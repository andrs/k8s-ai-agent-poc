"""Write tools.

The model never calls these directly. It submits a plan of actions; `check_plan` validates every
action (arguments, guards, server-side dry run) before a human sees it, and `execute_plan` runs
exactly the approved actions.
"""
import copy
import datetime
import json
import logging
import time
from typing import Any, Callable, Literal, Optional

import yaml
from kubernetes.client.rest import ApiException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import kube
from .guards import Refused, check_namespace, is_standalone, restart_would_not_help, secret_refs

logger = logging.getLogger(__name__)
Workload = Literal["Deployment", "StatefulSet", "DaemonSet"]
WritableKind = Literal[tuple(kube.WRITABLE_KINDS)]


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Namespaced(Args):
    namespace: str = Field(min_length=1)


class SetImage(Namespaced):
    """Change a container's image on a workload, or on a standalone Pod."""
    kind: Literal["Pod", "Deployment", "StatefulSet", "DaemonSet"]
    name: str
    container: str
    image: str


class PatchResource(Namespaced):
    """Strategic merge patch, starting at the object root (e.g. {"spec": {...}}). Containers merge by
    name; set a field to null to remove it, or use {"name": "x", "$patch": "delete"} to remove a list
    item. Most Pod spec fields are immutable: patch the owner, or delete and re-apply."""
    kind: WritableKind
    name: str
    patch: dict[str, Any]


class ApplyManifest(Namespaced):
    """Create an object, or update it by server-side apply. One complete object as YAML. When
    re-creating a live object, drop status, uid, resourceVersion, managedFields, nodeName and the
    injected kube-api-access volumes."""
    manifest: str


class DeleteResource(Namespaced):
    """Delete an object. Only when the user asked for it, or directly followed in the same plan by
    apply_manifest for the same object because an immutable field must change."""
    kind: WritableKind
    name: str


class Scale(Namespaced):
    """Set the replica count."""
    kind: Literal["Deployment", "StatefulSet"]
    name: str
    replicas: int = Field(ge=0, le=50)


class RolloutRestart(Namespaced):
    """Rolling restart. Only for transient faults where the spec is already correct."""
    kind: Workload
    name: str


class RestartPod(Namespaced):
    """Delete one controller-owned pod so its controller recreates it."""
    name: str


class LabelNode(Args):
    """Add or change node labels; null removes one. kubernetes.io and k8s.io keys are not allowed."""
    node: str
    labels: dict[str, Optional[str]] = Field(min_length=1)


class Context:
    """What earlier actions in the same plan would have done, so later ones can be checked."""
    def __init__(self, dry_run: bool):
        self.dry_run = dry_run
        self.deleted: set[tuple] = set()
        self.created: set[tuple] = set()
        self.warnings: list[str] = []


def _existing(ctx: Context, kind: str, namespace: str, name: str) -> dict | None:
    """The live object. None (dry run only) if an earlier action in this plan creates it."""
    key = (kind, namespace, name)
    if ctx.dry_run and key in ctx.created:
        ctx.warnings.append("Not dry-run checked: depends on an earlier step.")
        return None
    if ctx.dry_run and key in ctx.deleted:
        raise Refused(f"{kind}/{name} is deleted by an earlier step in this plan.")
    obj = kube.get_object(kind, namespace, name)
    if obj is None:
        raise Refused(f"{kind}/{name} does not exist in namespace '{namespace}'.")
    return obj


def _patch(ctx: Context, kind: str, namespace: str, name: str, patch: dict) -> None:
    if _existing(ctx, kind, namespace, name) is None:
        return
    kube.request("PATCH", kube.object_path(kind, namespace, name), patch,
                 "application/strategic-merge-patch+json", ctx.dry_run, {"fieldManager": kube.FIELD_MANAGER})


def _warn_secrets(ctx: Context, new: dict, old: dict | None) -> None:
    added = secret_refs(new) - secret_refs(old or {})
    if added:
        ctx.warnings.append(f"Gives this workload access to Secret(s): {', '.join(sorted(added))}.")


def _set_image(a: SetImage, ctx: Context) -> str:
    obj = _existing(ctx, a.kind, a.namespace, a.name)
    if obj is not None:
        spec = obj["spec"] if a.kind == "Pod" else obj["spec"]["template"]["spec"]
        names = {field: [c["name"] for c in spec.get(field) or []] for field in ("containers", "initContainers")}
        field = next((f for f, found in names.items() if a.container in found), None)
        if field is None:
            raise Refused(f"no container '{a.container}'; the containers are {names}.")
        patch = {"spec": {field: [{"name": a.container, "image": a.image}]}}
        _patch(ctx, a.kind, a.namespace, a.name, patch if a.kind == "Pod" else {"spec": {"template": patch}})
    return f"{a.kind}/{a.name}: container '{a.container}' set to image {a.image}"


