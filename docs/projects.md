# 个人账号、项目和消息交接

项目模式使用独立数据库。默认的单人工作区照常使用 `/api`。启用 `IA_PLATFORM=1` 后，旧接口会拒绝读写，只开放个人登录和项目路径。私有部署使用内网模型，没有公网服务商回退。

## 一台机器体验

先按[私有运行时](private-runtime.md)准备 Pi 与模型。在项目根目录执行，示例中的模型名应与本地服务一致。

```sh
export IA_PLATFORM=1 IA_MODE=pi IA_PROVIDER=private
export IA_WORKSPACE=ia-personal
export IA_PRIVATE_MODEL_URL=http://127.0.0.1:11434/v1 IA_MODEL=ia-qwen3:8b
export IA_PRIVATE_MAX_TOKENS=160 IA_NETWORK=isolated IA_EMBED_WORKER=1
export IA_DATA_DIR="$PWD/data/private"
python -m uvicorn backend.main:app --host 127.0.0.1 --port 18143 --no-proxy-headers --timeout-graceful-shutdown 10
```

使用新的数据目录，并确认环境及本地 `.env` 没有指定旧的数据库连接。打开 [本机工作区](http://127.0.0.1:18143)，首次创建个人账号后进入「订单项目」。点左下角姓名可以修改个人密码、添加账号和项目、给成员分配角色。个人密码至少 12 字符。部署管理员需先创建账号，项目管理员再按登录名添加成员。

| 范围 | 能力 |
| --- | --- |
| 部署管理员 | 初始化、创建项目、创建和停用账号。查看聊天内容仍需本人身份和项目成员角色 |
| 成员 | 访问本人在本项目的会话、队列、来源和个人用量 |
| 项目管理员 | 管理其他成员、配额、审计及项目资料。不能直接授予自己新角色 |
| 审批人 | 按项目策略和具体审批步骤处理申请。审批人与成员是两个可组合的角色 |

会话使用 HttpOnly、SameSite=Strict Cookie，最长 12 小时。密码变更或账号停用后注销旧登录。通过浏览器同源请求写入并携带 `X-IA-CSRF`。本机体验限定回环，生产接入需指定完整的 `IA_ORIGIN=https://...`，由受信任的反向代理保留原始 Host 并终止 TLS。参考 [OWASP 会话管理](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)和[密码存储指南](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)。

## 迁移和分离部署

1. 停旧写入，记录未完成任务，做一致性备份。SQLite 可在指向原库的环境中运行 `python -m backend.migrate backup --file /安全目录/原库.db`。MySQL 需使用数据库备份工具。先在隔离副本演练。
2. 设置平台、内网模型及 `IA_DATABASE_URL`，再执行 `python -m backend.migrate upgrade` 和 `python -m backend.migrate check`。核对会话、任务、幂等提交、事件与未归属记录。升级中断可重跑。发现不一致时停止写入，保留现场并核查备份。
3. 在分离部署运行 `python -m backend.admin init --login owner --examples`。初始密码在终端输入，或通过仅初始化作业可读的 `IA_BOOTSTRAP_PASSWORD_FILE` 注入。分离部署不开放网页初始化。
4. 旧历史默认隔离。核实每一条归属后，准备只在本地保存的 JSON 数组，每项含 `session_id`、`project_id`、`owner_id`。执行 `python -m backend.migrate assign --file /安全目录/归属.json` 后重新检查。中途停止的任务进入核查，排队项需人工确认，旧事件不会自动发往新主题。
5. 共享 MySQL 时设置 `IA_EMBED_WORKER=0`，区分 API、`python -m backend.worker` 和 `python -m backend.transport` 的运行身份。每个 Worker 一次处理一条宿主任务。不要让新旧进程同时写同一数据库。

## 跟踪一次补充消息

项目请求经由 `/api/v2/projects/{pid}`。先创建会话，再向 `/sessions/{sid}/messages` 发一条消息。写入带唯一 `Idempotency-Key`。运行中向 `/sessions/{sid}/guidance` 提交 `target_run_id`、独立正文和优先级。每次输入得到独立 `run_id`。网络重试复用同一个键和原始参数。项目页把未确定送达的消息、引导和队列转引导请求暂存在当前标签页，按用户、项目和会话分开。刷新后先核对会话，再点「原样重试」，不会自动发送。成功或明确拒绝后清除本次记录。点「放弃重试」会丢弃原编号，服务端已受理的请求仍会执行。关闭标签页、禁用存储或退出账号后请先查运行记录再决定是否重发。

- SQL 事务记录会话、宿主、输入、租约和事件号。只有持有当前租约的 Worker 能向对应 Pi 进程写入。无法核对租约时停止派发。
- Redis `ia:{workspace}:pending` 仅作唤醒。定向补充由 `ia:{workspace}:{project}:inbox:{worker}` 通知当前持有者。通知已经被取走时列表可为空，核对 SQL 事件确定实际状态。
- 用 `/sessions/{sid}/stream?after=游标` 恢复 SSE。按会话序号去重，按输入编号看正文、工具和用量。Kafka 从 SQL 待发记录投递脱敏元数据，消费者按事件 ID 去重，不接收正文、密钥或原始工具结果。
- 结束时同一事务只提升一项。排队期间不调用模型。停用账号、撤权或无法确认写入时，旧任务不能自动继续。输入和输出按实际推理尝试记账，不明用量保留预留额度并可按凭证补记。

## 复验

```sh
python -m pytest -q tests/test_project_api.py tests/test_migration.py tests/test_live_stream.py
python -m evaluation.profile .env.trial
docker compose --env-file .env.trial -f deploy/trial/stack.yaml -p ia-trial up -d --wait
python -m evaluation.delivery --trial-profile .env.trial
```

最后一项仅供独立试验环境。它会依次暂停并恢复新建的试验容器，使用专用空库 `ia_platform_test`。生成的私有配置只在本机保留。不要把测试库变量加载到日常服务。
