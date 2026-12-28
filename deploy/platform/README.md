# 在 Kubernetes 交付项目模式

这套清单使用已准备好的私有推理服务、MySQL、Redis、Kafka、共享存储和入口代理。只想在一台机器体验时请用[单机方案](../../docs/projects.md)。参考拓扑适合小范围试点。单地址示例不会替你部署多区数据服务、监控告警或证书管理。

## 先确认边界

- 平台集群运行两个 API、两个 Pi Worker、一个索引进程和一个事件导出进程。需要变更时单独启用两个执行器。目标集群只接入[独立测试命名空间](../../docs/changes.md)。请分开两个集群的上下文。
- 选择支持 [NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/) 的插件。先创建命名空间和默认拒绝策略，再挂载任何凭据。服务出站仅使用登记的私网地址和 TCP 端口。参考配置使用静态地址，禁用业务 Pod 的 DNS，代理和模型本身也需独立限制出口。
- 默认 `isolated`。离线节点先预载基础组件、Pod 沙箱和应用镜像，镜像策略为 `Never`。文档进入内网前由准备区审核。标准模式另起内部任务进程，只访问内网下载端。后者在单独出口区运行，详见[同步部署](../../docs/knowledge.md#标准网络下的公开同步)。
- API 通过 HTTPS 提供静态网页和接口。入口代理须保留原始 Host，使用同源 HTTPS，验证后端证书，关闭 SSE 缓冲并允许长连接。限制 `ingress_namespace` 只运行受信代理。客户端只访问 `origin`。模型和集群凭据均不下发到浏览器。

## 1. 准备镜像和配置

在联网的构建区固定源码版本、平台架构、基础镜像、依赖与权重，按组织要求校验来源、漏洞和许可证。下面的构建只用于准备区。`IA_SEARCH=1` 加入可选的本地向量依赖，权重另行核验并传入。`docker save` 不包含业务卷与模型。参见 [Docker 镜像导出](https://docs.docker.com/reference/cli/docker/image/save/)。

```bash
mkdir -p data/platform
docker build --build-arg IA_SEARCH=1 -t ia-platform:private-v1 .
docker image save -o data/platform/app.tar ia-platform:private-v1
(cd data/platform && shasum -a 256 app.tar > app.tar.sha256)
cp deploy/platform/example.json data/platform/profile.json
```

在隔离区通过独立可信渠道复核摘要，在每个可调度节点导入同一架构镜像。以使用 containerd 的节点为例，在有该节点管理权限的终端运行以下命令。

```bash
shasum -a 256 -c app.tar.sha256
ctr -n k8s.io images import app.tar
ctr -n k8s.io images list
```

从仓库根目录编辑 `data/platform/profile.json`。不要填密码、令牌或带账号的 URL。`namespace` 使用专属名称，`release` 每次升级变更。可用版本标签或摘要引用，生产建议使用核对过的镜像摘要。`model` 使用内网服务已部署模型的完整名称。地址的主机名需匹配证书，Kafka 的实际通告地址也要与清单相符。此模板按每项依赖一个稳定私有地址设计。多个代理节点、动态 DNS 或服务网格需要同时调整地址解析与放行策略。

```bash
export PROFILE=data/platform/profile.json
export NS=ia-platform
export PLATFORM_CONTEXT=你的平台集群名
python deploy/platform/render.py "$PROFILE" base > data/platform/base.json
kubectl --context "$PLATFORM_CONTEXT" apply -f data/platform/base.json
```

每个 `hostAliases` IP 只出现一次。启动校验对照 `IA_EXPECTED_HOSTS` 核验本 Pod 实际映射，缺项或主机名解析冲突会停止启动。复用同一个 IP 的多个依赖按不同端口授权。更新时检查实际 Pod 的 `/etc/hosts`，同时查看修改后的清单和实际生效的网络策略。

## 2. 按角色注入凭据

请用内网凭据管理服务或受控的本地文件生成下列命名空间 Secret。文件只读，单独轮换。防止认证信息进入命令行、仓库、镜像层和日志。试点外请为各角色分配独立数据库身份，迁移身份保留 DDL，其余身份按所需表授权。所有角色目前仍信任同一个 MySQL 数据库，应用级 RBAC 无法隔离已失陷的数据库管理员。

| 名称 | 键与使用范围 |
| --- | --- |
| `ia-角色-sql` | `url` 为 MySQL SQLAlchemy 连接串。角色分别用 `upgrade`、`init`、`api`、`worker`、`index`、`events`，按需加 `executor`、`sync`。形如 `mysql+pymysql://用户:编码后的口令@mysql.internal:3306/库名?charset=utf8mb4` |
| `ia-database-ca` | `ca.crt`。验证数据库证书链与主机名，服务端也应[强制加密连接](https://dev.mysql.com/doc/refman/8.4/en/using-encrypted-connections.html) |
| `ia-site` | `tls.crt`、`tls.key`。入口只转发到 `ia-api:443`，Pod 监听 8443 |
| `ia-redis`、`ia-redis-ca` | 分别为 `url` 和 `ca.crt`。API 与 Worker 使用 `rediss://用户:编码后的口令@redis.internal:6379/0`，启用[证书与主机名验证](https://redis.readthedocs.io/en/stable/examples/ssl_connection_examples.html) |
| `ia-broker` | `ca.crt`、`tls.crt`、`tls.key`。仅事件进程对接 [Kafka 客户端证书](https://aiokafka.readthedocs.io/en/stable/examples/ssl_consume_produce.html)。预建主题，只授予所需生产权限 |
| `ia-model`、`ia-model-ca` | 分别为 `key` 和 `ca.crt`。只有 Worker 能读取。服务路径为 `https://模型主机:端口/v1/chat/completions` |
| `ia-reader` | `targets.json`、`token`、`ca.crt`。清单格式见[测试集群](../../docs/changes.md)。地址用 `https://trial.internal:6443`，文件路径设为 `/private/reader/token` 和 `/private/reader/ca.crt`。无集群时使用空数组且关闭变更，并移除不需要的目标网络授权 |
| `ia-writer` | `targets.json`、`token`。仅 `enable_changes=true` 使用。与只读清单的目标、界限及资源身份一致，增加 `executor` 字段指向 `/private/writer/token`。不要把执行令牌或其路径放到只读清单 |
| `ia-bootstrap` | `password` 仅首次 `init` 使用。保存初始密码后及时轮换，初始化结束移除该 Secret |
| `ia-sync` | 仅标准模式。提供 `token`、`ca.crt`。配置额外的 `endpoints.fetch` 内网地址，创建 ConfigMap `ia-public-sources`，键 `allowlist` 为受审仓库清单 |

例如，凭据已在受保护文件中时，可执行以下命令。其余凭据也按上表从文件创建。

```bash
kubectl --context "$PLATFORM_CONTEXT" -n "$NS" create secret generic ia-worker-sql --from-file=url="$SECRETS/worker-url"
kubectl --context "$PLATFORM_CONTEXT" -n "$NS" create secret generic ia-model --from-file=key="$SECRETS/model-token"
```

默认 `tls_data=true`。关闭只允许在 `ia-trial-*` 专用命名空间，用于无敏感数据的封闭试验。应用容器 UID/GID 都是 10001。为 `objects_claim` 预建可供 API、索引和内部同步进程共享的读写 PVC。可选 `vectors_claim` 指向[已核验的本地模型目录](../../docs/knowledge.md#检索和授权)，工作负载以只读方式挂载。多节点需要支持对应访问模式的[持久存储](https://kubernetes.io/docs/concepts/storage/persistent-volumes/)，本地卷限制调度且无法覆盖节点丢失。

### 可选的运行数据观察

API 将 `ia-observations` 作为可选只读卷使用，仅投射 `pods.json` 和 `sample.json`。没有这个 Secret 也能启动。请按[项目模式的只读采样](../../docs/inspector.md#项目模式的只读采样)在独立的管理机上采集元数据。API 的 Kafka 出站仍被禁止，不要把观察进程的凭据或 kubeconfig 放进 Pod。

## 3. 分步安装

先检查 `kubectl config current-context` 和目标集群。以下命令仅对新库使用。迁移会创建表结构，初始化创建首个所有者和订单项目。`enable_samples=true` 会启用示例。出现错误时看具体 Job 日志，停止后续部署。

```bash
set -eo pipefail
RELEASE=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["release"])' "$PROFILE")
for phase in upgrade init; do
  python deploy/platform/render.py "$PROFILE" "$phase" > "data/platform/$phase.json"
  kubectl --context "$PLATFORM_CONTEXT" apply -f "data/platform/$phase.json"
  kubectl --context "$PLATFORM_CONTEXT" -n "$NS" wait --for=condition=complete --timeout=600s "job/ia-$phase-$RELEASE"
done
python deploy/platform/render.py "$PROFILE" services > data/platform/services.json
kubectl --context "$PLATFORM_CONTEXT" apply -f data/platform/services.json
kubectl --context "$PLATFORM_CONTEXT" -n "$NS" get deployment,pods,pdb,networkpolicy
kubectl --context "$PLATFORM_CONTEXT" -n "$NS" rollout status deploy/ia-worker --timeout=300s
```

执行环境需要为各角色预建本节提到的 Secret 和 PVC。第一次登录用 `owner` 及密钥管理系统中的密码，在「账号与项目」里改为个人密码。添加读者与审批人。用「项目资料」上传公开样例，问一次手册问题并点开引用。只在完成[集群身份及负向预检](../../docs/changes.md)后开启变更。撤销写入时还要停掉旧的 `ia-executor`、回收写权限，检查已有执行的回执。切换到离线配置时也要主动停掉旧的内部同步进程、关闭下载端并撤销出口。仅对新清单执行 `apply` 会保留其中已删除的旧对象。

## 4. 核验实际权限和运行状态

```bash
kubectl --context "$PLATFORM_CONTEXT" -n "$NS" get pods -o wide
kubectl --context "$PLATFORM_CONTEXT" -n "$NS" describe deploy ia-worker
kubectl --context "$PLATFORM_CONTEXT" -n "$NS" logs -l app.kubernetes.io/component=executor --prefix --tail=30
kubectl --context "$PLATFORM_CONTEXT" -n "$NS" exec deploy/ia-worker -- cat /etc/hosts
```

在自己的受控试验端点验证 TCP 能否连接，特别是拒绝路径。每个端点先从有权限的一方验证正常。权限预期如下。

| Pod | MySQL | Redis | Kafka | 模型 | 测试控制面 | 下载端 |
| --- | --- | --- | --- | --- | --- | --- |
| api | 允许 | 允许 | 拒绝 | 拒绝 | 只读 | 拒绝 |
| worker | 允许 | 允许 | 拒绝 | 允许 | 只读 | 拒绝 |
| index | 允许 | 拒绝 | 拒绝 | 拒绝 | 拒绝 | 拒绝 |
| events | 允许 | 拒绝 | 允许 | 拒绝 | 拒绝 | 拒绝 |
| executor | 允许 | 拒绝 | 拒绝 | 拒绝 | 准入范围内的写入 | 拒绝 |
| sync | 允许 | 拒绝 | 拒绝 | 拒绝 | 拒绝 | 仅内网地址 |

管理员在「账号与项目 → 项目管理 → 项目运行状态」查看指标。接口为 `GET /api/v2/projects/{pid}/diagnostics`。重点关注待核查变更、待核查用量、过期租约、暂停会话、最早待发事件、索引失败。对非零待核查变更立即通知值班负责人。最近 1 小时的延迟最多取 500 个输入，首段文字按输入入库到第一个文字事件计算，包含排队时间。结合[运行记录与消费计量](../../docs/private-runtime.md)按输入编号逐项核实。个别依赖的功能性故障可能不会影响进程探针，仍需定期做合成业务检查。

- [启动、就绪和存活检查](https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/)分别使用 `/startupz`、`/readyz`、`/livez`。就绪检查查询 SQL，存活检查不依赖模型和数据库。
- Worker 遇到 SIGTERM 后停止领取，继续给当前宿主续租、承接已定向的引导，最多等 65 秒，Pod 退出宽限期为 80 秒。超过宽限期按租约和回执处理，避免不确定输入被自动重放。需要跑长任务时同时调整两个参数。
- [滚动升级](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/)前备份数据库与原件。兼容的代码变更预载新镜像，修改 `release` 和 `image`，重新渲染并单独应用 `services`。同时检查旧会话的最后一个游标、未执行队列和变更核验。需要迁移时先停止旧写入，按[迁移步骤](../../docs/projects.md)执行 `upgrade`，已经初始化的库不再执行 `init`。旧镜像不兼容新结构时，按[隔离恢复流程](../../docs/recovery.md)处理。
- 将副本分布到不同故障域。调度偏好和 PDB 只能降低一部分中断风险，单台主机、单实例存储或单个推理进程仍可成为故障点。端到端上线前需验证多节点存储、目标数据规模、连续备份、告警送达、证书轮换和网络隔离。

[本次验证结果与未覆盖项](../../docs/acceptance.md)
