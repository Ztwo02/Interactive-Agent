# 从运维问答到受控变更

示例只允许测试命名空间中的无状态订单服务。Pi 可以查询和准备预览，只有已登录的申请人能建单并提交。独立执行器负责实际写入。默认安装没有写凭据、审批策略或执行器。

## 走一遍

1. 按[项目模式](projects.md)准备三个个人账号，给申请人「成员」角色，另两人分别获得本项目的「审批人」角色。只有审批角色的用户也能打开待办。先在管理员的「变更审批」里检查「服务范围」，把副本限制在 2 至 5。
2. 在「规则与试算」添加三条规则。滚动重启和扩容交给值班人，缩容添加第二级负责人。用申请人试算 2 → 3 和 3 → 2，再保存。没有规则时默认阻止提交。禁止规则优先，其余按最高优先级选择，同级冲突会阻断。多人同级任选一人，各级必须由不同人员批准。仅有明确所有人的独占测试沙箱允许本人确认重启。
3. 在订单项目问「根据手册和当前现场，order-test 现在可以扩容吗？」。点「来源」核对原文，展开「查看现场」核对业务 Pod、退出原因、就绪端点和采样时间。执行回答的 Worker 显示在「运行记录」中。诊断不会提交申请。
4. 问「准备把 order-test 扩容到 3 个副本的变更预览」。点回答中的「核对变更预览」。如果模型只读了现场，点「准备变更」，确认已带入用户明确给出的数值，点击「读取现场并预览」。不明确时必须人工选择。新预览有效 10 分钟。
5. 核对命名空间、资源 UID、当前与目标值、风险、审批顺序。需要复查才勾选「验证成功后，在原对话追加一次复查」。点击「创建草稿」后仍只有本人可见。确认提交后冻结参数和审批版本，等待期间可以继续聊天。审批有效期默认 30 分钟，可调整。
6. 用另一个浏览器配置文件登录审批人的个人账号。打开「变更审批 → 需要我处理」，核对差异和证据，填写理由并批准或拒绝。审批人看不到申请人的完整聊天。申请人改参数将产生新版本，之前的批准不沿用。最后一级批准后，已启动的执行器会自动领取。
7. 回到原对话点击申请，查看审批记录、执行编号、受理时间、最新核验结果。领取前可以撤回。领取后停止对话不会中止集群操作。拒绝、失败或需要恢复时重新发起申请。

## 连接专用测试集群

以下清单只适用于**独立演练集群**。确认当前上下文后显式指定 `--context`。应用第二份清单需要管理准入策略的权限，其中两份策略只匹配试验命名空间和执行账号。先在隔离环境评审这些规则。参考 [Kubernetes RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/) 和 [ValidatingAdmissionPolicy](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/)。

```sh
kubectl config get-contexts
export TARGET_CONTEXT=your-test-context
kubectl --context "$TARGET_CONTEXT" apply -f deploy/trial/order.yaml
kubectl --context "$TARGET_CONTEXT" -n ia-trial-order rollout status deploy/order-api
kubectl --context "$TARGET_CONTEXT" apply -f deploy/trial/executor.yaml
kubectl --context "$TARGET_CONTEXT" get validatingadmissionpolicies ia-trial-order-restart ia-trial-order-scale -o yaml
```

核对策略类型检查结果、绑定与拒绝动作。客户端只登记受信 HTTPS 地址、CA 文件和短期令牌的文件路径。下面的命令为本机分进程试验生成文件，请把 `IA_LAB` 设在仓库之外，保护好文件权限。由部署方分发和轮转，不把整个目录挂给聊天进程。

