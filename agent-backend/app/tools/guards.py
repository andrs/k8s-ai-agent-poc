"""Rules RBAC cannot express. RBAC and the admission policy remain the hard boundary."""
import os
import re

AGENT_NAMESPACE = os.getenv("AGENT_NAMESPACE", "ai-agent")
WRITABLE_NAMESPACES = [n.strip() for n in os.getenv("WRITABLE_NAMESPACES", "default").split(",") if n.strip()]

# Namespaces the agent creates for exercises, where it may also use Helm. The prefix and label must
# match k8s/platform/admission-policy.yaml.
LAB_PREFIX = "cka-"
LAB_LABEL = "kubecheck/lab"


class Refused(Exception):
    """The action is not allowed. Retrying it unchanged will be refused again."""


SPEC_BAKED_REASONS = {
    "CreateContainerConfigError": "a referenced ConfigMap/Secret or key is missing or wrong",
    "ImagePullBackOff": "the image cannot be pulled",
    "ErrImagePull": "the image cannot be pulled",
    "InvalidImageName": "the image name is not valid",
    "CreateContainerError": "the container cannot be created from this spec",
    "RunContainerError": "the container cannot be started from this spec",
}


def is_lab_namespace(namespace: str) -> bool:
    return bool(re.fullmatch(LAB_PREFIX + r"[a-z0-9]([a-z0-9-]{0,40}[a-z0-9])?", namespace))


def check_namespace(namespace: str) -> None:
    if is_lab_namespace(namespace):
        return
    if namespace not in WRITABLE_NAMESPACES or namespace == AGENT_NAMESPACE:
        raise Refused(f"the agent may only change resources in: {', '.join(WRITABLE_NAMESPACES)} and {LAB_PREFIX}* lab namespaces. "
                      f"'{namespace}' is read-only, so a human must make this change.")


def restart_would_not_help(pod: dict) -> str | None:
    status = pod.get("status") or {}
    for cs in (status.get("containerStatuses") or []) + (status.get("initContainerStatuses") or []):
        reason = ((cs.get("state") or {}).get("waiting") or {}).get("reason")
        if reason in SPEC_BAKED_REASONS:
            return f"{reason}: {SPEC_BAKED_REASONS[reason]}"
    for cond in status.get("conditions") or []:
        if cond.get("type") == "PodScheduled" and cond.get("status") == "False":
            return f"it cannot be scheduled: {(cond.get('message') or '')[:200]}"
    return None


def is_standalone(obj: dict) -> bool:
    return not (obj.get("metadata") or {}).get("ownerReferences")


def secret_refs(node) -> set[str]:
    """Names of all Secrets referenced anywhere in a manifest or patch."""
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("secretKeyRef", "secretRef") and isinstance(value, dict) and value.get("name"):
                found.add(value["name"])
            elif key == "secret" and isinstance(value, dict):
                name = value.get("secretName") or value.get("name")
                if name:
                    found.add(name)
            found |= secret_refs(value)
    elif isinstance(node, list):
        for item in node:
            found |= secret_refs(item)
    return found
