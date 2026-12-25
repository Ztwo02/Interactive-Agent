# 从一条回答查到它的执行记录

在有回答的会话中打开 **运行记录 → 查看运行数据**。数据页与聊天页使用相同的访问限制。点击左栏可切换数据源，点击行首可查看完整标识符。按 `Esc` 或选择 **返回对话** 即可继续编辑。

## 对照一条回答

1. 在回答下方点击波形图标。记下 Run ID 和执行实例。每条输入都保留自己的 Run ID。两次独立提问可以在不同的 Worker 上运行。
2. 在 **执行实例 → 执行分配** 中按 Run ID 找到 Worker ID。接入 Pod 清单后，可在 **Pod 列表** 查看集群、节点和就绪状态。页面按 Worker ID 中的主机名部分匹配 Pod 名称。多集群部署应保证 Worker 的主机名在项目内唯一。已经退出的 Pod 仍可能出现在历史分配中。
3. 进入 **MySQL** 或 **SQLite**。在 `ia_runs` 查看状态和模型上报的输入、输出 Token，在 `ia_chats` 查看 Session ID 与会话游标，在 `ia_events` 查看最近 512 条事件。选择“隐藏文本片段”可聚焦 `claimed`、`result` 和 `done` 等事件。用量缺失表示尚未上报或无法确认。实际费用以供应商账单为准。
4. 进入 **Redis → 写入回执**。API 收到 `RPUSH` 成功响应后才记录当时的列表长度。Worker 可能已通过 `BLPOP` 消费唤醒信号，因此页面再次执行 `LLEN` 时可能为 0。键会在最后一次写入 90 秒后过期，`TTL=-2` 表示查询时键已不存在。单看键消失无法确认究竟是被消费还是已过期，要结合 SQL 的领取记录判断。应用的任务状态和等待顺序由 SQL 管理。
5. 打开 **Kafka → 会话事件**，对照同一条事件的序号、Run ID 和完整 Event ID。消息键默认使用 Run ID，会话级事件使用 Session ID。用 `Session ID + 事件序号` 串联跨分区顺序。Offset 只在对应分区内有意义。**分区与位点** 中的末尾值为读取上界，不含该位置。

## 每次刷新会读取什么

- API 路径为 `GET /api/sessions/{sid}/inspect/{view}`，支持 `pods`、`sql`、`redis` 和 `kafka`。页面按需读取。刷新一次只查询当前数据源，SQL 与外部存储的采样时间可能不同。
- 页面只读。API 返回当前会话的标题、标识符、运行与事件元数据，不返回消息正文、数据库连接串、租约令牌或模型密钥。Pod 列表、Redis 实例统计和 Kafka 分区边界反映所连接的基础设施，范围可能大于单个会话。工作区面向单用户。
- Redis 页面使用 `INFO commandstats` 和最多 16 个相关键的 `LLEN`、`TTL`。回执仅保留在处理请求的 API 进程内，最多 256 条。进程重启后清空，多个 API 副本不共享。页面无法回溯接入前的回执。
- Kafka 页面直接查询配置的主题，不加入消费组或提交位点。单次最多 64 个分区，每分区末尾最多 512 个位置，合计上限 4096。读取窗口结束后按会话和事件标识筛选。跨越窗口、主题保留期或分区读取不完整时，事件数可能小于 SQL 的游标。待导出为 0 表示 SQL 中没有标记待发的记录。核对送达要查看对应的 Kafka 消息。
- 默认安装只有 SQLite 与 Worker 记录。为启用可选数据源，按 [部署文档](../deploy/README.md) 配置 MySQL、Redis 和 Kafka。启用 Kafka 会把事件正文发送到指定主题，建议使用专用实例和主题。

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
