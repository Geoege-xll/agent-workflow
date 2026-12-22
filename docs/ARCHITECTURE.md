# Agent Workflow 代码架构

## 系统概览

Codex、Claude 和 Antigravity 共享工作流规则和 Python 工具。各平台的插件入口负责接入宿主，PM 根据规则组织任务和文档，独立配置组件负责本机模型与角色设置。按业务主题查需求可回到[项目目录](PROJECT.md#主题目录)。

## C+ 会话调度

受管 CLI 副本使用项目和插件数据目录之外的私有临时目录。计划、凭据和共享保护保留在原存储。Claude 工作树交接绑定启动调用和实例，写入前重新核对目录身份、输出范围和只读输入。Codex 恢复同一 PM 时逐轮检查沙箱及工作目录，角色说明文件放在副本外，完整读取后再核对 Skill 和交付命令。临时副本丢失时不得跳过基线复验。原型任务立项、派发和交付共用同一目录检查，交付还须验证选中页面的依赖指纹。

Codex 常驻子线程的并行派发沿用会话计划和共享保护。每个 Writer 由父线程单独在指定副本启动。两次只读请求分别生成探测和工作轮次，逐项复核批准、依赖、保护、角色配置、原生身份及副本。工作轮次只接受原实例的 READY 和无工具 BOUND 回执。父线程回到只读项目目录，向各子线程发送工作内容后再等待。任务分别交付、复审和关闭。

本节描述 0.4.2 工作树中 Codex 和 Claude Code 的新委托。Antigravity 的受管派工暂不开放。

| 责任 | 源码入口 | 存储和约束 |
|---|---|---|
| 身份与立项 | [Harness](../lib/harness/dispatch/harness_cli.py)、[立项](../lib/harness/dispatch/session_inception.py) | 原生用户事件、具体方案、目标、范围和原型摘要绑定同一修订，命令行不能替换当前 PM |
| 动态追加 | [会话计划](../lib/harness/dispatch/session_flow.py) | 官方数据根下 `workflows/<项目和 PM 摘要>/plan.json`，按会话串行发布短事务。只保存本会话的计划、执行代次和验收依据，等待 Agent 时不占事务锁 |
| 专业角色 | [角色解析与激活](../lib/harness/dispatch/session_roles.py) | 立项固定专业职责。宿主按能力通过命名角色或通用实例执行。两种模式都以原专业角色解析配置，绑定后传递完整角色和默认 Skill 内容，按本轮标记核验真实读取 |
| 按需 Skill | [选择与来源](../lib/harness/dispatch/session_skills.py)、[独立交付](../lib/harness/qa/session_delivery.py) | 分开冻结开发与审查所需资料，按来源与完整正文核对本轮读取，只有批准命令可作为执行证据。审查声明与运行记录一起绑定交付 |
| 运行反馈 | [偏好契约](../native_config/preference_contract.py)、[配置页面](../native_config/web/console.js) | 区分本轮请求参数和观测值。反馈仅供诊断，不能用作派工、写入、复用或验收许可 |
| 文件保护 | [共享保护](../lib/harness/dispatch/write_guard.py)、[隔离副本](../lib/harness/dispatch/session_workspace.py) | 同一系统账户的 `.xy-workflow-guards` 统一仲裁物理路径和语义资源。保护代次不授予业务权限。宿主只给执行实例开放其隔离目录，目标写入由 PM 在保护下合入 |
| 结果与交付 | [原生回执](../lib/harness/dispatch/session_native.py)、[验收](../lib/harness/qa/session_delivery.py) | 核对父子身份、无工具首轮、最后完成轮次与命令原件。保留工作区、Git、文档基线及独立复审摘要，主题和索引分别核对 |

升级前必须核实旧宿主已停写或隔离。旧运行时看不到新锁，当前进程也无法凭空发现未暴露的另一宿主数据目录。不要并行启用两套写入口。运行时目录的清理清单不含会话计划、项目资料及保护目录。不同系统账户和不遵守协议的外部编辑器不受共享锁强制约束。

### 原生事件与历史记录的隔离

[原生 PM 事件](../lib/harness/dispatch/native_evidence.py)核对当前项目、宿主身份、输入顺序和提案关联。[历史回执](../lib/harness/dispatch/state_contract.py)按领取代次定位原始授权，[在线及离线验证](../lib/harness/dispatch/execution_slots.py)共用该代次的签发标记，缺失时拒绝验证。新立项和普通路径验证无需加载旧账本，旧写入冲突仍由共享保护检查。升级读取原件的路径保持不变。

[派发容量](../lib/harness/dispatch/admission.py)以宿主剩余名额为准，未绑定启动占用预留，项目上限只能收紧。Claude 用一次父日志读取关联 Agent 与 SendMessage，PreToolUse 可提前拒绝明确偏好冲突。最终验收复核完整回合及每条受审命令唯一的调用和结果。详细限制见[架构精简记录](plans/workflow-closure.md#架构精简源码实施与复核)。

[运行取证](../lib/harness/dispatch/session_native.py)从宿主原件提取回合、身份、权限和工具回执，过滤无关进度与思考正文。仍检查原始记录的来源、数量和顺序。必需 Skill 明确失败时丢弃该文件的分段进度并保留失败次数。Reviewer 声明使用的 Skill 必须先于验收命令读取完成。

[工作区检查](../lib/harness/dispatch/session_workspace.py)在同一次快照内合并嵌套目录扫描。绑定、只读咨询、并行和 QA 检查原件与隔离副本。Hook 与合入使用一致的可写路径判断。合入前后分别核对副本内容和节点身份，不跨阶段复用旧快照。详见[第二轮架构精简](plans/workflow-closure.md#第二轮架构精简)。

[第三轮专项](plans/workflow-closure.md#第三轮-token-与执行效率专项)将核验材料与激活消息分开。[角色激活](../lib/harness/dispatch/session_roles.py)仍核对角色、共享选择规范和 Skill 的完整内容与来源。消息保留完整角色、通用条款、分组和文件入口。只推迟已知的专项说明，保留跨栈触发与例外，标题无法唯一定位时回退全文。所有必需 Skill 在实例内分别读取，命令与结果逐条核验。普通参考批读不能替代这些回执。

[P2 收口](plans/workflow-closure.md#p2-与剩余效率收口)允许常驻 Codex 客户端按子线程和回合接收原生完成事件。模型省去重复等待，授权、绑定与验收仍由现有流程判定。未接入事件的客户端沿用原等待路径。断线停止使用单一实例的原工作区和权限，校验物理目录身份与原生历史。常驻并行派发仍支持多个不同工作区。

PM 收到宿主通知后核对原件，只等待尚未返回的目标。可选调度视图保留每项任务、依赖、保护、阻塞和待审批信息，省略部分绑定细节。它只影响输出，不参与授权和恢复判断，也不引入新的任务登记或状态缓存。

## 宿主与工作流的边界

**统一工作流和源码，宿主、运行时和数据各自独立。** 这条原则适用于 Codex 和 Claude Code 的插件设计与后续升级。

| 责任 | 归属 | 升级时保持的约束 |
| --- | --- | --- |
| 需求、方案确认，任务分级，交付与独立 QA | 共用工作流、领域规则和测试 | 开发自查不能替代独立验收。PM 负责规划、调度、证据核对和长期文档 |
| 会话、Agent、模型、并发上限、沙箱、工具授权、Hook 信任 | 各自宿主 | 按原生能力执行。插件不能自授权限，不能以自动化为由跳过确认 |
| 安装包、升级、回滚、任务原件、占用和回执 | 各自插件数据目录 | 宿主适配层确定数据根。共用源码只处理本端上下文，不查询另一端或启动跨端协调服务 |
| 设计、开发、自查和评审知识 | 项目规范、已提供的插件与 Skill | 先选适用能力，再按任务读取必要章节。保留证据引用，避免全文重复注入 |

Codex 采用宿主注入的 `PLUGIN_DATA`，Claude Code 采用 `CLAUDE_PLUGIN_DATA`。按物理包身份选择变量。若普通工具进程缺少 Hook 环境，沿用本次会话提供的定位信息并核验项目及来源。路径缺失、身份不符或原件无法验证时应给出可执行的诊断。禁止猜测路径或回落到共享池。

同一物理项目由共享文件保护协调写入。原生会话与凭据不跨宿主转移。安装、升级和卸载的影响范围见[插件手册](../plugins/INSTALL.md#用户级运行时)。

## 模块与目录

### 运行时入口与实现

插件的 [helper 清单](../plugins/source_pack.py)使用五条根层命令路径。任务图、派发准入、Agent 续用与持久池分别进入 [任务图](../lib/harness/task_graph/)和[派发](../lib/harness/dispatch/)；项目文档检查进入[文档模块](../lib/documents/validate_project_docs.py)。直接脚本与插件调用共用对应实现。

插件和独立配置包共用同一份[解释器选择逻辑](../lib/python_runtime.sh)。它先校验显式指定的 Python，未指定时在 PATH 和可发现的 Homebrew 安装中按实测版本选择可用解释器，探测过程不读取调用方的标准输入。任务图和派发类型分别定义于 [task_graph](../lib/harness/task_graph/model.py) 与 [dispatch](../lib/harness/dispatch/admission.py)。跨模块文件访问和插件来源检查位于 [runtime](../lib/runtime/)，视觉批准位于[原型模块](../lib/prototype/visual_authority.py)，基础验收位于 [Harness QA](../lib/harness/qa/)，工作树交付约束位于[交付模块](../lib/delivery/worktree_policy.py)。

### 平台插件与构建

每个宿主的清单、Hook 与接入说明集中在 [platforms](../platforms/)。三端共用的插件入口在 [plugins](../plugins/)，流程与协议归 [product](../product/)，七个角色的职责正文归 [roles](../roles/)。插件和 [Native Agent Config](../native_config/) 共用[版本源](../product/PLUGIN_VERSION)，分别打包。[组件描述](../plugins/maintenance/component.json)记录独立 ZIP 的摘要及发布状态。

[插件构建器](../packaging/build_plugin.py)选择宿主资源、共享规则与工具，生成对应的插件包。[插件入口](../plugins/source_pack.py)负责在指定项目目录调用许可的工具。Codex 角色说明、Claude PM 原稿和 AGY 插件说明保有原包内路径；需要回查物理源码时，使用成品清单中相应条目的 `projections[包内路径].source`。验证实际成品可从[解包测试](../tests/packaging/test_plugin_delivery.py)进入。

### 项目发现与上下文

模块识别和验证命令的推导由[项目发现模块](../lib/project/project_discovery.py)实现，具体项目样例见[项目发现测试](../tests/harness/project/test_project_discovery.py)。排查项目 ID 的生成与复用时，查看[身份初始化测试](../tests/harness/project/test_project_id_initialization.py)。核对交接中是否保留了命令参数、证据和工作目录时，查看[上下文测试](../tests/harness/project/test_profile_context.py)。

### PM 与任务交接

PM 按[业务确认规则](../product/WORKFLOW.md#business-confirmation-policy)核对目标和用户授权，使用[会话计划](../lib/harness/dispatch/session_flow.py)派发已就绪的工作。专业 Agent 执行修改和自查，独立 QA 通过[交付证据](../lib/harness/qa/session_delivery.py)核对实际结果。

### 专业角色与动态并行

[角色解析](../lib/harness/dispatch/session_roles.py)按项目模块及可写范围选择开发角色，核验指定角色来源并解析实际模型与推理偏好。[角色与 Skill 对照](../lib/skills/role_skills.py)提供当前角色所需的技能清单。PM 根据宿主实际字段传入配置，并按本次绑定交接角色原文和技能路径。只有宿主原生记录和执行结果能够证明任务的真实进度。

并行工作分别占用可用名额和写入范围。空闲 Writer 的复用是一次新派工，仍须核实宿主、身份、角色、配置和工作区。复用期间禁止同一实例并发执行第二项委托。独立 QA 使用全新角色实例，验收后再由 PM 同步受控文档。

### 项目文档

[文档读取器](../lib/documents/context_read.py)按目标截取内容。[文档校验器](../lib/validate_project_docs.py)检查选定来源或查询引用关系。格式与验收范围由[文档管理主题](plans/plan-document-quality.md#需求与验收)维护。

[验证命令](../lib/harness/qa/verification_evidence.py)执行已签收任务允许的检查。[证据存储](../lib/harness/qa/evidence_store.py)保全原始输出，按原 PM、请求与运行摘要提供查询。默认恢复视图只给出当前任务及下一步，证据按需展开。

[文档写入检查](../lib/harness/qa/document_policy.py)按项目适配器定位受控目录，核对本次实际变化。[记忆筛选](../lib/documents/knowledge.py)单独验证项目身份、来源与内容。筛选在本机完成，结果只供 PM 判断是否有可复用的事实。

### 原型反馈

反馈解析、评审准备与意见验证由 [lib/prototype/feedback.py](../lib/prototype/feedback.py) 实现。直接执行和插件 helper 均可使用[反馈命令](../lib/prototype/feedback_cli.py)。离线包 4 和活动评审 5 只使用带来源的上下文 4。旧包只允许通过显式指定的只读归档检查核验。[字节装配模块](../lib/prototype/review_assembly.py)负责当前离线包的装配。[评审模块](../lib/documents/prototype_review.py)读取项目与工具，按清单复核来源，并持锁发布不可变文件。

### 本机模型配置

[配置命令](../native_config/cli.py)是独立组件入口。[偏好模块](../native_config/preferences.py)处理调用偏好；操作流程见[原生 Agent 配置](agent-configuration.md)。

## 用户级持久存储

Codex 使用宿主提供的 `PLUGIN_DATA`，Claude Code 使用 `CLAUDE_PLUGIN_DATA`。从已验证的包确定宿主，禁止从项目路径、当前版本号或旧共享目录猜测数据根。插件安装目录只读。两个宿主各自保留以下运行时与任务数据。原共享池保留给旧会话收尾，不自动迁移、合并或清空。

| 根内位置 | 保存内容与权威 | 读写入口与隔离边界 |
| --- | --- | --- |
| `runtime/` | 本端生效指针、候选清单和按摘要保留的本端程序。 | [运行时存储](../plugins/runtime_store.py)只核验本端原件并原子切换。在办委托的原路径、版本、清单及启动资源摘要随指针保存。后续仅由生效包执行，执行授权、签收和租约各自独立核验。 |
| `workflows/` | 本会话的计划、隔离副本及交付证据 | 由当前 PM 按工程和会话身份管理。 |
| `templates/prototype/` | 正式包的配对 `page.html` 与基础 `prototype.css`。 | [受管资源入口](../plugins/source_pack.py)从实际包核验并发布。共用设计入口按版本、成对字节摘要及当前来源定位，已有项目 CSS 优先。 |
| `prototype-reviews/` | 用户级不可变原型评审包及支持已发链接和回执的资料。 | [评审保存与核验](../lib/documents/prototype_review.py)按物理项目、请求、评审身份及来源字节定位。旧绝对链接和短引用仍依原项目与原包验证。 |
| `components/native-agent-config/` | 插件维护入口负责的组件库存、已核验制品与 registry。 | [组件库存](../plugins/maintenance/component_store.py)使用已钉发行版本、摘要和实际载荷核验。安装准备按原确认规则和原子发布合同执行。 |
| `state/native-agent-config/` | 插件自己启动的组件服务状态。 | [维护启动器](../plugins/maintenance/launcher.py)按宿主、组件版本和物理插件来源摘要分槽，以 `--data-dir` 对接独立组件。实际连接、锁、凭据依当前实例正常生成和验证。 |
| `templates/docs/` | 已有 PROJECT、PLAN、ARCHITECTURE、STANDARDS 通用 Markdown 起点。 | 同一受管资源入口按版本与实际字节验证。PM 在授权写入时选择所需模板，项目自行保存文档、填入事实并校验相对链接。 |
| `standards/docs/` | 从同一发行来源提供的通用文档撰写、索引、链接及验收更新规则。 | [文档资源入口](../platforms/shared/skills/xy-workflow/references/plan-lifecycle.md#定位通用文档资源)按实际需要独立准备规则组和模板组。规则分页从已核验的共享版本读正文，以对应物理包的逻辑路径解析相对链接。明确全文及新实例读取义务继续执行。 |
| `skills/` | 核验来源、版本、字节、许可证与通知后的可共享只读参考资源。 | 由固定 Skill 查询入口验证、分页和消费。原生发现、调用名、完整 Skill 正文、角色预载、Adapter 与脚本保持物理插件来源。共享目录不参与技能自动发现、执行或用户覆盖。 |



[多仓库快照](../lib/harness/qa/session_repositories.py)按已批准路径追踪检出身份、引用、索引及文件差异。父仓保留子模块指针，子仓单独核对。隔离副本排除 Git 元数据。[联合验收](../lib/harness/dispatch/session_integration.py)从同一 PM 的请求成员派生只读范围，合并检查命令、审查面及 QA Skill，保留每批原始差异。回执随当前请求保存，跨会话只共享文件保护。

[受保护路径](../lib/harness/dispatch/session_protected.py)从工程硬规则和明确声明的保护范围取证。每次立项重新核对项目规范、当前会话历史及共享保护目录中的上游边界。以物理项目身份定位边界，同一用户的两端会话只共享规则编号、保护路径、扩展区与直接修改限制。收紧规则前检查活动写入。父子项目按写入交集双向检查，命中限制时回到规则所属项目审批。旧任务、批准和例外均不迁移。

[人工确认](../lib/harness/dispatch/session_confirmation.py)将额外业务决定绑定到原生立项回复。原型经静态校验后进入 `awaiting_visual`，视觉回执只覆盖对应页面和依赖。只读复验使用全新 xy-qa 的隔离目录和命令回执，终态 `reverified` 不授予写权或正式收口资格。只读咨询另走 `consulting → consulted`，复核实际阅读和隔离区，既不申请写权，也不能满足实施依赖。

Codex 和 Claude 的 Stop 仅读取当前会话状态。保留未完成工作的文件保护及仍被引用的证据，不自动验收、解锁或回滚。

具体产品 HTML、项目级样式、规范、需求及可协作的验收证据归项目。旧项目继续使用自己已验证的页面及依赖。交付与评审外壳取对应物理包或不可变评审包中经过版本与摘要核对的资源。宿主管理的插件安装登记、Hook 信任、原生 Agent 定义、授权和会话历史归宿主。

共享资料仅在实际消费者需要时发布。同版本且同内容可复用，版本或摘要不同的发布结果可并存。原生入口及离线发行所需的原件继续随包交付。同一实例只复用同物理来源、同版本且仍完整可用的适用正文；截断、压缩或范围变化时补齐所需范围，显式全文及重读义务继续有效。

真实模型与推理字段仍由独立组件按宿主支持的格式写入实际原生定义。派发偏好使用各宿主有效配置根下唯一的 `native-agent-config/dispatch-preferences.json`。配置写方和插件只读投影按[共享偏好合同](../native_config/preference_contract.py)核对同一位置，不建立第二份偏好。组件自身独立发行的默认目录由其发行合同维护。

Windows 插件发行当前暂停。未来用户目录下相同命名对应 `%USERPROFILE%\.xy-workflow`；点号前缀与 Windows 的隐藏文件属性分别处理。

定位相关操作可查 [PM 持续接单与恢复](../platforms/shared/skills/xy-workflow/references/dispatch.md#session-handoff)、[原型及静态交付](../platforms/shared/skills/xy-ui-design/references/prototype-canvas.md)、[原型反馈与历史回执](../platforms/shared/skills/xy-ui-design/references/prototype-feedback.md)、[本机配置](agent-configuration.md)和[候选验证](development.md#验证与证据)。验收记录应绑定实际项目、宿主、插件物理来源及版本、所用隔离根和原始结果。

## 关键调用链

### 方案确定后哪些任务可以开始

1. PM 在已有主题记录用户要决定的行为，为依赖该行为的原型或开发任务指定同一项决定。[方案确认指引](../platforms/shared/skills/xy-workflow/references/requirements-confirmation.md)
2. PM 使用[会话立项](../lib/harness/dispatch/session_inception.py)核实当前用户委托、具体方案、原型路线和范围。
3. 从会话视图选择已就绪的任务，核对依赖、容量和执行边界。通过角色和工作区检查后才能派工。

### 验收后怎样回写项目文档

[请求验收](../lib/harness/qa/foundation.py)把独立 QA 的回执绑定到当时的开发产物、方案和实际采用的依据。PM 需要在受审文档上补记验收事实时，[文档投影校验](../lib/harness/qa/projection.py)核对原稿、当前字节和可以修改的部分。[隔离交付检查](../lib/delivery/worktree_cli.py)使用同一请求的验收依据核对最终提交。核查返工后旧回执是否仍有效，可从[阶段与请求验收回归](../tests/harness/qa/test_foundation_qa.py)进入。核查本次要审什么、适用哪些规则、回执怎样交接，分别查看[评审目标](../tests/harness/qa/test_review_target.py)、[规则路由](../tests/harness/qa/test_qa_rule_routing.py)和 [QA 交接](../tests/harness/qa/test_qa_handoff.py)的回归用例。

[会话交付](../lib/harness/qa/session_delivery.py)核对当前修订、Git 与工作区基线、原生命令、独立复验和受控文档。只有符合本次审定范围的真实变化才能计入交付。验收后出现关联变化时重新核实，保留原有事实。

### 从插件读取一个项目文档章节

1. PM 指定项目物理目录、项目内文档和目标章节。平台通过[插件入口](../plugins/source_pack.py)的 `helper --project` 派发请求。
2. [文档读取器](../lib/documents/context_read.py)定位标题和范围，输出可继续读取的位置。读者按问题选择子节。
3. 修改该主题后，PM 用[文档校验器](../lib/validate_project_docs.py)检查来源中的文件与章节链接。读取边界的回归用例位于[文档读取测试](../tests/documents/test_context_read.py)。
