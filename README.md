<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/night.svg">
    <img src="docs/assets/interactive-agent.svg" width="100%" alt="Interactive Agent">
  </picture>
</h1>

<p align="center">
  <strong>自托管的 Kubernetes 运维助手</strong><br>
  在一次对话中查手册、看 Pod、申请变更。
</p>

<p align="center">
  <strong><a href="#快速开始">快速开始</a></strong> ·
  <strong><a href="#私有项目">私有项目</a></strong> ·
  <a href="#系统架构">系统架构</a> ·
  <a href="docs/en.md">English</a>
</p>

![订单项目工作台。助手引用值班手册，展示两个就绪 Pod 和三个副本的验收目标。申请仍待审批。](docs/assets/order-project.png)

<p align="center">
  <sub>演练数据 · 2 个 Pod 已就绪，扩容至 3 个的申请待审批</sub>
</p>

<details>
<summary><strong>展开查看审批人收到的申请</strong></summary>

审批人能核对目标、变更前后的副本数、现场采样和审批顺序。申请人的完整对话不会出现在审批页。修改参数会产生新版本，原有批准随之失效。

![同一申请的审批页。审批人核对 order-test 从两个副本扩至三个的申请，可以批准或拒绝。](docs/assets/order-review.png)

</details>

Interactive Agent 通过 [Pi](docs/pi.md) 连接私有模型。研发和运维人员可以检索权限范围内的资料、检查服务并生成预览。申请人提交变更并通过最后一级审批后，独立执行器才能对指定测试工作负载执行扩缩容或滚动重启。