def _patch_resource(a: PatchResource, ctx: Context) -> str:
    unexpected = set(a.patch) - {"spec", "data", "metadata", "binaryData"}
    if not a.patch or unexpected:
        raise Refused("the patch must start at the object root with spec, data or metadata.")
    old = _existing(ctx, a.kind, a.namespace, a.name)
    if old is not None:
        _warn_secrets(ctx, a.patch, old)
        _patch(ctx, a.kind, a.namespace, a.name, a.patch)
    return f"{a.kind}/{a.name}: patched"


def _apply_manifest(a: ApplyManifest, ctx: Context) -> str:
    try:
        docs = [d for d in yaml.safe_load_all(a.manifest) if d]
    except yaml.YAMLError as e:
        raise Refused(f"invalid YAML: {e}")
    if len(docs) != 1 or not isinstance(docs[0], dict):
        raise Refused("give exactly one object per apply_manifest action.")
    obj = docs[0]
    kind, meta = obj.get("kind"), obj.get("metadata") or {}
    if kind not in kube.WRITABLE_KINDS:
        raise Refused(f"kind '{kind}' cannot be written. Allowed: {', '.join(kube.WRITABLE_KINDS)}.")
    api_version = kube.WRITABLE_KINDS[kind][0].split("/", 1)[1]
    if obj.get("apiVersion") != api_version:
        raise Refused(f"apiVersion for {kind} must be {api_version}.")
    name = meta.get("name")
    if not name:
        raise Refused("metadata.name is required.")
    if meta.get("namespace", a.namespace) != a.namespace:
        raise Refused("metadata.namespace does not match the namespace argument.")
    obj = {**obj, "metadata": {k: v for k, v in {**meta, "namespace": a.namespace}.items()
                               if k not in ("managedFields", "resourceVersion", "uid", "creationTimestamp")}}
    obj.pop("status", None)

    key = (kind, a.namespace, name)
    recreated = key in ctx.deleted
    old = kube.get_object(kind, a.namespace, name)
    _warn_secrets(ctx, obj, old)
    if ctx.dry_run and recreated:
        # The old object still exists during the check, so validate the new one under another name.
        obj = copy.deepcopy(obj)
        name = obj["metadata"]["name"] = f"{name[:50].rstrip('-.')}-dryrun"
    kube.request("PATCH", kube.object_path(kind, a.namespace, name), json.dumps(obj),
                 "application/apply-patch+yaml", ctx.dry_run,
                 {"fieldManager": kube.FIELD_MANAGER, "force": "true"})
    ctx.deleted.discard(key)
    if old is None or recreated:
        ctx.created.add(key)
    return f"{kind}/{key[2]}: {'created' if old is None or recreated else 'updated'}"


def _delete_resource(a: DeleteResource, ctx: Context) -> str:
    obj = _existing(ctx, a.kind, a.namespace, a.name)
    if obj is not None:
        if a.kind == "Pod" and is_standalone(obj):
            ctx.warnings.append("Standalone pod: nothing recreates it unless a later step does.")
        if a.kind in ("PersistentVolumeClaim", "StatefulSet"):
            ctx.warnings.append("Stored data may be permanently lost.")
        path = kube.object_path(a.kind, a.namespace, a.name)
        kube.request("DELETE", path, dry_run=ctx.dry_run, query={"propagationPolicy": "Background"})
        if not ctx.dry_run:
            uid = obj["metadata"]["uid"]
            deadline = time.monotonic() + 60
            while (now := kube.get_object(a.kind, a.namespace, a.name)) and now["metadata"]["uid"] == uid:
                if time.monotonic() > deadline:
                    raise Refused(f"{a.kind}/{a.name} is still terminating after 60s (finalizer or slow shutdown).")
                time.sleep(1)
    ctx.deleted.add((a.kind, a.namespace, a.name))
    return f"{a.kind}/{a.name}: deleted"


def _scale(a: Scale, ctx: Context) -> str:
    if a.replicas == 0:
        ctx.warnings.append("Scales to zero: this workload stops serving.")
    _patch(ctx, a.kind, a.namespace, a.name, {"spec": {"replicas": a.replicas}})
    return f"{a.kind}/{a.name}: scaled to {a.replicas}"


def _rollout_restart(a: RolloutRestart, ctx: Context) -> str:
    obj = _existing(ctx, a.kind, a.namespace, a.name)
    if obj is not None:
        labels = obj["spec"]["selector"].get("matchLabels") or {}
        if ctx.dry_run and labels:
            pods = kube.request("GET", f"api/v1/namespaces/{a.namespace}/pods",
                                query={"labelSelector": ",".join(f"{k}={v}" for k, v in labels.items())})
            for pod in pods.get("items") or []:
                reason = restart_would_not_help(pod)
                if reason:
                    raise Refused(f"a restart would not help: {reason}. Fix that cause instead.")
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        _patch(ctx, a.kind, a.namespace, a.name, {"spec": {"template": {"metadata": {
            "annotations": {"kubectl.kubernetes.io/restartedAt": now}}}}})
    return f"{a.kind}/{a.name}: rolling restart started"


