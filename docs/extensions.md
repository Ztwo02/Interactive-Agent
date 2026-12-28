# 给 Pi 添加经过审核的只读能力

默认不加载额外能力。当前示范只开放内网维护窗口和重启排障说明，能查到窗口开放也仍需独立申请与审批。Pi 的通用终端、文件工具、自动发现的 Skills 和内置 MCP 继续关闭。

## 本机体验

先登记[只读测试目标](changes.md)。在独立终端运行 `python -m evaluation.window_mcp --state closed`。这会启动一个只响应回环请求的演练日历，状态由启动参数提供。没有真实排期服务权限。

将以下 JSON 存到仓库外的只读文件中。只在 Worker 环境设置 `IA_CAPABILITIES_FILE` 指向其绝对路径。单机内嵌模式重启应用，分离部署滚动更新 Worker。

```json
[
  {
    "project": "orders",
    "skills": ["triage-restarts"],
    "maintenance": {
      "endpoint": "http://127.0.0.1:18761/mcp",
      "targets": ["order-test"]
    }
  }
]
```

- 问「查 order-test 维护窗口，只答是否开放」。展开来源，核对状态和采样时间。服务只收到目标编号。协议采用 [MCP 2025-11-25 初始化](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)、[Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) 和 [Tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) 的受限子集。仅接受无会话、单工具、单请求对应单回复的服务，支持 JSON 或 SSE。
- 问「排查 order-test 频繁重启的原因」。应用只加载包内[已审定的排障步骤](../backend/skills/triage-restarts/SKILL.md)，并将该次输入可执行的工具限定在检索、读原文和读取现场。缺退出记录时原因未知。步骤文件采用 [Agent Skills](https://agentskills.io/specification) 的文本格式。审核版本和工具上限由应用代码固定，运行时不加载脚本、符号链接、外部指令和额外文件。
- 实际内网工具需部署可信的独立只读服务，使用 HTTPS，将 `maintenance.token_file` 和可选的 `maintenance.ca` 设为 Worker 内受保护的文件路径。不要把服务凭据写入清单。服务端必须独立限制访问范围。每次连接前、调用前和返回后都会复查任务归属、权限和目标。更换令牌文件的内容会在下次连接时生效。
- [本地契约](../backend/window_tool.py) 固定服务身份和版本、名称、描述、读写属性、输入和输出结构。客户端不信任远端的工具说明，工具清单或定义有变化时拒绝调用。只接受对应目标和两分钟以内的结构化窗口状态，忽略返回的任意文字。每次调用上限 8 秒、响应上限 32 KiB，另受项目工具次数和总预算限制。
- 维护者更新工具或说明时，先评审最小权限和输入输出，再更新代码里的契约或文件摘要，重跑越权、过期、变更与撤权用例。不要从运行中的服务自动更新受信清单。

```sh
IA_PI_TESTS=1 python -m pytest -q tests/test_capabilities.py
```

真实推理需有私有模型和只读的 `order-test` 登记。按需分别运行 `python -m evaluation.extension_trial mcp` 和 `python -m evaluation.extension_trial skill`。每条命令只提交一个用户问题，工具结果可能触发后续推理。评测在临时账号库中执行，维护日历是回环测试服务，排障查询使用已登记的真实测试集群。
