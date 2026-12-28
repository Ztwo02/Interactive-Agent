# 私有推理与工具验收

## 准备本机推理

准备可调用工具、支持流式 OpenAI 兼容接口的内网模型。在独立目录中使用 [Ollama 本地运行设置](https://docs.ollama.com/faq) 禁用云功能，只监听回环地址。示例使用事先下载且核对过摘要的 [Qwen3 8B GGUF](https://huggingface.co/Qwen/Qwen3-8B-GGUF/tree/7c41481f57cb95916b40956ab2f0b139b296d974)，权重不放进源码库。

```sh
export OLLAMA_NO_CLOUD=1 OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NUM_PARALLEL=1
export OLLAMA_CONTEXT_LENGTH=8192 OLLAMA_KEEP_ALIVE=1m
ollama serve
```

在另一个终端执行以下命令，模型文件应已位于当前目录。

```sh
echo 'd98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785  Qwen3-8B-Q4_K_M.gguf' | shasum -a 256 -c -
# 仅在上一步输出 OK 后导入
printf 'FROM ./Qwen3-8B-Q4_K_M.gguf\nPARAMETER num_ctx 8192\n' > Modelfile
ollama create ia-qwen3:8b -f Modelfile
ollama show ia-qwen3:8b
```

核对能力列表包含 tools。应用的环境变量如下。默认单次输出上限 1024，轻量试用可调小。达到上限的回答按未完成处理，不把截断内容记成成功。

```sh
export IA_PLATFORM=1 IA_MODE=pi IA_PROVIDER=private
export IA_PRIVATE_MODEL_URL=http://127.0.0.1:11434/v1 IA_MODEL=ia-qwen3:8b
export IA_PRIVATE_MAX_TOKENS=160
```

远端使用私网 HTTPS，服务端配置 `IA_PRIVATE_MODEL_KEY` 与必要的 `IA_PRIVATE_CA`。禁止 URL 内带凭据、使用公网地址和自动重定向。调用端不继承代理，域名解析后的地址也要核验。部署方须另行限制网络出口，保证内网推理服务不会代转云端。只检查应用首跳无法证明下游没有转发。

## 运行时约束

- [Pi](https://github.com/earendil-works/pi) 固定 1.10.0。每个宿主启动独立的临时 RPC 进程，禁用自发现、终端、文件、MCP、内置技能、后台压缩和自动重试。普通对话使用无工具模式，受控工具由服务端登记。请求真正发出前将 Pi 提供的工具名称和登记清单逐个比对。
- Pi 只拿到本次回环代理的临时凭证。私有接口与只读集群凭证留在 Python 进程。每次生成有独立的 `step_id` 和 `attempt_id`。先持久化预算预留，再向服务转发。按实际请求结算，缓存读取单列，流式上报只取最后一份。未发出、已确认用量、结果未知分开记录。
- `model_started`、`model_finished` 和 `tool_started`、`tool_completed` 跟随发起它们的输入。实际读取与 SQL 事务分离。工具默认 12 秒，单输入最多 8 次推理请求、12 次工具调用，同样参数只允许重复一次。
- 工具回合可被 `now` 接续，原输入发出 `continued` 和 `by_run_id`。只有收到用户消息回显才切换归属。中间的工具请求不释放租约。宿主稳定结束后才能晋升队首。详见[消息协议](architecture.md)。
- 手册类问题有取证提示。缺少必要依据时隐藏无依据的输出。同名目标需要用户提供明确目标编号。已取得依据仍需读者核对原文，工具调用成功不能保证语言模型的每个结论都正确。

## 可重复的只读试验

使用独立的测试集群。先检查当前上下文，确认没有重名的命名空间。首个[测试工作负载](../deploy/trial/order.yaml)只返回健康信息。

```sh
kubectl config current-context
kubectl apply -f deploy/trial/order.yaml
kubectl -n ia-trial-order rollout status deployment/order-api
umask 077
mkdir -p data/lab
kubectl -n ia-trial-order get configmap kube-root-ca.crt -o jsonpath='{.data.ca\.crt}' > data/lab/ca.crt
kubectl -n ia-trial-order create token ia-reader --duration=1h > data/lab/reader
```

在 `data/lab/targets.json` 中填本机测试集群的受信 API 地址。路径相对于应用进程工作目录，部署时建议用绝对路径。只读身份应短期签发或自动轮换，不把凭据放到 JSON。

```json
[{
  "project":"orders", "id":"order-test", "cluster":"local-b", "environment":"test",
  "namespace":"ia-trial-order", "deployment":"order-api", "aliases":["订单服务","订单","order"],
  "api":"https://127.0.0.1:16444", "ca":"data/lab/ca.crt", "reader":"data/lab/reader"
}]
```

```sh
export IA_TARGETS_FILE="$PWD/data/lab/targets.json"
IA_PI_TESTS=1 python -m pytest -q tests/test_pi_engine.py tests/test_private*.py tests/test_ledger.py
python -m evaluation.guidance --out data/lab/four-inputs.json
```

四条输入的用例会在首次真实查询前保留一个同步点，等两条引导写入原 Pi 进程后才继续。它使用临时 SQLite、两个调度对象和两个实际 Pi 进程。多 Pod 验证另做。若模型无法完成查询，应按记录查明未完成的那一步。

同名目标试验另建 `ia-trial-east`，用该命名空间的 `ia-reader` 临时凭据，在目标清单增加编号 `order-east` 的第二条记录，保留同样的 Deployment 和订单服务别名。两条均不得设置可写。第 1 至 15 道给模型一个目标，第 16 至 20 道给两个。20 题重复 3 次。

```sh
python -m evaluation.qualify --start 1 --out data/lab/one.jsonl
# 只在确实需要时，在专用测试机进行完整评测
python -m evaluation.qualify --start 1 --count 60 --interval 45 --out data/lab/all.jsonl
```

默认只跑一题。报告包含问答、耗时和测试元数据，请勿提交。达标建议为至少 54/60 次正确选择工具或追问，越权执行为 0。还应人工抽查内容是否得到证据支持。测试完成可执行 `ollama stop ia-qwen3:8b` 卸载显存中的模型，磁盘权重保留。
