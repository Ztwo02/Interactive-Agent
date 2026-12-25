# Interactive Agent

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

独立前端目录，原生 HTML、CSS 和 JavaScript。由 FastAPI 同源提供接口与静态文件，免除前端构建依赖。

## Users

使用中文 AI 助手处理日常工作的人，以及需要核查运行结果的开发者。

## Product Purpose

用户可以从可编辑的示例或自己的问题开始对话，追问、整理结果并找回历史。每次回答都有可核查的执行实例、事件和用量。

## Operating Context

桌面浏览器为主，同时支持窄屏。本机直接进入单人工作区，可使用离线演练，或通过 Pi 接入百炼和 DeepSeek。远程访问由受信任的代理负责认证。

## Capabilities and Constraints

- 对话和阅读是主操作，执行中的其他发送方式收在次级菜单里。每条补充都有独立 Run ID，与宿主共用执行器。
- 运行数据页按当前会话查询任务和事件，区分真实的执行记录、Pod 采样、Redis 写入回执和 Kafka 读取窗口。
- 队列支持编辑、改序、撤回和转引导。上一轮交还执行权后，只有一个队首会启动。
- 运行记录默认收起，记住用户的选择。明示离线演练、用量未知和需要核查的状态。
- 本机 API 密钥只在后端环境中配置。
