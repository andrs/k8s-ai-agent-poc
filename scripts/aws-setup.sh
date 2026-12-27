#!/usr/bin/env bash
# Creates the AWS side (idempotent): security group rules, worker IAM role, ECR repositories.
set -euo pipefail
source "$(dirname "$0")/config.env"
ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"

network() {
  # Cilium needs VXLAN and health traffic between nodes. Source is the group itself.
  local rule out
  for rule in "udp 8472 8472" "tcp 4240 4240" "icmp 8 -1"; do
    read -r proto from to <<<"$rule"
    if out="$(aws ec2 authorize-security-group-ingress --group-id "$NODE_SG" --ip-permissions \
      "IpProtocol=$proto,FromPort=$from,ToPort=$to,UserIdGroupPairs=[{GroupId=$NODE_SG,Description=cilium-node-to-node}]" 2>&1)"; then
      echo "sg: allowed $proto $from"
    elif grep -q InvalidPermission.Duplicate <<<"$out"; then
      echo "sg: $proto $from already allowed"
    else
      echo "$out" >&2; exit 1
    fi
  done
}

ecr() {
  local repo
  for repo in "$BACKEND_REPO" "$FRONTEND_REPO"; do
    if aws ecr describe-repositories --repository-names "$repo" >/dev/null 2>&1; then
      echo "ecr: $repo exists"
    else
      aws ecr create-repository --repository-name "$repo" --image-tag-mutability IMMUTABLE \
        --image-scanning-configuration scanOnPush=true --tags Key=project,Value=ai-agent >/dev/null
      echo "ecr: $repo created"
    fi
  done
}

iam() {
  local trust policy models="" r
  trust='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
  for r in $MODEL_REGIONS; do
    models+="\"arn:aws:bedrock:${r}::foundation-model/${MODEL_NAME}\","
  done
  policy=$(cat <<JSON
{"Version":"2012-10-17","Statement":[
 {"Sid":"InvokeAgentModel","Effect":"Allow",
  "Action":["bedrock:InvokeModel","bedrock:InvokeModelWithResponseStream"],
  "Resource":[${models}"arn:aws:bedrock:${AWS_REGION}:${ACCOUNT_ID}:inference-profile/${MODEL_ID}"]},
 {"Sid":"EcrLogin","Effect":"Allow","Action":"ecr:GetAuthorizationToken","Resource":"*"},
 {"Sid":"EcrPull","Effect":"Allow",
  "Action":["ecr:BatchCheckLayerAvailability","ecr:GetDownloadUrlForLayer","ecr:BatchGetImage"],
  "Resource":["arn:aws:ecr:${AWS_REGION}:${ACCOUNT_ID}:repository/${BACKEND_REPO}",
              "arn:aws:ecr:${AWS_REGION}:${ACCOUNT_ID}:repository/${FRONTEND_REPO}"]}]}
JSON
)
  if ! aws iam get-role --role-name "$NODE_ROLE" >/dev/null 2>&1; then
    aws iam create-role --role-name "$NODE_ROLE" --assume-role-policy-document "$trust" \
      --tags Key=project,Value=ai-agent >/dev/null
    echo "iam: role created"
  fi
  aws iam put-role-policy --role-name "$NODE_ROLE" --policy-name ai-agent --policy-document "$policy"
  if ! aws iam get-instance-profile --instance-profile-name "$NODE_ROLE" >/dev/null 2>&1; then
    aws iam create-instance-profile --instance-profile-name "$NODE_ROLE" >/dev/null
    aws iam add-role-to-instance-profile --instance-profile-name "$NODE_ROLE" --role-name "$NODE_ROLE"
    aws iam wait instance-profile-exists --instance-profile-name "$NODE_ROLE"
    sleep 15   # IAM is eventually consistent
  fi
  local current
  current="$(aws ec2 describe-iam-instance-profile-associations \
    --filters "Name=instance-id,Values=$WORKER_INSTANCE_ID" "Name=state,Values=associating,associated" \
    --query 'IamInstanceProfileAssociations[0].IamInstanceProfile.Arn' --output text)"
  case "$current" in
    None) aws ec2 associate-iam-instance-profile --instance-id "$WORKER_INSTANCE_ID" \
            --iam-instance-profile "Name=$NODE_ROLE" >/dev/null; echo "iam: profile attached to worker" ;;
    */"$NODE_ROLE") echo "iam: profile already attached" ;;
    *) echo "iam: worker already has a different profile ($current); not replacing it" >&2; exit 1 ;;
  esac
}

case "${1:-all}" in
  network) network ;; ecr) ecr ;; iam) iam ;; all) network; ecr; iam ;;
  *) echo "usage: $0 [all|network|ecr|iam]" >&2; exit 1 ;;
esac