def _restart_pod(a: RestartPod, ctx: Context) -> str:
    pod = _existing(ctx, "Pod", a.namespace, a.name)
    if pod is not None:
        if is_standalone(pod):
            raise Refused("this is a standalone pod; deleting it would destroy it, not restart it.")
        reason = restart_would_not_help(pod)
        if reason:
            raise Refused(f"a restart would not help: {reason}. Fix that cause instead.")
        kube.request("DELETE", kube.object_path("Pod", a.namespace, a.name), dry_run=ctx.dry_run)
    return f"Pod/{a.name}: deleted so its controller recreates it"


def _label_node(a: LabelNode, ctx: Context) -> str:
    reserved = [k for k in a.labels if "kubernetes.io/" in k or "k8s.io/" in k]
    if reserved:
        raise Refused(f"reserved node labels cannot be changed: {', '.join(reserved)}.")
    ctx.warnings.append("Cluster-wide: affects scheduling for every workload that selects these labels.")
    kube.request("PATCH", f"api/v1/nodes/{a.node}", {"metadata": {"labels": a.labels}},
                 "application/strategic-merge-patch+json", ctx.dry_run, {"fieldManager": kube.FIELD_MANAGER})
    return f"Node/{a.node}: labels set {json.dumps(a.labels)}"


WRITE_TOOLS: dict[str, tuple[type[Args], Callable[[Any, Context], str]]] = {
    "set_image": (SetImage, _set_image),
    "patch_resource": (PatchResource, _patch_resource),
    "apply_manifest": (ApplyManifest, _apply_manifest),
    "delete_resource": (DeleteResource, _delete_resource),
    "scale": (Scale, _scale),
    "rollout_restart": (RolloutRestart, _rollout_restart),
    "restart_pod": (RestartPod, _restart_pod),
    "label_node": (LabelNode, _label_node),
}


def describe_write_tools() -> str:
    """Reference text for the model: every action, its rules and its JSON schema."""
    return "\n\n".join(
        f"{name}: {' '.join(model.__doc__.split())}\nargs schema: "
        + json.dumps({k: v for k, v in model.model_json_schema().items() if k in ("properties", "required")})
        for name, (model, _) in WRITE_TOOLS.items()
    )


def _run(action: dict, ctx: Context) -> str:
    """Run or dry-run one action. Raises Refused with a message fit for the model and the user."""
    if action["tool"] not in WRITE_TOOLS:
        raise Refused(f"unknown action '{action['tool']}'. Available: {', '.join(WRITE_TOOLS)}.")
    model, func = WRITE_TOOLS[action["tool"]]
    try:
        args = model.model_validate(action["args"])
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(map(str, err['loc'])) or 'args'}: {err['msg']}" for err in e.errors())
        raise Refused(f"invalid arguments: {problems}")
    if isinstance(args, Namespaced):
        check_namespace(args.namespace)
    try:
        return func(args, ctx)
    except ApiException as e:
        raise Refused(kube.api_error_message(e))


def check_plan(actions: list[dict]) -> tuple[list[list[str]], list[str]]:
    """Dry-run a plan. Returns (warnings per action, errors)."""
    ctx, warnings, errors = Context(dry_run=True), [], []
    for i, action in enumerate(actions, 1):
        ctx.warnings = []
        try:
            _run(action, ctx)
        except Refused as e:
            errors.append(f"Action {i} ({action['tool']}): {e}")
        warnings.append(ctx.warnings)
    return warnings, errors


def execute_plan(actions: list[dict], on_result: Callable[[dict], None], should_stop: Callable[[], bool]) -> list[dict]:
    """Run approved actions in order. Re-checks the whole plan first and stops at the first failure."""
    _, errors = check_plan(actions)
    if errors:
        return [{"ok": False, "message": "Nothing was changed. The cluster changed since this plan was "
                                         "checked: " + " ".join(errors)}]
    ctx, results = Context(dry_run=False), []
    for i, action in enumerate(actions):
        if should_stop():
            results.append({"ok": False, "message": f"Cancelled; {len(actions) - i} action(s) not run."})
            break
        try:
            result = {"ok": True, "message": _run(action, ctx)}
        except Refused as e:
            result = {"ok": False, "message": f"{action['tool']} failed: {e}"}
        except Exception as e:  # e.g. a network error: the outcome is unknown, so stop here
            logger.exception("action %s failed", action["tool"])
            result = {"ok": False, "message": f"{action['tool']} failed unexpectedly: {e}"}
        logger.info("action %s args=%s result=%s", action["tool"], json.dumps(action["args"])[:500], result)
        results.append(result)
        on_result(result)
        if not result["ok"]:
            if i + 1 < len(actions):
                results.append({"ok": False, "message": f"{len(actions) - i - 1} later action(s) not run."})
            break
    return results
