import copy
import itertools
import time

import pytest
from fastapi.testclient import TestClient

from app import main
from app.agent import judge, loop, nodes
from app.sessions import Sessions

IDS = itertools.count()
FIX = {"tool": "scale", "args": {"kind": "Deployment", "name": "web", "namespace": "demo", "replicas": 2}, "reason": "r"}
DIAGNOSIS = ("submit_diagnosis", {"report": "broken", "remediation_needed": True, "issues": ["one"]})
PLAN = ("submit_plan", {"summary": "scale it", "actions": [FIX]})
GOOD, BAD = [("submit_verdict", {"goal_achieved": ok, "findings": "f"}) for ok in (True, False)]


class Model:
    """Plays back scripted replies and checks the conversation is append-only and well formed."""
    def __init__(self):
        self.script, self.seen = [], []

    def __call__(self, role, system, messages, specs):
        previous = self.seen[-1] if self.seen else []
        if len(messages) > 1:
            assert messages[:len(previous)] == previous, "history was edited"
        used = [b["toolUse"]["toolUseId"] for m in messages for b in m["content"] if "toolUse" in b]
        answered = [b["toolResult"]["toolUseId"] for m in messages for b in m["content"] if "toolResult" in b]
        assert used == answered, "every tool call needs exactly one result"
        self.seen.append(copy.deepcopy(messages))
        reply = self.script.pop(0)
        if isinstance(reply, str):
            return {"stopReason": reply, "output": {"message": {"role": "assistant", "content": [{"text": "hm"}]}}}
        calls = reply if isinstance(reply, list) else [reply]
        return {"stopReason": "tool_use", "output": {"message": {"role": "assistant", "content": [
            {"reasoningContent": {"reasoningText": {"text": "", "signature": "s"}}},
            *({"toolUse": {"toolUseId": f"t{next(IDS)}", "name": n, "input": i}} for n, i in calls)]}}}


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(loop, "converse", fake)
    monkeypatch.setattr(nodes.time, "sleep", lambda s: None)
    return fake


@pytest.fixture
def api(monkeypatch, cluster):
    cluster.add("Deployment", "demo", "web", spec={"replicas": 1, "selector": {}})
    monkeypatch.setattr(main, "sessions", Sessions())
    return TestClient(main.app)


def wait(api, session_id):
    for _ in range(200):
        view = api.get(f"/api/sessions/{session_id}").json()
        if view["status"] != "running":
            return view
        time.sleep(0.02)
    raise AssertionError("still running")


def ask(api):
    response = api.post("/api/query", json={"query": "fix web"})
    assert response.status_code == 202
    return wait(api, response.json()["session_id"])


def decide(api, view, approved=True, plan_id=None):
    return api.post("/api/decision", json={"session_id": view["session_id"], "approved": approved,
                                           "plan_id": plan_id or view["plan"]["id"]})


def test_question_needs_no_approval(api, model):
    model.script = [("submit_diagnosis", {"report": "all fine", "remediation_needed": False})]
    view = ask(api)
    assert view["status"] == "done" and view["diagnostic_report"] == "all fine" and view["plan"] is None


def test_approve_runs_exactly_the_plan_once(api, model, cluster):
    model.script = [DIAGNOSIS, PLAN, GOOD]
    view = ask(api)
    assert view["status"] == "awaiting_decision" and cluster.writes == []
    assert decide(api, view, plan_id="other").status_code == 409
    assert decide(api, view).status_code == 200
    assert decide(api, view).status_code == 409
    done = wait(api, view["session_id"])
    assert done["status"] == "done" and done["goal_achieved"]
    assert decide(api, view).status_code == 409
    assert cluster.writes == [("PATCH", "Deployment", "web")]


def test_reject_changes_nothing(api, model, cluster):
    model.script = [DIAGNOSIS, PLAN]
    view = ask(api)
    assert decide(api, view, approved=False).json()["status"] == "cancelled"
    assert decide(api, view).status_code == 409
    assert cluster.writes == []


def test_every_retry_needs_a_new_approval(api, model, cluster):
    model.script = [DIAGNOSIS] + [PLAN, BAD] * 3
    view = ask(api)
    for attempt in range(1, 4):
        assert len(cluster.writes) == attempt - 1
        old = view
        decide(api, view)
        view = wait(api, view["session_id"])
        assert len(cluster.writes) == attempt
        if attempt < 3:
            assert view["status"] == "awaiting_retry"
            assert decide(api, old).status_code == 409
            api.post("/api/retry", json={"session_id": view["session_id"], "retry": True})
            view = wait(api, view["session_id"])
            assert view["status"] == "awaiting_decision" and view["plan"]["id"] != old["plan"]["id"]
            assert decide(api, old).status_code == 409
    assert view["status"] == "done" and not view["goal_achieved"] and len(view["attempts"]) == 3


def test_stop_retrying(api, model):
    model.script = [DIAGNOSIS, PLAN, BAD]
    view = ask(api)
    decide(api, view)
    wait(api, view["session_id"])
    stopped = api.post("/api/retry", json={"session_id": view["session_id"], "retry": False}).json()
    assert stopped["status"] == "cancelled"


