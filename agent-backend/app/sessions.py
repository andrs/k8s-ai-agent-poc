"""Runs the graph in the background and turns its state into something the UI can poll."""
import logging
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .agent import MAX_ATTEMPTS, compiled_graph, judge
from .agent.loop import AgentError, Run
from .infra import bedrock
from .infra.conversation_store import ConversationStore

logger = logging.getLogger(__name__)
KEEP = 200


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


@dataclass
class Activity:
    """In-memory progress of a session. Everything that must survive a restart is in the graph state."""
    running: bool = False
    steps: list = field(default_factory=list)
    error: str | None = None
    cancel: threading.Event = field(default_factory=threading.Event)


class Sessions:
    def __init__(self, graph=compiled_graph, store: ConversationStore | None = None):
        self._graph = graph
        self._store = store or ConversationStore()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent")
        self._grader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="grader")
        self._lock = threading.Lock()
        self._activity: OrderedDict[str, Activity] = OrderedDict()

    # --- reading ---

    def _config(self, session_id: str) -> dict:
        return {"configurable": {"thread_id": session_id}}

    def view(self, session_id: str) -> dict:
        with self._lock:
            return self._view(session_id)

    def _view(self, session_id: str) -> dict:
        activity = self._activity.get(session_id)
        snapshot = self._graph.get_state(self._config(session_id))
        state = snapshot.values
        if not state and not activity:
            raise NotFound("Unknown session.")
        status, error = self._status(activity, state, snapshot.next)
        return {
            "session_id": session_id, "status": status, "error": error,
            "steps": list(activity.steps) if activity else [],
            "request": state.get("user_request", ""),
            "diagnostic_report": state.get("diagnostic_report", ""),
            "issues": state.get("issues") or [],
            "plan": state.get("plan"),
            "attempts": state.get("attempts") or [],
            "goal_achieved": bool(state.get("goal_achieved")),
            "max_attempts": MAX_ATTEMPTS,
        }

    @staticmethod
    def _status(activity: Activity | None, state: dict, next_nodes: tuple) -> tuple[str, str | None]:
        if activity and activity.running:
            return "running", None
        if activity and activity.error:
            return "error", activity.error
        if state.get("stopped") or state.get("approval") == "rejected":
            return "cancelled", None
        node = next_nodes[0] if next_nodes else None
        if node is None:
            return "done", None
        if node == "select_issues":
            return "awaiting_issue_selection", None
        if node == "propose_retry":
            return "awaiting_retry", None
        if node == "apply_remediation" and state.get("approval") == "pending":
            # A plan without actions is advice for a human: there is nothing to approve.
            return ("awaiting_decision" if state["plan"]["actions"] else "no_action"), None
        return "error", ("The backend restarted while this was running. "
                         "Some approved changes may have been applied; check before trying again.")

    # --- running ---

    def _start(self, session_id: str, graph_input) -> None:
        """Caller holds the lock."""
        activity = self._activity.setdefault(session_id, Activity())
        activity.running, activity.steps, activity.error, activity.cancel = True, [], None, threading.Event()
        self._activity.move_to_end(session_id)
        for old in [s for s, a in self._activity.items() if not a.running][:max(0, len(self._activity) - KEEP)]:
            del self._activity[old]
        self._pool.submit(self._run, session_id, activity, graph_input)

    def _run(self, session_id: str, activity: Activity, graph_input) -> None:
        started = time.monotonic()

        def step(text: str) -> None:
            activity.steps.append({"at": round(time.monotonic() - started, 1), "text": text})

        def answer(kind: str, request: str, response: str, evidence: list, goal_achieved: bool | None = None) -> None:
            row = self._store.record_response(session_id, kind, request, response, len(evidence), goal_achieved)
            if row is not None and judge.enabled():  # in the background: the user does not wait for the score
                self._grader.submit(self._grade, session_id, row, request, response, list(evidence))

        error = None
        bedrock.session_id.set(session_id)
        try:
            self._graph.invoke(graph_input, self._config(session_id),
                               context=Run(step, activity.cancel.is_set, answer))
        except AgentError as e:
            error = str(e)
        except Exception as e:
            logger.exception("session %s failed", session_id)
            error = f"The agent hit an unexpected error ({type(e).__name__}). See the backend logs."
        with self._lock:
            activity.error, activity.running = error, False
            view = self._view(session_id)
        if view["status"] not in ("awaiting_issue_selection", "awaiting_retry", "error"):
            self._remember(view)

    def _grade(self, session_id: str, row: int, request: str, response: str, evidence: list) -> None:
        bedrock.session_id.set(session_id)
        try:
            score, claims, note = judge.grade(request, response, evidence)
        except Exception as e:
            logger.exception("could not score response %s", row)
            score, claims, note = None, [], f"Not scored: {type(e).__name__}."
        self._store.record_grade(row, score, claims, note)

    def _remember(self, view: dict) -> None:
        text = view["diagnostic_report"]
        if view["plan"]:
            text += f"\nProposed: {view['plan']['summary']}"
        for attempt in view["attempts"]:
            text += "\nApplied: " + " ".join(r["message"] for r in attempt["results"])
            text += f"\nVerified: {attempt['verification']}"
        self._store.record(view["session_id"], view["request"], text)

    def _paused(self, session_id: str, *allowed: str) -> dict:
        view = self._view(session_id)
        if view["status"] not in allowed:
            raise Conflict(f"This session is '{view['status']}', so that action does not apply.")
        return view

    def _update(self, session_id: str, values: dict, as_node: str) -> None:
        self._graph.update_state(self._config(session_id), values, as_node=as_node)

    # --- actions ---

    def query(self, text: str) -> dict:
        session_id = str(uuid.uuid4())
        history = self._store.load_history()
        with self._lock:
            self._start(session_id, {"user_request": text, "history": history, "attempts": [], "guidance": []})
        return {"session_id": session_id, "status": "running"}

    def select_issues(self, session_id: str, indices: list[int]) -> dict:
        with self._lock:
            view = self._paused(session_id, "awaiting_issue_selection")
            issues = view["issues"]
            if not indices or any(not 0 <= i < len(issues) for i in indices):
                raise ValueError("Choose at least one valid issue.")
            self._update(session_id, {"selected_issues": [issues[i] for i in sorted(set(indices))]}, "select_issues")
            self._start(session_id, None)
            return self._view(session_id)

    def decide(self, session_id: str, plan_id: str, approved: bool) -> dict:
        with self._lock:
            view = self._paused(session_id, "awaiting_decision")
            if view["plan"]["id"] != plan_id:
                raise Conflict("The plan has changed since you reviewed it. Review the current plan.")
            # Recorded before starting, so the same approval can never be used twice.
            self._update(session_id, {"approval": "approved" if approved else "rejected"}, "propose_remediation")
            logger.info("plan %s %s", plan_id, "approved" if approved else "rejected")
            if approved:
                self._start(session_id, None)
            else:
                self._store.record(session_id, view["request"],
                                   f"{view['diagnostic_report']}\nThe user rejected the proposed fix: {view['plan']['summary']}")
            return self._view(session_id)

    def retry(self, session_id: str, retry: bool) -> dict:
        with self._lock:
            self._paused(session_id, "awaiting_retry")
            if retry:
                self._start(session_id, None)
            else:
                self._update(session_id, {"stopped": True}, "verify_remediation")
            return self._view(session_id)

    def guide(self, session_id: str, instruction: str) -> dict:
        with self._lock:
            view = self._paused(session_id, "awaiting_decision", "awaiting_retry", "no_action")
            state = self._graph.get_state(self._config(session_id)).values
            # Resume after the step that leads to planning, which discards the current plan's approval.
            node = "verify_remediation" if view["status"] == "awaiting_retry" else "select_issues"
            self._update(session_id, {"guidance": [*(state.get("guidance") or []), instruction],
                                      "approval": "superseded"}, node)
            self._start(session_id, None)
            return self._view(session_id)

    def cancel(self, session_id: str) -> dict:
        with self._lock:
            activity = self._activity.get(session_id)
            if activity and activity.running:
                activity.cancel.set()
            return self._view(session_id)
