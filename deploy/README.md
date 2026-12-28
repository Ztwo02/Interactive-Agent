# 单人工作区部署与联调

需要项目账号、知识库和审批时，使用[项目版 Docker 联调](trial/README.md)或[项目版 Kubernetes 部署](platform/README.md)。下面的根目录 Compose 和静态 Kubernetes 清单只启动单人工作区。

以下命令从仓库根目录执行。Compose 适合本机体验。Kubernetes 清单面向已备好 MySQL 和 Redis 的隔离测试集群。两种方式都是同一套前端和 API，配两个可独立领取任务的 Worker。默认只供本机单人使用。

## 1. 在本机启动

准备 Docker、支持 `up --wait` 的 Compose 及 OpenSSL。运行 `docker compose version` 和 `openssl version` 确认工具可用。首次创建独立配置文件，保存在仓库外。已有文件会保留。数据库首次初始化后请保留原密码。

```sh
umask 077
mkdir -p "$HOME/.config/interactive-agent"
cfg="$HOME/.config/interactive-agent/compose.env"
if [ ! -e "$cfg" ]; then
  {
    printf 'IA_DB_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'IA_DB_ROOT_PASSWORD=%s\n' "$(openssl rand -hex 32)"
    printf 'IA_MODE=demo\n'
  } > "$cfg"
fi
docker compose --env-file "$cfg" config --quiet
IA_MODE=demo DASHSCOPE_API_KEY='' DEEPSEEK_API_KEY='' docker compose --env-file "$cfg" up -d --build --wait
docker compose --env-file "$cfg" ps
```