@pytest.mark.parametrize("after_failure", [False, True])
def test_guidance_replaces_the_plan(api, model, cluster, after_failure):
    model.script = [DIAGNOSIS, PLAN, *([BAD] if after_failure else []), PLAN, GOOD]
    old = view = ask(api)
    if after_failure:
        decide(api, view)
        view = wait(api, view["session_id"])
    api.post("/api/guidance", json={"session_id": view["session_id"], "instruction": "use two replicas"})
    view = wait(api, view["session_id"])
    assert view["status"] == "awaiting_decision"
    assert "use two replicas" in model.seen[-1][0]["content"][0]["text"]
    assert decide(api, old).status_code == 409
    decide(api, view)
    assert wait(api, view["session_id"])["goal_achieved"]


def test_issue_selection(api, model):
    model.script = [("submit_diagnosis", {"report": "r", "remediation_needed": True, "issues": ["alpha", "beta"]}), PLAN]
    view = ask(api)
    assert view["status"] == "awaiting_issue_selection"
    body = {"session_id": view["session_id"], "selected_indices": [5]}
    assert api.post("/api/select-issues", json=body).status_code == 400
    api.post("/api/select-issues", json={**body, "selected_indices": [1]})
    assert wait(api, view["session_id"])["status"] == "awaiting_decision"
    prompt = model.seen[-1][0]["content"][0]["text"]
    assert "ONLY these issues:\n- beta" in prompt


def test_rejected_plan_is_corrected_by_the_model(api, model, cluster):
    outside = {**FIX, "args": {**FIX["args"], "namespace": "kube-system"}}
    model.script = [DIAGNOSIS, ("submit_plan", {"summary": "s", "actions": [outside]}), PLAN]
    view = ask(api)
    assert view["plan"]["actions"][0]["args"]["namespace"] == "demo"
    assert "read-only" in str(model.seen[-1]) and cluster.writes == []


def test_plan_without_actions_cannot_be_approved(api, model):
    model.script = [DIAGNOSIS, ("submit_plan", {"summary": "ask an admin", "actions": []})]
    view = ask(api)
    assert view["status"] == "no_action" and decide(api, view).status_code == 409


def test_loop_handles_bad_calls_and_plain_text(api, model):
    model.script = [[("no_such_tool", {}), ("get_pod_logs", {})], "end_turn",
                    ("submit_diagnosis", {"nonsense": 1}),
                    ("submit_diagnosis", {"report": "ok", "remediation_needed": False})]
    view = ask(api)
    assert view["status"] == "done" and view["diagnostic_report"] == "ok"


@pytest.mark.parametrize("reason, text", [("refusal", "declined"), ("max_tokens", "output space"), ("x", "(x)")])
def test_model_stops_are_reported(api, model, reason, text):
    model.script = [reason]
    view = ask(api)
    assert view["status"] == "error" and text in view["error"]


def test_restart_keeps_pending_plans_but_never_resumes_a_write(api, model, cluster, monkeypatch):
    model.script = [DIAGNOSIS, PLAN]
    view = ask(api)
    monkeypatch.setattr(main, "sessions", Sessions())  # same checkpoints, no in-memory activity
    assert api.get(f"/api/sessions/{view['session_id']}").json()["status"] == "awaiting_decision"
    main.sessions._update(view["session_id"], {"approval": "approved"}, "propose_remediation")
    after = api.get(f"/api/sessions/{view['session_id']}").json()
    assert after["status"] == "error" and "restarted" in after["error"]
    assert decide(api, view).status_code == 409 and cluster.writes == []


def test_unknown_session(api):
    assert api.get("/api/sessions/nope").status_code == 404
    assert api.post("/api/retry", json={"session_id": "nope", "retry": True}).status_code == 404


def test_answers_are_saved_with_their_score(api, model, monkeypatch):
    claims = [{"claim": "a", "verdict": "supported"}, {"claim": "b", "verdict": "unsupported"}]
    monkeypatch.setenv("GRADE_RESPONSES", "true")
    monkeypatch.setattr(judge, "converse", lambda *a: {"stopReason": "tool_use", "output": {"message": {"content": [
        {"toolUse": {"toolUseId": "g", "name": "submit_claims", "input": {"claims": claims}}}]}}})
    model.script = [("list_nodes", {}), ("submit_diagnosis", {"report": "password=hunter22", "remediation_needed": False})]
    ask(api)
    main.sessions._grader.shutdown(wait=True)
    row, = main.sessions._store.responses
    assert (row["kind"], row["score"], row["reads"]) == ("diagnosis", 50, 1)
    assert "hunter22" not in row["response"] and row["claims"] == claims


def test_answer_without_reads_is_not_scored():
    assert judge.grade("q", "a", [])[0] is None


def test_failing_judge_does_not_break_the_session(api, model, monkeypatch):
    monkeypatch.setenv("GRADE_RESPONSES", "true")
    monkeypatch.setattr(judge, "converse", lambda *a: 1 / 0)
    model.script = [("list_nodes", {}), ("submit_diagnosis", {"report": "ok", "remediation_needed": False})]
    assert ask(api)["status"] == "done"
    main.sessions._grader.shutdown(wait=True)
    row, = main.sessions._store.responses
    assert row["score"] is None and "ZeroDivisionError" in row["note"]
