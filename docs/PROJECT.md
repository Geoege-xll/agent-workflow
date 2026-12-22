# Agent Workflow 项目目录

源码与构建版本以 [PLUGIN_VERSION](../product/PLUGIN_VERSION) 为准。查看本机安装入口、实际使用的运行时及配套组件版本，请从 Agent 管理打开版本页。

[代码架构与模块入口](ARCHITECTURE.md)用于定位实现、调用关系和回归测试。
[用户级持久存储](ARCHITECTURE.md#用户级持久存储)说明各宿主的插件数据目录、任务归属和恢复边界。

## 主题目录

- [专业角色与实例复用](usage.md#专业角色与实例复用)介绍 C+ 双模式专业角色、Skill、模型偏好与并行边界。[开发入口](development.md#c-源码开发入口)列出源码回归范围。
- [七角色按需加载](plans/role-skill-routing.md)保留 Web、Apple、移动 UI 和外部技能的选用规则。
- [任务评估](plans/task-assessment.md)介绍任务分级。[独立验收](../platforms/shared/skills/xy-qa-review/SKILL.md)列出验证要求。
- [项目文档与计划管理](plans/plan-document-quality.md)记录需求如何归档、按章节读取及验收。
- [原生 Agent 配置](plans/native-model-preferences.md)说明模型、推理强度及插件管理入口。
- [工作流交付与收口](plans/workflow-closure.md)记录 0.4.2 原生能力与架构必要性审计。架构精简已正式立项，前两轮完成必需 Skill 重读和 QA 补证检查，第三轮在原流程内精简激活正文、普通参考读取和派发通信，P2 沿用原生完成事件并核对断线停止工作区。安装前稳定性复核追踪双宿主时延与 Claude 重读任务输出造成的 Token 波动，补回计划恢复入口及在途升级回归覆盖。仅验证 0.4.2 最新修改，正式安装继续暂停。历史记录涵盖安装前综合验收中的七角色派发、Codex 同一 PM 在途追加后的双 Writer 交付、独立复审和保护释放、在途切换和文档同步，以及已进入候选隔离验收且功能冻结的 0.4.2 C+ 的立项确认、动态追加、共享保护、独立 QA 和文档同步。REQ-458 至 REQ-461 增加专业角色与 Skill、模型偏好、同一 Writer 返工复用及双端回执核验。REQ-462 至 REQ-467 补充宿主能力检查、双模式派发、实际模型与推理核验、Skill 读取证据、Native 运行反馈及独立 QA。REQ-468 至 REQ-473 记录历史兼容性核查、按需技能分组与实际验收边界。后续源码核查补齐多仓库整体验收、只读方案咨询和受保护上游例外。补验涵盖任务级人工决定、原型视觉验收、跨会话只读复验及上游边界继承。[会话操作](usage.md#pm-持续接单与调度)与[迁移边界](ARCHITECTURE.md#c-会话调度)供开发和恢复时查阅。
- [原型交付与开发说明](plans/workflow-document-lifecycle.md#开发说明的交接范围)记录 UI Agent 给功能实现者补充哪些交互行为。

## 使用入口

- [0.4.2 版本说明](releases/0.4.2.md)汇总当前能力、第三方依赖及验收边界。

- [使用手册](usage.md)面向使用插件的项目。[开发手册](development.md)说明本仓库的构建、验收与发行方式。

## 历史查阅

旧版安装迁移、3.1.6 架构交接和当时的文件及测试清单可从 Git 提交 `bda8166` 的 `docs/plans/` 查阅。该提交只保存跟踪过的文档。旧计划中的归档文件名和摘要记录当时的验收依据，已清理的本机构建和日志无法从 Git 恢复。复验当前版本时，请使用[本地构建](development.md#本地构建)和[验证指南](development.md#验证与证据)。
