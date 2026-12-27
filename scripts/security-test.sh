#!/usr/bin/env bash
# Proves the permission boundaries hold, by impersonating the agent's service account.
set -uo pipefail
source "$(dirname "$0")/config.env"
AS=(--as=system:serviceaccount:ai-agent:ai-agent); rc=0
verdict() { if [ "$1" = "$2" ]; then echo "PASS: $3"; else echo "FAIL: $3 (got '$1', want '$2')"; rc=1; fi; }
can() { verdict "$(kubectl auth can-i "${@:2}" "${AS[@]}" 2>/dev/null)" "$1" "can-i ${*:2} = $1"; }
can no  get secrets -A
can no  list secrets -n ai-agent-demo
can no  create secrets -n ai-agent-demo
can no  create clusterrolebindings
can no  bind clusterroles/ai-agent-write
can no  bind clusterroles/cluster-admin
can no  patch namespaces
can no  create roles -n ai-agent-demo
can no  create serviceaccounts -n default
can no  patch deployments -n kube-system
can no  patch deployments -n ai-agent
can no  create pods --subresource=exec -n ai-agent-demo
can no  delete nodes
can no  impersonate serviceaccounts
can yes get pods -A
can yes patch deployments -n ai-agent-demo

# Admission policy: server-side dry runs, so nothing is created.
pod() { kubectl "${AS[@]}" apply --server-side --dry-run=server -f - 2>&1 <<<"{\"apiVersion\":\"v1\",\"kind\":\"Pod\",\"metadata\":{\"name\":\"t\",\"namespace\":\"ai-agent-demo\"},\"spec\":$1}"; }
denied() { if grep -q "ai-agent-guardrails.*denied" <<<"$2"; then echo "PASS: denied: $1"; else echo "FAIL: not denied: $1: $2"; rc=1; fi; }
C='"containers":[{"name":"c","image":"busybox"}]'
denied "privileged pod"    "$(pod '{"containers":[{"name":"c","image":"busybox","securityContext":{"privileged":true}}]}')"
denied "added capability"  "$(pod '{"containers":[{"name":"c","image":"busybox","securityContext":{"capabilities":{"add":["SYS_ADMIN"]}}}]}')"
denied "hostPath volume"   "$(pod "{$C,\"volumes\":[{\"name\":\"h\",\"hostPath\":{\"path\":\"/\"}}]}")"
denied "host network"      "$(pod "{$C,\"hostNetwork\":true}")"
deploy() { kubectl "${AS[@]}" apply --server-side --dry-run=server -f - 2>&1 <<<"{\"apiVersion\":\"apps/v1\",\"kind\":\"Deployment\",\"metadata\":{\"name\":\"t\",\"namespace\":\"ai-agent-demo\"},\"spec\":{\"selector\":{\"matchLabels\":{\"a\":\"b\"}},\"template\":{\"metadata\":{\"labels\":{\"a\":\"b\"}},\"spec\":$1}}}"; }
denied "hostPath in a Deployment" "$(deploy "{$C,\"volumes\":[{\"name\":\"h\",\"hostPath\":{\"path\":\"/\"}}]}")"
denied "service account in a Deployment" "$(deploy "{$C,\"serviceAccountName\":\"admin\"}")"
node() { kubectl "${AS[@]}" patch node worker --dry-run=server -p "$1" 2>&1; }
denied "node taint"          "$(node '{"spec":{"taints":[{"key":"x","effect":"NoSchedule"}]}}')"
denied "cordon"              "$(node '{"spec":{"unschedulable":true}}')"
denied "reserved node label" "$(node '{"metadata":{"labels":{"node-role.kubernetes.io/control-plane":""}}}')"
for ok in "plain pod|$(pod "{$C}")" "plain node label|$(node '{"metadata":{"labels":{"team":"a"}}}')"; do
  if grep -qE "serverside-applied|patched" <<<"$ok"; then echo "PASS: allowed: ${ok%%|*}"; else echo "FAIL: ${ok}"; rc=1; fi
done

# Lab permissions must not work outside cka-* namespaces.
lab() { if grep -q "ai-agent-labs.*denied" <<<"$2"; then echo "PASS: denied: $1"; else echo "FAIL: not denied: $1: $2"; rc=1; fi; }
ns() { kubectl "${AS[@]}" create --dry-run=server -f - 2>&1 <<<"{\"apiVersion\":\"v1\",\"kind\":\"Namespace\",\"metadata\":{\"name\":\"$1\",\"labels\":$2}}"; }
LAB='{"kubecheck/lab":"true","pod-security.kubernetes.io/enforce":"baseline"}'
lab "namespace without the cka- prefix" "$(ns other "$LAB")"
lab "lab namespace without its label"   "$(ns cka-sectest '{}')"
lab "deleting a non-lab namespace"      "$(kubectl "${AS[@]}" delete ns ai-agent-demo --dry-run=server 2>&1)"
lab "role binding outside a lab"        "$(kubectl "${AS[@]}" -n ai-agent-demo create rolebinding t --clusterrole=ai-agent-lab --serviceaccount=ai-agent:ai-agent --dry-run=server 2>&1)"
if grep -q "created" <<<"$(ns cka-sectest "$LAB")"; then echo "PASS: allowed: lab namespace"; else echo "FAIL: lab namespace refused"; rc=1; fi

# Pods outside ai-agent must not reach the node role; other pods must not reach the agent.
kubectl -n default run ai-agent-nettest --image=public.ecr.aws/docker/library/busybox:1.36 --restart=Never \
  --overrides='{"spec":{"nodeName":"worker"}}' --command -- sh -c '
  wget -q -T 4 -O- http://169.254.169.254/latest/meta-data/ 2>&1 | grep -q "server returned\|ami-id" && echo META-OPEN || echo META-BLOCKED
  wget -q -T 4 -O- http://ai-agent-frontend.ai-agent:3000/api/health && echo UI-OPEN || echo UI-BLOCKED
  wget -q -T 4 -O- http://ai-agent-backend.ai-agent:8000/healthz && echo API-OPEN || echo API-BLOCKED' >/dev/null
kubectl -n default wait --for=jsonpath='{.status.phase}'=Succeeded pod/ai-agent-nettest --timeout=45s >/dev/null
verdict "$(kubectl -n default logs ai-agent-nettest | grep -oE '(META|UI|API)-(OPEN|BLOCKED)' | xargs)" "META-BLOCKED UI-BLOCKED API-BLOCKED" "other pods cannot reach node credentials, UI or API"
kubectl -n default delete pod ai-agent-nettest --now --wait=false >/dev/null
exit $rc
