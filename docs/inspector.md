# 从一条回答查到它的执行记录

在有回答的会话中打开 **运行记录 → 查看运行数据**。数据页与聊天页使用相同的访问限制。点击左栏可切换数据源，点击行首可查看完整标识符。按 `Esc` 或选择 **返回对话** 即可继续编辑。

项目模式使用个人登录，用户只能检查自己的项目会话。查看 SQL 需要成员权限，查看执行实例、Redis 和 Kafka 还要有项目管理员角色。基础设施元数据可能包含同一工作区的其他活动统计，请限制访问范围。

## 对照一条回答

1. 在回答下方点击波形图标。记下 Run ID 和执行实例。每条输入都保留自己的 Run ID。两次独立提问可以在不同的 Worker 上运行。
2. 在 **执行实例 → 执行分配** 中按 Run ID 找到 Worker ID。接入 Pod 清单后，可在 **Pod 列表** 查看集群、节点和就绪状态。页面按 Worker ID 中的主机名部分匹配 Pod 名称。多集群部署应保证 Worker 的主机名在项目内唯一。已经退出的 Pod 仍可能出现在历史分配中。
3. 进入 **MySQL** 或 **SQLite**。在 `ia_runs` 查看状态和模型上报的输入、输出 Token，在 `ia_chats` 查看 Session ID 与会话游标，在 `ia_events` 查看最近 512 条事件。选择“隐藏文本片段”可聚焦 `claimed`、`result` 和 `done` 等事件。用量缺失表示尚未上报或无法确认。实际费用以供应商账单为准。
4. 直接连接 Redis 的部署进入 **Redis → 写入回执**。API 收到 `RPUSH` 成功响应后才记录当时的列表长度。Worker 可能已通过 `BLPOP` 消费唤醒信号，因此页面再次执行 `LLEN` 时可能为 0。键会在最后一次写入 90 秒后过期，`TTL=-2` 表示查询时键已不存在。单看键消失无法确认究竟是被消费还是已过期，要结合 SQL 的领取记录判断。应用的任务状态和等待顺序由 SQL 管理。
5. 打开 **Kafka → 会话事件**，对照同一条事件的序号、Run ID 和完整 Event ID。项目模式的 v2 事件以 Session ID 为消息键。单人版 v1 使用 Run ID，没有 Run 时使用 Session ID。用 `Session ID + 事件序号` 串联跨分区顺序。Offset 只在对应分区内有意义。**分区与位点** 中的末尾值为读取上界，不含该位置。

## 每次刷新会读取什么

- 单人版路径为 `GET /api/sessions/{sid}/inspect/{view}`，项目版为 `GET /api/v2/projects/{pid}/sessions/{sid}/inspect/{view}`，支持 `pods`、`sql`、`redis` 和 `kafka`。页面按需读取。刷新一次只查询当前数据源，SQL 与外部存储的采样时间可能不同。
- 页面只读。API 返回当前会话的标题、标识符、运行与事件元数据，不返回消息正文、数据库连接串、租约令牌或模型密钥。Pod 列表、Redis 实例统计和 Kafka 分区边界反映所连接的基础设施，范围可能大于单个会话。
- 直连 Redis 时使用 `INFO commandstats` 和最多 16 个相关键的 `LLEN`、`TTL`。回执仅保留在处理请求的 API 进程内，最多 256 条。进程重启后清空，多个 API 副本不共享。页面无法回溯接入前的回执。
- 直连 Kafka 时查询配置的主题，不加入消费组或提交位点。单次最多 64 个分区，每分区末尾最多 512 个位置，合计上限 4096。读取窗口结束后按会话和事件标识筛选。跨越窗口、主题保留期或分区读取不完整时，事件数可能小于 SQL 的游标。待导出为 0 表示 SQL 中没有标记待发的记录。核对送达要查看对应的 Kafka 消息。
- 默认安装只有 SQLite 与 Worker 记录。为启用可选数据源，按 [部署文档](../deploy/README.md) 配置 MySQL、Redis 和 Kafka。单人版会导出事件正文。项目版导出允许的事件元数据。两种模式都应使用受限的独立主题。

## 项目模式的只读采样

[平台清单](../deploy/platform/README.md)为 API 挂载可选的 `ia-observations` Secret。API 无需直连 Kafka，也不需要 Redis 的全局统计权限。没有快照时，Pod 页面仍列出 SQL 中的历史分配，另外两个页面提示没有采样。页面会标注采样时间，超过一分钟会提示更新。

