from . import kube  # noqa: F401  (loads the cluster configuration)
from .helm import list_helm_releases
from .read import (
    check_permission, describe_deployment, describe_node, describe_pod, get_cluster_events,
    get_pod_events, get_pod_logs, get_pod_status, get_resource, get_resource_usage, list_configmaps,
    list_cronjobs, list_daemonsets, list_deployments, list_hpas, list_ingresses, list_jobs,
    list_namespaces, list_nodes, list_pvcs, list_replicasets, list_services, list_statefulsets,
)

READ_TOOLS = {t.name: t for t in (
    list_namespaces, get_pod_status, get_pod_logs, get_pod_events, describe_pod, get_cluster_events,
    list_nodes, describe_node, list_deployments, describe_deployment, list_replicasets, list_services,
    list_ingresses, list_configmaps, list_pvcs, list_jobs, list_cronjobs, list_statefulsets,
    list_daemonsets, list_hpas, get_resource_usage, get_resource, check_permission,
    list_helm_releases,
)}
