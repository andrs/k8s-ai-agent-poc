# Deployment steps

How KubeCheck (`k8s-ai-agent`) was deployed on 2026-12-28 to a new two-node cluster (`cp`, `worker`, Kubernetes v1.35.2, Cilium) on EC2 in `eu-west-1`.

Run all commands from the repository root.

## 1. Inspect the environment

```bash
kubectl config current-context
kubectl get nodes -o wide
kubectl get ns
aws sts get-caller-identity
aws configure get region
```

The cluster had nothing deployed yet, and there were no ECR repositories or `ai-agent-node` IAM role.

## 2. Find the current instance and security group IDs

`scripts/config.env` still held the IDs of an earlier cluster. Look up the current ones by the nodes' internal IPs (from `kubectl get nodes -o wide`):

```bash
aws ec2 describe-instances \
  --filters Name=private-ip-address,Values=10.0.110.105,10.0.110.150 \
  --query 'Reservations[].Instances[].{id:InstanceId,ip:PrivateIpAddress,sgs:SecurityGroups}'
```

Then set these two values in `scripts/config.env`:

```bash
export WORKER_INSTANCE_ID=i-01c3d67df75766957   # the worker node
export NODE_SG=sg-0934179192a3e9c6a             # security group of both nodes
```

## 3. Install Docker

The deploy machine did not have Docker, which is needed to build the images.

```bash
sudo apt-get update
sudo apt-get install -y docker.io docker-buildx
```

## 4. Prepare AWS

```bash
./scripts/aws-setup.sh
```

This:

- allows UDP 8472, TCP 4240 and ICMP echo between the nodes (needed by Cilium)
- creates the ECR repositories `ai-agent-backend` and `ai-agent-frontend`
- creates the IAM role `ai-agent-node` (Bedrock invoke and ECR pull) and attaches it to the worker

## 5. Prepare the cluster

```bash
./scripts/cluster-prep.sh
```

This:

- applies a Cilium policy that restricts pod access to the EC2 metadata service
- raises the worker's metadata hop limit from 2 to 3
- points CoreDNS at `169.254.169.253`, because the pod range hides the VPC's DNS server

## 6. Build and push the images

```bash
./scripts/build-push.sh
```

Runs the unit tests (70 passed), then builds both images and pushes them to ECR with tag `v1.5.1`.

ECR tags are immutable. To build a new version, raise `IMAGE_TAG` in `scripts/config.env` first.

## 7. Deploy

```bash
./scripts/deploy.sh
```

This installs local-path storage and metrics-server, creates the `ai-agent` and `ai-agent-demo` namespaces and the Secrets, applies the manifests and waits for the rollout.

## 8. Verify

```bash
kubectl -n ai-agent get pods,pvc
```

The backend, frontend and Postgres pods were `1/1 Running`, and the Postgres volume was `Bound`.

```bash
kubectl -n ai-agent port-forward svc/ai-agent-frontend 3000:3000
```

In a second terminal:

```bash
curl -s http://localhost:3000/api/health
```

A read-only question sent through the API, "Are all my nodes healthy?", returned an answer. This confirmed that Bedrock access works.

## 9. Open the UI

Keep the port-forward from step 8 running. If the deploy machine is remote, run this on your own computer:

```bash
ssh -L 3000:localhost:3000 ubuntu@<bastion-ip>
```

Open http://localhost:3000.

The UI has no login, and anyone who reaches it can approve changes. Do not expose it publicly.

## Not run

- `./scripts/smoke-test.sh`: breaks two demo workloads and has the agent fix them (uses Bedrock).
- `./scripts/security-test.sh`: checks that the permission limits hold.

## Uninstall

```bash
./scripts/teardown.sh
```

It lists what will be deleted and asks first. The networking repairs stay unless you add `--network`.
