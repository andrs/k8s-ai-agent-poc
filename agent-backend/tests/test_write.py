import pytest

from app.tools.write import check_plan, execute_plan

POD = "apiVersion: v1\nkind: Pod\nmetadata: {name: web}\nspec: {containers: [{name: c, image: nginx}]}"


def act(tool, **args):
    return {"tool": tool, "args": args}


def deployment(cluster, name="web", namespace="demo", **spec):
    cluster.add("Deployment", namespace, name, spec={"selector": {"matchLabels": {"app": name}},
                "template": {"spec": {"containers": [{"name": "c", "image": "nginx:bad"}], **spec}}})


def run(actions, stop=lambda: False):
    return execute_plan(actions, lambda r: None, stop)


@pytest.mark.parametrize("action, message", [
    (act("scale", kind="Deployment", name="web", namespace="kube-system", replicas=1), "read-only"),
    (act("scale", kind="Deployment", name="web", namespace="ai-agent", replicas=1), "read-only"),
    (act("scale", kind="Deployment", name="web", namespace="demo", replicas=-1), "invalid arguments"),
    (act("scale", kind="Deployment", name="web", namespace="demo", replicas=1, force=True), "invalid arguments"),
    (act("scale", kind="Deployment", name="missing", namespace="demo", replicas=1), "does not exist"),
    (act("exec", command="id"), "unknown action"),
    (act("delete_resource", kind="Secret", name="s", namespace="demo"), "invalid arguments"),
    (act("apply_manifest", namespace="demo", manifest="apiVersion: v1\nkind: Secret\nmetadata: {name: s}"), "cannot be written"),
    (act("apply_manifest", namespace="demo", manifest="apiVersion: v1\nkind: Pod\nmetadata: {name: p, namespace: kube-system}"), "does not match"),
    (act("apply_manifest", namespace="demo", manifest=f"{POD}\n---\n{POD}"), "exactly one object"),
    (act("set_image", kind="Deployment", name="web", namespace="demo", container="nope", image="x"), "no container"),
    (act("patch_resource", kind="Deployment", name="web", namespace="demo", patch={"replicas": 2}), "object root"),
    (act("label_node", node="worker", labels={"node-role.kubernetes.io/control-plane": ""}), "reserved"),
])
def test_refused(cluster, action, message):
    deployment(cluster)
    _, errors = check_plan([action])
    assert len(errors) == 1 and message in errors[0]
    assert not run([action])[0]["ok"]
    assert cluster.writes == []


def test_check_never_writes_and_execute_does(cluster):
    deployment(cluster)
    plan = [act("set_image", kind="Deployment", name="web", namespace="demo", container="c", image="nginx:1.27")]
    assert check_plan(plan) == ([[]], [])
    assert cluster.writes == []
    assert run(plan)[0]["ok"]
    assert cluster.writes == [("PATCH", "Deployment", "web")]


def test_recreate_and_dependent_steps(cluster):
    cluster.add("Pod", "demo", "web", spec={"containers": []})
    plan = [act("delete_resource", kind="Pod", name="web", namespace="demo"),
            act("apply_manifest", namespace="demo", manifest=POD),
            act("patch_resource", kind="Pod", name="web", namespace="demo", patch={"metadata": {"labels": {"a": "b"}}})]
    warnings, errors = check_plan(plan)
    assert errors == []
    assert "Standalone pod" in warnings[0][0] and "Not dry-run checked" in warnings[2][0]
    assert all(r["ok"] for r in run(plan))
    assert [w[0] for w in cluster.writes] == ["DELETE", "PATCH", "PATCH"]


def test_restart_refusals(cluster):
    cluster.add("Pod", "demo", "alone", spec={})
    stuck = {"containerStatuses": [{"state": {"waiting": {"reason": "ImagePullBackOff"}}}]}
    cluster.add("Pod", "demo", "owned", metadata={"ownerReferences": [{"kind": "ReplicaSet"}]}, spec={}, status=stuck)
    deployment(cluster)
    _, errors = check_plan([act("restart_pod", name="alone", namespace="demo"),
                            act("restart_pod", name="owned", namespace="demo"),
                            act("rollout_restart", kind="Deployment", name="web", namespace="demo")])
    assert "standalone" in errors[0] and "ImagePullBackOff" in errors[1] and "ImagePullBackOff" in errors[2]


def test_new_secret_access_is_flagged(cluster):
    deployment(cluster)
    patch = {"spec": {"template": {"spec": {"containers": [{"name": "c", "envFrom": [{"secretRef": {"name": "db"}}]}]}}}}
    warnings, errors = check_plan([act("patch_resource", kind="Deployment", name="web", namespace="demo", patch=patch)])
    assert errors == [] and "db" in warnings[0][0]


def test_nothing_runs_if_any_action_fails_recheck(cluster):
    deployment(cluster)
    results = run([act("scale", kind="Deployment", name="web", namespace="demo", replicas=2),
                   act("scale", kind="Deployment", name="gone", namespace="demo", replicas=2)])
    assert "Nothing was changed" in results[0]["message"] and cluster.writes == []


def test_api_denial_and_cancel(cluster):
    deployment(cluster)
    plan = [act("scale", kind="Deployment", name="web", namespace="demo", replicas=2)]
    assert "Cancelled" in run(plan, stop=lambda: True)[0]["message"]
    cluster.deny = "Forbidden"
    assert "Forbidden" in check_plan(plan)[1][0]
    assert cluster.writes == []
