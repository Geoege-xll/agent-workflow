# Agent Workflow 项目目录

当前源码候选版本为 0.3.28。构建版本以 [PLUGIN_VERSION](../product/PLUGIN_VERSION) 为准。

[代码架构与模块入口](ARCHITECTURE.md)用于定位实现、调用关系和回归测试。
[用户级持久存储](ARCHITECTURE.md#用户级持久存储)维护共享资源与工作流状态的路径、归属和恢复边界。

## 主题目录

- [中央运行时与任务池](ARCHITECTURE.md#持续接单与任务池)说明任务登记、执行名额和资源占用。[恢复指南](development.md#任务池持久恢复)说明如何核对原件和在办任务。
- [任务评估](plans/task-assessment.md)介绍任务分级。[独立验收](../platforms/shared/skills/xy-qa-review/SKILL.md)列出验证要求。
- [项目文档与计划管理](plans/plan-document-quality.md)记录需求如何归档、按章节读取及验收。
- [工作流交付与收口](plans/workflow-closure.md)记录 PM 派发、验证和接收结果的流程。
- [原型交付与开发说明](plans/workflow-document-lifecycle.md#开发说明的交接范围)记录 UI Agent 给功能实现者补充哪些交互行为。

## 使用入口

- [使用手册](usage.md)面向使用插件的项目。[开发手册](development.md)说明本仓库的构建、验收与发行方式。

## 历史查阅

旧版安装迁移、3.1.6 架构交接和当时的文件及测试清单可从 Git 提交 `bda8166` 的 `docs/plans/` 查阅。该提交只保存跟踪过的文档。旧计划中的归档文件名和摘要记录当时的验收依据，已清理的本机构建和日志无法从 Git 恢复。复验当前版本时，请使用[本地构建](development.md#本地构建)和[验证指南](development.md#验证与证据)。
