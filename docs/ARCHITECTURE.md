# Agent Workflow 代码架构

## 系统概览

Codex、Claude 和 Antigravity 共享工作流规则和 Python 工具。各平台的插件入口负责接入宿主，PM 根据规则组织任务和文档，独立配置组件负责本机模型与角色设置。按业务主题查需求可回到[项目目录](PROJECT.md#主题目录)。

## 模块与目录

### 运行时入口与实现

插件的 [helper 清单](../plugins/source_pack.py)使用五条根层命令路径。任务图、派发准入、Agent 续用与持久池分别进入 [任务图](../lib/harness/task_graph/)和[派发](../lib/harness/dispatch/)；项目文档检查进入[文档模块](../lib/documents/validate_project_docs.py)。直接脚本与插件调用共用对应实现。

根层另有 Python 包标记和[解释器脚本](../lib/python_runtime.sh)。任务图和派发类型分别定义于 [task_graph](../lib/harness/task_graph/model.py) 与 [dispatch](../lib/harness/dispatch/admission.py)。跨模块文件访问和插件来源检查位于 [runtime](../lib/runtime/)，视觉批准位于[原型模块](../lib/prototype/visual_authority.py)，基础验收位于 [Harness QA](../lib/harness/qa/)，工作树交付约束位于[交付模块](../lib/delivery/worktree_policy.py)。

### 平台插件与构建

每个宿主的清单、Hook 与接入说明集中在 [platforms](../platforms/)。三端共用的插件入口在 [plugins](../plugins/)，流程与协议归 [product](../product/)，七个角色的职责正文归 [roles](../roles/)。插件和 [Native Agent Config](../native_config/) 共用[版本源](../product/PLUGIN_VERSION)，分别打包。[组件描述](../plugins/maintenance/component.json)记录独立 ZIP 的摘要及发布状态。

[插件构建器](../packaging/build_plugin.py)选择宿主资源、共享规则与工具，生成对应的插件包。[插件入口](../plugins/source_pack.py)负责在指定项目目录调用许可的工具。Codex 角色说明、Claude PM 原稿和 AGY 插件说明保有原包内路径；需要回查物理源码时，使用成品清单中相应条目的 `projections[包内路径].source`。验证实际成品可从[解包测试](../tests/packaging/test_plugin_delivery.py)进入。

### 项目发现与上下文

模块识别和验证命令的推导由[项目发现模块](../lib/project/project_discovery.py)实现，具体项目样例见[项目发现测试](../tests/harness/project/test_project_discovery.py)。排查项目 ID 的生成与复用时，查看[身份初始化测试](../tests/harness/project/test_project_id_initialization.py)。核对交接中是否保留了命令参数、证据和工作目录时，查看[上下文测试](../tests/harness/project/test_profile_context.py)。

### PM 与任务交接

[工作流定义](../product/WORKFLOW.md)说明谁负责需求确认、实现与验收。[任务图命令](../lib/task_graph_cli.py)导出单任务所需的上下文。[图模型](../lib/harness/task_graph/model.py)计算依赖、容量和 QA 就绪，[快照读取](../lib/harness/task_graph/snapshot.py)将经过规范及页面约束校验的输入转为任务对象，独立 QA 通过[验收交接命令](../lib/delivery/qa_handoff_cli.py)校验正式回执。

PM 统一向用户提方案。[业务确认规则](../product/WORKFLOW.md#business-confirmation-policy)定义何时要问，团队在这里维护产品行为。[方案确认模块](../lib/harness/task_graph/solution_confirmation.py)绑定请求和具体决定，并校验受影响任务的批准；批准记录、就绪查询和派发继续使用原任务图。

### 持续接单与任务池

对可能包含独立交付或共享依赖的实施请求，主会话用[任务评估 Skill](../platforms/shared/skills/xy-task-assessment/SKILL.md)核对实际消费者、写入归属及可验证结果。Full 规划将这份判断写入[任务与依赖](../platforms/shared/skills/xy-plan/SKILL.md)。[派发准入算法](../lib/harness/dispatch/admission.py)只计算已登记候选、资源冲突与等待原因；[CLI](../lib/dispatch_admission_cli.py)读取原件、投影实际文件系统身份并展示结果，领取、原生绑定和结算沿用现有任务池。宿主空位影响本次可领取的数量，工作间的依赖由交付契约决定。

[任务池入口](../lib/task_pool_cli.py)按物理项目与 PM 身份定位持久登记。[登记索引](../lib/harness/dispatch/pool_index.py)管理每个 PM 槽的初始化、加锁和身份校验。[任务原件](../lib/harness/dispatch/pool_records.py)核对物理身份、摘要与快照；[持久存储](../lib/harness/dispatch/pool_storage.py)负责目录、锁与原子写入。[准入命令](../lib/dispatch_admission_cli.py)依据实际容量、占用和批准裁决领取。[任务修订与撤回](../lib/harness/task_graph/task_intent.py)在原记录上处理新的要求、执行者确认和停止结果。对照用户指令可查看[持续接单示例](usage.md#pm-持续接单与调度)。

Codex 和 Claude Code 的[原生事件核验](../lib/harness/dispatch/host_events.py)以原领取和宿主原始调用为依据。[交付模块](../lib/harness/dispatch/task_delivery.py)核对绑定实例并控制凭据首签。[任务池 CLI](../lib/harness/dispatch/pool_cli.py)把本次绑定提交的结果转换为[退出码和后续操作](development.md#原生绑定与首次交付)。查询已有绑定不会重新签发凭据。

[恢复视图](../lib/harness/dispatch/task_pool.py)汇总任务进度，[Full 验收检查点](../lib/harness/dispatch/qa_checkpoint.py)从原请求和依赖关系定位缺项。写入仍由[实施交接](../lib/harness/dispatch/writer_to_qa.py)登记当前 Writer 的验证证据，由[独立 QA 结算](../lib/harness/dispatch/qa_settlement.py)核验原 Reviewer 对本次范围的正式回执。

当 QA 发现漏拆的交付或失效的前置关系，PM 通过[任务图命令](../lib/task_graph_cli.py)更新原图。[任务拆分修订](../lib/harness/feedback/replan.py)校验新 Writer 和待派 Writer 的修改范围。[AGY 交接](../lib/hosts/antigravity_pool.py)按原件核对领取、真实绑定和下一项交接，随 Antigravity 包交付。

[只读与取证任务入口](../lib/harness/settlement/result_entry.py)按原 PM、项目、请求和任务定位已登记的原件，生成结算预览。PM 核对原生终态和交付内容后提交。[结果结算](../lib/harness/settlement/result.py)核对交付证据与已接受的任务包，由任务记录更新入口写回结果。[实例收口](../lib/harness/settlement/closeout.py)核对原生终态和需要保留的原件，任务池据此回收请求占用及临时目录。

排查“任务为什么没有开始”时，先看[任务图回归](../tests/harness/task_graph/test_task_graph.py)中的依赖与批准，再看[派发准入回归](../tests/harness/dispatch/test_dispatch_admission.py)中的容量与占用。任务已完成但结果未交付时，查[结算回归](../tests/harness/settlement/test_task_settlement.py)；需要复现从批准到验收的完整流程时，查[跨阶段收口回归](../tests/harness/integration/test_workflow_closure.py)。运行命令见[开发手册](development.md#验证与证据)。

排查容量耗尽或路径归属冲突时，查看[调度边界测试](../tests/harness/task_graph/test_scheduler_boundaries.py)。用户修订或撤回任务后的状态变化见[任务修订测试](../tests/harness/task_graph/test_task_intent.py)。判断能否续用原执行实例时，查看[实例续用测试](../tests/harness/dispatch/test_agent_continuation.py)。

### 项目文档

[文档读取器](../lib/documents/context_read.py)按目标截取内容。[文档校验器](../lib/validate_project_docs.py)检查选定来源或查询引用关系。格式与验收范围由[文档管理主题](plans/plan-document-quality.md#需求与验收)维护。

### 原型反馈

反馈解析、评审准备与意见验证由 [lib/prototype/feedback.py](../lib/prototype/feedback.py) 实现。直接执行和插件 helper 均可使用[反馈命令](../lib/prototype/feedback_cli.py)。离线包 4 和活动评审 5 只使用带来源的上下文 4。旧包只允许通过显式指定的只读归档检查核验。[字节装配模块](../lib/prototype/review_assembly.py)负责当前离线包的装配。[评审模块](../lib/documents/prototype_review.py)读取项目与工具，按清单复核来源，并持锁发布不可变文件。

### 本机模型配置

[配置命令](../native_config/cli.py)是独立组件入口。[偏好模块](../native_config/preferences.py)处理调用偏好；操作流程见[原生 Agent 配置](agent-configuration.md)。

## 用户级持久存储

`~/.xy-workflow/` 是运行用户的插件状态根。Codex、Claude Code 和 Antigravity App 使用相同根。路径计算无写副作用，条目由各自所有者首次需要写入时创建。显式隔离根用于测试或受支持的指定数据目录，调用者须继续核对物理路径、属主、权限、版本和来源。代码入口见 [用户级路径计算](../lib/runtime/platform_fs.py)。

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

任务池只使用持久登记，忽略旧临时目录中的任务池索引。原 PM 可用 `resume-view` 只读查看当前状态，或用 [`recover`](../lib/harness/dispatch/task_pool.py) 重新核对槽内已登记的原件，按需更新已核实的占用信息。槽不存在时返回 `absent`。原件缺失、身份不符或内容冲突时，保留无法核实的占用并报告原因。领取、绑定和结算仍须遵守各自的 CAS、目录锁及原生回执要求。

同一物理原件用不同路径拼写访问时，只有源节点能核对为同一个文件才复用登记。回收请求临时目录前，先保全仍需引用的原件、链接以及退役回执所需的原生证据和摘要。临时目录清除后，继续用登记时的原路径定位持久原件。

历史用户级原型包和组件原件在原路径保留。现行任务池只认可当前登记格式和已验证的物理原件。已发布的受管原件可通过原登记恢复，错误来源、缺少占用边界或缺少原生核对的记录不具备新的派发或释放权限。旧服务的连接记录、锁和凭据归其原实例，新的来源槽通过实际握手取得新的运行证据。

具体产品 HTML、项目级样式、规范、需求及可协作的验收证据归项目。旧项目继续使用自己已验证的页面及依赖。交付与评审外壳取对应物理包或不可变评审包中经过版本与摘要核对的资源。宿主管理的插件安装登记、Hook 信任、原生 Agent 定义、授权和会话历史归宿主。

共享资料仅在实际消费者需要时发布。同版本且同内容可复用，版本或摘要不同的发布结果可并存。原生入口及离线发行所需的原件继续随包交付。同一实例只复用同物理来源、同版本且仍完整可用的适用正文；截断、压缩或范围变化时补齐所需范围，显式全文及重读义务继续有效。

真实模型与推理字段仍由独立组件按宿主支持的格式写入实际原生定义。派发偏好使用各宿主有效配置根下唯一的 `native-agent-config/dispatch-preferences.json`。配置写方和插件只读投影按[共享偏好合同](../native_config/preference_contract.py)核对同一位置，不建立第二份偏好。组件自身独立发行的默认目录由其发行合同维护。

Windows 插件发行当前暂停。未来用户目录下相同命名对应 `%USERPROFILE%\.xy-workflow`；点号前缀与 Windows 的隐藏文件属性分别处理。

定位相关操作可查 [PM 持续接单与恢复](../platforms/shared/skills/xy-workflow/references/dispatch.md#continuous-intake-dispatch)、[原型及静态交付](../platforms/shared/skills/xy-ui-design/references/prototype-canvas.md)、[原型反馈与历史回执](../platforms/shared/skills/xy-ui-design/references/prototype-feedback.md)、[本机配置](agent-configuration.md)和[候选验证](development.md#验证与证据)。验收记录应绑定实际项目、宿主、插件物理来源及版本、所用隔离根和原始结果。

## 关键调用链

### 方案确定后哪些任务可以开始

1. PM 在已有主题记录用户要决定的行为，为依赖该行为的原型或开发任务指定同一项决定。[方案确认指引](../platforms/shared/skills/xy-workflow/references/requirements-confirmation.md)
2. 用户明确选择后，PM 通过[任务记录更新](../lib/harness/task_graph/records.py)提交当前请求、任务、决定及其内容。[方案确认模块](../lib/harness/task_graph/solution_confirmation.py)校验是否匹配。
3. PM 用[调度命令](../lib/task_graph_cli.py)查询就绪任务。正式交接与登记开发交付共用 [Writer 前置检查](../lib/harness/task_graph/writer_prerequisites.py)，核对当前批准、原型和基础阶段验收。多份任务记录共用一个决定时，[跨记录准入](../lib/dispatch_admission_cli.py)登记参与记录，[成员关系检查](../lib/harness/task_graph/shared_solution_records.py)向原记录查询当前正文和批准。

### 验收后怎样回写项目文档

[请求验收](../lib/harness/qa/foundation.py)把独立 QA 的回执绑定到当时的开发产物、方案和实际采用的依据。PM 需要在受审文档上补记验收事实时，[文档投影校验](../lib/harness/qa/projection.py)核对原稿、当前字节和可以修改的部分。[隔离交付检查](../lib/delivery/worktree_cli.py)使用同一请求的验收依据核对最终提交。核查返工后旧回执是否仍有效，可从[阶段与请求验收回归](../tests/harness/qa/test_foundation_qa.py)进入。核查本次要审什么、适用哪些规则、回执怎样交接，分别查看[评审目标](../tests/harness/qa/test_review_target.py)、[规则路由](../tests/harness/qa/test_qa_rule_routing.py)和 [QA 交接](../tests/harness/qa/test_qa_handoff.py)的回归用例。

### 从插件读取一个项目文档章节

1. PM 指定项目物理目录、项目内文档和目标章节。平台通过[插件入口](../plugins/source_pack.py)的 `helper --project` 派发请求。
2. [文档读取器](../lib/documents/context_read.py)定位标题和范围，输出可继续读取的位置。读者按问题选择子节。
3. 修改该主题后，PM 用[文档校验器](../lib/validate_project_docs.py)检查来源中的文件与章节链接。读取边界的回归用例位于[文档读取测试](../tests/documents/test_context_read.py)。
