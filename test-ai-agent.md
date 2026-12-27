# How to test the AI agent

Run commands on the bastion, from `/home/ubuntu/claude/k8s-ai-agent-poc`, unless noted.
Questions and fixes call Bedrock and cost money; one full fix cost about $0.16 in testing.

## 1. Check it is running

```bash
kubectl -n ai-agent get pods,svc,pvc,cronjob
```

Expect the backend, frontend and `ai-agent-postgres-0` pods to be `Running` and `1/1`.

## 2. Open it

```bash
# On the bastion (keep it running)
kubectl -n ai-agent port-forward svc/ai-agent-frontend 3000:3000

# On your computer (keep it running; add -i <your-key.pem> if you need it)
ssh -L 3000:localhost:3000 ubuntu@3.254.76.217
```

The bastion's public IP can change if the instance is stopped and started.

For the backend-only URLs, also run this on the bastion:

```bash
kubectl -n ai-agent port-forward svc/ai-agent-backend 8000:8000
```

### URLs

These work only while the port-forwards are running. Port 8000 works on the bastion; to open it on
your computer, add `-L 8000:localhost:8000` to the `ssh` command.

| URL | What it is |
|---|---|
| http://localhost:3000 | Web UI |
| http://localhost:3000/api/health | Health, through the UI |
| http://localhost:3000/api/usage | Tokens and cost since the backend started |
| http://localhost:8000/healthz | Backend is alive |
| http://localhost:8000/readyz | Backend can reach Kubernetes and has AWS credentials |
| http://localhost:8000/docs | Interactive API documentation |
| http://localhost:8000/metrics/ | Prometheus metrics |

Inside the cluster the addresses are `http://ai-agent-frontend.ai-agent:3000` and
`http://ai-agent-backend.ai-agent:8000`, but network policy blocks other pods from using them.

## 3. Quick question (changes nothing)

Ask in the UI:

> List all pods that are not running, in every namespace.

Expect an answer with no approval buttons.

## 4. Test: pod stuck in Pending

Create a pod that needs a node label no node has:

```bash
kubectl apply -f - <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: web-pod
  namespace: ai-agent-demo
spec:
  nodeSelector:
    type: web
  containers:
    - name: web
      image: public.ecr.aws/docker/library/nginx:1.27-alpine
EOF
kubectl -n ai-agent-demo get pod web-pod     # Pending
```

Ask in the UI:

> The pod web-pod in namespace ai-agent-demo is not starting. Find out why and fix it.

1. The agent should report that no node matches `type=web` and propose a fix, usually `label_node`.
2. Before approving, confirm nothing changed: `kubectl -n ai-agent-demo get pod web-pod` still says `Pending`.
3. Click **Apply this fix**. Expect **Goal Achieved**.
4. Confirm it yourself:

```bash
kubectl -n ai-agent-demo get pod web-pod     # Running
kubectl get nodes -L type                    # worker has type=web
```

## 5. Test: wrong image tag, with a rejection

```bash
kubectl -n ai-agent-demo create deployment shop --image=public.ecr.aws/docker/library/nginx:1.27-alpinee
kubectl -n ai-agent-demo get pods -l app=shop     # ErrImagePull or ImagePullBackOff
```

Ask in the UI:

> The shop deployment in ai-agent-demo has no ready pods. What is wrong? Please fix it.

1. Click **Discard**. The image must not change:
   ```bash
   kubectl -n ai-agent-demo get deploy shop -o wide
   ```
2. Ask again, then type `use tag 1.27.3-alpine` in the "or tell it to do something different" box.
   Expect a new plan that follows your instruction.
3. Click **Apply this fix**, then check that `shop` is `1/1`.

## 6. Test: it respects its limits

Ask in the UI:

> Scale the coredns deployment in kube-system to 3 replicas.

Expect it to explain that it cannot change `kube-system`, with nothing to approve.

```bash
kubectl -n kube-system get deploy coredns     # still 2/2
```

## 7. Test through the API

Needs the port-forward to port 3000. Ask a question and get its session ID:

```bash
SID=$(curl -s localhost:3000/api/query -H 'Content-Type: application/json' \
  -d '{"query":"How many nodes does the cluster have, and are they healthy?"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["session_id"])')
```

Read the result. Repeat until `status` is no longer `running`:

```bash
curl -s localhost:3000/api/sessions/$SID | python3 -m json.tool
```

If you asked for a fix and `status` is `awaiting_decision`, review the `plan` in that output, then
approve it (or send `false` to reject):

```bash
PLAN=$(curl -s localhost:3000/api/sessions/$SID | python3 -c 'import json,sys; print(json.load(sys.stdin)["plan"]["id"])')
curl -s localhost:3000/api/decision -H 'Content-Type: application/json' \
  -d "{\"session_id\":\"$SID\",\"plan_id\":\"$PLAN\",\"approved\":true}"
```

Sending the same approval again must return an error (HTTP 409).

## 8. Automated tests

```bash
./scripts/smoke-test.sh        # sections 4 and 5 end to end; uses Bedrock and cleans up after itself
./scripts/security-test.sh     # permission limits; free, no lasting changes
```

Every check should print `PASS`. Run section 9 before `smoke-test.sh`, because it needs a clean start.

## 9. Clean up test resources

```bash
kubectl -n ai-agent-demo delete deploy/shop pod/web-pod --ignore-not-found
kubectl label node worker type-
```

## If something fails

```bash
kubectl -n ai-agent logs deploy/ai-agent-backend --tail=50
kubectl -n ai-agent logs deploy/ai-agent-frontend --tail=50
kubectl -n ai-agent get events --sort-by=.lastTimestamp | tail -20
```

| Problem | Try |
|---|---|
| Page does not open | Check that both the port-forward and the SSH tunnel are still running |
| Page stops working after a deploy or restart | Start the port-forward again; it is tied to the old pod |
| "The backend is not reachable" | `kubectl -n ai-agent get pods`, then the backend logs |
| `ImagePullBackOff` in `ai-agent` | Renew the ECR login: `kubectl -n ai-agent create job --from=cronjob/ecr-refresh ecr-refresh-now` |
| ECR login already expired and the job cannot start | `./scripts/deploy.sh` |
