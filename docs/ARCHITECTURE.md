# Agent Workflow 代码架构

## 系统概览

Codex、Claude 和 Antigravity 共享工作流规则和 Python 工具。各平台的插件入口负责接入宿主，PM 根据规则组织任务和文档，独立配置组件负责本机模型与角色设置。按业务主题查需求可回到[项目目录](PROJECT.md#主题目录)。

## Harness 七项核心职责

0.4.51 沿用既有用户流程。Harness 管理可核验的工作流事实。下表定义核心的全部职责。新增行为须说明它服务哪一项、需要什么事实、何时可以停止检查。产品能力与核心职责的对应关系见[历史能力对照](#七类职责与架构验收)，验收见[重构要求](plans/workflow-closure.md#harness-职责收缩的验收要求)。

| 核心职责 | 核心维护的事实及约束 | 由谁提供决定或能力 |
|---|---|---|
| 1. 任务与状态管理 | 任务身份、修订、依赖、允许的阶段转换和当前进度 | PM 解释需求、分级、拆分任务、决定调度顺序 |
| 2. 用户决策记录 | 可信原始事件、决定对象、批准范围、版本、撤回及消费记录 | 用户决定，PM 澄清歧义并区分需求、方案、视觉确认与实施授权 |
| 3. 角色与任务绑定 | 原生实例、上下级、代次、工作范围、必读材料版本与对应凭据 | PM 选派专业角色，宿主创建实例并落实模型和权限，角色使用 Skill |
| 4. 并发与资源保护 | 依赖冲突、已有修改、受保护输入、工作区基线和独占资源归属 | 宿主分配执行容量和工具权限，PM 协调并行工作 |
| 5. 交付与证据管理 | 交付快照、批准命令、原始证据引用、归属、版本和完整性 | Writer 实施并自检，宿主执行命令，适配器提供可核验的执行事实 |
| 6. 独立验收与收口 | 审核身份独立、交付未被改写、逐项覆盖、联合范围、必要确认与关闭条件 | 独立 QA 判断业务质量，PM 安排补证、整改和文档同步 |
| 7. 持久化与恢复 | 原子保存、幂等重试、历史兼容、有效交付复用和未停写保护 | 宿主管理会话与进程，发行组件管理安装、升级和回滚 |

### 四项长期原则

1. **宿主原生能力优先。** 宿主负责执行、等待、权限、模型、上下文和 Hook 信任。宿主特有的事件格式、兼容处理与能力差异由相应适配器处理。缺少可信事件时明确指出缺项。
2. **专业判断交给对应角色。** PM 负责意图、工作范围和用户沟通。专业角色负责具体方案和实现。独立 QA 负责覆盖与缺陷判断。原型、文档、技能和发行组件各自处理领域规则。
3. **Harness 只管必要的工作流事实、约束和状态。** 核心保留做出状态转换所需的最少信息及原件引用。适配器不能借助核心重新推演宿主调度，核心也不能自授权限、签发业务确认或替代审核人。
4. **能可靠验证结果时减少过程监督。** 同一实例、同一版本、同一范围内可复用仍然完整有效的材料。身份、先决授权、真实停写和独立审核等无法从产物反推的事实仍须独立举证。已有结果失效时只重核受影响的范围。

### 一次交付的依赖关系

PM 将用户确认的范围交给工作流。专业组件提供适用的交付要求和必要材料，宿主适配器提供原生身份与执行证据。核心核对这些事实，再更新任务状态和证据引用。独立 QA 对同一交付版本作出结论。跨模块交付还要核对成员版本及联合验收结果。任一环节失去必要依据时，保留已核实的工作并返回具体缺项。

例如，原型组件处理 HTML、画布、批注及离线浏览，UI/UX 负责设计，用户决定是否接受。核心记录选定页面、版本、依赖指纹与确认状态。原型发生实质变化时，只让受到影响的旧决定失效。文档组件负责正文、链接及历史保护，核心关联本次文档决定、允许更新的范围和交付证据。

## 七类职责与架构验收

以下沿用历史产品能力分类，便于追溯既有需求和反例。每一类能力都可能由多个组件协作完成。涉及 Harness 时，以上方[七项核心职责](#harness-七项核心职责)为准。下表中的相对模块名以 `lib/harness` 为根。验证栏列出适用的检查，测试发现或静态可达性均不能证明真实宿主已采用配置。

|职责及历史约束|模块|核验依据与反例|
|---|---|---|
|1 用户决策。Small、Light、Full、立项与实际开工、条件和拒绝、仅分析、UI 三路线、同范围续作|dispatch 下的 session_authorization、session_inception、native_evidence，配合 [原生问题](../lib/hosts/native_questions.py)和[确认问题定义](../lib/skills/confirmation_questions.py)|test_session_authorization、test_session_inception。用户原话须来自本次真实请求。改变方案、例外、范围或适配器不能沿用原决定。|
|2 专业分工。PM 组织咨询、设计、评估、审计和实施，七角色按专业与读写范围并行、动态追加|dispatch 下的 session_roles、session_pm、session_flow、session_claude_guard、session_native、admission，配合 [宿主事件](../lib/hosts/host_events.py)|test_session_roles、test_session_flow、test_session_pm、test_session_native、test_session_receipts。核验实际专业身份、代次和上下级。普通查询与夹带写操作分别验收，拒绝伪造停写及重放。|
|3 Skill 和规范。工程、设计、专项、项目知识、适用原型及 adapter docs.*|[适用材料与读取](../lib/skills/bound_skills.py)、dispatch 下的 session_protected、task_graph 下的 standards 和 qa 下的 session_delivery|test_session_protected、test_session_inception、test_session_receipts。标准清单只能提供默认值，角色仍须在实质工作前完整亲读原件。拒绝迟读、摘要漂移和未批准例外。|
|4 原型。新旧页面、视觉确认、独立标记和反馈整改|dispatch 下的 session_confirmation、session_feedback。配合[原型交付](../lib/prototype/delivery_contract.py)、lib/documents/prototype_file_entry、lib/documents/prototype_review 和 lib/prototype|test_session_confirmation、test_prototype_file_entry、test_prototype_workspace_runtime。另用真实浏览器在原目录和解压副本逐页直开，查目录、缩放平移、说明、页面交互与独立评审批注。只准备选定页及公共资源，不创建导航首页。|
|5 业务冲突。依赖、共享开发资源、真实非文件互斥、用户修改保护|dispatch 下的 write_guard、session_workspace、shared_workspace；task_graph 下的 model、fields、records|test_write_guard、test_shared_workspace、test_session_shared_git、test_session_workspace。跨宿主同路径可继续，历史混合记录只协调真实资源。冲突 DDL、基线漂移、路径逃逸仍拒绝。|
|6 自检、任务 QA、独立综合 QA、整改复验与原件|dispatch 下的 session_auto_evidence、session_integration；qa 下的 session_acceptance、session_delivery、session_repositories|test_session_acceptance、test_session_delivery、test_session_auto_evidence、test_session_shared_authority。复核不同实例、真实命令与结果、全部成员覆盖，拒绝跨轮次复用失败前证据。|
|7 交付与知识维护。继承决定、原文、索引、升级和恢复|dispatch 下的 harness_cli、private_storage，配合 [文档变更范围](../lib/documents/document_projection.py)和[文档收口核验](../lib/documents/closeout_projection.py)|test_session_recovery、test_plugin_delivery、test_session_pm。复核原项目和原来源、五项决定、实际文档与链接，拒绝陈旧或缺失证据。|

### 执行控制的去留

宿主负责启动、权限、执行和等待。[宿主派发适配](../lib/hosts/dispatch_contract.py)处理启动、复用、并行、停止、可用偏好和等待事件格式。[命令回执](../lib/hosts/native_tools.py)核对批准命令及结果。[会话核验](../lib/harness/dispatch/session_native.py)核对原父子、回合、绑定和激活顺序。只有符合协议的控制消息才能改变状态，普通说明中出现控制词不构成回执。[Skill 记录](../lib/skills/bound_skills.py)仅在本代维护已读文件、连续页和待收结果。进程退出、Skill 读取、用例通过和独立验收分别取证。

入口优先使用 SessionStart 定位。定位丢失或旧来源已不可用时，[插件入口](../plugins/source_pack.py)先校验包，再复用[原生证据模块](../lib/harness/dispatch/native_evidence.py)核实原 PM 与项目。恢复定位不产生业务授权。Claude 的一次模型回复可分多行记录，Skill 调用按回复和工具 ID 配对，同回复的其他工具不能覆盖它。只有来源、结果及附带正文的关联成立，才将其识别为 Skill 附件。

每次 Skill 选择只获取一次该批内置资源的包摘要，逐份核对实际使用的原件。Codex 共享激活在同一次观察中复用已核验的正文及 Skill 材料。下一次观察仍重新验证。独立 QA 的激活正文附上当前宿主的原生审核方法原文，缺失或有疑问时回到原文核实。普通引用的定位和复用不替代各实例独立的完整 Skill 读取。

计划写入与运行时升级在插件数据根目录上使用共享锁和独占锁，各 PM 仍保留自己的计划锁。升级检查只看当前计划及联合任务，历史不参与占用判断。检查到在途任务或未恢复的保护时保留原指针。权限需求从获批任务导出，宿主决定工具实际权限。拒收分类只使用原生审核意见协助 PM 决策，任何 PASS 仍要通过全套独立证据核验。

0.4.51 的[计划读写接口](../lib/harness/dispatch/private_storage.py)兼容旧单文件计划，新的保存方式分离当前状态、历史和可复用内容。64 MiB 是旧格式的读取边界。新格式按单件限制大小，历史总量不再共用一个 JSON 文件的容量。见[计划提交与回退](#计划提交与回退)。

复核历史交接时，[运行时来源校验](../plugins/runtime_store.py)按当前宿主和数据根验证受管历史版本或已独立登记的固定入口。交接文字中的路径只用于定位。核对来源后还要用原资源和当前绑定重建交接并比对原件。

原 PM 的 `session-recover` 复用既有停写、撤销预留和重审入口。[session_integration](../lib/harness/dispatch/session_integration.py) 统一判断单项重审范围和联合验收入口。状态建议不持有执行权限，实际转换重新检查。详见[本版审计处置](plans/workflow-closure.md#045-原生会话与故障恢复)。

- 591feb2、69e2436 和 db346e8 的原生派发由 Codex 和 Claude Code 各自创建实例、运行工具、管理上下文及执行权限。Harness 不另建执行器。两端的原生身份并不包含业务授权、角色亲读顺序和独立验收范围。保留启动记录、项目上限、READY 绑定及真正中断时的 STOPPED 取证，服务于角色绑定、资源保护和验收。Codex 核对父子回合和消息归属，Claude 核对启动调用、工具事件与子记录。启动与回执共用工具标识校验，兼容 call_、toolu_ 前缀及 32 位字母数字标识。格式匹配只用于解析，仍须逐项核对真实调用与结果。Claude 独立审核的 Bash 调用被 Hook 明确拒绝时，仅在核对原生调用、拒绝来源、配对结果和未结算工具后允许登记失败，不能据此通过验收或确认停写。两端没有可互换的回执格式。
- Claude 插件角色头通过官方 `disallowedTools` 禁止所有专业子代理再调 `Agent`，并禁止 `xy-qa` 调用 `Write`、`Edit`、`NotebookEdit`。插件 `PreToolUse` 通过官方 regex `matcher` 仅拦截 `Agent|Bash|Write|Edit|MultiEdit|NotebookEdit|mcp__.*`，普通只读发现工具（`Read`、`Grep`、`Glob` 等）直接由宿主处理，不冷启动 Python Hook。Claude 会话写入使用单个 JSON 参数，PM 检查与启动取证共用 `harness_cli.claude_invocation`；宿主决定普通工具权限，Hook 只核验受管上下文、启动预留与受控文档/证据范围。Codex 不增设相同的全局 Hook。
- 8cf767c 的分阶段依赖和非文件冲突继续有效。删除按路径申请、继承、占用、释放和恢复的流程及原型文件派生键。写前基线、交付快照和计划存储一致性分别用于资源保护、验收和恢复，不授予路径独占权。状态保留本次决定、绑定、在办来源和证据引用，不能用原生实例在线状态推断交付或授权。
- 3c899e3 的离线目录和 4defa43 的亲读及独立验收依赖实际输入。复用唯一 adapter、修订号、同任务已核验的规范及文档决定，并由现有原型交付入口生成检查命令。普通实施仍需事先明确可复验的检查，宿主无法从路径推导业务验收标准。保留交付核验和自检、独立重跑的区分。
- 0.4.4 彻底退役 0.4.2 之前的全局任务池、离线任务图 CLI（`task_graph_cli.py`）、旧账本与结算层（`settlement/`、`feedback/`、`legacy_*`、`state_contract`、`execution_slots`）、以及共享根 `PATCH` / `controller_patch` / 手工 `worktree-settings` 兼容路径。所有受管协作统一走 C+ 私有会话计划与宿主原生工具权限。

### 独立配置与证据边界

自动取证只对已核实的最终回合做命令选择。宿主适配层检查完整回合内的 ID 冲突、次数、顺序、退出、前台执行和工作区。证据目录按 PM、标记、实例、工作区及选中的原始调用与结果确定，普通进度输出不再影响目录。持久化后按原件重新核对来源，历史已登记路径仍按原摘要读取。

Claude 原生报告支持文本结束和 [SubagentHandback](https://code.claude.com/docs/en/hooks) 两种通道。适配层只把同一实例成功发送的单条报告交给统一终态核验。回传消息必须独立且标记精确。通道不具备工作权限，也不能把失败、未送达或混合了其他工具的记录当成 READY 或 STOPPED。

Native Config 由 native_config、plugins/maintenance 和双端原生角色入口独立提供。用 test_native_preferences、test_native_inventory、test_plugin_console、test_native_config_packaging 核查七角色、模型与推理强度、项目和用户优先级、强制偏好、诊断与控制台。保存配置、命名或通用派发、模型实际采用须分开记录。安装核对本机官方列表、缓存内容、运行时来源、角色与偏好，保留旧来源和 Hook 信任。

合成事件覆盖身份、时序、越权与失败分支。真实会话另核对查询、单页优化、动画落盘和跨宿主续作的结果及副作用。没有实际模型、浏览器或交付原件时，该项保持未验证。参见[工作流闭环](plans/workflow-closure.md)。

## C+ 会话调度

共享 Codex 绑定按当前代次保存私有激活文件，Writer 写入后另发验证文件。受管实例必须在对应回合先完整读取文件，随后按本次授权工作。共享审核只下发本 PM 当前交付的自动原件索引。单项审核核实 Writer，联合审核还核实每个成员的独立 Reviewer。每个绝对路径须与绑定摘要和私有存储中的原件一致。读取原件不计入本次审核的验证命令。

成功交付和独立审核可通过[原生取证模块](../lib/harness/dispatch/session_auto_evidence.py)直接保留已绑定实例最终回合中的批准命令及结果。当前 PM 在自己的 `workflows` 目录持有证据，项目目录和历史任务池均不承担自动证据写入。自动与手工原件共用工作目录、结果、原生事件来源及逐项验收校验。联合审核须独立重跑。后续追问不能覆盖已完成的失败，失败登记后通过新绑定重新审核。

0.4.4 在同一份 PM 计划中区分共享项目根和隔离副本。日常任务及原型默认在真实项目根绑定。两端继承宿主权限，核对原生工作目录。[Claude 共享保护](../lib/harness/dispatch/session_claude_guard.py)核对专用 PM、原生前置检查和新建命名角色的工具记录。按项目节点、会话、启动调用、标记、实例和工具参数关联私有回执。查验共享绑定时，目录锁不可用或计划读取失败会拒绝本次调用。项目目录名、缺失或未知的 `agent_type` 均不能证明实例未受管。这个检查依赖宿主执行 PreToolUse，不能当作操作系统沙箱。启动预留与持有保护均不能授权工作。绑定后按本次标记激活专业角色，复核必要 Skill 读取、模型和推理设置。独立 Reviewer 与咨询角色按职责保持受审内容不变。

共享 Writer 复核基线后直接开发和验证。[会话调度](../lib/harness/dispatch/session_flow.py)核验原生证据、工作目录、受保护输入及 Git 基线，更新交付快照。独立 QA 在实际项目复验。不占用文件路径，基线复核不能阻止检查之后的外部编辑。中断保留已有改动及未结算的非文件资源。旧交接仍可核验补丁回执。

隔离路径保留受管 CLI 副本、明确要求的隔离工作区、Claude 工作树与原有 `codex_resume` 续接。受管 CLI 副本使用项目和插件数据目录之外的私有临时目录。计划、凭据和共享保护保留在原存储。Claude 工作树交接绑定启动调用和实例，写入前重新核对目录身份、输出范围和只读输入。Codex 恢复同一 PM 时逐轮检查工作目录，角色说明文件放在副本外，完整读取后再核对 Skill 和交付命令。临时副本丢失时不得跳过基线复验。原型任务立项、派发和交付共用同一目录检查，交付还须验证选中页面的依赖指纹。

Codex 常驻子线程的并行派发沿用会话计划和共享保护。共享交接向原 PM 返回原生创建和激活请求，实际识别结果以子回合为准。显式隔离续接时，每个 Writer 由父线程单独在指定副本启动。直接派发前逐项复核批准、依赖、保护、角色配置、原生身份及副本。原实例无工具 READY 已核实时可直接进入工作轮次。旧流程发出探测后仍需核实对应 BOUND。父线程回到项目目录，向各子线程发送工作内容后再等待。任务分别交付、复审和关闭。

共享根上的多位 Codex Writer 各自完成 READY 和绑定。原 PM 在同一回合内先发完所有激活消息，再等待各自结果。批量交接会比对父记录的文件身份、完整末行、直接子任务名、完整路径和线程号，拒绝混合工作区、重复派发及检查期间变化的记录。交接与落盘分开计证。并行性要求原生工作回合重叠以及工具调用交错。

Claude Code 的共享交接使用 PM 私有目录中的激活文件。绑定实例先完整读取该文件，再按顺序读取所选 Skill。Reviewer 另按索引读取原始回执，再独立执行批准命令。前置工具检查和事后验收核对同一批文件与原生调用，紧凑输出不改变证据范围。

共享 Claude 新绑定额外固定激活文件全文摘要。跨构建读取只允许同机同宿主保留清单中的完好归档，按当前代码和原路径重建交接，并复核角色、Skill、策略和激活文件。旧绑定没有全文摘要时仅接受与当前构建逐字一致的内容，无法由此追溯原始路径。遇差异应停止、核验、重新派发。若首次激活 Read 被原生前置 Hook 拒绝，退役必须核对拒绝元数据、调用与响应的唯一身份、无其他工具、单独的零工具 STOPPED。该路径只允许退役，不产生交付或审核结论。

停写核验与激活、成功交付分开。[原生实例核验](../lib/hosts/native_generation.py)按宿主核对父子关系、工作区、代次和最后的独立无工具回合，检查工具调用配对与可见的进程退出。Codex 新绑定用原始启动指令和任务名简化就绪，不追加探测。复用仍核前一代交付和本代边界。Claude 仍核 Agent 回执和受管工具原件。宿主原生权限、进程调度与工作流验收分别生效。

Codex 的交互回执只表示消息送达。停写及当前共享 Writer 直接交付均核对同一目标的后续派发。明文核对后续完成回合中的用户输入和时间顺序，密文还须核对父回合、子回合、上下文和完成事件的归属。新请求可使旧停写失效，只有后续独立停写通过核验才能退役。历史 PATCH 仍用原补丁摘要和验证回合。

0.4.51 将三种判断分开。宿主调度顺序由客户端决定。公开事件的语义参见 [Codex App Server](https://developers.openai.com/codex/app-server/) 和 [Claude Code Hooks](https://code.claude.com/docs/en/hooks)。插件仍需读取宿主本机记录，其中的脚本输出格式属于版本适配细节。

- [宿主记录入口](../lib/hosts/host_events.py)提供原始事件。[派发适配](../lib/hosts/dispatch_contract.py)按调用 ID 和脚本单元 ID 关联交错的等待，保留各段原件。中间输出可以报告仍在运行的进程。只有对应脚本的终态才能结束该等待链。
- [宿主进程结算](../lib/hosts/native_processes.py)关联调用、进程和退出事件。唯一可归属的原生退出可以证明进程已结束。辅助输出截断不抹去该事实。终态冲突仍须拒绝。Claude Code 保留工具调用和结果的原生配对。
- Codex 数字进程编号允许复用。适配器以原生执行身份和生命周期区分实例。旧实例已经结束并完成消费、新实例有独立可归属的原件时，才能复用同一编号。仅收到完成事件时同样需要明确归属。缺失的旧终态不能由新执行补齐，已经消费的实例不能再接收迟到的运行中轮询。
- [回执采集](../lib/harness/dispatch/session_auto_evidence.py)只接受本轮符合约定的命令和完整结果。[中断恢复](../lib/harness/dispatch/session_flow.py)核对绑定、独立停止及未完成工作。恢复不会补发回执，也不会把已停止的实例视为已交付。

历史工作区改名后，排他资源按物理祖先与项目子树核对。无关兄弟工程仅有同名 DDL 不互斥，原路径仍相关、根被替换或目录不可核实时继续保守处理。

[恢复入口](../lib/harness/dispatch/session_flow.py)先核当前 PM，再对当前待执行任务的实际冲突定向核对同项目旧 Codex Writer。两份计划不同时持锁。仅只读打开原有私有计划，核对工作区节点、批准范围、持有代次与原生记录。原 PM 仍有活动目录记录时留给原会话。父记录已删除时只接受已绑定、具有启动承诺的非复用实例。原生归档仅用于退役。释放前在保护事务内复核持有者和记录变化。原计划、交付文件、旧回执及其他保护均不改写。

以下职责沿用 0.4.2 的 C+ 会话模型。Antigravity 的受管派工暂不开放。

| 责任 | 源码入口 | 存储和约束 |
|---|---|---|
| 身份与立项 | [Harness](../lib/harness/dispatch/harness_cli.py)、[立项](../lib/harness/dispatch/session_inception.py) | 原生用户事件、具体方案、目标、范围和原型摘要绑定同一修订，命令行不能替换当前 PM |
| 动态追加 | [会话计划](../lib/harness/dispatch/session_flow.py) | 官方数据根下 `workflows/<项目和 PM 摘要>/plan.json`，按会话串行发布短事务。只保存本会话的计划、执行代次和验收依据，等待 Agent 时不占事务锁 |
| 专业角色 | [角色绑定与激活](../lib/harness/dispatch/session_roles.py) | 立项固定专业职责。宿主按能力通过命名角色或通用实例执行。两种模式都以原专业角色解析配置，绑定后传递完整角色和默认 Skill 内容，按本轮标记核验真实读取 |
| 按需 Skill | [选择与来源](../lib/skills/bound_skills.py)、[独立交付](../lib/harness/qa/session_delivery.py) | 分开冻结开发与审查所需资料，按来源与完整正文核对本轮读取，只有批准命令可作为执行证据。审查声明与运行记录一起绑定交付 |
| 运行反馈 | [偏好契约](../native_config/preference_contract.py)、[配置页面](../native_config/web/console.js) | 区分本轮请求参数和观测值。反馈仅供诊断，不能用作派工、写入、复用或验收许可 |
| 资源保护 | [独占资源](../lib/harness/dispatch/write_guard.py)、[工作区基线](../lib/harness/dispatch/session_workspace.py) | 仅仲裁冲突的非文件资源。写入和读取路径用于核验授权及变更，旧文件记录不参与冲突计算 |
| 结果与交付 | [原生回执](../lib/harness/dispatch/session_native.py)、[验收](../lib/harness/qa/session_delivery.py) | 核对父子身份、无工具首轮、最后完成轮次与命令原件。保留工作区、Git、文档基线及独立复审摘要，主题和索引分别核对 |

升级前必须核实旧宿主已停写或隔离。旧运行时看不到新锁，当前进程也无法凭空发现未暴露的另一宿主数据目录。不要并行启用两套写入口。运行时目录的清理清单不含会话计划、项目资料及保护目录。不同系统账户和不遵守协议的外部编辑器不受共享锁强制约束。

### 原生事件与历史记录的隔离

在 0.4.51 中，[用户决定](../lib/harness/dispatch/user_decisions.py)区分业务批准范围与执行代次。原 PM 解释自然语言并负责识别限制、歧义和撤回。Harness 可以证明原件来自谁、对应哪个提案、是否已消费，无法独立证明 PM 对自由文本的理解正确。保守拒绝规则和高影响操作检查不能用作同意的证据。

旧提案待决时，新一轮明确委托可以单独登记。旧提案不能消费新委托的原件，短答有多个可能对象时仍须澄清。批量批准按冻结顺序一次消费。同一业务范围的技术重试可复用仍有效的决定，执行身份、交付和独立审核仍按本代取证。

在同一次核验中，[材料读取](../lib/runtime/safe_text.py)可复用身份未变的原件，[宿主输入](../lib/hosts/pm_inputs.py)可复用同一份原生输入的解析结果。新的授权核验重新读取输入。材料身份变化或新实例接手时重新核对，不能沿用上一实例的首读记录。

[授权事务](../lib/harness/dispatch/session_authorization.py)在原 PM 锁内保存单项或有序多项提案。PM 根据用户原话判断动作、对象、条件、拒绝及撤回。Harness 核对真实用户事件、冻结提案和消费记录，不使用固定中文口令判定意图。PM 填写的目标不能消除等待或事先确认的要求。原件保持不变。重提同一提案可复核原决定，其他对象不能沿用。可选的[原生问答](../lib/hosts/native_questions.py)仅识别 Codex 同步调用和可核实的单题回答，核对问题、选项、调用 ID、提案和本轮身份。没有可靠来源的宿主继续用原生用户文本。

[原生 PM 输入](../lib/hosts/pm_inputs.py)核对当前项目、宿主身份及输入顺序。[决策绑定](../lib/harness/dispatch/native_evidence.py)关联提案和可信事件。提案按任务 ID 和归一化目标保存各字段摘要。更换原生事件、重命名任务 ID 或改成批量提交仍要检查已知范围。0.4.4 已退役 0.4.2 之前的旧账本与离线任务池兼容层，新立项和恢复统一基于 PM 私有计划与[共享非文件保护](../lib/harness/dispatch/write_guard.py)。

[派发容量](../lib/harness/dispatch/admission.py)由宿主分配，旧的剩余名额字段不再参与计算，只有明确的项目上限参与判断。Claude 用一次父日志读取关联 Agent 与 SendMessage，PreToolUse 可提前拒绝明确偏好冲突。最终验收复核完整回合及所选命令组中每个调用与原始结果的一一对应关系。详细限制见[架构精简记录](plans/workflow-closure.md#架构精简源码实施与复核)。

[宿主实例适配](../lib/hosts/native_generation.py)从宿主原件提取回合、身份、权限和工具回执，过滤无关进度与思考正文。[工作流核验](../lib/harness/dispatch/session_native.py)依据本次角色绑定核对来源、数量和顺序。必需 Skill 明确失败时丢弃该文件的分段进度并保留失败次数。Reviewer 声明使用的 Skill 必须先于验收命令读取完成。

[命令回执](../lib/hosts/native_tools.py)统一核对两端的调用关联、命令顺序、工作区和退出结果。显式提交和自动采集共用一套选择规则。最终交付回合内重复执行时，只有每组都按批准顺序完整成功、有独立的原生完成证据且彼此不重叠，才选择最后一组。单命令重复还须证明不同的原生进程边界。任一组失败、不完整、顺序错误或归属不明时拒绝，禁止跨回合拼接。仍须核对完整输出、轮询链和调用编号冲突。当前代的停写检查、最终回合的命令筛选和已落盘单份原件的复验各有独立的证据范围。发布前核对整批原件的顺序、路径及摘要，发布后按项目身份重新打开文件，逐字节比对同一批已验证内容。此处无需再次遍历宿主事件。后续交付、重审和联合验收仍独立核对当前文件与原件。

[工作区检查](../lib/harness/dispatch/session_workspace.py)在同一次快照内合并嵌套目录扫描。共享路径只核对受保护的目标、输入和物理节点。隔离路径在绑定、只读咨询、并行和 QA 时检查原件与隔离副本。Hook 与合入使用一致的可写路径判断。合入前后分别核对副本内容和节点身份，不跨阶段复用旧快照。详见[第二轮架构精简](plans/workflow-closure.md#第二轮架构精简)。

[第三轮专项](plans/workflow-closure.md#第三轮-token-与执行效率专项)将核验材料与激活消息分开。[角色激活](../lib/harness/dispatch/session_roles.py)仍核对角色、共享选择规范和 Skill 的完整内容与来源。消息保留完整角色、通用条款、分组和文件入口。只推迟已知的专项说明，保留跨栈触发与例外，标题无法唯一定位时回退全文。所有必需 Skill 在实例内分别读取，命令与结果逐条核验。普通参考批读不能替代这些回执。

[P2 收口](plans/workflow-closure.md#p2-与剩余效率收口)允许常驻 Codex 客户端按子线程和回合接收原生完成事件。模型省去重复等待，授权、绑定与验收仍由现有流程判定。未接入事件的客户端沿用原等待路径。断线停止使用单一实例的原工作区和权限，校验物理目录身份与原生历史。常驻并行派发仍支持多个不同工作区。

PM 收到宿主通知后核对原件，只等待尚未返回的目标。可选调度视图保留每项任务、依赖、保护、阻塞和待审批信息，省略部分绑定细节。它只影响输出，不参与授权和恢复判断，也不引入新的任务登记或状态缓存。

## 宿主与工作流的边界

**统一工作流和源码，宿主、运行时和数据各自独立。** 这条原则适用于 Codex 和 Claude Code 的插件设计与后续升级。

[PM 权限检查](../lib/harness/dispatch/session_pm.py)复用当前计划、实际绑定、文档基线和文档代次。[插件分派](../plugins/source_pack.py)和 [Playwright 入口](../lib/skills/playwright_runtime.py)在执行前核对受管上下文。宿主身份信号及插件数据根中的同项目登记用于限制执行，不能借此授予权限。省略 `--session-data` 不会解除限制。Claude 专用 PM 另经现有 PreToolUse 核对启动身份和具体工具参数，普通主会话不继承该拦截。Codex 只注册 SessionStart 和 Stop，无法统一阻止通用 Shell、编辑器或浏览器操作。静默 Stop 不释放保护、不代签 QA。受管结果检查按任务返回，不能替代请求级联合验收。

| 责任 | 归属 | 升级时保持的约束 |
| --- | --- | --- |
| 用户需求、适用方案、分级、任务拆分与业务确认 | 用户决定，PM 解释和调度 | 用户原件、范围、修订和已消费的授权必须关联。PM 负责长期文档和最终汇报 |
| 实施方法、自检、设计和工程取舍 | 受派专业角色 | 按批准范围和项目规范实施，提供交付快照和真实自检结果。开发自查不能替代独立验收 |
| 业务质量、缺陷、验收覆盖与跨模块影响 | 独立 QA | 审核人亲自检查已冻结的交付。单项和联合审核分别核对范围与证据，审核人不得修改交付 |
| 状态迁移、依赖、资源占用、证据关联和中断恢复 | Harness 工作流核心 | 核对身份、授权、当前代次、交付版本、逐项结果和必要原件。普通对话不授予权限。无法证明停写时保留保护 |
| 工具事件、原生身份和执行结果的格式转换 | 对应宿主的适配代码 | 区分命令结束、结果可用和可以解除写入保护。保留核验依据，调度算法及展示文案不作为业务标准 |
| 会话、Agent、模型、并发上限、沙箱、工具授权、Hook 信任 | 各自宿主 | 按原生能力执行。插件不能自授权限，不能以自动化为由跳过确认 |
| 安装包、升级、回滚、任务原件、占用和回执 | 各自插件数据目录 | 宿主适配层确定数据根。共用源码只处理本端上下文，不查询另一端或启动跨端协调服务 |
| 设计、开发、自查和评审知识 | 项目规范、已提供的插件与 Skill | 先选适用能力，再按任务读取必要章节。保留证据引用，避免全文重复注入 |

职责变更按[验收要求](plans/workflow-closure.md#harness-职责收缩的验收要求)逐项核对。遇到阻塞时先区分执行未完成、材料缺失和确认存在业务缺陷。前两者保留仍有效的交付，按原授权补证或恢复。独立 QA 指出实际缺陷后，PM 再安排相应范围的整改。若交付版本、依赖或授权范围已经改变，须重新核对受影响的证据。

Codex 采用宿主注入的 `PLUGIN_DATA`，Claude Code 采用 `CLAUDE_PLUGIN_DATA`。按物理包身份选择变量。若普通工具进程缺少 Hook 环境，沿用本次会话提供的定位信息并核验项目及来源。路径缺失、身份不符或原件无法验证时应给出可执行的诊断。禁止猜测路径或回落到共享池。

同一物理项目仅对独占的非文件资源仲裁。原生会话与凭据不跨宿主转移。安装、升级和卸载的影响范围见[插件手册](../plugins/INSTALL.md#用户级运行时)。

### 宿主事件的使用范围

安装验收由维护端检查 App Server 的 Hook 发现结果和实际完成通知。日常派工沿用宿主原生会话。两者不互相授予权限。任务状态与交付只由原计划及对应的证据推进。

在[原生事件结算模块](../lib/hosts/native_processes.py)中，工具配对、进程结算、文件变更与 Codex 可见 Skill 读取共用配对状态。只有单一可归属的原生命令、正确目录及一致的可见内容才能确认该读取。原生记录冲突时禁止从脚本文本补推。缺少相应结构化事件的旧会话仍可使用原有字面量路径核验。验证命令、退出结果、角色身份和独立验收分别核实。当前仍需读取原生会话记录，安装事件无法单独证明这些事实。

### 独立审核与宿主权限

进程退出、取回剩余输出、验证成功和代理停止是不同的事实。进程退出后，同回合中穿插的通知不能代替取回输出。只有已追踪进程的退出证据可以解除相应等待，进度摘要不能证明验证成功。独立审核的文件变更检查复用同一次工具核验。进度查询用 `read --compact session-view`，声明最终结果前另行检查当前证据。

从 0.4.5 RC5 起，Codex 和 Claude 决定工具执行、审批与沙箱。派发结果中的 `permission_scope.read_only` 只表示审核人和咨询人不得修改交付物。共享审核直接沿用原 PM 和工程根。隔离副本及浏览器临时目录仍可按需使用，插件不设置宿主权限策略。

Harness 核验绑定、目录、原生写入记录、已批准的验证命令和未改变的交付范围。验收时复核文件与 Git 基线。宿主允许工具调用不代表该调用可以作为验收证据。这些核验只能阻止不合格的验收，不能作为文件系统隔离，也不能保证观察到所有瞬时副作用。

## 模块与目录

### 运行时入口与实现

| 事实来源 | 解析或决策入口 | 核心保留的检查 |
|---|---|---|
| 用户输入和确认 | [原生输入](../lib/hosts/pm_inputs.py)、[问答格式](../lib/hosts/native_questions.py)、[业务确认](../lib/skills/business_confirmation_policy.py)、[例外规则](../lib/skills/exceptional_confirmation.py) | 可信来源、本次方案与范围、确认是否仍有效 |
| 专业分工和必读材料 | [宿主角色定义](../lib/hosts/role_definitions.py)、[咨询要求](../lib/skills/consultation_policy.py)、[参考资料选择](../lib/skills/reference_selection.py)、[材料读取证据](../lib/skills/bound_skills.py) | 角色身份、代次、批准范围和材料凭据是否匹配 |
| 自检和独立审核 | [原生实例](../lib/hosts/native_generation.py)、[工具证据](../lib/hosts/native_tools.py)、[文档操作回执](../lib/hosts/document_receipts.py) | 执行者、交付版本、命令、证据和验收项的关联 |
| 设计与文档 | [原型交付要求](../lib/prototype/delivery_contract.py)、[文档决定](../lib/documents/document_projection.py)、[文档收口](../lib/documents/closeout_projection.py) | 适用的确认、交付范围、变更和审核是否齐备 |
| 私有文件 | [私有文件访问](../lib/runtime/private_files.py)、[记录读写](../lib/runtime/record_io.py)、[范围字段](../lib/runtime/scope_fields.py) | 当前计划归属、状态提交、容量边界与历史恢复 |

维护入口见[核心边界回归](../tests/harness/dispatch/test_core_boundaries.py)。跨组件调用应指向实际负责的模块。保留旧导入路径时只做兼容，不同时维护两份策略。

插件的 [helper 清单](../plugins/source_pack.py)使用五条根层命令路径。任务图、派发准入、Agent 续用与持久池分别进入 [任务图](../lib/harness/task_graph/)和[派发](../lib/harness/dispatch/)；项目文档检查进入[文档模块](../lib/documents/validate_project_docs.py)。直接脚本与插件调用共用对应实现。

插件和独立配置包共用同一份[解释器选择逻辑](../lib/python_runtime.sh)。它先校验显式指定的 Python，未指定时在 PATH 和可发现的 Homebrew 安装中按实测版本选择可用解释器，探测过程不读取调用方的标准输入。公共数据结构与派发类型分别定义于 [task_graph](../lib/harness/task_graph/model.py) 与 [dispatch](../lib/harness/dispatch/admission.py)。跨模块文件访问和插件来源检查位于 [runtime](../lib/runtime/)，视觉确认与原型评审位于[人工确认](../lib/harness/dispatch/session_confirmation.py)与[原型评审](../lib/documents/prototype_review.py)，会话交付与验收位于 [Harness QA](../lib/harness/qa/)，工作树配置校验位于[交付策略](../lib/delivery/worktree_policy.py)。

### 平台插件与构建

每个宿主的清单、Hook 与接入说明集中在 [platforms](../platforms/)。三端共用的插件入口在 [plugins](../plugins/)，流程与协议归 [product](../product/)，七个角色的职责正文归 [roles](../roles/)。插件和 [Native Agent Config](../native_config/) 共用[版本源](../product/PLUGIN_VERSION)，分别打包。[组件描述](../plugins/maintenance/component.json)记录独立 ZIP 的摘要及发布状态。

[插件构建器](../packaging/build_plugin.py)选择宿主资源、共享规则与工具，生成对应的插件包。[插件入口](../plugins/source_pack.py)负责在指定项目目录调用许可的工具。Codex 角色说明、Claude PM 原稿和 AGY 插件说明保有原包内路径；需要回查物理源码时，使用成品清单中相应条目的 `projections[包内路径].source`。验证实际成品可从[解包测试](../tests/packaging/test_plugin_delivery.py)进入。

### 项目发现与上下文

模块识别和验证命令的推导由[项目发现模块](../lib/project/project_discovery.py)实现，具体项目样例见[项目发现测试](../tests/harness/project/test_project_discovery.py)。排查项目 ID 的生成与复用时，查看[身份初始化测试](../tests/harness/project/test_project_id_initialization.py)。核对交接中是否保留了命令参数、证据和工作目录时，查看[上下文测试](../tests/harness/project/test_profile_context.py)。

### PM 与任务交接

PM 按[业务确认规则](../product/WORKFLOW.md#business-confirmation-policy)核对目标和用户授权，使用[会话计划](../lib/harness/dispatch/session_flow.py)派发已就绪的工作。专业 Agent 执行修改和自查，独立 QA 通过[交付证据](../lib/harness/qa/session_delivery.py)核对实际结果。

### 专业角色与动态并行

[角色选择规则](../lib/skills/role_selection.py)按项目模块及可写范围提供专业分工依据。[角色绑定](../lib/harness/dispatch/session_roles.py)核验指定角色来源，按[宿主派发能力](../lib/hosts/dispatch_contract.py)关联实际模型与推理偏好。[角色与 Skill 对照](../lib/skills/role_skills.py)提供当前角色所需的技能清单。PM 根据宿主实际字段传入配置，并按本次绑定交接角色原文和技能路径。只有宿主原生记录和执行结果能够证明任务的真实进度。

并行工作分别占用可用名额和写入范围。空闲 Writer 的复用是一次新派工，仍须核实宿主、身份、角色、配置和工作区。复用期间禁止同一实例并发执行第二项委托。独立 QA 使用全新角色实例，验收后再由 PM 同步受控文档。

### 项目文档

[文档读取器](../lib/documents/context_read.py)按目标截取内容。[文档校验器](../lib/validate_project_docs.py)检查选定来源或查询引用关系。格式与验收范围由[文档管理主题](plans/plan-document-quality.md#需求与验收)维护。

[原生取证](../lib/harness/dispatch/session_auto_evidence.py)在已绑定实例最终回合中自动提取批准命令及结果，并与[会话交付](../lib/harness/qa/session_delivery.py)共用工作目录、原生事件来源与验收校验。默认恢复视图只给出当前任务及下一步，证据按需展开。

[文档投影](../lib/documents/document_projection.py)与[投影校验](../lib/documents/plan_projection.py)按项目适配器定位受控目录，核对本次实际变化。[记忆筛选](../lib/documents/knowledge.py)单独验证项目身份、来源与内容。筛选在本机完成，结果只供 PM 判断是否有可复用的事实。

### 原型反馈

反馈解析、评审准备与意见验证由 [lib/prototype/feedback.py](../lib/prototype/feedback.py) 实现。直接执行和插件 helper 均可使用[反馈命令](../lib/prototype/feedback_cli.py)。离线包 4 和活动评审 5 只使用带来源的上下文 4。旧包只允许通过显式指定的只读归档检查核验。[字节装配模块](../lib/prototype/review_assembly.py)负责当前离线包的装配。[评审模块](../lib/documents/prototype_review.py)读取项目与工具，按清单复核来源，并持锁发布不可变文件。

### 本机模型配置

[配置命令](../native_config/cli.py)是独立组件入口。[偏好模块](../native_config/preferences.py)处理调用偏好；操作流程见[原生 Agent 配置](agent-configuration.md)。

## 用户级持久存储

Codex 使用宿主提供的 `PLUGIN_DATA`，Claude Code 使用 `CLAUDE_PLUGIN_DATA`。从已验证的包确定宿主，禁止从项目路径、当前版本号或旧共享目录猜测数据根。插件安装目录只读。两个宿主各自保留以下运行时与任务数据。原共享池保留给旧会话收尾，不自动迁移、合并或清空。

| 根内位置 | 保存内容与权威 | 读写入口与隔离边界 |
| --- | --- | --- |
| `runtime/` | 本端生效指针、候选清单和按摘要保留的本端程序。 | [运行时存储](../plugins/runtime_store.py)只核验本端原件并原子切换。在办委托的原路径、版本、清单及启动资源摘要随指针保存。后续仅由生效包执行，执行授权、签收和租约各自独立核验。 |
| `workflows/` | 本会话的计划、隔离副本及交付证据 | 由当前 PM 按工程和会话身份管理。新格式须一并保留 `plan.json`、提交标记 `plan.json.committed` 和 `plan-objects/`，恢复时使用完整计划目录。 |
| `templates/prototype/` | 正式包的配对 `page.html` 与基础 `prototype.css`。 | [受管资源入口](../plugins/source_pack.py)从实际包核验并发布。共用设计入口按版本、成对字节摘要及当前来源定位，已有项目 CSS 优先。 |
| `prototype-reviews/` | 用户级不可变原型评审包及支持已发链接和回执的资料。 | [评审保存与核验](../lib/documents/prototype_review.py)按物理项目、请求、评审身份及来源字节定位。旧绝对链接和短引用仍依原项目与原包验证。 |
| `components/native-agent-config/` | 插件维护入口负责的组件库存、已核验制品与 registry。 | [组件库存](../plugins/maintenance/component_store.py)使用已钉发行版本、摘要和实际载荷核验。安装准备按原确认规则和原子发布合同执行。 |
| `state/native-agent-config/` | 插件自己启动的组件服务状态。 | [维护启动器](../plugins/maintenance/launcher.py)按宿主、组件版本和物理插件来源摘要分槽，以 `--data-dir` 对接独立组件。实际连接、锁、凭据依当前实例正常生成和验证。 |
| `templates/docs/` | 已有 PROJECT、PLAN、ARCHITECTURE、STANDARDS 通用 Markdown 起点。 | 同一受管资源入口按版本与实际字节验证。PM 在授权写入时选择所需模板，项目自行保存文档、填入事实并校验相对链接。 |
| `standards/docs/` | 从同一发行来源提供的通用文档撰写、索引、链接及验收更新规则。 | [文档资源入口](../platforms/shared/skills/xy-workflow/references/plan-lifecycle.md#定位通用文档资源)按实际需要独立准备规则组和模板组。规则分页从已核验的共享版本读正文，以对应物理包的逻辑路径解析相对链接。明确全文及新实例读取义务继续执行。 |
| `skills/` | 核验来源、版本、字节、许可证与通知后的可共享只读参考资源。 | 由固定 Skill 查询入口验证、分页和消费。原生发现、调用名、完整 Skill 正文、角色预载、Adapter 与脚本保持物理插件来源。共享目录不参与技能自动发现、执行或用户覆盖。 |

### 计划提交与回退

[计划存储](../lib/harness/dispatch/private_storage.py)负责事务和格式识别，[不可变原件](../lib/harness/dispatch/plan_objects.py)负责按内容保存和核对引用。读取方使用同一入口，避免把只有引用的提交记录当作没有任务的计划。

1. **读。** 没有新格式标志的旧计划仍按原结构读取，查看状态不修改文件。新提交核对格式、计划归属和校验值。只需要当前状态的查询可以跳过历史内容。完整恢复需要所有相应的历史原件。
2. **写。** 在原计划锁内准备所需的不可变内容。同一计划的相同内容复用已验证原件。先保存依赖，再检测基础提交是否已改变，最后原子替换 `plan.json`。发布前中断时，未引用的新原件不能改变已提交状态。
3. **保护。** 引用绑定计划位置和目录物理身份。原件缺失、损坏或归属不符时中止相关读取，不能重置为空任务。不要单独复制提交文件、移动原件目录或手工清理看似不再使用的内容。
4. **切换。** [运行时预检](../plugins/runtime_store.py)核实当前任务、联合审核、保护及目标运行时的读取能力。目标不支持当前格式时保留原运行时。读取旧格式的兼容性不代表旧版本能读取新提交。保留在途绑定和版本实体，禁止靠删除计划实现降级。

### 交付基线与受保护输入

[多仓库快照](../lib/harness/qa/session_repositories.py)按已批准路径追踪检出身份、引用、索引及文件差异。父仓保留子模块指针，子仓单独核对。隔离副本排除 Git 元数据。[联合验收](../lib/harness/dispatch/session_integration.py)从同一 PM 的请求成员派生只读范围，合并检查命令、审查面及 QA Skill，保留每批原始差异。共享模式在绑定和接收结果时均须复核输入快照。[逐项验收](../lib/harness/qa/session_acceptance.py)按各成员清单顺序核对本次独立执行的命令和结论。回执随当前请求保存，跨会话只共享独占资源状态。

[受保护路径](../lib/harness/dispatch/session_protected.py)从工程硬规则和明确声明的保护范围取证。每次立项核对当前项目规范、适用硬规则和明确批准的例外。历史路径登记不提供授权，也不阻塞新任务。

[人工确认](../lib/harness/dispatch/session_confirmation.py)将额外业务决定绑定到原生立项回复。原型在共享根完成受保护写入与静态核验，或在隔离副本核验后受保护落地，再进入 `awaiting_preparation`。PM 显式准备画布并打开当前评审，核对授权需求与原稿后冻结依赖，才进入 `awaiting_visual`。预览和确认都复核[当前评审绑定](../lib/documents/prototype_service.py)，确认绑定展示过的实例及交付摘要。已验收后无需维持服务。文档同步仍须核对受审需求、历史证据和获准的目标正文。只读复验核对全新 xy-qa 的绑定目录、只读权限和命令回执，终态 `reverified` 不授予写权或正式收口资格。只读咨询另走 `consulting → consulted`，复核实际阅读和工作区基线，既不申请写权，也不能满足实施依赖。

Codex 和 Claude 的 Stop 仅读取当前会话状态。保留未完成工作的独占资源及仍被引用的证据，不自动验收、解锁或回滚。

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

[会话验收](../lib/harness/qa/session_acceptance.py)把独立 QA 的回执绑定到当时的开发产物、方案和实际采用的依据。PM 需要在受审文档上补记验收事实时，[文档投影校验](../lib/documents/plan_projection.py)核对原稿、当前字节和可以修改的部分。[只读 Git 辅助](../lib/delivery/worktree_cli.py)为多仓库与共享基线提供统一读取。核查验收条目、规则路由与交付闭环，可分别查看[逐项验收](../tests/harness/qa/test_session_acceptance.py)、[规则路由](../tests/harness/qa/test_qa_rule_routing.py)和[会话交付](../tests/harness/qa/test_session_delivery.py)的回归用例。

[会话交付](../lib/harness/qa/session_delivery.py)核对当前修订、Git 与工作区基线、原生命令、独立复验和受控文档。只有符合本次审定范围的真实变化才能计入交付。验收后出现关联变化时重新核实，保留原有事实。

新生产任务统一冻结第 2 版非空 `acceptance_items`。PM 对照用户原话逐条列全独立条件，避免合并或遗漏。技术名称和路径中的符号不用于推断条件数量。单项可由立项入口生成，多项显式列出。并存的需求正文和清单由 PM 核实一致，独立 QA 复核覆盖范围。[逐项核验](../lib/harness/qa/session_acceptance.py)按冻结成员和条目顺序匹配原生 Reviewer 的 `acceptance_results`、观察结论和本次运行索引。单项须有唯一对应结果。单任务和联合复核各用自己的回执。业务结论由独立 Reviewer 判断。既有提案和在途任务按冻结时的版本及清单核验。

联合 QA 分开看成员的实施差异和合成的 `joint_baseline`。前者回答每位 Writer 改了什么，后者用于确认联合审查期间内容是否稳定。即使联合基线之后没有新增变动，仍要逐项复核成员交付并执行联合验收命令。

拒绝原因和通过结论共用逐行校验。只有完整、顺序正确且归属有效的结构化结果才能区分证据缺口和实现缺陷。`UNCOVERED` 需要说明未覆盖原因。缺失原因、错误成员或无效执行索引等不完整报告进入 `review_rejected`，保留当前交付，由 PM 核实原因。补充证据后仍须取得有效的独立审核结论。

文档同步对照原主题的历史交付段落、验收行和当前验收摘要。普通导航追加链接后，去掉对应新增行应能还原原文。架构实质变化在提案时提供单独的目标正文，获批并经独立复核后按摘要核对。不得借索引更新改写架构说明或已有主题。

### 从插件读取一个项目文档章节

1. PM 指定项目物理目录、项目内文档和目标章节。平台通过[插件入口](../plugins/source_pack.py)的 `helper --project` 派发请求。
2. [文档读取器](../lib/documents/context_read.py)定位标题和范围，输出可继续读取的位置。读者按问题选择子节。
3. 修改该主题后，PM 用[文档校验器](../lib/validate_project_docs.py)检查来源中的文件与章节链接。读取边界的回归用例位于[文档读取测试](../tests/documents/test_context_read.py)。

### 同版本升级中的原生交付

Codex 和 Claude 的旧激活文件只能来自本端保留清单。按唯一策略路径核对旧安装、角色与 Skill 原文，再用已核实的目录重建整份激活内容。Claude 还须匹配原始绑定摘要。Codex 的正式交付继续核对原线程、命令、实际读取顺序和完整文件内容。旧原型仅允许迁移完整匹配的内置校验命令，不能借此改写业务检查。相关测试见 test_session_shared_authority、test_session_receipts、test_runtime_store。

### 跨宿主历史原型与浏览器复验

原型入口按物理项目身份定位。默认只匹配当前宿主及同一用户的另一个官方插件数据根，显式选择的私有根优先且排除其他根。项目链接本身不能授权读取任意数据目录。原挂载、项目 ID、目录摘要、已登记工具清单及 viewer 字节全部核验后，准备、评审服务和历史离线包使用原根。短反馈引用只定位精确请求和修订，跨根歧义要求选择原根。`XY_WORKFLOW_PROTOTYPE_DATA_DIR` 是客户端启动时对已授权历史根的显式选择，测试不通过修改项目适配器来指定用户私有数据目录。

Codex 共享 QA 使用宿主原生只读权限。只读环境需要浏览器写临时 profile 时，可用隔离 Reviewer 的原生 per-turn sandbox，只给该验收副本和专有浏览器 scratch 权限，排除默认临时目录写权限。原项目及交付证据不变，验收命令独立重跑，补充浏览器观察保留实际执行事实。Claude 仍通过角色职责限制保证共享 QA 不具备业务写入和越权执行能力。PM 普通资料读取、工具发现、Agent 展示名称与后台调度由宿主管理；受管角色、批准范围、启动身份、已结算原件和验收仍由业务层核对。

新建 Codex 共享及带浏览器 scratch 的 Reviewer 使用原生 `approvalPolicy: never`，由宿主拒绝权限提升，并回验实际回合。普通原生工具及并行批量调用无需再分类，Reviewer 仅能向原 PM 回报。历史 on-request 回执保留可证明无提升的字面单命令及批量读取兼容路径；不从脚本结果推测权限，也不能因成功退出替代必读、独立命令和验收原件。
