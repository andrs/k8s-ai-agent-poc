#!/usr/bin/env bash
# Removes everything this project created. Asks first; --yes skips the question.
# Cluster networking repairs (security group rules, CoreDNS upstream) stay unless --network is
# given, because removing them breaks cross-node traffic and external DNS again.
set -euo pipefail
source "$(dirname "$0")/config.env"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
YES=false NETWORK=false
for arg in "$@"; do
  case "$arg" in --yes) YES=true ;; --network) NETWORK=true ;;
    *) echo "usage: $0 [--yes] [--network]" >&2; exit 1 ;; esac
done
echo "This deletes from $(kubectl config current-context):"
echo "  namespaces $NAMESPACE and $DEMO_NAMESPACE with all their data, all cka-* lab namespaces, agent RBAC and policies,"
echo "  the 'type' label on node worker, and local-path storage if nothing else uses it"
echo "and from AWS: ECR repositories $BACKEND_REPO and $FRONTEND_REPO, IAM role $NODE_ROLE."
$NETWORK && echo "It also reverts the security group rules and CoreDNS, which breaks pod networking."
$YES || { read -rp "Type 'delete' to continue: " a; [ "$a" = delete ] || exit 1; }

kubectl delete rolebinding ai-agent-write -n default --ignore-not-found
kubectl delete ns "$NAMESPACE" "$DEMO_NAMESPACE" --ignore-not-found --timeout=180s
kubectl delete ns -l kubecheck/lab=true --ignore-not-found --timeout=180s
kubectl delete clusterrolebinding ai-agent-read ai-agent-lab-setup --ignore-not-found
kubectl delete clusterrole ai-agent-read ai-agent-write ai-agent-lab ai-agent-lab-setup --ignore-not-found
kubectl delete -f "$ROOT/k8s/platform/admission-policy.yaml" --ignore-not-found
kubectl label node worker type- >/dev/null

volumes() { kubectl get pv -o jsonpath='{range .items[?(@.spec.storageClassName=="local-path")]}{.spec.claimRef.namespace}/{.spec.claimRef.name}{"\n"}{end}'; }
for _ in $(seq 45); do [ -z "$(volumes)" ] && break; sleep 2; done
if [ -z "$(volumes)" ]; then
  kubectl delete -f "$ROOT/k8s/platform/local-path-storage.yaml" --ignore-not-found
else
  echo "Keeping local-path storage; still used by: $(volumes | xargs)"
fi

# Detach the role before lifting the policy that keeps other pods away from it.
assoc="$(aws ec2 describe-iam-instance-profile-associations --filters "Name=instance-id,Values=$WORKER_INSTANCE_ID" \
  "Name=state,Values=associated" --query "IamInstanceProfileAssociations[?ends_with(IamInstanceProfile.Arn, '/$NODE_ROLE')].AssociationId" --output text)"
[ -z "$assoc" ] || aws ec2 disassociate-iam-instance-profile --association-id "$assoc" >/dev/null
aws ec2 modify-instance-metadata-options --instance-id "$WORKER_INSTANCE_ID" --http-put-response-hop-limit 2 \
  --http-tokens required --http-endpoint enabled >/dev/null
kubectl delete -f "$ROOT/k8s/platform/metadata-policy.yaml" --ignore-not-found
if aws iam get-role --role-name "$NODE_ROLE" >/dev/null 2>&1; then
  aws iam remove-role-from-instance-profile --instance-profile-name "$NODE_ROLE" --role-name "$NODE_ROLE" || true
  aws iam delete-instance-profile --instance-profile-name "$NODE_ROLE" || true
  aws iam delete-role-policy --role-name "$NODE_ROLE" --policy-name ai-agent || true
  aws iam delete-role --role-name "$NODE_ROLE"
fi
for repo in "$BACKEND_REPO" "$FRONTEND_REPO"; do
  aws ecr delete-repository --repository-name "$repo" --force >/dev/null 2>&1 && echo "ecr: $repo deleted" || echo "ecr: $repo not deleted (already gone?)"
done

if $NETWORK; then
  kubectl replace -f "$ROOT/k8s/platform/coredns-original.json"
  kubectl -n kube-system rollout restart deploy/coredns
  for rule in "udp 8472 8472" "tcp 4240 4240" "icmp 8 -1"; do
    read -r proto from to <<<"$rule"
    aws ec2 revoke-security-group-ingress --group-id "$NODE_SG" --ip-permissions \
      "IpProtocol=$proto,FromPort=$from,ToPort=$to,UserIdGroupPairs=[{GroupId=$NODE_SG}]" >/dev/null
  done
fi
echo "Done."
