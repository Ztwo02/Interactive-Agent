# 单人工作区

本页适用于单人使用。在一个干净的目录中按[快速开始](../README.md#快速开始)安装 Python 依赖，不要复制项目模式的环境文件。需要多人账号、资料权限或审批时请使用[私有项目](../README.md#私有项目)。

## 单人离线演练

![单人离线演练中的书店周报及晨会简报](workspace.png)

在没有 `.env`、没有预设 `IA_*` 环境变量的独立目录，完成[快速开始](../README.md#快速开始)后运行以下命令。演练使用本地规则，不需要 Node.js、Docker 或模型密钥。

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 10
```

打开 [本机聊天页](http://127.0.0.1:8000/)。输入框下方显示 **离线演练** 即可开始。会话保存在 `data/chat.db`。按 `Ctrl+C` 停止服务。下次进入仓库目录，重新激活虚拟环境并运行最后一条命令即可。

> [!IMPORTANT]
> 本机版是单人工作区，打开即可使用。同一台电脑上能访问端口的用户和程序也能读取会话、提交任务。请保持绑定 `127.0.0.1`。远程访问前请先配置[身份验证和 TLS](../SECURITY.md)。

<details>
<summary>在 PyCharm 中运行，或改用其他端口</summary>

选择项目的 `.venv` 解释器，添加 Python 运行配置。将运行目标选为 **模块名称**，填入 `uvicorn`，参数填 `backend.main:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 10`，工作目录选仓库根目录。环境变量可以在运行配置或本地 `.env` 中设置。

若 8000 已被占用，将参数改成 `--port 8001`，再打开 [127.0.0.1:8001](http://127.0.0.1:8001/)。

</details>

### 用一次对话验证安装

1. 点击 **分析数据**，确认输入框里的书店示例后发送。表格中，加购到下单的转化率应从 **40.0%** 降到 **33.3%**。
2. 点击表格下的 **写成晨会简报** 并发送，检查简报是否沿用刚才的数字。新建对话再试一次，把本周下单人数从 `72` 改成 `108`，本周转化率会变成 **50.0%**。
3. 打开 **运行记录 → 查看运行数据**，在 SQLite 视图按 Run ID 对照两次输入。返回对话后，可以给会话改名，之后从侧栏搜索继续。

还可以试 **整理笔记**、**制定计划** 和 **编写代码**。离线演练只识别内置示例和有限的修改。想用自己的问题自由对话，请接入模型。

## 接入真实模型

本节适用于单人工作区。项目模式只连接[私有模型](../README.md#私有项目)。所有模型请求都通过 [Pi RPC](pi.md) 执行。**选择一个服务商即可**。Worker 会把当前输入和近期对话发给所选服务商，实际调用可能产生费用。单人工作区禁用了 Pi 的本地工具、扩展和项目上下文加载。

### 1. 安装 Pi

本机运行时先停止服务，安装 Node.js 和 npm。项目镜像使用 Node.js 24，并已包含 Pi。使用 Docker 的读者可直接查看[容器配置](../deploy/README.md#1-在本机启动)。

```bash
mkdir -p data/pi
npm install --prefix ./data/pi --omit=dev --no-audit --no-fund @earendil-works/pi-coding-agent@1.10.0
export IA_PI_BIN="$PWD/data/pi/node_modules/.bin/pi"
"$IA_PI_BIN" --version
test -f .env || cp .env.example .env
chmod 600 .env
```

### 2. 配置一个服务商

新开终端时重新导出 `IA_PI_BIN`，也可将它的绝对路径保存在本机 `.env`。用编辑器修改 `.env` 中的同名字段。只填写所选平台的密钥。下方模型 ID 是[项目默认值](../backend/providers.py)，请先确认账号和地域是否支持。设置 `IA_MODEL` 可指定账号已开通的其他兼容模型。

**阿里云百炼** · [获取 API Key](https://help.aliyun.com/zh/model-studio/get-api-key) · [模型列表](https://help.aliyun.com/zh/model-studio/models) · [地域与接口地址](https://help.aliyun.com/zh/model-studio/base-url)

```dotenv
IA_MODE=pi
IA_PROVIDER=bailian
IA_MODEL=deepseek-v4.1-flash-1214
DASHSCOPE_API_KEY=
```

默认连接北京地域。其他地域可用 `IA_PI_BASE_URL` 设置对应的 OpenAI 兼容根地址，省略末尾的 `/chat/completions`。

**DeepSeek 官方直连** · [获取 API Key](https://platform.deepseek.com/api_keys) · [官方接入说明](https://api-docs.deepseek.com/zh-cn/)

```dotenv
IA_MODE=pi
IA_PROVIDER=deepseek
IA_MODEL=deepseek-flash
DEEPSEEK_API_KEY=
```

默认连接 `https://api.deepseek.com`。从百炼切换时，清空 `IA_PI_BASE_URL`，同时更新模型 ID 和密钥。

**终端或 PyCharm 已设置的环境变量优先于 `.env`**。密钥只放在服务端，请勿提交到 Git 或粘贴进对话。

### 3. 重启并验证

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 10
```

刷新页面，确认输入框下方显示模型名。新建对话并发送「请只回复‘接入成功’」。收到回答后展开 **运行记录**，检查完成状态、执行实例和用量。页面显示模型名仅说明已读取配置，收到实际回答才能确认调用成功。

## 对话与运行记录

每个会话都有独立的历史和等待列表。按 `Enter` 发送，`Shift+Enter` 换行。回答生成时，输入新内容并打开右下角的 **···** 菜单，选择发送方式。

| 你的意图 | 操作 | 接入 Pi 后的行为 |
| --- | --- | --- |
| 补充当前任务的要求 | `now`，也可按 `Ctrl/⌘ + Enter` | 原 Worker 向当前 Pi 进程发送 `steer`，由 Pi 在下一个可处理的步骤优先接收 |
| 等本轮工作完成再追问 | `next` | 原进程通过 `follow_up` 接收，在当前工作和优先补充处理完后继续 |
| 安排另一项独立任务 | 排队发送，或在生成时按 `Enter` | 先保存到数据库，轮到它时由空闲 Worker 启动新的 Pi 进程 |

等待中的消息可以编辑、换序、撤回或改为补充。离线演练会用 `now` 中断示例输出，真实 Pi 则可能先完成当前模型请求。[Pi 的处理时机和事件说明](pi.md#如何核对运行记录)解释了这一区别。

展开 **运行记录**，选中一条回答即可查看 Run ID、执行实例和输入输出 Token。补充有自己的 Run ID，并通过 `host_run_id` 关联原任务。**提交排队本身不调用模型**。补充和后续任务执行时可能产生新的模型调用，用量分别记录在对应的 Run 上。缺失的用量显示为「未知」，费用以服务商账单为准。

## HTTP API

项目模式通过个人登录和项目路径访问，写操作另带 CSRF 凭据。参见[项目接口](projects.md#跟踪一次补充消息)。下面的命令用于**单人版**。在本机离线服务运行时，另开一个已激活虚拟环境的终端，使用 `curl` 创建会话并发出一条消息。在真实模型模式下，这个示例会调用服务商。

```bash
base=http://127.0.0.1:8000/api
sid=$(curl -fsS "$base/sessions" -H 'Content-Type: application/json' \
  -d '{"title":"API 演练"}' | python -c 'import json, sys; print(json.load(sys.stdin)["id"])')

curl -fsS "$base/sessions/$sid/messages" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: weekly-report-01' \
  -d '{"text":"帮我写一份周报提纲"}'
```

接口返回 `202` 和 `run_id`，表示任务已受理。稍后查询会话快照，或按游标读取事件。

```bash
curl -fsS "$base/sessions/$sid" | python -m json.tool --no-ensure-ascii
curl -fsS "$base/sessions/$sid/events?after=0" | python -m json.tool --no-ensure-ascii
```

同一会话内，重试同一请求时复用 `Idempotency-Key`，每条新消息换一个键。引导、队列管理、停止、恢复和 SSE 续传见 [HTTP 接口表](architecture.md#http-调用)。

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| 浏览器无法连接 | 确认启动终端仍在运行，检查 [健康接口](http://127.0.0.1:8000/api/health) 是否返回 `{"status":"ok"}`。改过端口时同步修改地址。 |
| 从旧版本升级后提示拒绝访问 | 本机页面已取消口令输入。在可信单机上按[迁移步骤](../deploy/README.md#1-在本机启动)检查旧的 `IA_ACCESS_TOKEN`。远程部署请保留代理认证。 |
| 仍显示离线演练 | 检查 `IA_MODE=pi`、运行目录和环境变量覆盖，重启服务。旧配置 `IA_MODE=bailian` 需改为 `IA_MODE=pi` 与 `IA_PROVIDER=bailian`。 |
| 模型名正确但没有回答 | 在 Worker 所在环境执行 `"$IA_PI_BIN" --version` 和 `node --version`，检查密钥、地域、模型权限和余额。参见 [Pi 排查指南](pi.md#常见问题)。 |
| 运行数据中看不到 Redis、Kafka 或 Pod | SQLite 快速启动不包含它们。按[部署指南](../deploy/README.md)启用对应组件，Pod 清单需要额外配置只读采样。 |
