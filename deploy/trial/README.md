# 在本机运行项目版与三个数据服务

这个联调环境让浏览器和 Pi 使用宿主机的私有模型。Docker 运行独立的 MySQL 8.4、Redis 7.4 和 Kafka 3.9.1。一个 FastAPI 进程同时承担网页、API、Worker、索引和事件导出。默认不连接 Kubernetes，也没有执行变更的权限。

这是一套单机测试配置。端口只发布在回环地址，容器网络内使用明文，Kafka 只有一个 Broker。请使用无敏感信息的测试数据。团队部署请用[分离式 Kubernetes 模板](../platform/README.md)。

## 1. 生成专用配置

先在新目录完成[Python 安装](../../README.md#快速开始)和[私有模型与 Pi 准备](../../README.md#私有项目)。从仓库根目录运行。确认 Docker 使用本机上下文、Compose 支持 `up --wait`，没有同名 `ia-project-lab` 项目或数据卷，端口 `13416`、`16491`、`29194` 和 `18143` 空闲。

```bash
docker context show
docker compose version
docker compose ls --all
python -m deploy.trial.prepare
```

[生成器](prepare.py)只在空配置下创建两个权限为 `0600` 的文件。它不会启动容器、安装模型或修改现有配置。

| 本机文件 | 谁使用 | 内容 |
| --- | --- | --- |
| `.env` | Python 应用 | 项目模式、模型名、应用数据库连接、Redis、Kafka |
| `data/trial/compose.env` | Docker Compose | 随机生成的 MySQL 管理口令、应用口令及 Redis 口令 |

妥善保留这两个文件，重启请复用原配置。不要打印、提交或分享它们。`.env` 不包含数据库管理员口令或故障注入测试库的连接。模型默认使用 `http://127.0.0.1:11434/v1` 和 `ia-qwen3:8b`。请根据需要修改模型设置。进程环境变量优先于文件，先确认当前终端没有遗留的 `IA_*` 和 `TRIAL_*` 配置。

## 2. 启动并初始化

以下命令适用于新建的专用库。请勿指向日常使用的数据库。在同一个 Bash 或 Zsh 终端定义函数，后续命令沿用它。

```bash
project_compose() {
  docker compose -p ia-project-lab --env-file data/trial/compose.env -f deploy/trial/stack.yaml "$@"
}
project_compose config --quiet
project_compose up -d --wait --wait-timeout 180
project_compose ps
```

等到三个容器均为 `healthy`。确保已激活虚拟环境，且以下命令使用刚生成的项目配置。MySQL 初次使用需显式创建表结构。迁移输出的 `discrepancies` 应为空。

```bash
export IA_PI_BIN="$PWD/data/pi/node_modules/.bin/pi"
python -m backend.migrate upgrade
python -m backend.migrate check
python -m uvicorn backend.main:app --host 127.0.0.1 --port 18143 --no-proxy-headers --timeout-graceful-shutdown 10
```

打开[项目工作区](http://127.0.0.1:18143/)。首次创建个人账号，在「订单项目」上传 [order-service.md](../../examples/order-service.md)。发布后提问「只查值班手册的『副本调整』，测试订单服务允许几个副本？」。点击回答下的来源，核对手册与引用位置。

## 3. 核对消息

进入本人的会话，点击「运行记录 → 查看运行数据」。基础设施视图需要项目管理员权限。

| 数据源 | 看什么 | 如何判断 |
| --- | --- | --- |
| MySQL | 运行、会话和事件 | 同一轮输出的 Run ID 应与输入一致。事件序号在会话内递增 |
| Redis | 唤醒列表、写入回执 | 列表被 Worker 取走后可立即变空。结合 SQL 领取事件确认实际状态 |
| Kafka | `ia.trial.metadata.v2`、分区、Offset | 项目消息键匹配 Session ID。按 `event_id` 去重并比对 SQL 事件。刚启动时等待主题创建和事件导出 |
| 执行实例 | Worker ID | 这里运行的是宿主机进程。要看真实 Pod，请按[部署指南](../platform/README.md)接入集群 |

服务读写的数据库为 `ia_platform`。额外的 `ia_platform_test` 仅供自愿执行的隔离测试。不要在本联调环境运行故障注入，或让故障演练和本联调共用端口。

## 4. 停止与重启

先在应用终端按 `Ctrl+C`，再执行以下命令。关闭服务会保留 MySQL、Kafka 的数据卷，Redis 的唤醒提示可丢弃。

```bash
project_compose down
```

再次使用时重新激活虚拟环境，重新定义 `project_compose` 并执行 `project_compose up -d --wait --wait-timeout 180`。导出 `IA_PI_BIN` 后运行上面的 Uvicorn 命令。已有数据的版本升级请先看[迁移指南](../../docs/projects.md#迁移和分离部署)。

如果发现端口冲突，请先核对已运行的项目，避免覆盖已有数据卷。原有配置与当前数据库密码不一致时，应找回原有凭据。共享或发布问题报告时只附脱敏的状态和错误摘要。
