import shutil

import pytest

from app.tools import helm
from app.tools.write import check_plan, execute_plan

pytestmark = pytest.mark.skipif(not shutil.which("helm"), reason="needs the helm client")

DEPLOYMENT = """apiVersion: apps/v1
kind: Deployment
metadata: {name: "{{ .Release.Name }}"}
spec:
  selector: {matchLabels: {app: web}}
  template:
    metadata: {labels: {app: web}}
    spec: {containers: [{name: c, image: {{ .Values.image | quote }}}]}
"""


def ns(name="cka-one"):
    return {"tool": "create_lab_namespace", "args": {"name": name}}


def install(namespace="cka-one", template=DEPLOYMENT, filename="deployment.yaml"):
    return {"tool": "helm_install", "args": {"namespace": namespace, "release": "web", "chart_name": "web",
            "templates": {filename: template}, "values": {"image": "kodekloud/click-counter:latest"}}}


def test_lab_plan(cluster, monkeypatch):
    calls, real = [], helm.run_helm
    monkeypatch.setattr(helm, "run_helm", lambda *a: real(*a) if a[0] == "template" else calls.append(a) or "")
    plan = [ns(), install()]
    warnings, errors = check_plan(plan)
    assert errors == [] and "Not dry-run checked" in warnings[1][0]
    assert cluster.writes == [] and calls == []
    assert all(r["ok"] for r in execute_plan(plan, lambda r: None, lambda: False))
    assert cluster.writes == [("POST", "Namespace", "cka-one"), ("POST", "RoleBinding", "cka-one")]
    assert [c[:3] for c in calls] == [("upgrade", "--install", "web")]
    assert calls[0][-2:] == ("-n", "cka-one")


@pytest.mark.parametrize("action, message", [
    (ns("prod"), "not a lab namespace"),
    (ns("cka-../x"), "not a lab namespace"),
    (install("demo"), "not a lab namespace"),
    (install("kube-system"), "read-only"),
    (install(template='{{ lookup "v1" "Secret" "x" "y" }}'), "templates may only use"),
    (install(filename="../x.yaml"), "must look like"),
    (install(template="apiVersion: v1\nkind: Secret\nmetadata: {name: s}"), "cannot be written"),
    (install(template=DEPLOYMENT.replace("metadata: {name:", "metadata: {namespace: default, name:")), "another namespace"),
    ({"tool": "delete_lab_namespace", "args": {"name": "cka-foreign"}}, "not created by the agent"),
])
def test_refused(cluster, action, message):
    cluster.namespaces["cka-foreign"] = {"metadata": {"name": "cka-foreign"}}
    _, errors = check_plan([action])
    assert len(errors) == 1 and message in errors[0]
    assert cluster.writes == []


def test_rendered_values():
    import tempfile
    with tempfile.TemporaryDirectory() as root:
        chart = helm.write_chart(root, "web", "0.1.0", "1", {"d.yaml": DEPLOYMENT}, {"image": "nginx:alpine"})
        obj, = helm.render(chart, "rel", "cka-one")
    assert obj["metadata"]["name"] == "rel"
    assert obj["spec"]["template"]["spec"]["containers"][0]["image"] == "nginx:alpine"


ROLE = """apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: gateway-reader}
rules: [{apiGroups: [""], resources: [pods, services], verbs: [list]}]
"""
BINDING = """apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: gateway-reader-binding}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: gateway-reader}
subjects: [{kind: ServiceAccount, name: gateway-sa, namespace: cka-one}]
"""


def apply(manifest, namespace="cka-one"):
    return {"tool": "apply_manifest", "args": {"namespace": namespace, "manifest": manifest}}


def test_rbac_exercise_in_a_lab(cluster):
    account = "apiVersion: v1\nkind: ServiceAccount\nmetadata: {name: gateway-sa}"
    plan = [apply(account), apply(ROLE), apply(BINDING)]
    warnings, errors = check_plan(plan)
    assert errors == [] and "binds a Role" in warnings[2][0] and cluster.writes == []
    assert all(r["ok"] for r in execute_plan(plan, lambda r: None, lambda: False))
    assert [w[1] for w in cluster.writes] == ["ServiceAccount", "Role", "RoleBinding"]


@pytest.mark.parametrize("action, message", [
    (apply(ROLE, "demo"), "only be written in cka-"),
    (apply(BINDING.replace("gateway-reader-binding", "ai-agent-lab")), "own access"),
    ({"tool": "delete_resource", "args": {"namespace": "cka-one", "kind": "RoleBinding", "name": "ai-agent-lab"}}, "own access"),
    ({"tool": "delete_resource", "args": {"namespace": "demo", "kind": "ServiceAccount", "name": "x"}}, "only be written in cka-"),
])
def test_rbac_refused(cluster, action, message):
    _, errors = check_plan([action])
    assert len(errors) == 1 and message in errors[0] and cluster.writes == []


ROUTE = """apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata: {name: web}
spec: {parentRefs: [{name: web}]}
"""


def test_gateway_api_in_a_lab(cluster):
    gateway = "apiVersion: gateway.networking.k8s.io/v1\nkind: Gateway\nmetadata: {name: web}\nspec: {gatewayClassName: nginx}"
    plan = [apply(gateway), apply(ROUTE)]
    assert check_plan(plan)[1] == []
    assert all(r["ok"] for r in execute_plan(plan, lambda r: None, lambda: False))
    assert [w[1] for w in cluster.writes] == ["Gateway", "HTTPRoute"]
    cluster.patch_types.clear()
    patch = {"tool": "patch_resource", "args": {"namespace": "cka-one", "kind": "HTTPRoute", "name": "web",
                                                "patch": {"spec": {"hostnames": ["a.example"]}}}}
    assert check_plan([patch])[1] == [] and cluster.patch_types == ["application/merge-patch+json"]


def test_gateway_api_refused_outside_labs(cluster):
    _, errors = check_plan([apply(ROUTE, "demo")])
    assert len(errors) == 1 and "only be written in cka-" in errors[0] and cluster.writes == []
