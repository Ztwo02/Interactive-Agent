# 参与贡献

先创建独立分支，把改动限制在一个可以验证的行为上。提交前请确认没有包含个人对话、供应商返回原文、密钥、浏览器存储、数据库或部署凭证。

## 开发环境

按 [快速开始](README.md#快速开始) 创建虚拟环境，并安装开发依赖。检查前端脚本请使用 Node.js 24 或兼容版本。

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
node --test tests/composer.test.mjs
for file in frontend/*.js backend/*.mjs; do node --input-type=module --check < "$file"; done
```

- API 修改要覆盖参数错误、跨会话访问和请求重试。涉及队列或 Worker 时，加上并发交接和失联用例。
- UI 修改要附桌面和窄屏截图，检查键盘焦点、中文输入法、SSE 断线、版本冲突及用户草稿。
- 测试真实 CLI 协议时，用 `IA_PI_TESTS=1 python -m pytest -q`。测试会在回环地址启动模拟服务并注入测试凭据。
- MySQL 兼容测试只允许使用**一次性空测试库**。把 `IA_TEST_DATABASE_URL` 指向库名以 `_test` 结尾的空 MySQL 数据库，再执行 `python -m pytest tests/test_dispatch.py -q`。这些测试会建表和删除测试表。测试进程会忽略应用的 `.env`。请在启动 pytest 的终端显式导出测试开关，避免把测试地址写进部署配置。
- 私有项目相关修改需在不带真实密钥的环境中复验对应的[功能组](docs/acceptance.md)。中间件故障、集群写入及[容量测试](docs/capacity.md)只用于独立试验环境，默认测试不会发起这些操作。

## 提交要求

说明待解决的问题、关键判断和验证命令。协议变更请同步维护 [API 文档](docs/architecture.md)。贡献者应有权提交所包含的全部代码和素材，并同意以本项目的 Apache-2.0 许可贡献。

## GitHub Actions

仓库提供[测试工作流模板](.github/test-workflow.yml.example)。模板默认不执行。维护者可在具有工作流写权限的仓库中启用它，将下列修改纳入一次单独的提交。

```bash
mkdir -p .github/workflows
git mv .github/test-workflow.yml.example .github/workflows/test.yml
```

启用后，推送和 Pull Request 会触发 Python 3.12 与 3.13 测试、前端测试和脚本语法检查、两种 Compose 配置检查，以及项目模式 Kubernetes 清单渲染。模板不需要模型密钥，也不执行付费请求。
