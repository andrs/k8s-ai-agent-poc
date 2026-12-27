#!/usr/bin/env bash
# Tests, builds and pushes both images. Tags are immutable: set IMAGE_TAG for each new version.
set -euo pipefail
source "$(dirname "$0")/config.env"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REGISTRY="$(aws sts get-caller-identity --query Account --output text).dkr.ecr.${AWS_REGION}.amazonaws.com"
DOCKER="sudo docker"

backend() {
  $DOCKER build -q --target test -t kubecheck-test "$ROOT/agent-backend"
  $DOCKER run --rm --network none kubecheck-test
  $DOCKER build -q --target runtime -t "$REGISTRY/$BACKEND_REPO:$IMAGE_TAG" "$ROOT/agent-backend"
}
frontend() { $DOCKER build -q -t "$REGISTRY/$FRONTEND_REPO:$IMAGE_TAG" "$ROOT/agent-interface"; }

backend & b=$!; frontend & f=$!
wait $b; wait $f
trap '$DOCKER logout "$REGISTRY" >/dev/null' EXIT
aws ecr get-login-password | $DOCKER login --username AWS --password-stdin "$REGISTRY" >/dev/null 2>&1
$DOCKER push -q "$REGISTRY/$BACKEND_REPO:$IMAGE_TAG" & b=$!
$DOCKER push -q "$REGISTRY/$FRONTEND_REPO:$IMAGE_TAG" & f=$!
wait $b; wait $f
