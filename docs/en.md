<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/night.svg">
    <img src="assets/interactive-agent.svg" width="100%" alt="Interactive Agent">
  </picture>
</h1>

<p align="center">
  <strong>A self-hosted Kubernetes assistant</strong><br>
  Check runbooks, inspect pods and track approvals in one conversation.
</p>

<p align="center">
  <strong><a href="#quick-start">Quick start</a></strong> ·
  <strong><a href="#private-projects">Projects</a></strong> ·
  <a href="#architecture">Architecture</a> ·
  <a href="../README.md">中文</a>
</p>

![The orders workspace shows two ready pods, a target of three, two runbook citations and a pending request.](assets/order-project.png)

<p align="center">
  <sub>Sample data · 2 pods ready · 3 requested</sub>
</p>

<details>
<summary><strong>View the request as a reviewer</strong></summary>

Reviewers see the target, replica counts, observations and approval order. The applicant's full chat stays private. Editing the parameters creates a new revision and invalidates previous approvals.

![A reviewer can approve or reject a request to scale order-test from two replicas to three.](assets/order-review.png)

</details>

Interactive Agent connects [Pi](pi.md) to a private model. Developers and operators can search authorized documents, inspect workloads and prepare a preview. A person submits the request. Only a separate executor can scale or restart a permitted test workload after final approval.

