# 在隔离环境恢复项目

适用于已初始化的项目库。先在空库演练。操作员需要分别访问源库、原件目录、专用备份位置和一个**全新隔离库**。不要在同一数据库上操作两个实例。恢复环境全程禁用外部事件投递、变更执行和公开同步。

## 1. 备份并另存核验信息

使用源实例的项目配置。在升级、迁移或清理原件前完成备份，期间不要运行表结构变更。备份目录须尚不存在。

```sh
umask 077
export IA_PLATFORM=1 IA_EMBED_WORKER=0
unset IA_RESTORE
python -m backend.recovery backup /secure/ia/round-01
```

单独记录结果中的 `manifest_sha256`、快照时间、模型版本和工单编号。将该摘要保存在独立的可信位置。备份含账号密码摘要、对话、原件、权限、用量、审批和执行记录，输出本身没有加密。给备份加密、限制读取、在不同故障域保留多代并验证可读性。另行保管模型、镜像、配置、工具清单和密钥恢复流程。切勿提交到 Git。

工具用一致的逻辑快照导出，与快照一起复制仍可引用的文档版本。排除登录会话、限流缓存和向量，保留引用编号。待处理的上传需重新提交。大库还要按数据库团队的恢复策略做物理备份和时间点恢复，参照 [MySQL 备份说明](https://dev.mysql.com/doc/refman/8.4/en/mysqldump.html)。原生数据库副本必须先在完全隔离的网络离线核对，直接接上旧执行器可能产生重复写入。

## 2. 还原并只读核对

新开一个进程环境，指定与备份相同版本的代码、解析器、向量模型、`IA_MODEL` 和私有模型地址。以下使用新的 SQLite 目录。恢复到 MySQL 时改用单独的空数据库连接。对外服务、旧集群密钥和业务库必须隔离。

```sh
export IA_PLATFORM=1 IA_EMBED_WORKER=1 IA_RESTORE=1 IA_NETWORK=isolated
export IA_DATA_DIR=/secure/ia/isolated-01
export IA_DATABASE_URL="sqlite:///$IA_DATA_DIR/recovered.db"
unset IA_REDIS_URL IA_KAFKA_BOOTSTRAP IA_TARGETS_FILE IA_EXECUTOR_TARGETS_FILE IA_CAPABILITIES_FILE
mkdir -m 700 "$IA_DATA_DIR"
python -m backend.recovery restore /secure/ia/round-01 --manifest-sha256 "$TRUSTED_DIGEST"
python -m backend.recovery review
python -m backend.recovery rebuild
python -m backend.recovery review
```

SQLite 需要单进程模式。`IA_RESTORE=1` 会阻止内嵌 Worker 启动。恢复到 MySQL 时使用 `IA_EMBED_WORKER=0`。`TRUSTED_DIGEST` 由独立渠道提供。若还原中断，保留故障库，从另一套空位置重新开始。重建按文档记录进度，只有一个操作员可以运行。逐段核对原件、位置、版本和摘要，保留已撤销的限制。向量化消耗正常记账，缺少对应模型时保持冻结。

就地查看时可运行 `python -m uvicorn backend.main:app --host 127.0.0.1 --port 8011`，用获授权的核查账号登录。恢复库会接受登录、退出和对应审计。业务写入、工作领取与执行都被阻止。不要把恢复环境开放给未经重新核对的历史成员。

| 核查字段 | 恢复动作与人工检查 |
| --- | --- |
| `point`、`snapshot` | 对照故障时间、最后可确认的消息和审批，核验缺失窗口。核对快照后发生的撤权、账号停用、口令和策略变化 |
| `index` | 应有已核对的文档数与本次重建结果。抽查授权原文、已撤销内容和检索 |
| `stale_changes` | 旧审批失效。查证原环境是否已执行，需要继续时重新预览并审批 |
| `held_executions` | 保留写入意图和资源锁。用执行编号、资源 UID、模板标记、变更记录及集群审计核查。副本数相同不足以证明归属 |
| `paused_sessions`、`unknown_usage` | 对照模型请求后补记不明用量。确认旧进程停止再决定是否恢复排队 |
| `unpublished_events` | 对照消费端已处理的事件编号。恢复后先验证去重，再开投递 |

## 3. 受控放行

先停止只读页面服务，撤销旧部署的写权限并确认旧进程已退出。将最新核查结果和人工对账记录归档。特别关注快照之后成功的操作，备份本身无法证明这段时间没有集群写入。只在隔离库上完成放行和账号权限复核。

```sh
python -m backend.recovery release --review-sha256 "$REVIEW_DIGEST" --ticket "$TICKET_ID"
unset IA_RESTORE
```

传入最新 `review_sha256` 和外部工单号。旧摘要、未建索引和未清空的活动占用会阻止放行。放行清除核查期间的登录，写入审计，未核实的单项资源锁和暂停队列继续保留。先核对用户权限，再按顺序恢复受控访问、消息处理与投递。最后单独授权执行器。无法确认历史写入时保留锁，禁止补发。

演练分别记录故障时刻到快照的差距、恢复可查询时间和恢复可写时间。试点目标为数据丢失窗口不超过 15 分钟，基本服务恢复不超过 60 分钟。必须计入传输、准备新环境、权限复核和人工核查。小样本结果见[验收记录](acceptance.md)。
