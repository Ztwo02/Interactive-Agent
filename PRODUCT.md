# Interactive Agent

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

独立前端目录，原生 HTML、CSS 和 JavaScript。由 FastAPI 同源提供接口与静态文件，免除前端构建依赖。

## Users

使用中文和Interactive Agent对话的人，以及需要核查消息去向的开发者。

## Product Purpose

在一轮执行中直接补充条件，或把独立任务放入可管理的等待队列。操作时保持对话连续，随时能核查输入、接收者和输出。

## Operating Context

桌面浏览器为主，同时支持窄屏。可使用离线演练或配置百炼。个人服务通过访问口令保护。

## Capabilities and Constraints

- 用户可选 now 与 next，默认 now。每条引导有独立 Run ID，与宿主共用执行器。
- 队列支持编辑、改序、撤回和转引导。上一轮交还执行权后，只有一个队首会启动。
- 运行记录默认收起，记住用户的选择。明示离线演练、用量未知和需要核查的状态。
- 本机 API 密钥只在后端环境中配置。