在受信任的管理机安装[应用依赖](../README.md#快速开始)。通过凭据管理工具为观察进程单独注入以下变量。不要把连接串直接写入命令行、清单或仓库。

| 变量 | 访问范围 |
| --- | --- |
| `IA_OBSERVER_DATABASE`、`IA_MYSQL_CA` | 只读 SQL 连接和受信 CA。只查询 `ia_chats` 和 `ia_runs` 所需列 |
| `IA_OBSERVER_REDIS`、`IA_REDIS_CA` | 只读 Redis 连接及 CA。对本工作区的唤醒键执行 `LLEN`、`TTL` |
| `IA_KAFKA_BOOTSTRAP`、`IA_KAFKA_TOPIC` | 部署所用的 broker 和项目事件主题。观察身份只有读取权限 |
| `IA_KAFKA_CA`、`IA_KAFKA_CERT`、`IA_KAFKA_KEY` | CA 和观察端客户端证书、私钥的路径。与发布进程分开授权 |

从仓库根目录执行。`PLATFORM_CONFIG` 指向只含平台读取身份的专用 kubeconfig，`SESSION_ID` 在运行数据的「会话详情」中查找。核对工作区、项目、集群别名和命名空间是否与部署配置一致。`PLATFORM_CONTEXT` 应指向同一平台集群的受限发布身份。

```bash
set -eo pipefail
umask 077
inventory="$HOME/.local/share/interactive-agent/observations"
mkdir -p "$inventory"
NS=ia-platform
python deploy/pod_snapshot.py --cluster "platform-a=$PLATFORM_CONFIG" \
  --namespace "$NS" --out "$inventory/pods.json"
python -m deploy.platform.observe --workspace internal --project orders \
  --session-id "$SESSION_ID" --out "$inventory/sample.json"
kubectl --context "$PLATFORM_CONTEXT" -n "$NS" create secret generic ia-observations \
  --from-file=pods.json="$inventory/pods.json" \
  --from-file=sample.json="$inventory/sample.json" --dry-run=client -o yaml |
  kubectl --context "$PLATFORM_CONTEXT" -n "$NS" apply --server-side -f -
```

等待挂载内容更新，点击「刷新」，对照界面采样时间。每次只发布一个会话的 Redis 和 Kafka 元数据，后一次采样覆盖前一次。其他会话不共享这份记录。SQL 仍在请求时读取。这里的 Pod 清单展示平台 Worker，目标业务 Pod 的现场从对话诊断结果查看。

- Redis 采样最多包含 16 个唤醒键，没有 API 进程的历史写入回执。它不包含消息正文，不能还原已经消失的入列记录。
- Kafka 采样保留最近窗口中至多 512 条匹配消息，只展示可与当前会话 SQL 事件对应的元数据。采样器不提交消费位点。采样后的新事件要在下一次采集后才能看到。
- 自行部署 API 时，可挂载只读目录并设置 `IA_INSPECTION_FILE` 指向 `sample.json`、`IA_PODS_FILE` 指向 `pods.json`。前者启用后不再从 API 进程直读 Redis 或 Kafka。请勿上传采样文件。

## 接入 Kubernetes 清单

未配置清单时，执行实例页直接显示 Worker 的历史分配。要展示 Pod，请在有项目命名空间 Pod 列表读取权限、装有 `kubectl` 的管理机执行以下命令。把文件名换成自己的 kubeconfig，只保留需要的集群参数。

```bash
inventory="$HOME/.local/share/interactive-agent/inventory"
mkdir -p "$inventory"
python3 deploy/pod_snapshot.py \
  --cluster east="$HOME/.kube/ia-east" \
  --cluster west="$HOME/.kube/ia-west" \
  --namespace interactive-agent \
  --out "$inventory/pods.json"
```

脚本使用 [Worker 资源](../deploy/worker.yaml) 中的标签。自定义部署通过 `--selector` 指定项目的 Worker 标签。每次导出只写入采样时间、集群别名、命名空间、Pod 名称、节点、阶段、就绪状态、重启次数和启动时间。某个集群无法读取时保留上次完整清单。

- 直接运行 API 时，启动前在同一终端设置 `export IA_PODS_FILE="$inventory/pods.json"`。
- 容器化 API 只读挂载该专用目录，将 `IA_PODS_FILE` 指向容器内的 `pods.json`。脚本原子替换文件，挂载整个目录才能看到新版本。不要向应用容器挂载 kubeconfig、其他私有目录或 Docker Socket。

例如，把以下配置合并到 API 服务中，保留其他环境变量及已有挂载。

```yaml
services:
  api:
    environment:
      IA_PODS_FILE: /opt/ia-inventory/pods.json
    volumes:
      - ${HOME}/.local/share/interactive-agent/inventory:/opt/ia-inventory:ro
```

导出时加 `--interval 5 --duration 900`，将在前台每五秒采样一次，最多十五分钟，按 `Ctrl+C` 提前结束。网页的“刷新”会重读文件，采样时间超过一分钟会显示提醒。
