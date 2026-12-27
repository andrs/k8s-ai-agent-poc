#!/usr/bin/env bash
# End-to-end test through the UI's API: a pending pod, and a bad image tag.
set -euo pipefail
source "$(dirname "$0")/config.env"
cd "$(dirname "$0")"
OUT="$(mktemp -d)"
kubectl -n "$NAMESPACE" port-forward svc/ai-agent-frontend 13000:3000 >/dev/null & pf=$!
cleanup() {
  kill $pf 2>/dev/null; rm -rf "$OUT"
  kubectl -n "$DEMO_NAMESPACE" delete deploy/shop pod/web-pod --now --ignore-not-found >/dev/null
  kubectl label node worker type- >/dev/null
}
trap cleanup EXIT
for _ in $(seq 30); do curl -sf localhost:13000/api/health >/dev/null && break; sleep 0.5; done
declare -A pid; rc=0
for s in pending-pod bad-image; do python3 smoke_client.py http://localhost:13000 "$s" >"$OUT/$s" 2>&1 & pid[$s]=$!; done
for s in "${!pid[@]}"; do wait "${pid[$s]}" || rc=1; echo "===== $s"; cat "$OUT/$s"; done
echo "===== usage"; curl -s localhost:13000/api/usage; echo
exit $rc