```sh
umask 077
export IA_LAB="$(mktemp -d)"
kubectl --context "$TARGET_CONTEXT" config view --minify --flatten --raw \
  -o 'jsonpath={.clusters[0].cluster.certificate-authority-data}' | python -c 'import base64,sys;sys.stdout.buffer.write(base64.b64decode(sys.stdin.buffer.read()))' > "$IA_LAB/ca.crt"
kubectl --context "$TARGET_CONTEXT" -n ia-trial-order create token ia-reader --duration=2h > "$IA_LAB/reader"
kubectl --context "$TARGET_CONTEXT" -n ia-trial-order create token ia-change --duration=2h > "$IA_LAB/writer"
export IA_API="$(kubectl --context "$TARGET_CONTEXT" config view --minify -o 'jsonpath={.clusters[0].cluster.server}')"
python - <<'PY'
import os, json
from pathlib import Path
d = Path(os.environ["IA_LAB"])
row = dict(project="orders", id="order-test", environment="test", cluster="trial",
           namespace="ia-trial-order", deployment="order-api", aliases=["订单服务"],
           api=os.environ["IA_API"], ca=str(d/"ca.crt"), reader=str(d/"reader"),
           minimum=2, maximum=5, writable=True)
(d/"reader.json").write_text(json.dumps([row]))
(d/"executor.json").write_text(json.dumps([{**row, "executor":str(d/"writer")}]))
PY
export IA_TARGETS_FILE="$IA_LAB/reader.json"
```

只读体验可跳过写身份与相关准入清单，将 `writable` 改为 `False`。重启 API 和 Worker 读取清单。多实例部署使用相同的项目数据库、工作区和资源编号。执行器需单独挂载执行清单和专用令牌。同一操作系统账号运行多个进程只适用于本机演练。隔离部署应使用独立容器和独立卷。

以下第一条命令只做服务探测和服务端 dry-run。检查镜像、额外注解、发布参数、1 或 6 个副本均被拒绝，合法变更预检通过，原基线不变。第二条命令会自动执行已批准的测试申请，仅在验收专用环境启动。

```sh
IA_EXECUTOR_TARGETS_FILE="$IA_LAB/executor.json" python -m backend.cluster_write --project orders --target order-test
IA_EXECUTOR_TARGETS_FILE="$IA_LAB/executor.json" python -m backend.executor
```

## 核对一次变更

| 环节 | 依据 | 失败时的处理 |
| --- | --- | --- |
| 申请 | 原始 Run、预览、版本、冻结内容、审批人和审批时间 | 策略变化、人员失效、过期或越权时重新申请 |
| 领取 | 项目、申请、资源行锁，申请和版本唯一的执行编号 | 两个执行器只有一个可领取。存在未决操作时阻断该资源 |
| 预检 | 重新读 UID、代次、模板、原副本、HPA、配额、健康与准入限制 | 控制器接管、超限、超期、无权、未知配额类型均停止。试验只计算 Pod 数量配额 |
| 提交 | SQL 先记唯一写意图，再发带 UID、最新资源版本和原值测试的 JSON Patch | 请求归属不明时仅观察，不会自动重发 |
| 滚动重启 | 只更新预留的模板注解，值为执行号。新 Pod 可用、旧 Pod 全退出、服务探测通过 | 通过执行号、资源 UID 和代次补证。其他变化需核查 |
| 扩缩容 | 对 scale 子资源写绝对目标值。模板保持一致，各项就绪数与端点相符，服务探测通过 | 仅看到目标副本数不足以归属到本次申请。无回执时保留待核查 |
| 复查 | 用户主动勾选且变更已验证。再次核对成员、会话与队列容量 | 每个已验证版本最多新增一条独立 Run，跳过时留审计。等待不调用模型 |

「已受理，核验中」表示控制面接收了请求。「已验证」还需要发布完成和服务可用。观察超时显示失败或待核查，原始依据保留。点击「只读核对现场」只安排一次观察。若仍无法证明归属，保持资源锁，结合集群审计与执行号人工对账，禁止直接清锁或重放写请求。参考 [Deployment 完成条件](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/#complete-deployment)、[Scale 前置条件](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_scale/) 和 [操作授权](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html)。

```sh
python -m pytest -q tests/test_changes.py
kubectl --context "$TARGET_CONTEXT" -n ia-trial-order get deployment,pods,endpointslices
```

`tests/test_cluster_live.py` 默认跳过。仅在专用空库、已完成预检、2 个就绪副本和回环测试控制面环境中使用。显式设置 `IA_TEST_DATABASE_URL`、两份清单和 `IA_TRIAL_CLUSTER_CONFIRM=ia-trial-order/order-api` 后运行。该测试进行真实重启、扩至 3、缩至 2，最后清理专用测试库。不要指向项目数据。
