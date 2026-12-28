# 会话、执行与事件

本文记录单人版的消息契约。项目模式保留输入、交接和事件顺序，访问路径改为 `/api/v2/projects/{pid}`，并额外检查登录、角色、成员版本和会话所有权。项目版的 Redis 键包含工作区，Kafka 只发脱敏元数据，用量按模型请求结算。

[项目访问与交接](projects.md) · [私有推理](private-runtime.md) · [资料与检索](knowledge.md) · [变更申请和执行](changes.md) · [独立进程部署](../deploy/platform/README.md) · [恢复](recovery.md)

一次对话由多个独立输入组成。每条输入在受理时取得一个 `run_id`。执行中的任务称为宿主，只有宿主拥有 Worker 租约。发给宿主的补充消息沿用它的执行进程和租约，保留自己的 Run ID。

```mermaid
sequenceDiagram
    participant UI as 浏览器
    participant API as API
    participant DB as SQL
    participant W as Worker
    participant P as Pi RPC
    UI->>API: 发送 A
    API->>DB: 预留 A，设为当前任务
    W->>DB: 锁定会话并领取 A
    W->>P: prompt 提交 A
    UI->>API: 为 A 提交引导 B
    API->>DB: B 绑定 A、执行实例与租约
    API-->>W: 可选 Redis 定向提示
    W->>DB: 验证租约、宿主和 B，标记派发
    W->>P: 通过同一进程写入 steer 或 follow_up
    P-->>W: 回显带有随机标记的用户消息
    W->>DB: 按 A 或 B 追加事件
    UI->>API: 追加独立任务 C 和 D
    API->>DB: 等待列表加入 C 和 D
    P-->>W: agent_settled 本轮及补充处理结束
    W->>DB: 释放 A，将 C 置为 pending，D 等待 C
    API-->>UI: 按会话序号推送增量
```

## 四个保证及边界

1. **定向投递。** 领取时生成一次性 `claim`。实例名含启动时的随机后缀，重启后变化。引导事务核对宿主 ID、可写状态与租期，把认领和实例写入补充记录。Redis 的 `ia:inbox:<worker>` 列表只存唤醒 ID，正文从 SQL 的合法认领读取。即便提示丢失，Worker 仍会定期检查 SQL。每次只将一条待写入指令交给引擎。旧进程在失去租约后无法再提交事件。
2. **回答归属。** `written` 表示 Pi 接受引导命令，`echo` 表示 Pi 开始处理该条输入。Worker 根据回显中的随机标记和正文识别每条消息。接收新命令时，原回答剩余的增量仍归原 Run。每条消息事件同时包含 `run_id` 与 `host_run_id`。每次助手 `message_end` 产生一个 `result`，用量记在对应的 Run 上。供应商未返回的数据保持未知，实际费用以供应商账单为准。
3. **队列修改。** 等待项在 `ia_runs` 中只预留 ID、正文和顺序，不占执行权。仅 `queued` 状态可编辑、改序、撤回或转引导。写操作提交当前会话的 `version`，并发冲突返回 409。等待列表和单次执行的引导入口各限制为 64 条。确认未送达的引导可保留 ID 排至队首。
4. **唯一交接。** MySQL 写操作先锁定会话行，SQLite 使用 `BEGIN IMMEDIATE`。同一事务检查当前认领、释放宿主、提升一个队首并重绑剩余依赖。没有先弹出再创建任务的时间窗口。重复释放和过期写入会失去认领检查资格。中间 `result` 不触发下一轮。租约过期或写入不明时暂停，核查原进程之后手动继续。恢复只处理剩余等待项，不重复调用处于未知状态的任务。

分布式执行不能保证外部模型只计费一次。进程崩溃前发出去的调用可能已经到达供应商。运行时只对同一条记录的受理和宿主交接提供互斥保护。

## 存储与传输

