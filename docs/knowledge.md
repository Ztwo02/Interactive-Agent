# 项目资料

在[个人工作区](projects.md)左侧打开「项目资料」。成员可查看授权的资料、查原文和管理本人的回答偏好。管理员还可上传、更新、同步和撤销来源。部署管理员看不到其他成员的私人对话。

## 跟着做一次

1. 选「订单项目」，打开「上传文件」。第一次练习可上传[仓库附带的值班手册](../examples/order-service.md)，也可将下方两行保存为 UTF-8 的 `值班手册.md`。默认先仅自己可读。文件限 30 MB，PDF 最多 500 页。
2. 点击「上传并解析」。看到「已发布」后，点「阅读」，核对标题、行号和内容。
3. 返回对话，输入「按值班手册，测试订单服务可以有几个副本？」。打开答案下的「来源」核对原文。用「运行记录」区分生成与向量化，建库的用量归入项目。
4. 到「管理来源」上传同格式的新版。旧引用仍打开原本的段落，并提示已有新版。新版解析失败时可继续使用仍获授权的上一版。
5. 保留旧对话，取消本人的阅读权限。旧回答会隐藏，历史事件保留序号。来源彻底停用后需要重新导入。已展示、复制或发送出去的内容无法追溯收回。

```md
# 副本调整
订单服务在测试环境的副本允许范围为 2 至 5。先检查就绪状态、配额和自动扩缩容配置，再提交审批。
```

在启用示例的项目里，内置资料只在没有可读的索引片段时参与检索。上传首个文件后，请用该文件里的题目核对搜索结果。这样可以避免将项目资料和示例内容混在同一条回答里。

上传原件写入 `IA_DATA_DIR/objects` 下的项目目录，解析结果进入业务库。多进程部署需要受控的共享目录，原件与数据库一同备份。运行 `python -m backend.ingest` 处理排队文件，单机内嵌模式自带。上传内容在无应用环境变量的独立进程解析，限制时间、大小和部件数量。生产部署还需给解析工作负载配置网络出口限制及操作系统隔离。解析进程的 Python 钩子不能替代完整沙箱。参考 [OWASP 文件接收指南](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html)。

支持文字 PDF、DOCX 和 Markdown。PDF 记录页码，DOCX 保留标题、段号和表格列名，Markdown 保留标题和行范围。扫描页需要内网文字识别，旧版 Word 要先转换。解析失败不会发布空索引。

## 从公开仓库更新

