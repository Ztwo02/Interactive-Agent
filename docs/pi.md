# 用 Pi 连接模型

每次独立任务启动一个 Pi RPC 进程。执行时补充的引导由同一个进程处理。下一条排队任务在原任务结束后启动新进程，从数据库读取最近的对话片段。

## 配置与切换

项目模式使用[私有推理服务](private-runtime.md)。以下两种云服务供单人工作区选择。先按[模型接入步骤](single-user.md#接入真实模型)安装 Pi 1.10.0，配置一个平台并重启服务。镜像已经包含 Pi。宿主机运行时，在启动 Worker 的同一环境里执行 `pi --version`。

| 服务商 | `IA_PROVIDER` | Worker 密钥变量 | `IA_MODEL` 留空时使用 | 默认接口根地址 |
|---|---|---|---|---|
| 阿里云百炼 | `bailian` | `DASHSCOPE_API_KEY` | `deepseek-v4.1-flash-1214` | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| DeepSeek 官方 | `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-flash` | `https://api.deepseek.com` |

- 两个平台都设置 `IA_MODE=pi`。请求使用 OpenAI 兼容的流式 Chat Completions 接口。Worker 只把所选平台的密钥传给 Pi，不会在出错时自动切换平台。离线演练用 `IA_MODE=demo`，可在无 Pi、无密钥的环境运行。
- `IA_PI_BIN` 可选，指定可信的 Pi 可执行文件路径。未设置时从 Worker 的 `PATH` 查找 `pi`。在 PyCharm 找不到可执行文件时，使用终端 `command -v pi` 返回的完整路径，并确保该环境能找到 `node`。
- `IA_PI_BASE_URL` 用于覆盖[百炼地域地址](https://help.aliyun.com/zh/model-studio/base-url)。填写可信的 HTTPS 接口根地址，Pi 会拼接 `/chat/completions`。直连 DeepSeek 时清空此项，使用[官方默认地址](https://api-docs.deepseek.com/zh-cn/)。本机回环测试可用 HTTP。
- 独立部署时 API 和所有 Worker 的模式、服务商和模型应一致。生产配置只向 Worker 注入模型密钥。切换平台前先等执行中和排队任务结束，然后同步更新。已有密钥时也请移除不再使用的平台配置。
- Pi 使用临时 HOME、工作目录和配置目录。模型文件仅引用环境变量名。禁用工具、扩展、技能、提示模板和上下文文件。启动参数 `--offline` 限制 Pi 的附加联网行为，指定模型的请求仍会发送给供应商。每条消息附带随机标记，正文中的 `!` 和 `/` 保持为消息文本。输入、标记和近期对话内容会发送给所选平台。

## 常见问题

| 现象 | 检查方法 |
|---|---|
| 本机打开后显示拒绝访问 | 使用 `http://127.0.0.1:8000/`。旧配置迁移见[本机部署](../deploy/README.md#1-在本机启动)。远程部署请检查代理授权。 |
| 仍显示离线演练 | 确认启动的是目标项目和端口，检查 shell 或 PyCharm 是否覆盖了 `.env`，修改后重启进程。 |
| 启动提示缺少密钥 | 按上表确认变量名。独立部署时在实际执行任务的 Worker 配置。不要把密钥复制到浏览器或工单。 |
| 百炼提示 `Arrearage` | 按[百炼错误码说明](https://help.aliyun.com/zh/model-studio/error-code/)检查欠费及密钥所属账号。账户恢复后再新发一条短消息验证。 |
| 能打开页面但没有模型回复 | 在 Worker 上检查 `pi --version`、`node --version` 和网络，再核对模型授权、地域、接口地址、账户余额及限流。先检查运行记录再决定是否重试。 |
| 原配置为 `IA_MODE=bailian` | 升级后设置 `IA_MODE=pi` 和 `IA_PROVIDER=bailian`，重新安装项目依赖和 Pi，移除旧接口地址。 |
| 引导没有立即结束原回答 | 查看下表的处理时机。只有 `written` 还不能证明模型开始处理这条引导。 |

## 如何核对运行记录

在生成期间输入要发送的内容。点输入框右下角 **···**，可从菜单选择处理方式。

| 点击操作 | Pi 收到的命令 | 消息处理时机 |
|---|---|---|
| 发送 | `prompt` | 启动本轮回答 |
| 当前步骤后补充 · now | `steer` | 在 Pi 可处理引导的下一处边界优先处理，当前模型请求可能完整返回 |
| 本轮结束后补充 · next | `follow_up` | 本轮当前工作和优先引导处理完后继续 |
| 排队发送 | 暂不写入 Pi | 任务释放、队首获准执行后启动新的 `prompt` |

当原回答仍在生成，可以发送一条 next，再发送一条 now。若两次都在第一轮结束前被 Pi 接收，通常先看到原回答，再看到 now 和 next 对应的回答。Pi 的 `steer` 不承诺立即断开当前模型连接。

- `written` 表示 Pi 接受命令。此时原回答的增量仍归原 Run。
- `echo` 表示 Pi 开始处理该条用户消息。适配器按回显的完整文本及随机标记识别 Run，因此相同正文的两次输入仍可区分。
- 每个助手 `message_end` 只登记一次结果和 Pi 返回的输入、输出 token 字段。全零用量视为未知。页面计数仅供核对，具体费用以供应商账单为准。
- 主问题和每条引导分别记录成功或失败。已识别的模型错误只保留固定错误码和提示，不回传服务商原始报错。
- 只有 `agent_settled` 才表示本轮没有自动延续工作。未收到回显且无法证明已拒绝的引导标记为未知，不自动重复发送。

## 离线验证

安装开发依赖后执行以下命令。测试会调用本机 Pi，分别模拟百炼和 DeepSeek 的 HTTP 路径，并注入虚拟凭据。测试覆盖同文引导的先后次序、流式归属、用量、拒绝、停止和异常回显，无需真实账号。

```sh
IA_PI_TESTS=1 .venv/bin/python -B -m pytest -q tests/test_pi_engine.py
```