| 位置 | 用途 |
|---|---|
| `ia_chats` | 当前宿主、租约、队列版本、暂停状态和会话事件游标 |
| `ia_runs` | 独立输入、等待顺序、宿主关联、Worker、回答和用量 |
| `ia_submissions` | 会话内提交键摘要及请求指纹。同键同参数返回同一 ID，内容变化返回 409 |
| `ia_events` | 以会话 ID 和序号为主键的事件日志，支持重放与可选 Kafka 导出 |
| `ia_steps`、`ia_model_attempts`、`ia_tool_calls` | 模型请求、用量与调用工具的执行记录 |
| `ia_citations` | 资料片段与使用它的运行、步骤 |
| `ia_change_previews`、`ia_changes`、`ia_change_revisions` | 发起变更的输入、预览及冻结的申请版本 |
| `ia_approval_steps`、`ia_executions`、`ia_execution_attempts` | 审批结果、执行任务、提交尝试与核验记录 |
| `ia_follow_up` | 验证后回到原会话的可选复查 |

SSE 与查询接口直接读取同一份 SQL 日志。启用 Kafka 时只导出当时已标记为待发的事件。在单人工作区，API 按 Run ID 导出 v1 事件，没有 Run 时用会话 ID，消息可包含正文。项目模式的 v2 事件只导出白名单中的元数据，同一会话统一用 Session ID 作消息键。项目分离部署使用 `python -m backend.transport`，内嵌部署由应用后台任务发送。发送成功后才清除待发标志，发送结果不明会重试。订阅者要按 `event_id` 去重，跨分区按 `session_id + id` 重建顺序。数据库和事件日志不会自动清理，请自行设置存储保留策略。

## HTTP 调用

下表使用单人工作区的 `/api/sessions/{sid}` 路径。本机默认直接访问。项目模式使用 `/api/v2/projects/{pid}/sessions/{sid}`，以个人 Cookie 登录，写请求另需同源 Origin 和 `X-IA-CSRF`。详见[项目接口](projects.md#跟踪一次补充消息)。

单人工作区中，显式配置 `IA_ACCESS_TOKEN` 后，由 API 客户端或完成身份验证的代理提供 `Authorization: Bearer <token>`。提交消息和引导必须带 `Idempotency-Key`，网络重试复用原键。首次创建会话用 `POST /api/sessions` 和空对象 `{}`。

| 方法和路径 | 参数 |
|---|---|
| `GET /api/config`、`GET /api/sessions` | 运行配置摘要、会话列表 |
| `GET /api/sessions/{sid}` | 包括 `runs`、`queue`、`active_run_id`、`version`、`cursor` 的快照 |
| `PATCH /api/sessions/{sid}` | `{"title":"新名称"}` |
| `POST /messages` | `{"text":"写一份提纲"}`，当前有任务时自动排队 |
| `POST /guidance` | `{"target_run_id":"<宿主 ID>","priority":"now","text":"改为三段"}` |
| `GET /queue`、`GET /queue/{rid}` | 等待次序和版本、单条消息状态 |
| `PATCH /queue/{rid}` | `{"text":"修改内容","version":1}` |
| `DELETE /queue/{rid}?version=2` | 按版本撤回 |
| `POST /queue/reorder` | `{"run_ids":["<第二条>","<第一条>"],"version":3}`，提供完整顺序 |
| `POST /guidance` | `{"target_run_id":"<宿主 ID>","priority":"next","run_id":"<等待 ID>","version":4}`，原 ID 转引导 |
| `POST /stop` | `{"run_id":"<宿主 ID>"}` |
| `POST /queue/resume` | `{"version":5}`，核实旧执行器已停止后恢复 |
| `GET /inspect/{view}` | 按需读取 [运行数据](inspector.md)。可选 `pods`、`sql`、`redis`、`kafka`，沿用会话接口鉴权 |
| `GET /events?after=0` | 每页最多 256 条，以返回的最后一条 `id` 继续 |
| `GET /stream?after=0` | SSE，支持 `Last-Event-ID`。两种事件接口均可追加 `run_id` 过滤 |

事件序号是会话内递增整数。客户端先加载快照，再用 `after=cursor` 接续，恢复时从 `max(after, Last-Event-ID)` 的下一条开始。按 Run 过滤时序号跳跃属于正常行为。
