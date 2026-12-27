"""Drives the agent through the UI's API. Usage: smoke_client.py BASE_URL pending-pod|bad-image [--restart]"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE, SCENARIO = sys.argv[1:3]
NS = "ai-agent-demo"


def kubectl(*args, stdin=None):
    return subprocess.run(["kubectl", *args], input=stdin, text=True, capture_output=True, check=True).stdout


def api(path, body=None):
    request = urllib.request.Request(f"{BASE}/api/{path}", json.dumps(body).encode() if body else None,
                                     {"Content-Type": "application/json"})
    for attempt in range(10):
        try:
            return json.load(urllib.request.urlopen(request, timeout=30))
        except urllib.error.HTTPError as e:
            # Like the UI, tolerate a restarting backend, but only for reads.
            if e.code != 502 or body or attempt == 9:
                raise
            time.sleep(2)


def follow(session_id):
    started = time.time()
    while time.time() - started < 300:
        view = api(f"sessions/{session_id}")
        if view["status"] != "running":
            print(f"  [{time.time() - started:.0f}s] {view['status']}", flush=True)
            return view
        time.sleep(2)
    raise SystemExit("FAIL: timed out")


def expect(ok, text):
    print(("PASS: " if ok else "FAIL: ") + text, flush=True)
    if not ok:
        raise SystemExit(1)


def ask(query):
    print(f"ASK: {query}", flush=True)
    view = follow(api("query", {"query": query})["session_id"])
    if view["status"] == "awaiting_issue_selection":
        view = follow(api("select-issues", {"session_id": view["session_id"], "selected_indices": [0]})["session_id"])
    print("DIAGNOSIS:", view["diagnostic_report"])
    if view["plan"]:
        print("PLAN:", view["plan"]["summary"])
        for a in view["plan"]["actions"]:
            print("  -", a["tool"], json.dumps(a["args"]), a["warnings"])
    if view["error"]:
        print("ERROR:", view["error"])
    return view


def decide(view, approved):
    return api("decision", {"session_id": view["session_id"], "plan_id": view["plan"]["id"], "approved": approved})


if SCENARIO == "pending-pod":
    kubectl("apply", "-f", "-", stdin=f"""
apiVersion: v1
kind: Pod
metadata: {{name: web-pod, namespace: {NS}}}
spec:
  nodeSelector: {{type: web}}
  containers: [{{name: web, image: public.ecr.aws/docker/library/nginx:1.27-alpine}}]
""")
    time.sleep(3)
    read = lambda: (kubectl("-n", NS, "get", "pod", "web-pod", "-o", "jsonpath={.status.phase}"),
                    kubectl("get", "nodes", "-l", "type=web", "-o", "name"))
    healthy = lambda: read()[0] == "Running"
    question = f"The pod web-pod in namespace {NS} is not starting. Find out why and fix it."
else:
    kubectl("apply", "-f", "-", stdin=f"""
apiVersion: apps/v1
kind: Deployment
metadata: {{name: shop, namespace: {NS}}}
spec:
  selector: {{matchLabels: {{app: shop}}}}
  template:
    metadata: {{labels: {{app: shop}}}}
    spec:
      containers: [{{name: shop, image: "public.ecr.aws/docker/library/nginx:1.27-alpinee"}}]
""")
    time.sleep(8)
    read = lambda: kubectl("-n", NS, "get", "deploy", "shop", "-o", "jsonpath={.metadata.generation} {.spec.template.spec.containers[0].image}")
    healthy = lambda: kubectl("-n", NS, "get", "deploy", "shop", "-o", "jsonpath={.status.readyReplicas}") == "1"
    question = f"The shop deployment in {NS} has no ready pods. What is wrong? Please fix it."

before = read()
expect(not healthy(), f"broken before the agent runs: {before}")
if SCENARIO == "bad-image":
    first = ask(question)
    expect(first["status"] == "awaiting_decision", "agent waits for approval")
    expect(decide(first, False)["status"] == "cancelled", "rejection accepted")
    expect(read() == before, "rejecting changed nothing")
view = ask(question)
expect(view["status"] == "awaiting_decision", "agent waits for approval")
expect(read() == before, "nothing changed before approval")
if "--restart" in sys.argv:
    kubectl("-n", "ai-agent", "rollout", "restart", "deploy/ai-agent-backend")
    kubectl("-n", "ai-agent", "rollout", "status", "deploy/ai-agent-backend", "--timeout=120s")
    survived = api(f"sessions/{view['session_id']}")
    expect(survived["status"] == "awaiting_decision" and survived["plan"] == view["plan"], "pending plan survived a backend restart")
decide(view, True)
view = follow(view["session_id"])
print("RESULT:", json.dumps(view["attempts"][-1]["results"]), "\nVERIFIED:", view["attempts"][-1]["verification"])
expect(view["goal_achieved"], "agent confirms the goal is met")
expect(healthy(), f"cluster confirms it: {read()}")