Project mode is a single-organization pilot for isolated test environments. **It has no Kubernetes write access by default.** See the [two-executor cluster trial](acceptance.md#两个执行器-pod-的实际写入) and [rollout checks](acceptance.md#试点之后的放行条件). The interface and detailed guides are in Chinese.

## Quick start

| Goal | Start here |
| --- | --- |
| Reproduce the project workflow above | [Private projects](#private-projects) with Python, Node.js 24, Pi and an internal model |
| Try chat and run history locally | [Offline demo](#offline-demo) with Python only. No project files or approvals |
| Inspect MySQL, Redis and Kafka | [Docker lab](../deploy/trial/README.md) with the project prerequisites and Docker Compose |
| Run the API, workers and executor separately | [Kubernetes deployment](../deploy/platform/README.md) with private inference and data services |

Use Git and Python 3.12 or 3.13 on macOS or Linux. Replace `python3.13` with `python3.12` if needed. FastAPI serves both the frontend and the API without a frontend build.

```bash
git clone https://github.com/Ztwo02/Interactive-Agent.git
cd Interactive-Agent
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Choose one path below. Use separate checkouts and databases for the two modes. Back up an existing installation before [migrating](projects.md#迁移和分离部署).

## Private projects

### 1. Prepare the model and Pi

After [installing the Python dependencies](#quick-start), prepare an internal OpenAI-compatible endpoint with streaming and tool calling. The [local Ollama example](private-runtime.md#准备本机推理) serves `ia-qwen3:8b` at `http://127.0.0.1:11434/v1`. Supply your own model weights. A private inference failure returns an error without falling back to a cloud provider.

Use Node.js 24 and npm to install Pi locally. In a new shell, activate the virtual environment and export `IA_PI_BIN` again, or put its absolute path in your private `.env`.

```bash
mkdir -p data/pi
npm install --prefix ./data/pi --omit=dev --no-audit --no-fund @earendil-works/pi-coding-agent@1.10.0
export IA_PI_BIN="$PWD/data/pi/node_modules/.bin/pi"
"$IA_PI_BIN" --version
```

### 2. Choose storage and start the server

**MySQL, Redis and Kafka** · Follow the [Docker lab](../deploy/trial/README.md) **before** creating `.env`. The lab generates its own configuration.

**SQLite** · Continue below for one process running the API, worker and indexer with keyword search.

```bash
umask 077
test -f .env || cp .env.project.example .env
chmod 600 .env
```

Check `IA_MODEL` and `IA_PRIVATE_MODEL_URL` against the [project example](../.env.project.example). Only loopback endpoints allow HTTP. Remote private endpoints require HTTPS, `IA_PRIVATE_MODEL_KEY` and, when needed, `IA_PRIVATE_CA`. Shell and IDE settings override `.env`.

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 18143 --no-proxy-headers --timeout-graceful-shutdown 10
```

Visit [127.0.0.1:18143](http://127.0.0.1:18143/) from a trusted machine. Create the first administrator account with a password of at least 12 characters.

### 3. Trace an answer to its source

1. As administrator, open **订单项目 → 项目资料** (Orders → Project files). Upload [order-service.md](../examples/order-service.md). Wait for **已发布** (Published) and click **阅读** (Read).
2. Start a chat. Paste **只查值班手册的「副本调整」，测试订单服务允许几个副本？** to ask for the allowed replica count.
3. Open **来源** (Source) and check [line 7](../examples/order-service.md#副本调整). The runbook allows **2 to 5 replicas** and recommends **3** before an event. Open **运行记录** (Run history) to check `knowledge_search`, the run ID and usage.
4. [Register a read-only test target](private-runtime.md#可重复的只读试验) to get the actual count. Ask **order-test 现在有几个就绪副本？** and click **查看现场** (Inspect) to see the timestamp, pods and ready endpoints.

[Project files](knowledge.md) also support text-based PDFs, DOCX and controlled public Git sync. Each citation keeps its source version and respects current permissions.

### Review a change

Use the [approval guide](changes.md#走一遍) to configure a test service, reviewers, policy, cluster admission controls and an independent executor. Ask **准备把 order-test 扩容到 3 个副本的变更预览** for a preview. Review the diff, click **创建草稿** (Create draft) and submit.

| Action | What to verify |
| --- | --- |
| Preview a scale from 2 to 3 | The preview shows the target and current count. The cluster stays unchanged |
| Reject the request | The [request shows 已拒绝](projects.png) (Rejected). The executor skips this change |
| Submit a fresh request and approve each stage | The executor checks the live state and submits the change. A cluster receipt means verification is in progress |
| Wait for verification | **已验证** (Verified) requires the expected replicas, ready pods, ready endpoints and a successful service probe |

Opt in to a follow-up when submitting. After verification, the system rechecks access and session state before starting at most one new run in the original conversation. See [audit and recovery checks](changes.md#核对一次变更).

## Offline demo

Complete the [quick start](#quick-start) in a separate checkout without `.env` or inherited `IA_*` settings. This single-user demo uses built-in rules and SQLite at `data/chat.db`. **There is no sign-in.** Keep the server on loopback.

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --timeout-graceful-shutdown 10
```

Open [127.0.0.1:8000](http://127.0.0.1:8000/). Select **分析数据** (Analyze data), send the example, then select **写成晨会简报** (Write a team briefing) and send. In a new chat change the second week's orders from 72 to 108. Conversion should rise from **33.3%** to **50.0%**. Press `Ctrl+C` to stop.

[Demo screenshot](workspace.png) · [Run history](single-user.md#对话与运行记录) · [Troubleshooting](single-user.md#常见问题)

## Connect a model

The single-user workspace supports two cloud providers via Pi. Stop the local server. Use Node.js 24 and [the Pi installation commands above](#1-prepare-the-model-and-pi). Skip the private model setup. The Docker image already includes Pi.

```bash
umask 077
test -f .env || cp .env.example .env
chmod 600 .env
```

Set `IA_MODE=pi` in [your local configuration](../.env.example). Pick one provider and supply only its server-side credential. A blank `IA_MODEL` selects the corresponding default below.

- **[Alibaba Cloud Model Studio](https://help.aliyun.com/zh/model-studio/get-api-key)** · Set `IA_PROVIDER=bailian` and `DASHSCOPE_API_KEY`. Default model `deepseek-v4.1-flash-1214`.
- **[DeepSeek direct](https://api-docs.deepseek.com/)** · Set `IA_PROVIDER=deepseek` and `DEEPSEEK_API_KEY`. Default model `deepseek-flash`.

Confirm model availability for your account. Model Studio defaults to Beijing. For another region set `IA_PI_BASE_URL` to its [compatible endpoint](https://help.aliyun.com/zh/model-studio/base-url). Clear it before using DeepSeek direct. Restart the server and send a short prompt. The provider receives the prompt and recent conversation. **Charges may apply.**

<details>
<summary>Upgrading an older single-user installation</summary>

Replace `IA_MODE=bailian` with `IA_MODE=pi` and `IA_PROVIDER=bailian`. For trusted local use, remove a legacy `IA_ACCESS_TOKEN` and restart the API. Remote access requires authentication at a trusted proxy. See [Security](../SECURITY.md).

</details>

## Architecture

<picture>
  <source media="(max-width: 620px)" srcset="assets/runtime-mobile.svg">
  <img src="assets/runtime.svg" width="100%" alt="Web and API share SQL state with the Pi worker and executor. The worker can inspect Kubernetes. Only the executor can apply approved changes.">
</picture>

- **Conversation** · The API streams events over SSE. Use `run_id` to trace tool calls, citations and [model usage](private-runtime.md#运行时约束). Each inference request is metered separately. An unknown outcome keeps its reservation.
- **Data** · SQL stores conversations, task order, approvals and events. Redis wakes workers. Optional Kafka export sends selected project metadata keyed by session ID. Deduplicate by `event_id`. Single-user events may include response text.
- **Execution** · Only the independent executor holds write credentials. If a result is uncertain, reconcile the execution ID, cluster audit and resource state before considering another change.

[Data flow](architecture.md) · [File access](knowledge.md) · [Project roles](projects.md) · [Extensions](extensions.md) · [Run inspector](inspector.md)

## Deployment

| Guide | Components |
| --- | --- |
| [Project lab](../deploy/trial/README.md) | Application on the host with MySQL, Redis and Kafka in Docker. No cluster connection by default |
| [Project Kubernetes](../deploy/platform/README.md) | Separate API, workers, indexer and relay. Optional executor. Isolated or controlled network access |
| [Single user](../deploy/README.md) | Root `compose.yaml` or single-user Kubernetes manifests, without project accounts or approvals |

Review [security](../SECURITY.md), [capacity](capacity.md) and [recovery](recovery.md). Project administrators can inspect [read-only snapshots](inspector.md#项目模式的只读采样) without giving the API administrator credentials.

## HTTP API

Project endpoints use `/api/v2/projects/{pid}` and a personal session cookie. Same-origin writes require `X-IA-CSRF`. Give each message a unique `Idempotency-Key` and reuse it on retries. Resume SSE with the session cursor.

[Project sessions](projects.md#跟踪一次补充消息) · [Event API](architecture.md#http-调用) · [Single-user curl example](single-user.md#http-api)

## Tests and support

[Frontend](../frontend/) · [Backend](../backend/) · [Deployment templates](../deploy/) · [Tests](../tests/) · [Evaluation](../evaluation/)

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
node --test tests/composer.test.mjs
```

The default suite needs no paid model or live cluster. With Pi installed, use `IA_PI_TESTS=1 python -m pytest -q` to test the real CLI against simulated loopback services. Live database and cluster tests need explicit configuration. See [validation](acceptance.md#如何复验).

[Open an issue](https://github.com/Ztwo02/Interactive-Agent/issues) with a sanitized example or read the [contributing guide](../CONTRIBUTING.md) before a pull request. [Report vulnerabilities privately](../SECURITY.md#reporting-a-vulnerability). Keep private conversations, credentials, recordings and databases out of contributions.

## License

Original code is licensed under [Apache-2.0](../LICENSE). See [NOTICE](../NOTICE) for attribution. Pi, model weights and other dependencies have their own terms.
