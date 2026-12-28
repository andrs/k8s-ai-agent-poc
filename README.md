<div align="center">

<img src="docs/images/banner.svg" alt="KubeCheck: the Kubernetes AI agent that asks before it acts" width="100%">

<br><br>

![Kubernetes](https://img.shields.io/badge/Kubernetes-1.35-326CE5?style=for-the-badge&logo=kubernetes&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.169-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1.3-1C3C3C?style=for-the-badge)
![Next.js](https://img.shields.io/badge/Next.js-16-000000?style=for-the-badge&logo=nextdotjs&logoColor=white)
<br>
![Amazon Bedrock](https://img.shields.io/badge/Amazon_Bedrock-eu--west--1-FF9900?style=for-the-badge)
![Claude](https://img.shields.io/badge/Claude-Opus_5.5-D97757?style=for-the-badge)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)
![Cilium](https://img.shields.io/badge/Cilium-1.20-F8C517?style=for-the-badge&logo=cilium&logoColor=black)
![License](https://img.shields.io/badge/License-All_rights_reserved-B3261E?style=for-the-badge)

**Describe a problem in plain English. Get the root cause and an exact fix.<br>Nothing changes until you approve it.**

[✨ Features](#-key-features) · [🏗️ Architecture](#️-architecture) · [🚀 Quick start](#-quick-start) · [🧪 Testing](#-testing) · [🔒 Security](#-security)

</div>

---

## 👋 What is KubeCheck?

KubeCheck investigates your cluster the way an engineer would: it reads pod states, logs, events and related objects until it finds the root cause. It then shows you the exact change it wants to make, applies it only if you agree, and checks that it worked.

<div align="center">
<img src="docs/images/plan.png" alt="KubeCheck explaining why a pod is pending and proposing a node label, with Apply and Discard buttons" width="850">
<br><sub>🙋 A proposed fix, waiting for approval</sub>
</div>

## ✨ Key Features

- 🔍 **Root-cause diagnosis:** 23 read-only tools cover pods, logs, events, nodes, storage, networking and RBAC.
- 📋 **Exact plans:** you see every action and its arguments, already checked against the cluster where possible.
- ✋ **Real approval:** one approval runs one plan, once. Every retry asks again.
- ✅ **Independent verification:** the agent re-reads the live objects before it reports success.
- 💬 **Steerable:** reject a fix, or tell the agent what to do instead.
- 🛡️ **Least privilege:** it writes only in namespaces you allow, and can use Secrets only in the `cka-*` lab namespaces it creates.
- 💾 **Durable sessions:** pending plans survive page reloads and backend restarts.
- 💰 **Visible cost:** token use and estimated spend are shown in the UI.

## 🏗️ Architecture

```mermaid
flowchart LR
    U["👤 You"] -->|port-forward| F

    subgraph K8S["☸️ Kubernetes cluster"]
        subgraph NS["📦 ai-agent namespace"]
            F["🖥️ Frontend<br/>Next.js :3000"] -->|"/api/*"| B["🧠 Backend<br/>FastAPI + LangGraph :8000"]
            B -->|sessions, history| P[("🐘 Postgres")]
            C["⏰ ECR login refresh<br/>every 8 hours"]
        end
        A["⚙️ Kubernetes API<br/>RBAC + admission policy"]
        W["🎯 Your workloads"]
    end

    subgraph AWS["☁️ AWS eu-west-1"]
        M["✨ Bedrock<br/>Claude Opus 5.5"]
        R["🐳 ECR"]
    end

    B -->|"read, approved writes"| A
    A --> W
    B -->|node IAM role| M
    C --> R
```

| Component | Role |
|---|---|
| 🖥️ **Frontend** | Chat UI, live progress and approval buttons. Forwards API calls to the backend. |
| 🧠 **Backend** | Runs the agent workflow, checks plans and executes approved actions. |
| 🐘 **Postgres** | Stores sessions, pending plans and conversation history. |
| ✨ **Bedrock** | Runs the model. Access comes from the worker's IAM role, so no AWS keys are stored. |
| ⏰ **ECR refresh** | Renews the image pull login, which AWS expires after 12 hours. |

## 🔄 Flows

### 🩺 From problem to fix

```mermaid
sequenceDiagram
    actor U as 👤 You
    participant B as 🧠 Backend
    participant M as ✨ Claude
    participant K as ☸️ Kubernetes

    U->>B: "web-pod won't start, fix it"
    loop Until the cause is clear
        M->>B: Request a read tool
        B->>K: Read pods, events, nodes
        K-->>M: Results, credentials redacted
    end
    M->>B: Submit a plan
    B->>K: Dry-run each action
    B-->>U: Diagnosis and exact plan
    Note over U,K: ✋ Nothing changes until you decide
    U->>B: Approve this plan
    B->>K: Run exactly those actions
    M->>K: Re-read the live state (via backend)
    B-->>U: ✅ Goal achieved, or offer a retry
```

### 🚦 Decision points

```mermaid
flowchart LR
    D["🔍 Diagnose"] -->|question only| E["💬 Answer"]
    D -->|several issues| S["☑️ You choose"]
    D -->|one issue| P["📋 Propose"]
    S --> P
    P --> A{"✋ You decide"}
    A -->|reject| X["🚫 Nothing changes"]
    A -->|guide| P
    A -->|approve| R["⚙️ Apply"]
    R --> V["✅ Verify"]
    V -->|solved| Z["🎉 Done"]
    V -->|"not solved, up to 3 attempts"| Q{"🔁 Retry?"}
    Q -->|yes| P
    Q -->|no| X2["⏹️ Stop"]
```

<div align="center">
<img src="docs/images/done.png" alt="KubeCheck showing a Goal Achieved badge after verifying the pod is running" width="850">
<br><sub>✅ The result, after approval and verification</sub>
</div>

## 🚀 Quick Start

### 📌 Prerequisites

- ☸️ A Kubernetes cluster on EC2 that uses Cilium, with `kubectl` admin access
- ☁️ AWS CLI credentials that can manage IAM, EC2 and ECR
- ✨ Access to Claude Opus 5.5 in Amazon Bedrock
- 🐳 Docker, Python 3 and OpenSSL on the machine you deploy from

> ⚠️ **Set your own values first.** `scripts/config.env` holds the worker instance and security group IDs of the cluster it was built on. The scripts also expect the worker node to be named `worker`.

### 1️⃣ Configure

```bash
nano scripts/config.env      # WORKER_INSTANCE_ID, NODE_SG, AWS_REGION, IMAGE_TAG
```

### 2️⃣ Prepare AWS

Creates the security group rules, the worker's IAM role and the ECR repositories.

```bash
./scripts/aws-setup.sh
```

### 3️⃣ Prepare the cluster

Restricts access to node credentials, then raises the worker's metadata hop limit and changes the CoreDNS upstream.

```bash
./scripts/cluster-prep.sh
```

> 💡 **Tip:** The CoreDNS change is needed only if your pod range hides the VPC's DNS server, as it did on the cluster this was built on. Read the script before running it elsewhere.

### 4️⃣ Build and deploy

```bash
./scripts/build-push.sh      # runs the unit tests, then builds and pushes both images
./scripts/deploy.sh          # creates the Secrets, applies the manifests, waits for the rollout
```

### 5️⃣ Open the UI

```bash
# On the machine with cluster access
kubectl -n ai-agent port-forward svc/ai-agent-frontend 3000:3000

# On your computer, if that machine is remote
ssh -L 3000:localhost:3000 ubuntu@<bastion-ip>
```

🎉 Open **http://localhost:3000** and ask: *"Is anything unhealthy in my cluster?"*

## ⚙️ Configuration

Edit `k8s/manifests/configmap.yaml`, run `./scripts/deploy.sh`, then restart the backend:

```bash
kubectl -n ai-agent rollout restart deploy/ai-agent-backend
```

| Setting | Default | Purpose |
|---|---|---|
| `MODEL_ID` | `eu.anthropic.claude-opus-5-5` | Bedrock model. The IAM policy must allow it too. |
| `MODEL_EFFORT` | `medium` | Reasoning depth: `low`, `medium`, `high`, `xhigh` or `max` |
| `WRITABLE_NAMESPACES` | `default,ai-agent-demo` | Where the agent may make changes |
| `MAX_REMEDIATION_ATTEMPTS` | `3` | Fix attempts per request |
| `MODEL_PRICE_*_PER_1M` | eu-west-1 prices | Used for the cost estimate |
| `GRADE_RESPONSES` | `true` | Save a score for how well each answer is backed by evidence |
| `LOG_BEDROCK_CALLS` | `true` | Log every prompt and reply sent to Bedrock. Contains cluster data |
| `LOG_LEVEL` | `INFO` | Backend log detail |

> 🔑 **Allowing another namespace takes two changes:** add it to `WRITABLE_NAMESPACES`, and copy a `RoleBinding` for it in `k8s/manifests/rbac.yaml`.

### 🎓 Practice labs

The agent can create `cka-*` namespaces and install Helm releases in them, always after your approval. Inside them it can also create Gateways and HTTPRoutes (the Gateway API CRDs must be installed), ServiceAccounts, Roles and RoleBindings for RBAC exercises, limited to permissions it holds itself. For example: *"Set up a CKA lab with four Helm releases in different namespaces, one of them using kodekloud/click-counter:latest."* Ask it to delete the lab when you finish.

### 🗝️ Credentials

You don't need to enter any passwords or API keys.

| Credential | Where it lives | Created by |
|---|---|---|
| Bedrock access | Worker node IAM role | `aws-setup.sh` |
| Database password | Secret `ai-agent-db` | `deploy.sh`, randomly generated |
| ECR pull login | Secret `ai-agent-registry` | `deploy.sh`, then renewed every 8 hours |

## 🧪 Testing

### 🔌 Check connectivity

With the port-forward from step 5 running:

```bash
kubectl -n ai-agent get pods                  # all Running and 1/1
curl -s http://localhost:3000/api/health      # UI to backend
```

### 🐍 Ask a question from Python

This needs only the standard library, and a question changes nothing in the cluster.

```python
import json, time, urllib.request

def api(path, body=None):
    request = urllib.request.Request(
        f"http://localhost:3000/api/{path}",
        data=json.dumps(body).encode() if body else None,
        headers={"Content-Type": "application/json"},
    )
    return json.load(urllib.request.urlopen(request))

session_id = api("query", {"query": "Are all my nodes healthy?"})["session_id"]
while (session := api(f"sessions/{session_id}"))["status"] == "running":
    time.sleep(2)
print(session["diagnostic_report"])
```

### 🤖 Run the automated tests

```bash
./scripts/smoke-test.sh       # breaks two demo workloads and has the agent fix them
./scripts/security-test.sh    # proves the permission limits hold
```

> 💰 **Cost:** the agent calls Bedrock for every request. One full fix cost about $0.16 in testing.

📖 See **[test-ai-agent.md](test-ai-agent.md)** for manual scenarios, all URLs and troubleshooting.

## 🔒 Security

| Layer | What it does |
|---|---|
| ✋ **Approval** | The workflow always stops before a write. This can't be switched off in the configuration. |
| 👮 **RBAC** | Writes only in allowed namespaces, plus node labels. No access to Secrets outside lab namespaces. |
| 🚧 **Admission policy** | Blocks privileged containers, host access and service account changes by the agent. Limits namespace creation, role bindings and Helm Secrets to labelled `cka-*` namespaces. |
| 🌐 **Network policy** | Other pods can't reach the UI, API or database. |
| 🕵️ **Redaction** | Common credential patterns are removed before data goes to the model. |

> 🚨 **There is no login.** Anyone who can reach the UI can approve changes. Keep it behind `kubectl port-forward` and never expose it publicly.

**Know the limits:**

- 🌍 Cluster data, including logs, is sent to Bedrock. The EU profile may process it in other EU regions.
- 🔐 Redaction can miss secrets, and a workload you approve can use Secrets from its own namespace.
- 💽 Postgres data sits on the worker's disk without backups.
- 1️⃣ Run only one backend replica. A restart ends any work in progress.

## 📁 Repository Structure

```text
k8s-ai-agent-poc/
├── 🧠 agent-backend/          Python API and agent
│   ├── app/agent/             Workflow, prompts and model loop
│   ├── app/tools/             Read tools, write tools and safety checks
│   ├── app/infra/             Bedrock, storage, metrics, redaction
│   └── tests/                 Unit tests
├── 🖥️ agent-interface/        Next.js chat UI
├── ☸️ k8s/
│   ├── manifests/             Workloads, RBAC and network policies
│   └── platform/              Storage, admission and metadata policies
├── 🔧 scripts/                Set up, build, deploy, test and tear down
├── 🧭 strategy/               Notes on Bedrock access, networking and Kustomize (Spanish)
├── 🖼️ docs/images/            Images used in this README
└── 🧪 test-ai-agent.md        Testing guide
```

## 🧹 Uninstall

```bash
./scripts/teardown.sh
```

It lists what will be deleted and asks first. The networking repairs stay in place unless you add `--network`.

## 🤝 Contributing

1. 🌿 Create a branch for your change.
2. 🧪 Add or update tests in `agent-backend/tests/`.
3. 🏷️ Raise `IMAGE_TAG` in `scripts/config.env`, because ECR tags can't be overwritten.
4. ✅ Run `build-push.sh`, `deploy.sh`, `smoke-test.sh` and `security-test.sh`.
5. 📬 Open a pull request that explains what changed and why.

> 🛡️ If you change what the agent can write, keep `WRITABLE_KINDS` in `app/tools/kube.py`, the RBAC rules and the admission policy in step.

## 📄 License

🔒 **Closed license. All rights reserved.**

You may read this code, but you may not copy, modify, distribute or use it commercially without written permission from the author.

Third-party components are not covered by this notice. They remain under the terms of their respective owners.

---

<div align="center">

### ⭐ Is this project useful to you?

**Give it a star!** It helps other people find it and keeps the project going. 💙

</div>
