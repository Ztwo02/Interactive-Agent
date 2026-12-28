# <img src="frontend/mark.svg" width="44" alt=""> Interactive Agent

**在同一段对话里查项目手册、核对 Kubernetes 现场、发起变更并追踪执行结果。**

Interactive Agent 是面向研发和运维团队的自托管 Agent 工作台。项目模式使用私有模型和 Pi，按成员权限检索资料。模型可以读取已授权的现场、准备变更预览。实际变更由独立执行器在审批通过后提交给指定的测试集群。

[English](docs/en.md) · [快速开始](#快速开始) · [部署指南](#部署方式) · [架构与接口](docs/architecture.md) · [验收记录](docs/acceptance.md) · [贡献指南](CONTRIBUTING.md) · [Apache-2.0](LICENSE)

> [!IMPORTANT]
> 项目模式适合单个组织在隔离测试环境中试点。默认没有 Kubernetes 写权限。正式接入前，请复核[安全边界](SECURITY.md)、[变更策略](docs/changes.md)、[容量](docs/capacity.md)与[恢复流程](docs/recovery.md)。

![订单项目中的手册来源、Pod 就绪情况和变更审批记录](docs/projects.png)

*图中使用测试数据。审批人拒绝了申请，服务仍保持两个就绪副本。*

## 从一次扩容看项目能力

值班同事想把订单服务扩到 3 个副本。团队需要知道手册是否允许、当前有多少实例在接收流量，以及谁为变更负责。

| 步骤 | 在工作台里做什么 | 可以核对的证据 |
| --- | --- | --- |
| 查资料 | 上传 Markdown、文本型 PDF、DOCX，或同步受信的公开 Git 仓库 | 文件版本、章节、页码或行号，引用按阅读权限过滤 |
| 查现场 | 在对话中指定服务，请 Agent 读取 Kubernetes | 采样时间、Pod、就绪副本、服务端点和自动扩缩容状态 |
| 提交申请 | 查看变更前后差异，选择是否在验收后复查，保存草稿并提交 | 目标资源、申请版本、发起人、关联的 Run ID |
| 审批与执行 | 审批人独立核对并填写理由，最后一级通过后由执行器领取 | 审批记录、执行尝试、集群回执、就绪与健康探测结果 |
| 回到对话 | 复查完成后查看运行记录 | 工具调用、模型用量、Worker、事件顺序和复查结果 |

[资料与引用](docs/knowledge.md) · [项目与角色](docs/projects.md) · [审批和执行演练](docs/changes.md) · [运行数据](docs/inspector.md)

## 快速开始

| 目标 | 选择 | 需要准备 |
| --- | --- | --- |
| 使用个人账号、项目资料与审批 | [私有项目](#私有项目) | Python、Node.js、Pi、内网模型 |
| 先看聊天、引导和队列 | [单人离线演练](#单人离线演练) | Python，无需模型或 API Key |
| 用真实中间件观察事件 | [项目模式与 Docker](deploy/trial/README.md) | 私有项目的依赖、Docker Compose |
| 部署分离的 Worker 和执行器 | [Kubernetes](deploy/platform/README.md) | 内网推理、数据服务、共享卷、入口和证书 |

以下命令适用于 macOS 或 Linux。使用 Python 3.12 或 3.13，按已安装版本调整第一条 Python 命令。FastAPI 直接提供网页与 API，前端无需构建。

```bash
git clone https://github.com/Ztwo02/Interactive-Agent.git
cd Interactive-Agent
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

在新目录中选择一种启动方式。单人工作区和项目工作区请使用不同的数据库和资料目录。已有数据先按[迁移指南](docs/projects.md#迁移和分离部署)备份并检查。

## 私有项目

### 1. 准备推理服务与 Pi

准备支持流式输出和工具调用的 OpenAI 兼容内网服务。[本机推理指南](docs/private-runtime.md#准备本机推理)介绍如何用 Ollama 导入 Qwen3 8B。默认示例使用 `http://127.0.0.1:11434/v1` 下的 `ia-qwen3:8b`。仓库不包含模型权重。

在已激活的虚拟环境中使用 Node.js 24 和 npm 安装 Pi。它只安装在当前项目的 `data/pi` 目录。

```bash
mkdir -p data/pi
npm install --prefix ./data/pi --omit=dev --no-audit --no-fund @earendil-works/pi-coding-agent@1.10.0
export IA_PI_BIN="$PWD/data/pi/node_modules/.bin/pi"
"$IA_PI_BIN" --version
```

### 2. 选择存储并启动

**使用 MySQL、Redis 和 Kafka** 时，从这里转到[项目联调指南](deploy/trial/README.md)。该流程会生成专用配置。

**使用 SQLite** 时，继续执行以下命令。此配置将 API、Worker 和索引处理放在同一个进程内，默认使用关键词检索。

```bash
umask 077
test -f .env || cp .env.project.example .env
chmod 600 .env
```

核对本机 `.env` 中的 [项目配置](.env.project.example)。其他模型需修改 `IA_MODEL` 和 `IA_PRIVATE_MODEL_URL`。远端内网服务要求 HTTPS、`IA_PRIVATE_MODEL_KEY` 和受信 CA。只有本机回环地址允许 HTTP。进程环境变量优先于文件，启动前请确认没有继承旧的数据库或模型配置。

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 18143 --no-proxy-headers --timeout-graceful-shutdown 10
```

打开 [http://127.0.0.1:18143](http://127.0.0.1:18143/)。首次访问创建部署管理员，密码至少 12 个字符。只在可信机器上开放首次设置。再次启动时激活虚拟环境并重新导出 `IA_PI_BIN`，再运行上面的启动命令。

### 3. 验证第一次问答

1. 进入「订单项目」，打开「项目资料」，上传仓库内的 [order-service.md](examples/order-service.md)。等到「已发布」后，点击「阅读」。
2. 新建对话，发送 **只查值班手册的「副本调整」，测试订单服务允许几个副本？**
3. 展开回答下的来源。手册第 7 行写明范围是 **2 至 5**，活动前建议准备 **3 个**。打开「运行记录」，检查 `knowledge_search`、Run ID 和模型用量。模型回答可能不同，请以引用原文为准。
4. 需要了解实际副本数时，先[登记测试集群的只读目标](docs/private-runtime.md#可重复的只读试验)，再问「请检查 order-test 当前有几个就绪副本」。接着按[变更演练](docs/changes.md)配置审批人、准入规则与独立执行器。

只有当前账号没有可读的已索引片段时，启用了示例的项目才会查询内置手册。上传资料后请优先使用该文件里的关键词。私有模型不可用时，项目模式会报告错误，不会切换到云服务。

## 单人离线演练

在完成[快速开始](#快速开始)的独立目录中，不复制环境文件，清除已有 `IA_*` 设置，然后运行以下命令。

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --timeout-graceful-shutdown 10
```

打开 [单人工作区](http://127.0.0.1:8000/)，点击「分析数据」发送示例，再选择「写成晨会简报」。离线结果由内置规则生成，数据保存在 `data/chat.db`。该入口没有登录保护，保持绑定回环地址。按 `Ctrl+C` 停止服务。

### 接入真实模型

单人工作区可用 Pi 接入阿里云百炼或 DeepSeek。复制 [.env.example](.env.example) 并按[安装与接入步骤](docs/single-user.md#接入真实模型)配置其中一家。云服务会接收你的输入和近期对话，调用可能产生费用。模型凭据只应存在于服务端。

| 服务 | `IA_PROVIDER` | Worker 读取的环境变量 |
| --- | --- | --- |
| 阿里云百炼 | `bailian` | `DASHSCOPE_API_KEY` |
| DeepSeek 直连 | `deepseek` | `DEEPSEEK_API_KEY` |

## 对话、引导和排队

一条会话内可以连续提交多条输入。每条输入有独立的 `run_id`，补充消息通过 `host_run_id` 指向当前执行任务。

| 运行中继续输入 | 处理方式 |
| --- | --- |
| `now` · `Ctrl/⌘ + Enter` | 定向发送给持有该会话租约的 Worker，通过当前 Pi 进程的 `steer` 在可处理的步骤优先接收 |
| `next` | 通过同一进程的 `follow_up` 在当前工作和优先补充之后处理 |
| 排队 · `Enter` | 先写入 SQL。等待中可编辑、重排、撤回或改为引导。轮到它时启动独立任务 |

当前宿主结束后，同一 SQL 事务只提升一条队首任务。发送结果不确定时，队列暂停等待核查。排队等待不发起模型调用。项目模式按每次实际推理尝试记录用量，未知结果保留待核查额度。详见[执行与计量](docs/private-runtime.md)和[消息协议](docs/architecture.md)。

## 系统架构

```mermaid
flowchart LR
    UI["Web 工作台"] <-->|HTTP / SSE| API["FastAPI"]
    API <-->|会话、审批| DB[("SQL")]
    API -.->|唤醒| Redis[("Redis")]
    Redis -.-> W["Worker"]
    W <-->|租约、事件、用量| DB
    W --> Pi["Pi RPC"] --> LLM["私有模型"]
    W --> Read["授权资料与集群只读工具"]
    Index["索引进程"] --> DB
    DB --> Relay["事件导出"] --> Kafka[("Kafka")]
    DB -->|获批任务| X["独立执行器"]
    X -->|伸缩、滚动重启| K8s["授权测试工作负载"]
```

SQL 保存会话、审批、任务顺序与事件。Redis 提供唤醒提示，Kafka 用于可选异步导出。项目模式只导出允许的元数据，按 Session ID 分区，消费者按 `event_id` 去重。单人版的事件可能包含正文。详见[数据流与表结构](docs/architecture.md#存储与传输)。

## 部署方式

- [项目联调](deploy/trial/README.md)在宿主机运行应用，Docker 提供 MySQL、Redis、Kafka。适合检查运行记录和消息流。
- [项目 Kubernetes 部署](deploy/platform/README.md)分离 API、Worker、索引和事件进程，支持隔离网络及受控的公开仓库同步。独立执行器按需启用。[运行数据采样](docs/inspector.md#项目模式的只读采样)无需给 API 挂载管理员 kubeconfig。
- [单人部署](deploy/README.md)使用根目录 `compose.yaml` 或单人 Kubernetes 清单。默认不启用项目账号、资料与审批。

## HTTP API

项目接口使用 `/api/v2/projects/{pid}` 前缀、个人会话 Cookie 和同源写请求。写入需携带 `X-IA-CSRF`，提交消息和引导还需 `Idempotency-Key`。重试同一输入时复用原键。SSE 按会话游标续读。

[项目 API 与会话归属](docs/projects.md#跟踪一次补充消息) · [消息、队列和事件接口](docs/architecture.md#http-调用) · [单人版 curl 示例](docs/single-user.md#http-api) · [运行数据与权限](docs/inspector.md)

## 开发与测试

[frontend/](frontend/) 存放原生 HTML、CSS、JavaScript 界面。[backend/](backend/) 包含 FastAPI、Pi 适配、资料检索和变更执行。[deploy/](deploy/) 提供部署模板。[tests/](tests/) 和 [evaluation/](evaluation/) 分别提供自动化测试与独立演练。

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
node --test tests/composer.test.mjs
```

默认测试不需要付费模型或真实集群。安装 Pi 后可用 `IA_PI_TESTS=1 python -m pytest -q` 验证真实 CLI 与本机模拟端点的交互。真实数据库及测试集群写入需要单独开启。参见[贡献指南](CONTRIBUTING.md)和[分阶段验收](docs/acceptance.md)。

## 参与贡献

欢迎通过 [Issues](https://github.com/Ztwo02/Interactive-Agent/issues) 提交可复现的问题，或按[贡献指南](CONTRIBUTING.md)发起 Pull Request。安全问题请按[私下报告流程](SECURITY.md#reporting-a-vulnerability)处理。请勿上传真实会话、模型密钥、数据库、录屏或部署凭据。

## 许可证

项目原创代码采用 [Apache License 2.0](LICENSE)，署名见 [NOTICE](NOTICE)。Pi、模型权重及其他依赖遵循各自的许可证和服务条款。
