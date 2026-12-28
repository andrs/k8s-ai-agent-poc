import json
import logging

from kubernetes import client, config
from kubernetes.client.rest import ApiException

logger = logging.getLogger(__name__)

try:
    config.load_incluster_config()
except config.ConfigException:
    try:
        config.load_kube_config()
    except Exception as e:
        logger.error("No Kubernetes configuration found: %s", e)

FIELD_MANAGER = "ai-agent"

# The only kinds the agent can write: kind -> (API path, plural). Must match k8s/manifests/rbac.yaml.
WRITABLE_KINDS = {
    "Pod": ("api/v1", "pods"),
    "Service": ("api/v1", "services"),
    "ConfigMap": ("api/v1", "configmaps"),
    "PersistentVolumeClaim": ("api/v1", "persistentvolumeclaims"),
    "Deployment": ("apis/apps/v1", "deployments"),
    "StatefulSet": ("apis/apps/v1", "statefulsets"),
    "DaemonSet": ("apis/apps/v1", "daemonsets"),
    "Job": ("apis/batch/v1", "jobs"),
    "CronJob": ("apis/batch/v1", "cronjobs"),
    "Ingress": ("apis/networking.k8s.io/v1", "ingresses"),
    "NetworkPolicy": ("apis/networking.k8s.io/v1", "networkpolicies"),
    "HorizontalPodAutoscaler": ("apis/autoscaling/v2", "horizontalpodautoscalers"),
    "Gateway": ("apis/gateway.networking.k8s.io/v1", "gateways"),
    "HTTPRoute": ("apis/gateway.networking.k8s.io/v1", "httproutes"),
    "ServiceAccount": ("api/v1", "serviceaccounts"),
    "Role": ("apis/rbac.authorization.k8s.io/v1", "roles"),
    "RoleBinding": ("apis/rbac.authorization.k8s.io/v1", "rolebindings"),
}
# Writable only in lab namespaces.
LAB_ONLY_KINDS = ("ServiceAccount", "Role", "RoleBinding", "Gateway", "HTTPRoute")
# Custom resources: the API server rejects strategic merge patches for them.
MERGE_PATCH_KINDS = ("Gateway", "HTTPRoute")


def api_error_message(e: ApiException) -> str:
    try:
        message = json.loads(e.body).get("message")
        if message:
            return f"{message} (HTTP {e.status})"
    except (TypeError, ValueError, AttributeError):
        pass
    return f"{e.reason} (HTTP {e.status})"


def request(method: str, path: str, body=None, content_type: str = "application/json",
            dry_run: bool = False, query: dict | None = None) -> dict:
    params = list((query or {}).items())
    if dry_run:
        params.append(("dryRun", "All"))
    return client.ApiClient().call_api(
        f"/{path}", method, query_params=params, body=body,
        header_params={"Accept": "application/json", "Content-Type": content_type},
        auth_settings=["BearerToken"], response_type="object",
        _return_http_data_only=True, _request_timeout=30,
    )


def object_path(kind: str, namespace: str, name: str) -> str:
    base, plural = WRITABLE_KINDS[kind]
    return f"{base}/namespaces/{namespace}/{plural}/{name}"


def get_object(kind: str, namespace: str, name: str) -> dict | None:
    """The live object, or None if it does not exist."""
    try:
        return request("GET", object_path(kind, namespace, name))
    except ApiException as e:
        if e.status == 404:
            return None
        raise