打开 [http://127.0.0.1:8000](http://127.0.0.1:8000) 即可进入聊天页。需要更改宿主机端口时在配置文件增加 `IA_PORT=8080` 并重新启动。只有 API 映射到本机回环地址，MySQL、Redis 与可选 Kafka 都仅在 Docker 网络内访问。

**从旧版迁移**　仅在端口保持绑定 `127.0.0.1`、本机为可信单人环境时，从 `compose.env`、`.env` 或运行配置中移除旧的 `IA_ACCESS_TOKEN`，清除终端里的同名变量。仅变更访问配置时可按下方重建 API。升级运行引擎时，请等待任务完成，再同步重建 API 和所有 Worker。首次按新版安装可跳过此步。

```sh
unset IA_ACCESS_TOKEN
docker compose --env-file "$cfg" up -d --build --no-deps api
```

Compose 设置的 `IA_DOCKER_LOOPBACK=1` 允许由本机回环端口经 Docker 网桥转发的请求。请保持 `127.0.0.1` 端口绑定，在其他部署中不要启用此设置。显式设置 `IA_ACCESS_TOKEN` 后，API 会要求请求头授权，浏览器应通过已认证的代理访问，详见 [安全说明](../SECURITY.md)。

真实对话使用镜像内的 Pi。等待当前任务和排队任务结束，按 [模型接入指南](../README.md#接入真实模型)将一个平台的四个变量写入 `compose.env`，替换原有的 `IA_MODE=demo`。百炼使用 `IA_PROVIDER=bailian` 和 `DASHSCOPE_API_KEY`，DeepSeek 直连使用 `IA_PROVIDER=deepseek` 和 `DEEPSEEK_API_KEY`。两个平台都设置 `IA_MODE=pi`。切换时清理旧的 `IA_MODEL` 和 `IA_PI_BASE_URL`。Compose 只向 Worker 传入模型密钥，请确保未选平台的密钥为空。调用会消耗模型额度。

```sh
cfg="$HOME/.config/interactive-agent/compose.env"
docker compose --env-file "$cfg" config --quiet
docker compose --env-file "$cfg" up -d --build --wait
docker compose --env-file "$cfg" ps
```

Compose 优先读取 shell 中的同名变量。勿把真实口令、API Key 或含密钥的 Compose 展开结果提交到仓库或发到聊天中。普通 `down` 停止容器并保留 MySQL 和 Redis 的数据卷。

```sh
docker compose --env-file "$HOME/.config/interactive-agent/compose.env" down
```

容器中的 Pi 不使用宿主机的个人登录配置。可执行 `docker compose --env-file "$cfg" exec --index 1 worker pi --version` 检查镜像中的版本。模型接入、引导和排查步骤见 [Pi 接入](../docs/pi.md)。

## 2. 检查两个 Worker 与队列

先点击 **分析数据** 并发送。出现回复后，通过输入框的 **···** 菜单选择 **next** 补充「写成晨会简报」。再用 Enter 分别排入「写周报」和「策划团建」，编辑第二条并撤回其中一条。若输出已结束，可以新建对话重试。展开运行记录，对照宿主 Run ID、引导 Run ID 和 Worker ID。引导应由宿主的执行实例处理。队首接手后可以由另一实例运行。若要观察另一个 Worker 同时工作，在新会话发起第二项任务。

```sh
cfg="$HOME/.config/interactive-agent/compose.env"
docker compose --env-file "$cfg" exec mysql mysql -uinteractive_agent -p interactive_agent
```

按提示输入 `IA_DB_PASSWORD`，在 MySQL 中检查最新事件。退出客户端再执行 Redis 命令。

```sql
SELECT sid, seq, rid, host, worker, kind
FROM ia_events ORDER BY created DESC, seq DESC LIMIT 20;
```

```sh
docker compose --env-file "$cfg" exec redis redis-cli --scan
```

Redis 的临时键会随投递完成或超时而消失。可在任务进行中重复观察。不要在共用服务上清空数据库。

## 3. 可选 Kafka

启用后，运行记录中的回答片段也会导出到 Kafka，请确保有权在目标集群处理这些内容。停用期间创建的事件不会在之后补发。之前启用时尚未确认的事件会继续投递。消费端按 event_id 去重。

可在 `compose.env` 设置容器可到达的 `IA_KAFKA_BOOTSTRAP` 和 `IA_KAFKA_TOPIC`，或用以下组合在本机运行单节点 Kafka。先等待现有任务结束，切换后保持使用相同的两个 `-f` 参数管理应用。单节点 broker 只供演练，删除容器会丢失其中的事件。

```sh
cfg="$HOME/.config/interactive-agent/compose.env"
IA_MODE=demo DASHSCOPE_API_KEY='' DEEPSEEK_API_KEY='' docker compose --env-file "$cfg" -f compose.yaml -f deploy/kafka.compose.yaml up -d --build --wait
docker compose --env-file "$cfg" -f compose.yaml -f deploy/kafka.compose.yaml exec kafka \
  /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:9092 --list
```

从页面发送任务后，可查看默认主题的分区状态。若使用自定义主题，请替换主题名。

```sh
docker compose --env-file "$cfg" -f compose.yaml -f deploy/kafka.compose.yaml exec kafka \
  /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:9092 --describe --topic interactive.events
```

## 4. Kubernetes 多副本

先确认 `kubectl config current-context` 是自己的测试集群。以下示例使用已有的 kind 集群。其他集群请把镜像推送到自有镜像库，并在 `deploy/kustomization.yaml` 的 `images` 下设置 `newName` 和唯一版本 `newTag`。清单不会自动拉取本机的 Compose 数据。

```sh
kubectl config current-context
kind get clusters
docker build -t localhost/interactive-agent:local .
kind load docker-image localhost/interactive-agent:local --name "${KIND_CLUSTER_NAME:?请先设置当前 kind 集群名}"
kubectl create namespace interactive-agent
```

准备专用空库 `interactive_agent`、仅能在此库建表并读写数据的账号，以及与其他环境隔离的 Redis。地址须能从 Pod 访问。用本地编辑器新建 `$HOME/.config/interactive-agent/cluster.env`，权限设为 600。按下面格式逐项替换占位符。URL 中的用户名和密码需要做百分号编码。用 `kubectl --from-env-file` 读取时不要给值加引号。

```dotenv
IA_DATABASE_URL=mysql+pymysql://USER:PASSWORD@MYSQL_HOST:3306/interactive_agent?charset=utf8mb4
IA_REDIS_URL=redis://:PASSWORD@REDIS_HOST:6379/0
IA_MODE=demo
```

如需调用模型，设置 `IA_MODE=pi` 并按 [Pi 配置表](../docs/pi.md)加入 `IA_PROVIDER`、`IA_MODEL` 和所选平台的密钥变量。模型密钥只传给 Worker。下方示例使用 `kubectl port-forward` 提供回环访问。要开放网络 API，请先按[安全说明](../SECURITY.md)配置认证代理，并在 Secret 中增加仅供 API 使用的 `IA_ACCESS_TOKEN`。如需 Kafka，增加 `IA_KAFKA_BOOTSTRAP` 与 `IA_KAFKA_TOPIC`。只把应用需要的环境变量放入此文件。限制对命名空间的 Secret 读取和 Pod 执行权限。

```sh
cfg="$HOME/.config/interactive-agent/cluster.env"
chmod 600 "$cfg"
kubectl -n interactive-agent create secret generic interactive-agent-runtime --from-env-file="$cfg" \
  --dry-run=client -o yaml | kubectl -n interactive-agent apply --server-side -f -
kubectl -n interactive-agent apply -k deploy
kubectl -n interactive-agent rollout status deployment/interactive-agent-api
kubectl -n interactive-agent rollout status deployment/interactive-agent-worker
kubectl -n interactive-agent get pods -o wide
kubectl -n interactive-agent port-forward svc/interactive-agent-api 8000:8000 --address=127.0.0.1
```

若本机 Compose 正占用 8000，可改为 `8001:8000`。保持端口转发运行，在另一终端跟踪日志或调整副本。Worker 标识以 Pod 名开头。

```sh
kubectl -n interactive-agent logs -l app.kubernetes.io/component=worker --prefix --tail=30 -f
kubectl -n interactive-agent scale deployment/interactive-agent-worker --replicas=3
kubectl -n interactive-agent get pods -w
```

修改 Secret 后需重新创建 Pod 才会读取新值。请先等待任务完成，然后执行 `kubectl -n interactive-agent rollout restart deployment/interactive-agent-api deployment/interactive-agent-worker`。移除本组工作负载可使用 `kubectl -n interactive-agent delete -k deploy`，外部存储与 Secret 会保留。

## 5. 在聊天页查看运行数据

打开任意一条已有回答的对话，依次点击 **运行记录 → 查看运行数据**。SQL 使用应用自己的连接。Redis 和 Kafka 页面分别按各自的配置启用。Worker 的分配记录无需 Kubernetes 权限。要显示 Pod 清单和采样时间，按 [运行数据说明](../docs/inspector.md) 从操作端导出清单，向 API 只读挂载输出目录。