项目模式适合单个组织在隔离测试环境中试点，**默认没有集群写权限**。参阅[两个执行器 Pod 的实测记录](docs/acceptance.md#两个执行器-pod-的实际写入)和[上线前检查项](docs/acceptance.md#试点之后的放行条件)。

## 快速开始

| 你想先做什么 | 从这里开始 |
| --- | --- |
| 复现上图的资料问答，再接入测试集群 | [私有项目](#私有项目) · Python、Node.js 24、Pi 和内网模型 |
| 在本机试用聊天和运行记录 | [单人离线演练](#单人离线演练) · 只需 Python，不含项目资料和审批 |
| 查看 MySQL、Redis、Kafka 中的数据 | [Docker 联调](deploy/trial/README.md) · 私有项目依赖和 Docker Compose |
| 分开部署 API、Worker 和执行器 | [Kubernetes 部署](deploy/platform/README.md) · 内网推理与独立数据服务 |

在 macOS 或 Linux 上准备 Git 和 Python 3.12 或 3.13。以下命令以 3.13 为例。FastAPI 同时提供网页和 API，前端无需单独构建。

```bash
git clone https://github.com/Ztwo02/Interactive-Agent.git
cd Interactive-Agent
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

选择一种启动方式。单人和项目模式请使用不同的工作目录和数据库。升级已有实例前先按[迁移说明](docs/projects.md#迁移和分离部署)备份。

## 私有项目

### 1. 准备模型并安装 Pi

完成[快速开始](#快速开始)后，准备支持流式输出和工具调用的 OpenAI 兼容内网服务。[本机推理示例](docs/private-runtime.md#准备本机推理)使用 Ollama，在 `http://127.0.0.1:11434/v1` 提供 `ia-qwen3:8b`。模型权重需自行准备。私有模型不可用时，项目会报告错误，不会回退到云服务。

使用 Node.js 24 和 npm 在当前目录安装 Pi。每次打开新终端时，重新激活虚拟环境并导出 `IA_PI_BIN`，或在本机 `.env` 中写入它的绝对路径。

```bash
mkdir -p data/pi
npm install --prefix ./data/pi --omit=dev --no-audit --no-fund @earendil-works/pi-coding-agent@1.10.0
export IA_PI_BIN="$PWD/data/pi/node_modules/.bin/pi"
"$IA_PI_BIN" --version
```

### 2. 选择存储并启动

**MySQL、Redis 和 Kafka**　请在创建 `.env` 之前转到 [Docker 联调指南](deploy/trial/README.md)，让工具生成专用配置。

**SQLite**　继续执行以下命令。API、Worker 和索引任务在同一进程运行，默认使用关键词检索。

```bash
umask 077
test -f .env || cp .env.project.example .env
chmod 600 .env
```

按[配置示例](.env.project.example)核对 `IA_MODEL` 和 `IA_PRIVATE_MODEL_URL`。仅回环地址允许 HTTP。远端内网服务需使用 HTTPS，配置 `IA_PRIVATE_MODEL_KEY` 和必要的 `IA_PRIVATE_CA`。终端和 IDE 的环境变量优先于 `.env`。

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 18143 --no-proxy-headers --timeout-graceful-shutdown 10
```

打开 [127.0.0.1:18143](http://127.0.0.1:18143/)，在可信机器上创建首个管理员账号，密码至少 12 个字符。

### 3. 从手册查到现场

1. 以管理员身份在「订单项目 → 项目资料」上传 [order-service.md](examples/order-service.md)。状态变为「已发布」后，点击「阅读」。
2. 新建对话，发送 **只查值班手册的「副本调整」，测试订单服务允许几个副本？**
3. 打开回答下方的「来源」，对照[手册第 7 行](examples/order-service.md#副本调整)。允许范围为 **2 至 5 个**，活动前建议 **3 个**。在「运行记录」里核对 `knowledge_search`、Run ID 和模型用量。
4. 要查询实际副本数，先[登记只读测试目标](docs/private-runtime.md#可重复的只读试验)，再问 **order-test 现在有几个就绪副本？** 展开「查看现场」，核对采样时间、Pod 和就绪端点。

[项目资料](docs/knowledge.md#检索和授权)也支持文本型 PDF 和 DOCX。受控联网的部署可以[同步公开 Git 仓库](docs/knowledge.md#从公开仓库更新)。引用会保留来源版本，并按当前成员的阅读权限过滤。

### 4. 走一次审批

按[变更演练](docs/changes.md#走一遍)设置服务范围、审批人和规则。在隔离集群配置准入策略与执行器身份。

发送 **准备把 order-test 扩容到 3 个副本的变更预览**，核对差异后点击「创建草稿」，再确认提交。

| 操作 | 应该看到什么 |
| --- | --- |
| 预览从 2 扩到 3 | 展示服务、当前副本和目标数。预览不会写入集群 |
| 提交申请，审批人拒绝 | [申请显示已拒绝](docs/projects.png)，执行器不会提交这次变更 |
| 新建申请，逐级批准 | 执行器复核现场后提交。收到集群回执时显示「已受理，核验中」 |
| 等待核验 | 目标副本、就绪副本、就绪端点与服务探测均通过，才显示「已验证」 |

如果勾选了复查，系统会在验证通过后重新检查权限和会话状态，最多向原对话追加一次独立运行。[查看异常处理与审计依据](docs/changes.md#核对一次变更)

## 单人离线演练

在独立目录中完成[快速开始](#快速开始)。保留默认设置，不创建 `.env`，并确认终端未继承 `IA_*` 变量。此模式使用内置规则，数据保存在 `data/chat.db`。它没有登录保护，请保持回环监听。

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --timeout-graceful-shutdown 10
```

打开 [127.0.0.1:8000](http://127.0.0.1:8000/)，点击「分析数据」发送示例，再选择「写成晨会简报」并发送。新建对话，将第二周的订单数从 72 改成 108，转化率应从 **33.3%** 变为 **50.0%**。按 `Ctrl+C` 停止服务。

[查看离线界面](docs/workspace.png) · [对话与运行记录](docs/single-user.md#对话与运行记录) · [常见问题](docs/single-user.md#常见问题)

### 接入真实模型

单人工作区可以通过 Pi 调用云模型。按[接入指南](docs/single-user.md#接入真实模型)安装 Pi 并复制 [.env.example](.env.example)，设置 `IA_MODE=pi`，选择一家服务商。仅在服务端保存密钥。服务商会收到输入和近期对话，调用可能产生费用。

- **阿里云百炼**　选择 `IA_PROVIDER=bailian`，填写 `DASHSCOPE_API_KEY`。
- **DeepSeek 直连**　选择 `IA_PROVIDER=deepseek`，填写 `DEEPSEEK_API_KEY`。

## 系统架构

<picture>
  <source media="(max-width: 620px)" srcset="docs/assets/runtime-mobile.svg">
  <img src="docs/assets/runtime.svg" width="100%" alt="项目模式的执行路径。Worker 使用 Pi 连接私有模型。SQL 保存运行和审批状态，只有独立执行器能提交获批变更。">
</picture>

- **对话与证据**　FastAPI 通过 SSE 返回事件。按 `run_id` 对照工具调用、来源和[模型用量](docs/private-runtime.md#运行时约束)。每次实际发出的推理请求单独结算。用量未知时暂不释放预留额度。
- **存储与分发**　SQL 保存会话、任务顺序、审批和事件。Redis 唤醒 Worker。Kafka 可选，项目模式仅导出允许的元数据，按会话 ID 分区，消费者按 `event_id` 去重。单人模式的事件可能含正文。
- **变更与核验**　只有执行器持有集群写凭据。若无法确认写入结果，请先核对执行编号、集群审计与当前资源，避免重复提交。

[数据流与表结构](docs/architecture.md) · [资料索引和权限](docs/knowledge.md) · [角色管理](docs/projects.md) · [工具扩展](docs/extensions.md) · [运行数据](docs/inspector.md)

## 部署方式

| 入口 | 部署内容 |
| --- | --- |
| [项目联调](deploy/trial/README.md) | 应用在宿主机，Docker 提供 MySQL、Redis 和 Kafka，默认不连接集群 |
| [项目 Kubernetes 部署](deploy/platform/README.md) | 分离 API、Worker、索引和事件进程，执行器按需启用。支持隔离网络和受控联网两种部署 |
| [单人部署](deploy/README.md) | 根目录 `compose.yaml` 或单人 Kubernetes 清单，不提供项目账号、资料和审批 |

部署前核对[安全边界](SECURITY.md)、[容量](docs/capacity.md)、[备份与恢复](docs/recovery.md)。项目管理员可使用[只读采样](docs/inspector.md#项目模式的只读采样)检查运行数据。

## HTTP API

项目接口使用 `/api/v2/projects/{pid}` 前缀和个人会话 Cookie。同源写请求携带 `X-IA-CSRF`。提交消息时提供唯一的 `Idempotency-Key`，同一请求重试时复用原键。SSE 按会话游标续读。

[项目会话](docs/projects.md#跟踪一次补充消息) · [事件接口](docs/architecture.md#http-调用) · [单人版 curl 示例](docs/single-user.md#http-api)

## 开发与测试

[前端](frontend/) · [后端](backend/) · [部署模板](deploy/) · [测试](tests/) · [独立演练](evaluation/)

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
node --test tests/composer.test.mjs
```

默认测试无需付费模型或真实集群。安装 Pi 后，可用 `IA_PI_TESTS=1 python -m pytest -q` 对本机模拟端点验证真实 CLI。真实数据库和集群写入需要单独启用，详见[复验说明](docs/acceptance.md#如何复验)。

## 参与贡献

欢迎提交[可复现的问题](https://github.com/Ztwo02/Interactive-Agent/issues)，或按[贡献指南](CONTRIBUTING.md)发起 Pull Request。漏洞请[私下报告](SECURITY.md#reporting-a-vulnerability)。请勿上传真实会话、密钥、数据库、录屏或部署凭据。

## 许可证

项目原创代码采用 [Apache License 2.0](LICENSE)，署名见 [NOTICE](NOTICE)。Pi、模型权重和其他依赖遵循各自的许可证与服务条款。