每个来源对应一个阅读范围。管理员登记 `组织/仓库`、分支、目录。默认只接受 `Ztwo02/Interactive-Agent@main:docs`。运维人员可在服务端用 `IA_GIT_SOURCES` 设置逗号分隔的清单。只使用匿名 GitHub REST API，拒绝私有来源、未获准路径、不完整的[目录树](https://docs.github.com/en/rest/git/trees)和脚本、符号链接、子模块。仅解析允许的文档，读取固定提交对应的[文件对象](https://docs.github.com/en/rest/git/blobs)。单次限制 80 份文档及 30 MB。

- 标准网络将下载、任务领取和文档解析拆为三个权限不同的进程，见下节。点「同步公开目录」才发起任务。网络暂断单独标记。确认不再公开后停用来源，已确认删除的路径立即失效。
- 默认隔离部署只接受审核过的 ZIP。先在联网的准备区运行 `python -m evaluation.snapshot --out public-docs.zip`。后续增加 `--previous 上次的完整提交号`。通过可信渠道核对包摘要和公开来源，将包送入内网，再在「管理来源」导入。包内 `manifest.json` 含来源、提交、前序提交及文件摘要。完整性检查不能证明离线包的来源身份，审核由管理员负责。离线状态无法实时确认公网变更，快照在 30 天后失效，重传旧包不会延期。

## 标准网络下的公开同步

用隔离的部署单元分配权限。API、内部任务进程和下载端的 `IA_NETWORK` 设为 `standard`，给各端配置相同的 `IA_GIT_SOURCES`。在凭据管理系统生成至少 32 字节随机值，以 32 至 128 个字母、数字、下划线或短横线组成的文本文件只读挂载给下载端和内部任务进程。两端各自设置 `IA_SYNC_TOKEN_FILE`。禁止将凭据放入公开仓库。

| 进程 | 配置及允许访问的资源 |
| --- | --- |
| `python -m backend.sync_service` | 默认监听 `127.0.0.1:8144`。跨主机时指定内网监听 IP `IA_SYNC_BIND`、`IA_SYNC_CERT` 和 `IA_SYNC_KEY`。只允许内部任务进程访问。只放行企业 DNS 和 `api.github.com` HTTPS，禁用集群账号自动挂载。不得挂载原件、业务库凭据、模型或集群令牌 |
| `python -m backend.ingest --public-sync` | 业务库、原件目录、内网 `IA_SYNC_URL` 和可选 `IA_SYNC_CA`。例如 `https://git-fetch.corp:8144`。仅回环允许 HTTP。无公网出口 |
| `python -m backend.ingest` | 业务库、原件目录和可选向量模型。无需下载端凭据和公网出口 |

下载端只接受已登记的仓库、分支、目录和原公开提交号，拒绝其他字段和跳转。下载端无法读取项目问题、成员和文件。内部任务进程收到快照后校验来源、前序版本和文件摘要，再交给离线导入进程。网络出口需由部署环境的域名过滤器或具备相应能力的网络插件强制限制。仅用 IP 清单无法限定 GitHub 的域名。

离线模式不要启动前两个进程，不挂载同步凭据，保留第三个。命令行 `evaluation.snapshot` 只能在联网准备区运行。

## 检索和授权

默认查询使用本地关键词，页面查原文也只做关键词匹配。可选的[中文小模型](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)仅在 CPU 上单线程运行，由本地 ONNX Runtime 加载。只在联网准备机下载，在隔离环境部署时复制已核对的目录。

```sh
python -m pip install -r requirements-search.txt
export ORT_DISABLE_TELEMETRY=1
export IA_VECTOR_DIR="$PWD/data/bge-zh"
mkdir -p "$IA_VECTOR_DIR"
root=https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/75c43b069aac4d136ba6bc1122f995fedcfd2781
curl -fsSL --proto '=https' "$root/onnx/model_quantized.onnx" -o "$IA_VECTOR_DIR/model.onnx"
curl -fsSL --proto '=https' "$root/tokenizer.json" -o "$IA_VECTOR_DIR/tokenizer.json"
```

在加载 ONNX Runtime 之前，设置 `ORT_DISABLE_TELEMETRY=1`。容器、集群清单和运行时代码都设置了这个值，同时调用 Python 禁用接口。内网仍需在网络层限制出口。参见 [ONNX Runtime 隐私说明](https://github.com/microsoft/onnxruntime/blob/main/docs/Privacy.md)。

在导入进程和 Worker 同时设置变量，版本摘要由 [vectors.py](../backend/vectors.py)检查。向量为 512 维。现有向量维度或版本不匹配时降级到关键词。当前实现先按权限在 SQL 过滤，最多读取 12000 个片段，再在进程内比较。两路各选 20 个候选，按名次融合，前 12 个按关键词覆盖、语义相似度及短语匹配重排，最多返回 5 段。重排使用规则，未启用独立神经重排模型。超出容量时明确拒绝查询。未对大规模向量库作性能承诺。

回答的原文入口来自工具实际返回的编号。工具调用、材料访问、下一次推理、历史重放和出队均重新核验。共享上下文的补充输入共同继承依赖关系。服务端不允许模型或文档直接批准与执行变更。内容冲突与提示注入检测采用有限规则，仍需核对原文。参见 [OWASP 检索授权指南](https://cheatsheetseries.owasp.org/cheatsheets/RAG_Security_Cheat_Sheet.html)。

长期偏好只提供语言、格式和详略三个可选项，按人和项目保存，最长 365 天。会话上下文从有权限的近期轮次按需组装。不会把模型推断出的副本数、凭据或历史审批自动记为长期偏好。

## 验证

```sh
python -m pytest -q tests/test_ingest.py tests/test_knowledge.py
python -m evaluation.retrieval --dense --out data/retrieval.jsonl
python -m evaluation.retrieval --dense --reserved --out data/retrieval-held-out.jsonl
```

评测使用固定 40 道题和合成语料，另保留复测题。统计前五命中及第一条原文是否包含人工标注事实，权限与撤销另有真实 API 测试。生成式回答质量需要单独人工复核。
