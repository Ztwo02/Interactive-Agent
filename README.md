<img src="frontend/mark.svg" width="62" alt="">

# Interactive Agent

一个可自托管的中文 AI 对话工作台。用一段对话分析数据、整理笔记或编写代码，随时回来接着做。点开一条回答，可以查到它在哪个 Worker 上执行、用了多少 Token、产生了哪些事件。

[English](docs/en.md) · [Pi 接入](docs/pi.md) · [运行数据](docs/inspector.md) · [运行机制与 API](docs/architecture.md) · [部署](deploy/README.md) · [贡献指南](CONTRIBUTING.md)

![Interactive Agent 中文对话工作台](docs/workspace.png)

## 本机快速启动

需要 Python 3.12 或更高版本。在 macOS 或 Linux 终端执行以下命令。前端随服务一起启动，不需要另开开发服务器。

```sh
git clone https://github.com/Ztwo02/Interactive-Agent.git
cd Interactive-Agent
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

打开 [本地聊天页](http://127.0.0.1:8000)。默认使用 SQLite 和内置 Worker。**离线演练使用预设示例，不调用外部模型。** 数据保存在 `data/chat.db`。在 PyCharm 中选择项目的 `.venv`，以模块 `uvicorn` 运行，参数为 `backend.main:app --host 127.0.0.1 --port 8000`，工作目录为仓库根目录。

### 第一次试用

1. 新建对话，选择“分析数据”。输入框会填入一家书店两周的访问、加购和订单数据，可以先编辑再点箭头发送。离线模式用来熟悉交互。要分析自己的数据，先完成下方的模型配置。
2. 在同一会话中追问“把结论写成 80 字的晨会简报”。点击标题旁的铅笔重命名，之后可以从左栏搜索并继续对话。
3. 展开 **运行记录**，选择一条回答查看 Run ID、执行实例和用量。点击 **查看运行数据**，分别浏览项目的 Worker、数据库、Redis 和 Kafka。各数据源的范围与启用方法见 [运行数据说明](docs/inspector.md)。
4. 在运行数据页点击 **返回对话**，原来编辑到一半的草稿会留在输入框里。

生成时可以继续输入。按 `Enter` 安排后续任务，`Ctrl / ⌘ + Enter` 补充当前任务，`Shift + Enter` 换行。输入框右下角的 **···** 菜单支持 `now`、`next` 和排队发送。等待中的任务可以编辑、换序、撤回或改为补充。停止当前任务会保留等待列表。结果不明时，先确认上一个执行器已停止，再手动恢复。

## 使用真实模型

把 `.env.example` 复制为 `.env`，或在 PyCharm 的运行配置中设置环境变量。服务端读取 `DASHSCOPE_API_KEY` 和 `IA_MODEL`。填入当前地域已开通的模型 ID，修改设置后重启服务。使用真实 API 会消耗模型额度。

| `IA_MODE` | 运行方式 | `now` | `next` |
|---|---|---|---|
| `demo` | 本地演练 | 切换到补充内容 | 当前一段结束后再处理 |
| `pi` | [Pi RPC](docs/pi.md) 连接百炼 OpenAI 兼容接口 | `steer`，在 Pi 可接受引导的边界优先处理 | `follow_up`，当前工作结束后处理 |
| `bailian` | Claude Agent SDK 连接百炼 Anthropic 兼容接口 | 向原 CLI 发送顶层 `priority: now`，可能提前结束一次请求 | 向原 CLI 发送 `priority: next` |

Pi 模式需在 Worker 环境安装 Pi。Pi 的 `steer` 不承诺立即中断网络请求。两种在线模式都禁用本机工具，使用临时工作目录，按需携带最近的对话片段。**排队**由应用管理，在前一项交接后单独启动。

## 组件

| 目录 | 用途 |
|---|---|
| [frontend](frontend/) | 中文聊天、Markdown 表格与代码、SSE 续传、运行数据视图 |
| [backend](backend/) | FastAPI、SQL 事务、租约、运行引擎和事件导出 |
| [tests](tests/) | HTTP、并发、故障恢复、Pi 和 SDK 协议测试 |
| [deploy](deploy/) | 双 Worker、MySQL、Redis、可选 Kafka 和 K8s 部署 |

默认是**单人工作区**。绑定本机回环地址，远程访问前设置独立的 `IA_ACCESS_TOKEN`，使用受保护的网络和 TLS。同一口令可查看整个工作区。对话和事件按原文保存在数据库。Kafka 默认关闭，开启后会将包括模型回答片段在内的事件导出到配置的集群。详见 [安全说明](SECURITY.md)。

## 本地测试

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

普通测试使用临时 SQLite、离线引擎和模拟传输。安装 Pi 后，执行 `IA_PI_TESTS=1 IA_CLI_TESTS=1 python -m pytest -q`，还会启动真实 CLI 对接本地模拟网关，无需付费密钥。MySQL 测试见 [贡献指南](CONTRIBUTING.md)。

### 启用 GitHub Actions

仓库提供了 [测试工作流模板](.github/test-workflow.yml.example)。有工作流写权限的维护者可执行以下命令，再提交并推送变更。启用后，每次推送和拉取请求都会用 Python 3.12 和 3.13 运行测试，并检查前端脚本和 Compose 配置。

```sh
mkdir -p .github/workflows
git mv .github/test-workflow.yml.example .github/workflows/test.yml
```

## 许可

本仓库的原创代码采用 [Apache License 2.0](LICENSE)。外部 CLI、模型服务和依赖遵循各自的许可及使用条款。
