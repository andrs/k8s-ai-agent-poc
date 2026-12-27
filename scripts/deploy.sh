#!/usr/bin/env bash
# Deploys or updates everything in the cluster (idempotent).
set -euo pipefail
source "$(dirname "$0")/config.env"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REGISTRY="$(aws sts get-caller-identity --query Account --output text).dkr.ecr.${AWS_REGION}.amazonaws.com"

kubectl apply -f "$ROOT/k8s/platform/local-path-storage.yaml" -f "$ROOT/k8s/manifests/namespaces.yaml"
kubectl apply -f "$ROOT/k8s/platform/metrics-server.yaml"

if ! kubectl -n "$NAMESPACE" get secret ai-agent-db >/dev/null 2>&1; then
  # Piped through stdin so the password never appears in a process list or file.
  openssl rand -hex 24 | tr -d '\n' | kubectl -n "$NAMESPACE" create secret generic ai-agent-db --from-file=password=/dev/stdin
fi
aws ecr get-login-password | REGISTRY="$REGISTRY" NAMESPACE="$NAMESPACE" python3 -c '
import base64, json, os, sys
auth = base64.b64encode(b"AWS:" + sys.stdin.read().strip().encode()).decode()
print(json.dumps({"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/dockerconfigjson",
  "metadata": {"name": "ai-agent-registry", "namespace": os.environ["NAMESPACE"]},
  "stringData": {".dockerconfigjson": json.dumps({"auths": {os.environ["REGISTRY"]: {"auth": auth}}})}}))' \
  | kubectl apply --server-side --force-conflicts -f -

kubectl kustomize "$ROOT/k8s" | sed "s#image: REGISTRY/\(.*\):TAG#image: $REGISTRY/\1:$IMAGE_TAG#" | kubectl apply -f -
for w in statefulset/ai-agent-postgres deployment/ai-agent-backend deployment/ai-agent-frontend; do
  kubectl -n "$NAMESPACE" rollout status "$w" --timeout=180s
done
kubectl -n "$NAMESPACE" get pods,pvc
