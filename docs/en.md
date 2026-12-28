# <img src="../frontend/mark.svg" width="42" alt=""> Interactive Agent

**A self-hosted Agent workspace with a Chinese interface.** Ask questions about project documents and review live Kubernetes evidence in the same conversation. A separate executor handles approved changes to explicitly authorized test workloads. Project mode is a pilot. Check the [validation record](acceptance.md) before planning a rollout.

[简体中文](../README.md) · [Private projects](#private-projects) · [Quick start](#quick-start) · [Connect a model](#connect-a-model) · [Deployment](#deployment) · [HTTP API](architecture.md#http-调用) · [Contributing](../CONTRIBUTING.md) · [Apache-2.0](../LICENSE)

![Project mode with test data and a rejected change request](projects.png)

## Private projects

Use this mode for individual accounts, memberships, document access, change requests and local inference. The default installation has no Kubernetes write access. Start with Python 3.12 or 3.13 and Node.js 24. Install a local tool-capable streaming model using the [Ollama example](private-runtime.md), or use your own approved internal endpoint. No cloud provider credentials are required.

```bash
git clone https://github.com/Ztwo02/Interactive-Agent.git
cd Interactive-Agent
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p data/pi
npm install --prefix ./data/pi --omit=dev --no-audit --no-fund @earendil-works/pi-coding-agent@1.10.0
export IA_PI_BIN="$PWD/data/pi/node_modules/.bin/pi"
"$IA_PI_BIN" --version
```

To test with MySQL, Redis and Kafka instead of SQLite, stop after installing Pi and follow the [Compose lab](../deploy/trial/README.md) **before** creating `.env`. For SQLite, continue here.

```bash
umask 077
test -f .env || cp .env.project.example .env
chmod 600 .env
```

Check the [project settings](../.env.project.example) in `.env` before starting. The example expects `ia-qwen3:8b` at `http://127.0.0.1:11434/v1`. For a private HTTPS endpoint, set `IA_PRIVATE_MODEL_KEY` and the CA path if required. Shell variables override this file. Use fresh data and a dedicated database. Export `IA_PI_BIN` in each new shell or set its absolute path in `.env`.

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 18143 --no-proxy-headers --timeout-graceful-shutdown 10
```

1. Visit [the project workspace](http://127.0.0.1:18143/). The first local account becomes the administrator. Choose a personal password of at least 12 characters.
2. Open the orders project and use **项目资料** to upload [order-service.md](../examples/order-service.md). Wait for **已发布**. Ask `只查值班手册的「副本调整」，测试订单服务允许几个副本？`. Follow the citation to line 7. The sample permits 2 to 5 replicas. A live cluster check is required for the current count.
3. Open **项目资料** for documents, **变更审批** for requests, and your name for account and membership controls. See the [Chinese walkthrough](../README.md#私有项目), [approval guide](changes.md) and [isolated deployment instructions](../deploy/platform/README.md).

For private deployments, use the [Kubernetes renderer](../deploy/platform/README.md). Only the optional executor receives write credentials. Project events are keyed by session ID and export selected metadata, without chat text. The [operator snapshots](inspector.md#项目模式的只读采样) show run assignments, Redis lists and Kafka offsets without giving the API direct broker access.

The following quick start, cloud settings and deployment table apply to the single-user edition in a separate checkout without project settings.

![The Chinese workspace showing a bookstore conversion report and a follow-up briefing](workspace.png)

## Quick start

Use Git and Python 3.12 or 3.13 on macOS or Linux. Replace `python3.13` with `python3.12` if needed. FastAPI serves the frontend and starts a local worker. No frontend build, API key or external database is required.

```bash
git clone https://github.com/Ztwo02/Interactive-Agent.git
cd Interactive-Agent
python3.13 -m venv .venv
source .venv/bin/activate
python --version
python -m pip install -r requirements.txt
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 10
```

Visit [the local workspace](http://127.0.0.1:8000/). The composer should show **离线演练** (offline demo). If the port is busy, change both the command and URL to port 8001. Press `Ctrl+C` to stop. SQLite keeps your conversations in `data/chat.db`.

> [!IMPORTANT]
> Local use requires no sign-in. Any user or program on your computer with access to the port can read chats and start tasks. Keep the server bound to `127.0.0.1`. Read the [security guide](../SECURITY.md) before enabling remote access.

### Try the demo

1. Click **分析数据** (analyze data) and send the prefilled example. The bookstore’s cart-to-order conversion falls from 40.0% to 33.3%.
2. Click **写成晨会简报** (write a team briefing), then send. In a new chat, change the second week’s 72 orders to 108 and check that the rate becomes 50.0%.
3. Open **运行记录 → 查看运行数据** (run history → inspect data). Match the replies to their Run IDs in SQLite. Return to the chat to continue editing.

The demo uses built-in rules and supports a limited set of inputs. The other examples extract meeting actions, plan a timed talk, and generate a sample CSV script with tests. Connect a model for open-ended conversation.

## Connect a model

All online requests use [Pi RPC](pi.md). Stop the server, install Node.js and npm, then prepare a private environment file. The Docker image includes Node.js 24 and Pi.

```bash
npm install -g @earendil-works/pi-coding-agent@1.10.0
pi --version
test -f .env || cp .env.example .env
chmod 600 .env
```

Set `IA_MODE=pi` in `.env`. Choose one provider and fill in only its API key. A blank `IA_MODEL` selects the corresponding project default.

| Provider | `IA_PROVIDER` | Default `IA_MODEL` | Worker credential |
| --- | --- | --- | --- |
| [Alibaba Cloud Model Studio](https://help.aliyun.com/zh/model-studio/get-api-key) | `bailian` | `deepseek-v4.1-flash-1214` | `DASHSCOPE_API_KEY` |
| [DeepSeek direct](https://api-docs.deepseek.com/) | `deepseek` | `deepseek-flash` | `DEEPSEEK_API_KEY` |

Confirm the model is available to your account. Model Studio uses the Beijing endpoint by default. For other regions, set `IA_PI_BASE_URL` to the corresponding [compatible base URL](https://help.aliyun.com/zh/model-studio/base-url). Clear that variable when switching to DeepSeek direct. Shell and IDE variables override `.env`.

Restart Uvicorn and refresh the page. Check the model name under the composer, send a short question and verify the reply in the run history. The worker sends the prompt and recent conversation to the selected provider. **Provider charges may apply.** Pi runs with local tools and extensions disabled.

**Upgrading** · Replace `IA_MODE=bailian` with `IA_MODE=pi` and `IA_PROVIDER=bailian`. For a trusted loopback-only workspace, remove a legacy `IA_ACCESS_TOKEN` from the local configuration and restart the API. For remote use, keep authentication at a trusted proxy as described in [Security](../SECURITY.md).

## Working with a running task

| Action while a reply is in progress | Online behavior |
| --- | --- |
| `now` or `Ctrl/⌘ + Enter` | Send `steer` to the current Pi process at the next available processing boundary. The current model request may finish first. |
| `next` | Send `follow_up` to the same process after the current work and priority instructions. |
| `Enter` | Queue a separate task. Edit, reorder or withdraw it before a worker starts it. |

Use `Shift+Enter` for a newline. Each input has its own Run ID. A follow-up points back to the original task through `host_run_id`. Enqueuing alone makes no model call. Check token counts on each run and consult the provider for actual charges.

## Deployment

| Setup | Components |
| --- | --- |
| [Local](#quick-start) | One process, embedded worker and SQLite |
| [Docker Compose](../deploy/README.md#1-在本机启动) | MySQL, Redis and two workers, with [optional Kafka](../deploy/README.md#3-可选-kafka) |
| [Kubernetes](../deploy/README.md#4-kubernetes-多副本) | API and worker deployments in a test cluster with existing MySQL and Redis |

SQL holds the ordered queue and event log. Redis wakes workers. Optional Kafka export includes response text. Deduplicate events by `event_id`. If a worker's outcome is uncertain, check that it has stopped before resuming the queue. See the [architecture and HTTP API](architecture.md), [curl example](single-user.md#http-api), and [run inspector](inspector.md) for details in Chinese.

## Tests and support

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

With Pi installed, run `IA_PI_TESTS=1 python -m pytest -q` to include real CLI tests against simulated services on loopback. No paid API key is needed.

Read the [contribution guide](../CONTRIBUTING.md) or [open an issue](https://github.com/Ztwo02/Interactive-Agent/issues) with a minimal, sanitized example. For vulnerabilities, follow the [private reporting guidance](../SECURITY.md#reporting-a-vulnerability).

## License

Original code is licensed under [Apache-2.0](../LICENSE). See [NOTICE](../NOTICE) for attribution. External services and dependencies have their own terms.
