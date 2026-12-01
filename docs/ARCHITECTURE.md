# Agent Workflow 代码架构

## 系统概览

Codex、Claude 和 Antigravity 共享工作流规则和 Python 工具。各平台的插件入口负责接入宿主，PM 根据规则组织任务和文档，独立配置组件负责本机模型与角色设置。按业务主题查需求可回到[项目目录](PROJECT.md#主题目录)。

## 模块与目录

### 平台插件与构建

[插件构建器](../packaging/build_plugin.py)选择宿主资源、共享规则与工具，生成对应的插件包。[插件入口](../plugins/source_pack.py)负责在指定项目目录调用许可的工具。验证实际成品可从[解包测试](../tests/packaging/test_plugin_delivery.py)进入。

### PM 与任务交接

[工作流定义](../product/WORKFLOW.md)说明谁负责需求确认、实现与验收。[任务图命令](../lib/task_graph_cli.py)导出单任务所需的上下文，独立 QA 通过[验收交接命令](../lib/delivery/qa_handoff_cli.py)校验正式回执。

PM 统一向用户提方案。[业务确认规则](../product/WORKFLOW.md#business-confirmation-policy)定义何时要问，团队在这里维护产品行为。[方案确认模块](../lib/solution_confirmation.py)绑定请求和具体决定，并校验受影响任务的批准；批准记录、就绪查询和派发继续使用原任务图。

### 持续接单与任务池

[任务池入口](../lib/task_pool_cli.py)按当前项目与 PM 身份恢复登记。[索引](../lib/task_pool.py)定位任务原件，查询时再读当前摘要、任务状态和执行者。[准入命令](../lib/dispatch_admission_cli.py)依据实际容量、占用和批准裁决领取。[任务修订与撤回](../lib/task_intent.py)在原记录上处理新的要求、执行者确认和停止结果。对照用户指令可查看[持续接单示例](usage.md#pm-持续接单与调度)。

排查“任务为什么没有开始”时，先看[任务图回归](../tests/workflow/task_graph/test_task_graph.py)中的依赖与批准，再看[派发准入回归](../tests/workflow/dispatch/test_dispatch_admission.py)中的容量与占用。任务已完成但结果未交付时，查[结算回归](../tests/workflow/settlement/test_task_settlement.py)；需要复现从批准到验收的完整流程时，查[跨阶段收口回归](../tests/workflow/integration/test_workflow_closure.py)。运行命令见[开发手册](development.md#验证与证据)。

### 项目文档

[文档读取器](../lib/documents/context_read.py)按目标截取内容。[文档校验器](../lib/validate_project_docs.py)检查选定来源或查询引用关系。格式与验收范围由[文档管理主题](plans/plan-document-quality.md#需求与验收)维护。

### 原型反馈

反馈解析、评审准备与意见验证由 [lib/prototype/feedback.py](../lib/prototype/feedback.py) 实现。直接执行和插件 helper 均可使用[反馈命令](../lib/prototype/feedback_cli.py)。已有调用可继续使用 [Python 旧模块](../lib/documents/prototype_feedback.py)和[旧命令路径](../lib/documents/prototype_feedback_cli.py)。评审包的装配和历史来源核验见[评审模块](../lib/documents/prototype_review.py)。

### 本机模型配置

[配置命令](../native_config/cli.py)是独立组件入口。[偏好模块](../native_config/preferences.py)处理调用偏好；操作流程见[原生 Agent 配置](agent-configuration.md)。

## 用户级持久存储

`~/.xy-workflow/` 是运行用户的插件状态根。Codex、Claude Code 和 Antigravity App 使用相同根。路径计算无写副作用，条目由各自所有者首次需要写入时创建。显式隔离根用于测试或受支持的指定数据目录，调用者须继续核对物理路径、属主、权限、版本和来源。代码入口见 [用户级路径计算](../lib/platform_fs.py)。

| 根内位置 | 保存内容与权威 | 读写入口与隔离边界 |
| --- | --- | --- |
| `task-pools/` | 恢复登记、任务权威原件或经验证的恢复信息、活动占用和必要回执。 | [PM 任务池](../lib/task_pool_cli.py)负责登记、恢复和结算。按物理项目和带宿主的 PM 会话身份隔离；读取原件时复核身份、摘要、批准、锁和当前状态。 |
| `templates/prototype/` | 正式包的配对 `page.html` 与基础 `prototype.css`。 | [受管资源入口](../plugins/source_pack.py)从实际包核验并发布。共用设计入口按版本、成对字节摘要及当前来源定位，已有项目 CSS 优先。 |
| `prototype-reviews/` | 用户级不可变原型评审包及支持已发链接和回执的资料。 | [评审保存与核验](../lib/documents/prototype_review.py)按物理项目、请求、评审身份及来源字节定位。旧绝对链接和短引用仍依原项目与原包验证。 |
| `components/native-agent-config/` | 插件维护入口负责的组件库存、已核验制品与 registry。 | [组件库存](../plugins/maintenance/component_store.py)使用已钉发行版本、摘要和实际载荷核验。安装准备按原确认规则和原子发布合同执行。 |
| `state/native-agent-config/` | 插件自己启动的组件服务状态。 | [维护启动器](../plugins/maintenance/launcher.py)按宿主、组件版本和物理插件来源摘要分槽，以 `--data-dir` 对接独立组件。实际连接、锁、凭据依当前实例正常生成和验证。 |
| `templates/docs/` | 已有 PROJECT、PLAN、ARCHITECTURE、STANDARDS 通用 Markdown 起点。 | 同一受管资源入口按版本与实际字节验证。PM 在授权写入时选择所需模板，项目自行保存文档、填入事实并校验相对链接。 |
| `standards/docs/` | 从同一发行来源提供的通用文档撰写、索引、链接及验收更新规则。 | [文档资源入口](../platforms/shared/skills/xy-workflow/references/plan-lifecycle.md#定位通用文档资源)按实际需要独立准备规则组和模板组。规则分页从已核验的共享版本读正文，以对应物理包的逻辑路径解析相对链接。明确全文及新实例读取义务继续执行。 |
| `skills/` | 核验来源、版本、字节、许可证与通知后的可共享只读参考资源。 | 由固定 Skill 查询入口验证、分页和消费。原生发现、调用名、完整 Skill 正文、角色预载、Adapter 与脚本保持物理插件来源。共享目录不参与技能自动发现、执行或用户覆盖。 |

3.1.3 的任务池迁移以已知系统临时路径和可验证原件为依据。原件缺失、身份不符、内容冲突或中断待核时，保留不确定占用并报告可定位的原因。恢复和重试沿现行 CAS、目录锁及原生回执。普通临时工作资料继续按请求管理和回收；需要原件或链接时先核对其保留条件。

同一物理原件用不同路径拼写访问时，只有源节点能核对为同一个文件才复用登记。旧临时目录清除后使用登记原定位继续恢复。退役回执引用的必要原生证据与证据摘要一并保全。新索引启用后发现旧版同会话新增或改写的索引时，报告冲突并保留名额，待核实两边记录再继续准入。

历史用户级原型包和组件原件在原路径保留。读取只定位请求涉及的已知路径并执行原验证。迁移遇到冲突时保留证据和现行权威，成功发布前后分别核查可恢复性。旧服务的连接记录、锁和凭据归其原实例，新的来源槽通过实际握手取得新的运行证据。

具体产品 HTML、项目级样式、规范、需求及可协作的验收证据归项目。旧项目继续使用自己已验证的页面及依赖。交付与评审外壳取对应物理包或不可变评审包中经过版本与摘要核对的资源。宿主管理的插件安装登记、Hook 信任、原生 Agent 定义、授权和会话历史归宿主。

共享资料仅在实际消费者需要时发布。同版本且同内容可复用，版本或摘要不同的发布结果可并存。原生入口及离线发行所需的原件继续随包交付。同一实例只复用同物理来源、同版本且仍完整可用的适用正文；截断、压缩或范围变化时补齐所需范围，显式全文及重读义务继续有效。

真实模型与推理字段仍由独立组件按宿主支持的格式写入实际原生定义。派发偏好使用各宿主有效配置根下唯一的 `native-agent-config/dispatch-preferences.json`。配置写方和插件只读投影按[共享偏好合同](../native_config/preference_contract.py)核对同一位置，不建立第二份偏好。组件自身独立发行的默认目录由其发行合同维护。

Windows 插件发行当前暂停。未来用户目录下相同命名对应 `%USERPROFILE%\.xy-workflow`；点号前缀与 Windows 的隐藏文件属性分别处理。

定位相关操作可查 [PM 持续接单与恢复](../platforms/shared/skills/xy-workflow/references/dispatch.md#continuous-intake-dispatch)、[原型及静态交付](../platforms/shared/skills/xy-ui-design/references/prototype-canvas.md)、[原型反馈与历史回执](../platforms/shared/skills/xy-ui-design/references/prototype-feedback.md)、[本机配置](agent-configuration.md)和[候选验证](development.md#验证与证据)。验收记录应绑定实际项目、宿主、插件物理来源及版本、所用隔离根和原始结果。

## 关键调用链

### 方案确定后哪些任务可以开始

1. PM 在已有主题记录用户要决定的行为，为依赖该行为的原型或开发任务指定同一项决定。[方案确认指引](../platforms/shared/skills/xy-workflow/references/requirements-confirmation.md)
2. 用户明确选择后，PM 通过[任务记录更新](../lib/task_graph_records.py)提交当前请求、任务、决定及其内容。[方案确认模块](../lib/solution_confirmation.py)校验是否匹配。
3. PM 用[调度命令](../lib/task_graph_cli.py)查询就绪任务。正式交接与登记开发交付共用 [Writer 前置检查](../lib/writer_prerequisites.py)，核对当前批准、原型和基础阶段验收。多份任务记录共用一个决定时，[跨记录准入](../lib/dispatch_admission_cli.py)登记参与记录，[成员关系检查](../lib/shared_solution_records.py)向原记录查询当前正文和批准。

### 验收后怎样回写项目文档

[请求验收](../lib/foundation_qa.py)把独立 QA 的回执绑定到当时的开发产物、方案和实际采用的依据。PM 需要在受审文档上补记验收事实时，[文档投影校验](../lib/qa_projection.py)核对原稿、当前字节和可以修改的部分。[隔离交付检查](../lib/delivery/worktree_cli.py)使用同一请求的验收依据核对最终提交。核查返工后旧回执是否仍有效，可从[阶段与请求验收回归](../tests/workflow/qa/test_foundation_qa.py)进入。核查本次要审什么、适用哪些规则、回执怎样交接，分别查看[评审目标](../tests/workflow/qa/test_review_target.py)、[规则路由](../tests/workflow/qa/test_qa_rule_routing.py)和 [QA 交接](../tests/workflow/qa/test_qa_handoff.py)的回归用例。

### 从插件读取一个项目文档章节

1. PM 指定项目物理目录、项目内文档和目标章节。平台通过[插件入口](../plugins/source_pack.py)的 `helper --project` 派发请求。
2. [文档读取器](../lib/documents/context_read.py)定位标题和范围，输出可继续读取的位置。读者按问题选择子节。
3. 修改该主题后，PM 用[文档校验器](../lib/validate_project_docs.py)检查来源中的文件与章节链接。读取边界的回归用例位于[文档读取测试](../tests/documents/test_context_read.py)。
