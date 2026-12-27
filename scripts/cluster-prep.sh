#!/usr/bin/env bash
# Cluster prerequisites (idempotent): metadata policy, then hop limit, then CoreDNS upstream.
set -euo pipefail
source "$(dirname "$0")/config.env"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

kubectl apply -f "$ROOT/k8s/platform/metadata-policy.yaml"
for _ in $(seq 20); do
  [ "$(kubectl get ccnp deny-ec2-metadata -o jsonpath='{.status.conditions[?(@.type=="Valid")].status}')" = True ] && break
  sleep 1
done
[ "$(kubectl get ccnp deny-ec2-metadata -o jsonpath='{.status.conditions[?(@.type=="Valid")].status}')" = True ] \
  || { echo "metadata policy not accepted by Cilium; stopping before raising the hop limit" >&2; exit 1; }

# Cilium's datapath uses one more hop than the default limit of 2 allows.
aws ec2 modify-instance-metadata-options --instance-id "$WORKER_INSTANCE_ID" \
  --http-put-response-hop-limit 3 --http-tokens required --http-endpoint enabled >/dev/null
echo "metadata hop limit: 3"

# The pod range overlaps the VPC, hiding its DNS server (10.0.0.2). Use the link-local address.
BACKUP="$ROOT/k8s/platform/coredns-original.json"
if kubectl -n kube-system get cm coredns -o jsonpath='{.data.Corefile}' | grep -q 'forward \. /etc/resolv.conf'; then
  kubectl -n kube-system get cm coredns -o json | python3 -c '
import json, sys
c = json.load(sys.stdin)
json.dump({"apiVersion": "v1", "kind": "ConfigMap", "data": c["data"],
           "metadata": {"name": "coredns", "namespace": "kube-system"}}, sys.stdout, indent=2)' >"$BACKUP"
  sed 's#forward \. /etc/resolv.conf#forward . 169.254.169.253#' "$BACKUP" | kubectl replace -f -
  kubectl -n kube-system rollout restart deploy/coredns
  kubectl -n kube-system rollout status deploy/coredns --timeout=90s
else
  echo "coredns: already changed"
fi
