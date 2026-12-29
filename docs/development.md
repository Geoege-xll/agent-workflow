# xy-workflow 开发手册

插件与 Native Agent Config 只从 [product/PLUGIN_VERSION](../product/PLUGIN_VERSION) 读取版本。文件使用 ASCII 编码，格式为 `X.Y.Z` 或 `X.Y.Z-alpha.N`，以单个 LF 结尾，最长 100 字节。两种 ZIP 都在同一路径保留原文件。独立组件继续单独安装和校验 CLI、服务协议。正式发行使用通过 CI 的原始归档。[发行记录](plans/stable-product-release.md)

薄启动器向独立组件传入 `--preparation-source`，使用随插件固定的组件版本和摘要。[组件描述](../plugins/maintenance/component.json)

## C+ 源码开发入口

[0.4.5 发行说明](releases/0.4.5.md)保留历史验证范围。0.4.52 开发版按[七项职责与四项原则](plans/workflow-closure.md#0452-七项职责与四项原则的验收要求)核对。正式插件通过 `published` 描述绑定独立组件的下载地址和 SHA-256。离线使用前按组件描述核对归档摘要。以下源码回归使用临时工程和原生格式夹具。它们无法证明桌面、CLI 或常驻服务已经实际交接权限。

按[独立复核整改条件](plans/workflow-closure.md#044-独立复核整改)在仓库根用 Bash 分组运行。部分历史用例在临时 Git 仓库构造索引。原型测试需要 Node 和本机回环服务。各组与完整发行验证的范围不同。

```bash
# 派发、在途兼容和物理路径保护
bash scripts/test_workflow.sh \
  tests.harness.dispatch.test_{session_flow,session_native,session_receipts,session_roles,session_workspace,write_guard,shared_workspace}

# 授权、历史文档与原型交付
python3 -B -m unittest \
  tests.harness.dispatch.test_session_{authorization,inception,protected,shared_git} \
  tests.prototype.test_prototype_adapters tests.harness.qa.test_session_delivery
python3 -B -m unittest tests.harness.dispatch.test_session_confirmation

# 更完整的原型与上游回归，按实际条件另行运行
python3 -B -m unittest tests.prototype.test_prototype_{workspace_runtime,file_entry,workspace,live,server}
env npm_config_userconfig=/dev/null npm_config_offline=true npm_config_update_notifier=false \
  python3 -B -m unittest tests.prototype.test_prototype_{fingerprints,feedback,review} \
  tests.harness.dispatch.test_write_guard tests.harness.contracts.test_task_assessment

# PM、共享交付、逐项验收、规则与文档
bash scripts/test_workflow.sh \
  tests.harness.dispatch.test_{session_pm,document_projection} \
  tests.harness.qa.test_session_acceptance tests.harness.hosts.test_claude_authorization \
  tests.harness.contracts.test_{rule_boundary_contracts,workflow_authorities} \
  tests.packaging.test_source_freeze \
  tests.harness.runtime.test_selected_skills.SelectedSkillsTest.test_playwright_launcher_forwards_only_fixed_entry_and_environment \
  tests.harness.runtime.test_selected_skills.SelectedSkillsTest.test_playwright_native_worker_keeps_host_permissions plans
```

#### 交付保留范围与项目清理回归

```bash
python3 -B -m unittest -v tests.harness.test_452_cleanup_boundary
```

定向测试经过双宿主 Harness CLI、旧冻结证据和新 `acceptance_paths` 合同、独立审核及关闭、维护只读预览和变化拒绝。三份归档的既有原预检或历史等价报告可通过 `--archive-equivalence-from-receipt TASK RECEIPT` 复用定位，一次报告读取原审核摘要和等价事实；错误宿主、项目、PM、修订、缺失映射及其他任务的冻结证据仍严格核对。仅在有此次历史原件读取授权时，显式以 `XY452_REPLAY_PLAN` 指向获准读取的原始 `workflows/<标识>/plan.json` 绝对路径并指定私有 `TMPDIR` 运行同模块；验证原件后，在临时副本删除、恢复、篡改并对比旧两次查询与新一次报告的实际归档读取次数，原计划不写入。普通回归无需任何历史私有材料。

| 排查阶段 | 对照原件与恢复动作 |
|---|---|
| 安装与来源 | 核对客户端版本、实际缓存、官方 Hook 信任和 Harness 的 `read source`。客户端安装不会自动切换已登记的活动运行时。两端分别按[运行时预检与切换](../plugins/INSTALL.md#用户级运行时)核验清单和回滚来源。同版本更新后仍须比对缓存与 ZIP。 |
| 单项和联合 | 新主题的 `drafts` 位于单项规格顶层，需单独冻结确认。后续同请求任务用 `request_id` 关联，避免重复声明相同文档。仅普通且可共用一个决定的任务使用批量提案。 |
| 停写和直接交付 | 区分已登记的业务结果和实际资源占用。以当前交接和宿主事实核实停写或从未派发，保护仍有冲突的资源。 |
| 目录移动 | 对照原工程节点、申请路径和当前项目子树。分别测试独立兄弟目录与移入嵌套仓库，后者仍需保护同一冲突 DDL。 |
| 命令回执 | PM 用 `session-deliver` 登记实际交付。开发者与独立审核人分别执行批准的检查，使用 `auto_evidence: true` 或手动 `runs` 登记真实回执。 |
| 独立 QA | PM 用 `session-review` 登记实际 `verdict` 与 `report`。联合审核用 `session-integrate`，覆盖每个成员和跨模块行为。 |
| 独立审核补证 | 先登记真实 FAIL。普通开发项仅缺审核材料且原交付仍有效时，在联合审核和文档同步前可用 `write session-retry` 传 `{"id":"A","review_only":true}`。使用实际任务 ID。新 QA 须复核上一代异议、适用规范和投影前文档基线，重新核实每一项目标。代码缺陷仍须返工。 |
| 提案与授权 | 单项用 `id`、批次用有序 `ids` 定位提案。每次新登记都附上覆盖该范围的 [`decision`](../platforms/shared/skills/xy-workflow/references/runtime-records.md#confirmation-and-reverification)。PM 可引用原始明确委托，无需用户重复表态。保留条件和排除项，暂缓事项保持待定，拒绝和撤回的来源不得再次消费。高影响操作和架构正文分别核对适用批准。 |
| 启动与绑定 | `session-start` 交接任务，`session-bind` 关联宿主实际身份。共享根省略 `isolated_workspace`，保留显式隔离。 |
| 修改与验证 | 新 Writer 在原生工作区修改并验证，按任务 ID 交付，独立 QA 核验实际改动与原件。旧补丁绑定沿用原始提交、应用和验证协议。 |
| 失败与停止 | 核实原任务、交接标识、实际改动及冲突。只在确认安全时释放对应占用，旧回执不能解除新保护。 |
| 文档与汇报 | PM 在独立 QA 后决定验收，按需用 `session-documents` 登记范围，以 `read session-pm-check document TASK PATH` 核对原件，完成同步后决定 `session-close`。咨询和复验不能关闭开发。 |

返回 `status=stopping`、`resource_pending=true` 时，`recorded_status` 表示已登记的业务结果。保留原件和相关保护。PM 核实宿主已停写或从未派发且无冲突后，可用 `session-stop` 携带 `release` 续接，`marker` 取当前交接标识，`evidence` 写明实际依据。无需重复交付或审核，释放保护不改变原结论。

`read session-pm-check report TASK` 只读查询历史结果。当前文件、缓存或环境的变化不改写已关闭记录。明确要求复验当前版本时单独发起。

[Codex 共享交接](../platforms/codex/references/pm-integration.md#concurrent-writers-on-one-codex-pm)按宿主能力选用原 PM 的 app-server 或 CLI 通道。按实际字段使用 `fork_context=false` 或 `fork_turns=none`。原生身份与 SessionStart 记录必须匹配。重装后先由同一 PM 触发 SessionStart，旧定位仅用于查看同一工程和数据目录的会话，写入使用最新定位。

[Claude 共享交接](../platforms/claude/references/pm-integration.md#workspace-and-handoff)使用专用 PM 和新的命名实例。宿主决定权限和工具调用。审核人保持交付物只读并独立验证。共享原型从 `read permissions` 返回的 `claude_prototype_prefix` 取得解释器和脚本前缀，再按所选 adapter 和页面补齐参数。

共享原型在受管写入后对实际页面执行 `--standalone --json --page` 静态验证。沿用所选 adapter，保留既有受管挂载并核查依赖。`--writer-copy` 仅用于显式隔离。准备、反馈与返工仍核对当前原稿、实例和修订。旧页已有本地改动时，不能绕过共享写入的原文保护。

正常共享派发由已绑定的开发代理直接修改并验证。写前检查最新文件、Git 暂存区和 HEAD，保留用户未提交的内容与删除。相同路径不自动互斥，冲突 DDL 等独占资源仍须错开。旧版补丁交接仅适用于其原有在途合同，不能把历史补丁作为新任务的交付入口。中断后保存原件并核对现状，禁止超时解锁、自动回滚或重放。

新生产任务由立项入口设置 `acceptance_version=2`，调用方不得指定版本。省略 `acceptance_items` 时入口从 `acceptance` 提取并冻结完整清单。多个验收点建议每行写一项。显式列表须完整且顺序一致。PM 按业务含义区分条件，入口只按明确换行提取条目。

每项都须有独立 Reviewer 的[逐项回执](../platforms/shared/skills/xy-workflow/references/closeout.md#individual-acceptance-items)。核对 `report.acceptance_results` 中的任务、条目、实际观察和本次运行索引 `run_index`。未标版本或版本为 1 的在途任务沿用原合同。

要更新架构正文时，将实际 adapter 对应的 `ARCHITECTURE.md` 列入 `affected_features`，在 `drafts` 中提供该路径的目标全文。用户明确批准该正文与范围后，`session-authorize` 随 `decision` 提交提案的 `architecture_decision`，独立 QA 核对同一目标摘要。仅新增导航时使用已核验主题的相对链接。需保留旧交付和验收原文，另段补记新交付，不把运行日志写入主题。

[第二轮精简](plans/workflow-closure.md#第二轮架构精简)提供精简的 PM 回执。已核实的 `--session-data` 和 `--pm-id` 之后、`session-start` 或 `session-bind` 动作之前可加 `--compact`。用完整视图核对遗漏的任务信息。

[0.4.4 受管交接](plans/workflow-closure.md#044-受管取证与失败恢复)支持 Codex 仅使用 CLI 的调用者在启动、绑定、受管应用补丁和联合验收的启动或绑定前使用 `--compact --launch-transport cli`。当前授权采用原提案摘要和对应决定。批量提案保留批准顺序的 `ids`。

Codex 长会话优先保持同一官方客户端和原 PM 的活动连接。已有 app-server 客户端在同一线程逐轮使用 `turn/start`，仅在真正断线时恢复。CLI 单次执行仍可使用原来的 resume 路径。不得跨线程复用身份、授权或回执。收到 SessionStart 后先核对入口、项目根和原记录。

使用宿主原生压缩后，先核对原 PM 的状态与锁，缺失或冲突时恢复完整视图和必要原件。不要把压缩摘要当作授权或 QA 回执。避免为单次状态查询主动压缩。测量时单列压缩回合、首次恢复与后续稳定回合，按线程和响应 ID 去重，统计输入减缓存输入，避免累加 CLI 历史总量。实测见[受管取证与失败恢复](plans/workflow-closure.md#044-受管取证与失败恢复)。

Claude Code 压缩后核对原任务、决定来源、授权范围和撤回情况。QA 可复用已核实且未变化的材料，缺失部分按实际需要补齐。

并行派发时，`host_available_subagents` 填宿主此刻报告的空位。Harness 会扣除仍处于 `starting` 的预留。尚未真正创建实例时不要手动再减一次。已绑定实例占用的槽位以宿主实际空位为准。遇到容量不足，先核对已有实例和真实空位，保留已排队任务。联合验收的 `--compact session-view` 只展示与普通绑定相同的身份字段。查看完整 Skill 配置、原件及联合验收范围时用完整视图和绑定交接。

模型和推理强度以宿主实际报告为准。缓存通知或偏好设置不能证明已生效，也不授予业务权限。

共享 Writer 的执行与交付分别计时。按实际工作区、任务和实例核对并行结果，超时或通知不能代替交付。

Claude 的专用 PM 在有活动任务且宿主延迟加载通信工具时，可用精确的 `ToolSearch` 参数 `{"query":"select:SendMessage"}`。结果数量由宿主管理，可省略或传入正整数 `max_results`。该查找不授予发消息权限。Claude 原型检查命令从已验证的插件环境固定数据根，子代理无需猜测或自行导出变量。跨宿主续作须使用同一可信交付根。可根据实际项目挂载核验另一官方历史安装名；任意其他数据根或与明确选择不符的挂载仍拒绝读取或迁移。

专项复验可运行 `python3 -B -m unittest tests.harness.dispatch.test_compact_handoff tests.harness.dispatch.test_shared_workspace tests.harness.dispatch.test_session_shared_authority tests.harness.dispatch.test_session_native tests.harness.dispatch.test_session_pm`。

[第三轮专项](plans/workflow-closure.md#第三轮-token-与执行效率专项)还支持在已核实的身份参数后使用 `--compact session-view`。该只读视图标记 `compact=true`，保留所有任务及阻塞，只投影当前绑定的角色、标记、实例、线程、工作区、种类与复用状态。原件核查、冲突处理和恢复仍使用默认完整回执。比较真实用量时按 Codex 线程与响应 ID 去重，对照每个线程的终值。Claude 恢复会话只取最后的累计 `modelUsage`，不要累加中间快照。

支持原生完成事件的 Codex app-server 客户端可使用 `--native-events`。按实际容量派发独立任务，核对各自的工作区、实例及真实结果。中断后只续接未完成部分。详见 [Codex PM 约定](../platforms/codex/references/pm-integration.md#native-completion-events-and-recovery)。

保留 0.4.3 [原型交付专项](plans/workflow-closure.md#043-统一原型交付与独立评审)。运行 `bash scripts/test_workflow.sh tests.harness.dispatch.test_session_confirmation tests.harness.qa.test_session_delivery tests.prototype.test_prototype_server tests.prototype.test_prototype_file_entry tests.prototype.test_prototype_live tests.prototype.test_prototype_workspace_runtime` 复核确认、回填、真实评审服务及交付交互。回环测试使用临时工程。浏览器实测须有明确授权。

[双宿主隔离验收](plans/workflow-closure.md#043-双宿主隔离实战验收)先核对实际加载的版本、角色与会话记录。Codex 0.179.0 仅覆盖旧插件的启用项仍可能收到旧版启动指令。仅在独立验收进程中隔离旧插件和钩子，显式指定候选角色与 Harness 时应单列结果，不能据此认定正式插件会自动加载。Claude Code 使用隔离配置与 `--plugin-dir`，沿用宿主给出的插件数据目录。不要手动覆盖该目录或借用其他项目的定位记录。

按[派发协议](../platforms/shared/skills/xy-workflow/references/dispatch.md)交接当前范围、修订、工作区、适用规范、验收条件和证据位置。大型单项及联合 QA 可按交接索引定位原始仓库、成员差异和检查回执。核对实际交付与原件，保留私有材料的访问边界。核对反馈时使用同一项目、请求和存储位置，先校验当前稿，再交接精简意见。整改后重新准备并预览新稿，保留原意见与原授权边界。用户对实际页面明确批准后方可登记视觉验收。

新建临时工程时，按[项目索引模板](../templates/docs/PROJECT.md)将进行中的主题链接放在 `## 主题目录` 下。尚未交付的原型只写目标路径，交付后在验收段补充实际链接。提案前核查生命周期字段、主题目录和当前链接，把“等待确认”等过程状态留在主题文档。若已有索引记录会随交付改变，立项时将索引纳入文档更新范围。回填时分别核对主题阶段、已验收版本、批准依据和验收证据。原型确认不改变主题阶段，也不扩大已批准的写入范围。关闭后按实际工程根复核保护释放。

[同一候选复核](plans/workflow-closure.md#043-安装前最终稳定性复核)比较归档清单、实际缓存与插件来源。Codex 分开检查官方插件发现、两项 Hook 的信任和原生完成事件，以及专业角色的实际注册与绑定。使用官方 `/hooks` 逐项审阅。常驻客户端只向原 PM 传递 `app_server_turn`，保留返回的工作目录和工作区根。不要把主工程的写入范围传给设计实例。对两轮分别核对实例、工作区、新激活标记和完整交付回执。

复用符合条件的空闲设计实例时，核对原授权、依赖和实际工作区，重新交接当前范围、模板与整改意见。保留原目录及已有修改。复用失败先核对实际状态，避免重复派发。

复现中断时只在隔离目录使用测试账本。分开验证保护登记前后和停止核验通过后的释放边界。确认重启后不会重复解锁，且其他写入者、新代次和未确认停止的任务仍受保护。实际工程出现历史工作目录漂移时，应保留原始记录和保护，在独立工程复验。不要改写停止回执或手动删除共享账本。

首次原型交付沿用[计划模板](../templates/docs/PLAN.md)。已验收版本为 `none` 时，普通进展说明放在恢复入口，等有真实批准依据与验收回执再补证据章节。Claude Code 设计实例读取参考资料时，由 PM 核对候选文件路径，交给实例使用 `Read`。只让实例运行已批准的验证命令。Codex 在隔离配置中使用命名角色时，除定位客户端配置文件，也需核对宿主配置根下 `agents` 目录的角色实体与候选模板一致。

0.4.2 冻结期曾对照[前轮基线](plans/workflow-closure.md#最新候选优化专项)验证本轮最新候选，已进入[本机双宿主安装验证](plans/workflow-closure.md#双宿主安装验证)，不扩大到跨版本测试。参见[安装前源码审计](plans/workflow-closure.md#042-安装前源码审计)。核对双端分发可运行 `python3 -B -m unittest tests.packaging.test_source_freeze`。它在临时目录构建 ZIP，独立核对包内文件、导入依赖和来源摘要。比较测试登记时分别使用 `bash scripts/test_workflow.sh --list current` 和 `bash scripts/test_workflow.sh --list full`。省略 `--list` 会执行包含构建与候选步骤的测试。

选择纯源码用例前还需检查基类、初始化、共享夹具和间接调用。`tests.native_config.test_version_view` 通过 `RuntimePair` 构建、解包并激活隔离候选，只能在允许候选验证的阶段执行。

参见[真实宿主专项](plans/workflow-closure.md#真实宿主兼容性专项)和 [Claude 会话设置](../platforms/claude/references/pm-integration.md)。使用真实进程的在途升级测试为 `tests.packaging.test_inflight_upgrade`。系统不能确认进程占用时应保留旧包，不能据此宣称清理通过。

复验[受管交付](plans/workflow-closure.md#双宿主受管写入与真实交付)时，分别使用 [Codex 恢复参数](../platforms/codex/references/pm-integration.md)和 Claude 专用会话参数。隔离测试只授予当前副本。Codex 长正文同时预留外层和命令输出额度。向执行者说明可读的同包规范引用。独立 QA 使用不同实例和副本，分别核对落地内容、命令原件、最终状态和共享保护释放。

[安装前综合验收](plans/workflow-closure.md#安装前综合验收)核对实际任务归属、交付、独立复审与 PM 验收。验证并行时核实工作时段。Claude CLI 测试使用同一隔离配置及插件数据根。启动结果不明时先核实实际创建及资源占用，遵守宿主权限。

复核 Codex 调度成本时，保留同一原生 PM 及其直接子线程。分别统计从会话创建和首个明确委托到最终状态检查的时间，按原生响应 ID 去重。重新启动、等候和补证都计入，记录缓存命中与非缓存输入。只批量处理已经就绪且互不依赖的结果，每个状态变更保留独立调用与回执。需要人工决定时核对原提案和相应用户输入。文档同步和原始证据核验不能合并省略。

隔离回归在临时目录验证版本页与运行时存储，使用独立配置、插件数据和测试工程，不写入正式安装。本机安装验证单独执行，必须区分固定插件入口和受管运行时。记录清单摘要、之前版本和在途任务，先预检再激活，保留回滚来源。真实 CLI 登录验证与隔离配置发现分别记录。只核对本轮父子线程的角色、回执、模型和强度，未报告的字段保持未知。检查同一消息分段回执时须保留工具调用和原始事件。构建期间冻结来源，校验七份 ZIP 及清单；构建通过不会自动写入运行验收。禁止提交时连同在临时仓库创建提交的夹具一起排除。

先读[开发计划](plans/workflow-closure.md#c-会话内多任务并行与跨会话文件保护)和[架构说明](ARCHITECTURE.md#c-会话调度)。以下源码回归使用临时项目、隔离存储和宿主格式日志，不启动真实客户端。

```bash
bash scripts/test_workflow.sh tests.harness.dispatch.test_session_inception tests.harness.dispatch.test_session_confirmation tests.harness.dispatch.test_session_protected tests.harness.dispatch.test_session_authorization tests.harness.dispatch.test_session_recovery tests.harness.dispatch.test_session_flow tests.harness.dispatch.test_session_native tests.harness.dispatch.test_write_guard tests.harness.dispatch.test_session_workspace tests.harness.qa.test_session_delivery
```

恢复回归需覆盖旧写锁仍在时的独立复验、无写权、日志丢失、输入变化、暂停继续和同请求决定冲突。用两个不同 PM 的 Codex 与 Claude 格式日志核对同一项目仅继承上游限制。人工确认覆盖额外决定、原型预览、过期回复与依赖变化。操作见[会话确认和复验](../platforms/shared/skills/xy-workflow/references/runtime-records.md#confirmation-and-reverification)。

多仓回归在临时 Git 父仓及嵌套仓核对索引、检出身份、未跟踪文件与联合证据。复测时分别移走联合日志、修改子仓、重复声明受控文档，核对补证和阻断时机。只读咨询核实实际依据、输入变化和越界拒绝。核对完整用户原话与咨询目标，验证没有新增写保护。PM 用 `session-consult` 登记 `report` 中真实的 `facts`、`options` 与 `tradeoffs`。例外测试分别核对普通开工、错误编号、授权补丁落盘和独立复审。详见[联合验收步骤](../platforms/shared/skills/xy-workflow/references/closeout.md#joint-acceptance)。

按需加载回归还需覆盖 [Skill 选择](../lib/harness/dispatch/session_skills.py)、宿主回执、权限以及 Native 摘要。先在临时目录中模拟完整读取、分页、缺失、并发和返工。不得把临时回执解释为真实客户端证据。

```bash
bash scripts/test_workflow.sh tests.harness.dispatch.test_session_roles tests.harness.dispatch.test_session_receipts tests.harness.hosts.test_claude_authorization tests.harness.contracts.test_workflow_authorities tests.native_config.test_native_preferences.NativePreferencesTest.test_skill_feedback_round_trip_groups_dynamic_sources_commands_and_privacy
```

## 升级前的检查

0.4.52 另有独立工作流维护入口 `plugins/maintenance/workflow_maintenance.py`，实质维护代码集中于 `lib/maintenance/`。构建器显式装入同一宿主 ZIP，从独立清单验证实际包和全部载荷。现有运行时版本、计划对象、原生事件和保护组件保持各自权威。隔离定向验证使用 `python3 -B -m unittest tests.harness.test_maintenance_452`，包括真实构建展开包执行离线查询、隔离运行时预检/恢复、权限、授权与并发替换边界。系统原生确认由测试夹具提供模拟结果，不能据此声明已发生真实宿主用户界面确认。维护开发无需安装候选、运行宿主模型或接触日用配置。

每个涉及工作流或宿主集成的变更都要对照[架构边界](ARCHITECTURE.md#宿主与工作流的边界)。把适用项放入现有方案和独立 QA 范围，沿用现有确认步骤。

1. **先核对复用方案。** 查看目标宿主当前官方文档和实际可用的插件、Skill 及项目已有入口。记录能直接复用的能力、缺口和证据。能直接使用就调用原入口，能组合就复用现有接口。只有剩余缺口需要代码，并说明未来何时可以删掉它。
2. **检查数据归属。** 共用规则只实现一份，宿主差异放在适配层。列出每项写入的所有者、目录、生命周期和清理条件。拒绝新增全局运行时指针、跨宿主服务和隐式旧路径回退。
3. **验证自动化与稳定性。** 分别用两端的隔离会话验证原生创建、签收、恢复、开发自查、独立 QA、结算和 Stop。另测一端缺失、退出或升级时另一端能否独立运行。核实本端原件与在办任务，禁止用删除活动记录代替升级验证。
4. **核算实际开销。** 分开报告需求与方案确认、首次信任、预配置授权及执行中新增审批。分别统计重复调用、规范读取范围与 Token 用量。宿主未提供的指标标为未测，不能把预授权等同于零授权。能用结构化结果和摘要完成的步骤，避免反复读取整份源码、日志或规范。
5. **复核维护成本。** 删除重复实现和失效说明。把长期约束写回相关主题，过程、原件和验收证据由 Harness 保存。独立 QA 要对照用户需求和真实产物复核，明确尚未验证的风险。

**按实际交付取证。** 开发者和独立 QA 分别检查当前版本。PM 逐项核对执行者、环境、命令、输出、退出码和交付差异。同一稳定版本的独立检查可以分次或并行执行。登记失败可复用有效原件，缺证时只补缺项，版本改变时复核受影响结论。保留真实失败和整改前后证据。定向入口 `tests/harness/test_452_receipts.py` 使用隔离夹具。

遇到授权拒绝时，区分真正发给用户的请求、自动审批和权限通道错误。只读查询也要保留原宿主的权限边界。通道已关闭时先停下，核对命令格式和当前绑定状态，禁止不变重试或放宽整个 Shell 的权限。

官方入口见 [Codex 插件](https://developers.openai.com/plugins/build/plugins) 和 [Claude Code 插件清单](https://code.claude.com/docs/en/plugins/manifest-reference)。升级时核实目标版本的实际能力，避免按历史行为作推断。

### Codex 安装与 Hook 验收

向 [候选登记预检](../packaging/candidate_registration.py) 补充 `--codex-installed-root`，传入客户端报告的当前插件物理目录。已有项目目标也会检查。相同版本逐文件核对内容、执行位和文件集合，完全一致才能复用。不同内容须改用独立候选市场。更高的已装版本阻止常规升级。输出 `upgrade` 只表示版本方向正确，切换前仍要核对在途任务和回退材料。未提供已装目录时，不能据项目目标推断用户级安装状态。

在官方客户端完成安装与 [Hook 审阅](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)。维护端通过 [App Server](https://learn.chatgpt.com/docs/app-server) 新建或恢复线程，调用 `hooks/list`，完成一个简短回合，收集本次连接的通知。用下列调用核对实际的安装位置和回合。参数分别来自安装回执、本次查询和本次执行。

```python
from candidate_registration import check_codex_hooks  # 从 packaging 目录导入

check_codex_hooks(installed_root, plugin_id, hooks, notifications,
                  thread_id=thread_id, turn_id=turn_id)
```

只有同步的 SessionStart、Stop 在该回合依次成功，才记本轮 Hook 验收通过。中断回合无 Stop 时另验恢复回合。维护者还须核实实际插件内容，函数不改信任、不发放授权、不参与任务关闭。客户端未提供通知时如实记录未验证。

## 权威与职责

三个宿主用英文发现和执行插件能力。自维护 Skill 的正文与引用规则、角色指令、Hook 注入提示、构建器生成的启动说明、任务包及 helper 返回给 PM 或子 Agent 的执行提示，以及用于发现的 `description` 和短描述均使用英文。验收从实际发行 ZIP 读取这些内容，覆盖正文和投影。安装手册、面向用户的界面和答复沿用读者语言；机器解析的固定标记、用户原话与需逐字生成的中文模板保留原文。[角色语言合同](../product/AGENT_SCHEMA.md)

| 路径 | 职责 |
| --- | --- |
| `product/WORKFLOW.md` | 工作流唯一产品权威，定义 Small、Light、Full 的适用范围，以及确认、调度、所有权、QA 与收口规则 |
| `product/` | 三端随包交付的流程、数据约定、约束、角色元数据、命令身份与版本 |
| `roles/xy-*.md` | 角色职责、技术边界与权限 |
| `platforms/shared/skills/` | 内部公共 Skill、条件适配与按需 references |
| `product/command_identity.json`、`product/command_identity.py` | 两个独立产品采用的冻结安装身份及其完整性校验 |
| `lib/skills/role_skills.py` | 工作流当前发现的核心 Skill、精选别名与 Worker 预载范围 |
| `third_party/selected-skills.lock.json`、`third_party/selected-skills/` | 精选上游固定来源、完整文件与许可清单及原版资源；不混入本地流程修改 |
| `lib/skills/selected_skills.py` | 精选资源完整性、安全读取和候选归档校验的公共实现 |
| `lib/skills/playwright_runtime.py` | 固定 Playwright CLI、Node／浏览器环境与命名会话执行；不拥有 PM 流程 |
| `platforms/codex/`、`platforms/claude/`、`platforms/antigravity/` | 各宿主的原生清单模板、Hook、角色上下文、接入说明和构建映射 |
| `plugins/` | 三端共用的插件入口、资源解析、项目引导与维护启动器 |
| `plugins/runtime_store.py` | 根据包内宿主身份，在对应官方数据根内完成单端预检、切换、回滚和 Hook 路由。 |
| `plugins/maintenance/skills/` | 独立的 xy-config 维护 Skill，不加入核心业务 Skill 或 Worker 预载 |
| `lib/` | 根层保留已发布入口。任务图、派发、结算与 QA 在 `lib/harness/`，共用读取与来源校验在 `lib/runtime/`。按[运行时入口与实现](ARCHITECTURE.md#运行时入口与实现)定位其余职责 |
| `templates/` | 项目适配器、主题 Markdown 与通用原型模板 |
| `native_config/` | 独立发现、读取、校验、预览、保存、恢复和诊断核心，以及 HTTP、网页、脚本、可选 MCP |
| `packaging/build_plugin.py` | 三宿主插件及完整本地市场来源包 |
| `packaging/build_agent_config.py` | 独立配置组件 ZIP 与依赖闭包核验 |
| `packaging/build_config_distribution.py` | 根据真实资产下载与校验生成组件发行描述 |
| `packaging/build_candidates.py` | 两个独立构建器的候选编排、七包与摘要 |
| `packaging/publish_plugin_sources.py` | 校验已构建候选并投影所选 stable／alpha 的三宿主 Git 分支，不另建插件构建链 |
| `.github/workflows/publish-plugins.yml` | 仅 main 手动触发，固定来源 SHA 并发布同 SHA 成功 CI 的候选 |
| `tests/`、`scripts/test_workflow.sh` | 当前产品行为、合同、原型与候选交付验证 |

产品、角色和 Skill 保持单一权威；使用文档说明入口与边界，不复制完整执行规则。插件不导入配置服务，普通业务不依赖组件、HTTP 或 MCP。配置网页、HTTP、脚本和 MCP 复用同一核心，不各写一套校验或保存。插件缓存只读，原生完整定义的覆盖语义不变。

调用偏好的唯一只读合同源是 `native_config/preference_contract.py`，纯标准库且不导入服务。插件构建逐字节投影为 `plugins/dispatch_preferences.py` 并记录来源摘要，`source_pack.py dispatch-preferences` 校验出处后调用；源包开发运行原文件。两边共用固定宿主根、版本化格式与字段解析，不手写第二份验证逻辑，也不恢复只支持固定七角色的旧管理器。目录发现、偏好预览和保存仍由独立核心持有，UI 不直接写文件。

仓库维护 xy-workflow 插件和独立的 Native Agent Config。当前运行时的选择和任务恢复见[会话派工与证据](#会话派工与证据)。早期插件记录保存在 `docs/archive/`。查阅已移除的迁移计划及盘点清单时，使用[历史查阅](PROJECT.md#历史查阅)中的 Git 基线。

双宿主的原生会话历史定位由 `lib/harness/dispatch/session_storage.py` 统一维护。稳定目录只保存单一物理计划和该项目／PM 的定位记录，旧市场计划保留原绝对路径及目录节点。SessionStart 持账户命名空间锁及原计划锁发布当前市场和入口来源代次；所有业务写入在原计划事务内再次核对代次，旧定位回执只可用于读取。旧单体计划在定位、接管和计划锁内再次确认存在；缺失不允许进入首次保存。历史代次的确切 SessionStart 原件路径由同一定位记录保留，文档预检只在原 PM、物理项目、文档代次与当前文档基线一致时延续。定位记录格式由目标运行时明确声明支持，不能仅凭存在同名模块接受不兼容降级。独立维护恢复以已核验的副本和原计划物理节点绑定专用恢复范围，现有业务写入代次门禁继续适用。激活、回滚和维护检查复用同一账户的原件枚举、身份验证与保护合同，运行时可执行来源依然由各宿主物理包和本端运行时指针决定。定向验证 `python3 -B -m unittest discover -s tests/harness -p test_session_storage_continuity.py` 使用当前真实双端构建归档及隔离模拟宿主记录验证固定入口、唯一历史、原回执、独立 QA 和文档关闭。

维护 C+ 派工时，先查[会话计划](../lib/harness/dispatch/session_flow.py)、[角色解析](../lib/harness/dispatch/session_roles.py)和[原生证据](../lib/harness/dispatch/session_native.py)。

## 本地构建

本节适用于源码开发、离线候选和发布维护。正式发布后可使用[远程安装](../plugins/INSTALL.md)。源码开发需要 Git、已有 Python 3.11+ 和 Bash。

调整发行版本时，先修改 `product/PLUGIN_VERSION`，再从仓库根运行同步命令，将三份文档的改动与版本文件一起提交。

```bash
bash lib/python_runtime.sh -B -X utf8 packaging/build_plugin.py --sync-version-docs
```

命令同步仓库 `README.md`、`plugins/INSTALL.md` 和 `plugins/PLUGIN.md` 的当前插件版本声明。历史记录保留原文。单端打包与整批候选构建都会检查这些声明，遇到遗漏会列出文件、行号、实际版本和期望版本并退出。

更改发行版本或组件载荷时，先构建独立 ZIP，按其真实字节生成 `unpublished` 描述。此步骤会刷新源码中的 `plugins/maintenance/component.json`，不下载或发布资产。以下命令从仓库根执行。

```bash
build_dir="$(mktemp -d)" &&
version="$(cat product/PLUGIN_VERSION)" &&
bash lib/python_runtime.sh -B -X utf8 packaging/build_agent_config.py --output-dir "$build_dir" &&
bash lib/python_runtime.sh -B -X utf8 packaging/build_config_distribution.py \
  --artifact "$build_dir/native-agent-config-$version.zip" --output plugins/maintenance/component.json
```

构建和 Codex 交接共用 [Python 选择器](../lib/python_runtime.sh)。默认从 `PATH` 中的绝对目录和可识别的 Homebrew 安装中选取版本最高的 Python 3.11+。显式设置 `AGENT_WORKFLOW_PYTHON` 时只核验指定的解释器，不可用或版本过低就停止。选择器不安装软件，也不修改 `PATH`。

单独构建插件或构建整批候选时，分别使用源码树外的新目录。

```bash
bash lib/python_runtime.sh -B -X utf8 packaging/build_plugin.py \
  --host all --output-dir /absolute/new-output-directory --local-source
bash lib/python_runtime.sh -B -X utf8 packaging/build_candidates.py \
  --output-dir /absolute/another-new-output-directory
```

插件 ZIP、完整 local-source ZIP 与本地市场目录用途不同；构建本身不安装到用户客户端。Codex/Claude 开发本地市场名为 `xy-workflow-local`，正式远程市场为 `xy-workflow`，预发行市场为 `xy-workflow-alpha`；来源变更通过官方客户端明确执行，不能当作自动迁移。候选编排核验统一版本与包内版本文件、同一修订与源码摘要、包种类和包摘要，拒绝混包、源码漂移及覆盖旧输出。

开发候选可按实际宿主本地加载：

```bash
codex plugin marketplace add /absolute/new-output-directory/local/codex
codex plugin add xy-workflow@xy-workflow-local
claude --plugin-dir /absolute/new-output-directory/local/claude/plugins/xy-workflow
agy plugin validate --strict /absolute/new-output-directory/local/antigravity/xy-workflow
agy plugin install /absolute/new-output-directory/local/antigravity/xy-workflow
```

这些官方命令在执行时会改变对应客户端状态，构建本身不安装。保留来源目录，不将临时测试安装误报为用户全局迁移。Codex Hook 仍须官方审阅与信任；本地和远程同名候选避免同时启用。

维护者在 macOS 验收 Claude 本地目录候选时，可用限时收据独立比对实际载荷与冻结 ZIP，记录本次来源证据。该证明适用于默认 Claude 配置和提供所需元数据的 APFS 卷。普通业务会话从 Claude 实际加载项取得来源、版本和物理根，工具授权由宿主管理。[Claude 本地候选维护说明](../platforms/claude/references/candidate-receipt.md#安装或更新候选)

## 发行分发维护

唯一构建器继续生成三宿主 plugin/local-source 六包及独立配置一包。手动发布工作流只允许 main，固定触发时的 `github.sha`，从成功的 `release.yml` push/main 运行中读取同 SHA 的唯一候选 artifact；不是再从发布分支另行构建。

发布器校验候选来源、摘要、版本与干净输入，向固定仓库 `Geoege-xll/agent-workflow` 的所选渠道分支 `xy-workflow-codex-*`、`xy-workflow-claude-*`、`xy-workflow-antigravity-*` 投影对应宿主完整来源。正式渠道市场名为 `xy-workflow`；预发行市场为 `xy-workflow-alpha`，开发本地市场为 `xy-workflow-local`，均取自唯一命令身份声明。新分支与旧发布线隔离，拒绝未知来源、降级和同版不同载荷；相同输入重发幂等，三个分支通过普通 Git atomic push 一并发布，不 force 覆盖未知历史。

Ubuntu 和 macOS 26 Intel 各按四个分片运行完整的 `current` 模块清单。Linux 测试使用独立非特权账户，在该账户下检查实际进程及工作目录。所有分片通过后才构建候选。CI 验证作业与发布作业分离，只有专用发布 job 获得写权限。正式 Git 分发与官方公开目录审查分别判断，渠道名不授予额外权限。实际分支与安装发现应在发布后分别核对，并与源码 SHA、artifact 和载荷摘要对应；设计与验收见[远程安装计划](archive/plugin-remote-install.md)。

发布作业在 `RUNNER_TEMP` 下为每次候选下载创建独立目录，下载 ZIP 和解压副本在步骤成功或失败退出时一并清理。发布 JSON 回执与 GitHub 作业摘要存放在候选目录外，CI 原始候选附件和正式包按发行流程保留。用 `bash scripts/test_workflow.sh tests.packaging.test_plugin_source_publication` 可在临时本地 Git 仓库复现发布与清理检查。

独立工具的源码命令、HTTP 生命周期、包结构和恢复资料边界见[原生配置说明](agent-configuration.md)。组件发行描述只登记实际发布且下载校验过的资产，不猜测 URL，不把本地构建成功写成公开稳定发行。

正式发布先取通过 CI 的独立组件原始 ZIP。发布后，通过 `packaging/build_config_distribution.py --artifact <ZIP> --url <已发布资产地址> --output plugins/maintenance/component.json` 实际下载、校验并生成 `published` 描述，再由最终插件 CI 固定绑定。最终候选的 Native ZIP 必须与已发布正式包同字节，之后才能发布插件及三个 stable 来源。任何已发布载荷的改动都要提升统一版本。

Codex 七个角色的原生模板生成到插件非发现目录 `native-agent-templates/codex`。模板保留身份和固定引导，绑定后按本轮角色配置核验插件来源，读取同包 `roles/` 中的完整角色正文；插件安装和更新本身不向用户或项目根自动写入。从完整 Codex 插件显式执行`xy-config open`时，按来源校验和 CAS 自动补齐用户级缺失定义。启动回执单独列出项目同名文件。已有定义、正文、模型与推理字段保持，重复打开及升级不重写。网页不再提供手动准备入口，模型与偏好保存仍须预览确认。[控制台状态目录](agent-configuration.md#插件内打开)按宿主、已校验组件版本和解析后的插件物理来源隔离连接状态，同一身份复用服务；实际宿主配置根仍唯一，不复制或迁移模型、原生定义和调用偏好。旧`state`服务不自动停止或删除。

原生文件创建、发现、宿主加载、按名称调用与实际模型分别验收。项目信任不足或会话未暴露 `agent_type` 时，保留实际能力边界；不能将该限制替代功能 QA 的通过或失败证据，也不能改写用户信任或功能开关补造运行结论。

## 项目与原型边界

### 工作台视觉参考

工具外壳的视觉参考为 [Solid Glass（deeplethe/solid-glass）](https://github.com/deeplethe/solid-glass)，本轮固定参考[提交 6e8903e494a15491ceda38fafea5056c95a74d44](https://github.com/deeplethe/solid-glass/tree/6e8903e494a15491ceda38fafea5056c95a74d44)。采用其材质层次和控件风格，覆盖 Agent 配置控制台、原型交付外壳与评审工具；画布内业务原型的字体、色彩、布局和交互保持独立。上游使用 [MIT 许可证](https://github.com/deeplethe/solid-glass/blob/6e8903e494a15491ceda38fafea5056c95a74d44/LICENSE)，改编代码须保留版权、许可与固定来源记录。

用户已确认三页交互原型，具体范围、依赖指纹和实施状态见[工作台工具外壳视觉统一](plans/workbench-solid-glass-style.md)。上游更新只作为后续评估输入，不在运行时加载远程样式，不因更新参考自动重写业务稿件或恢复发行。

画布尺寸与手势分别归`canvas-presentation.js`和`review-camera.js`，file／HTTP子稿桥复用该边界。普通滚动留给原型内部，到边界也不接续相机平移；空格加拖动／中键平移，Ctrl／Cmd加滚轮或工具按钮缩放，画布聚焦时保留方向键操作。固定视口按明确声明取值，响应式稿按画布可用视口展示，不能用业务内容的整页高度撑大iframe再缩成一张长图。右侧评审清单独立滚动，工具不能改写业务内部滚区或全局禁用触摸。

插件资源从同一安装版本精确解析，helper 在明确的实际项目目录执行；项目 adapter 与插件权威分开。inspect 只读，显式 apply 仅创建缺失的最小 `.awf/project.yaml`。不能写全局或项目指令替代官方发现、Hook 信任和权限审阅。

原型工具必须接收任务已选择的同一adapter，沿其`docs.plans`和`docs.standards_root`读取。计划仅维护Markdown；具体 HTML 保存业务设计与必要的开发说明，校验业务资产和视觉依赖指纹。Antigravity 直接交付通过静态验证的具体 HTML。Codex 和 Claude Code 交付前先从物理插件解析`templates/prototype/page.html`，再通过白名单helper执行`prepare-delivery --root --adapter --pages`，最后以相同项目／adapter及本轮需求、request-id、明确pages执行`open`。正式入口是项目具体HTML的file URI；文件页提供默认收起的浮动目录、可缩放画布与开发说明弹窗，“进入评审”新开同一页。评审进入即批注，无目录、预览切换和开发说明。缺少准备准确报`preparation_required`；file按钮不负责启动Python，服务由Agent在交付时准备并启动。

交付准备在业务 HTML 中插入固定相对入口。每个原型目录共用一份 `xy-viewer/`，从唯一的 `delivery.html` 生成文件浏览外壳，校验资源完整性。旧标签在显式准备时逐页升级，旧在途快照按原标签核验。本机 `.xy-prototype-entry` 只为本机评审和旧入口保留。复制后的目录不需要此链接。目录最多256页，单次open仍只绑定同一已批准需求的最多16页，其他页可有独立请求绑定。已有index及旧壳属于历史资料，不作为新交付入口；只有明确证明纯导航／工具、保留可恢复原件并获得对应项目清理授权后才清理，不按文件名删除业务首页或共享CSS／JS。维护规则见[文档与原型指南](plans/workflow-document-lifecycle.md)。

共享 Writer 的隔离解释器命令优先返回完整依赖指纹。仅当准备状态异常且未指定 `--expect` 时，才对选定页复核业务闭包，缺件可返回 `checked`。共享暂存沿用同一检查。未选依赖、交付、预览与验收仍需完整验证。PM 在已有项目锁中核对同一数据根、属主和缓存摘要。只有既有资源逐字匹配且无未知文件时才补缺。旧链接指向本项目当前私有发布目录且目标缺失或为空时，允许重建登记，冻结协议除外。跨根链接、未知目录和改动的工具均保留现场。整套画布缺失且旧登记没有迁移清单时，只读取已登记的同目录文件来识别入口，不改写未选页。

Harness 在各次交接与验收时核对本轮审定的文档基线。`.gitignore` 字节和模式未变时允许时间变化或同内容替换。重建受管链接须核对原目标摘要、当前项目的可信准备态和原有页面。旧基线没有目标摘要时，原节点仅时间变化仍可核验，换节点后不能从现状推断旧目标。缺少证据时保留原件、领取和独占资源。首次准备或实际改写仍需受权设计页，免原型决定不授予写入权。

反馈入口 `lib/prototype/feedback_cli.py` 复用`lib/documents`与`templates/prototype`的现有白名单打包。`prototype_file_entry.py`管理受管入口、公开目录与共享缓存；`prototype_publication.py` 在原项目锁中按已持久化的原件及后像身份执行原子交换与独占换名，并依据提交标记恢复中断；`prototype_live.py`、`prototype_service.py`和`prototype_server.py`分别负责活跃来源、生命周期及受限HTTP；来源定位、反馈消费与历史不可变包沿原模块分工。当前live反馈为5，控制凭据不进入文件页或业务iframe。离线 `prepare` 生成不可变包 4。现行 `validate` 只处理离线反馈 4 和活动反馈 5，复核来源后输出精简修订输入，不产生需求或批准。历史离线包 2／3／4 可用 `archive-inspect` 只读核验，旧反馈 1／2／3 已停止接收。`diagnose-delivery` 复用同一格式和来源校验，`migrate-delivery` 在既有发布锁内实际转换受支持的历史工具和入口。工具载荷版本与业务源修订分开核验；历史缓存和旧批注保留，源完全相同的唯一原修订可重开。已提交的入口迁移历史与旧依赖完整摘要共同约束历史字节投影；局部修订继承同一请求中仍完全同源页面的草稿和原条目 ID，原确认回执继续独立核验。独立维护提供 `prototype-doctor` 复用该只读诊断。完整命令与安全合同只在[反馈消费合同](../platforms/shared/skills/xy-ui-design/references/prototype-feedback.md)维护，避免此处复制第二套格式权威。

## 会话派工与证据

定位权限和派发问题时区分宿主工具拒绝、业务授权缺失、任务归属不符与实际资源冲突。两端由宿主管理权限、工具、上下文和实例。PM 负责调度和最终验收，Harness 辅助登记并保护必要资源。单任务传一个 `task` 对象，参见[请求示例](../platforms/shared/skills/xy-workflow/references/runtime-records.md#inception-and-dispatch)。业务验收核对批准、交付、项目基线、独立 QA 和文档。

在临时项目重放恢复与单文件委托可运行 `bash scripts/test_workflow.sh tests.harness.dispatch.test_shared_workspace tests.harness.dispatch.test_session_native tests.harness.dispatch.test_write_guard tests.harness.dispatch.test_session_authorization tests.harness.dispatch.test_session_pm`。用 `bash scripts/test_workflow.sh full` 覆盖全量。合成宿主事件、系统 CLI 实测和已安装插件端到端分别登记。故障保留原始错误，仅向调用方返回相关任务与原因。不得用真实项目、原会话保护或旧验收结果替代夹具。

Codex 常驻客户端使用 `--compact --native-events session-start` 且获得 `app_server_turn` 时，直接提交该完整回合。此时精简结果省略重复的 `profile.native_arguments` 和为空的可选 Skill 字段，具体包括 `external_skills`、`skill_commands`、`optional_unavailable`。非空声明仍需核验。直接创建、普通精简模式和完整结果保留原字段。连接中断后先核对原线程和未决事件，不重复派发成功的任务。

长参考资料的交接可给出标题和行范围。以单项实现复核为例，按当前绑定版本定位宿主的 Native review method、验收的 Bound Reviewer decisions 和 Fixed receipt construction，以及 Session closeout。Reviewer 仍需自行查找遗漏，读取适用条款的完整上下文及例外。按规范路径、当前指纹和覆盖区间复用同一审核中的普通资料。要求全文、来源变化、边界不清或输出截断时补齐原文。

[会话协议](../platforms/shared/skills/xy-workflow/references/runtime-records.md)给出立项、追加及中断处理步骤。[原生派工](../platforms/shared/skills/xy-workflow/references/dispatch.md)约束隔离、角色、模型和复用。按[交付验收](../platforms/shared/skills/xy-workflow/references/closeout.md)核对实际命令、独立 Reviewer、项目文档和当前修订。

REQ-462 至 REQ-467 的源码复核覆盖命名和注入两种启动方式。核对 Codex 通用实例和隔离的 Claude Code `general-purpose` 是否遵守同一专业角色和授权范围。区分请求的模型、推理档位和宿主实测值。配置或能力无法核实时保留未知，不静默降级硬性要求。

源码复核应分别检查技术栈选择、命名角色缺失、Skill 内容漂移、宿主字段不支持、并发满额、同一实例重复占用及旧消息重放。源码夹具不能证明客户端已实际加载模型、角色或隔离配置。

验证 [Codex 同一 PM 并行](../platforms/codex/references/pm-integration.md)时，在 A 工作期间授权并追加 B，检查 A 未被重复派发。另测批量派发、显式隔离与共享根。核对各自的任务、实际工作时段、目录、交付和独立 QA。中断后只恢复缺项，核实每项结果和真实资源占用。不得手动删锁。

## 验证与证据

指定计划可独立做只读机械校验，无需 `PROJECT.md` 或项目配置；路径相对实际项目根，也可使用根内绝对路径：

```bash
bash lib/python_runtime.sh -B -X utf8 lib/validate_project_docs.py --root /path/to/project --plan docs/plans/topic.md --plan docs/plans/another.md
```

裸 `--plan` 只读选中的稿件，校验元信息、紧凑或历史正文、已有的验收依据与本地链接安全。增加 `--adapter` 可同时核对 PROJECT 中指向该主题的条目。普通导航和明确的验收声明分别校验。

要找引用某项规范的主题，可以在源码根运行下列只读查询。将示例中的根、适配器和目标替换为实际路径。

```bash
bash lib/python_runtime.sh -B -X utf8 lib/validate_project_docs.py \
  --root /path/to/project --adapter .awf/project.yaml \
  --relations docs/standards/DESIGN_MINI_PROGRAM.md
```

查询返回普通 Markdown 链接的位置和覆盖范围，供 PM 或 QA 核查。业务是否依赖某项规则、相应页面是否已验收，仍须对照正文及证据。

当前门禁入口为：

```bash
bash scripts/test_workflow.sh --list current
bash scripts/test_workflow.sh --list-cases current
bash scripts/test_workflow.sh current
```

`prototype` 及继承它的 `current` 包含 `prototype_workspace_runtime`、`prototype_feedback` 与 `prototype_review` 的真实模块。产品归属只维护在[测试入口](../scripts/test_workflow.sh)。`full` 独立递归发现测试，排除夹具目录。`current` 对遗漏、重复和失效的登记报错。[入口回归](../tests/test_validation_runner.py)独立枚举完整用例 ID，核对四个分片互斥并且并集完整。`--list-cases current --shard 1 4` 可查看第一个分片。

[五项验收条件](../tests/harness/qa/test_native_two_repo_acceptance.py)引用实际用例。分片前查全，分片内按执行结果核对，缺项、失败、跳过或预期失败都不能计为通过。单独检查可用 `bash lib/python_runtime.sh -B -m unittest tests.harness.qa.test_native_two_repo_acceptance.five_release_conditions`。CI 不再嵌套执行这些测试。平台专属、真实宿主、业务双仓和私人原件另报跳过原因，不能用隔离夹具代替现场结论。

runtime 用例消费生产模板，不是业务原型自动化授权。三宿主独立包的 prepare／validate 集成由 `plugin_delivery` 覆盖；浏览器、CLI、静态证据与宿主模型运行分层报告。

测试按职责放在 `tests/harness/`、`tests/documents/`、`tests/prototype/`、`tests/native_config/` 和 `tests/packaging/`。入口自测和共享辅助留在 `tests/`，夹具放在使用方目录。工作流测试可按下表定位。

| 要验证的行为 | 测试目录 |
| --- | --- |
| 项目发现、上下文与项目身份初始化 | [project/](../tests/harness/project/) |
| 会话准入、共享保护和 Agent 实例续用 | [dispatch/](../tests/harness/dispatch/) |
| 交付回执、资源保护及中断恢复 | [执行回执](../tests/harness/test_452_receipts.py)、[共享工作区](../tests/harness/dispatch/test_shared_workspace.py)和[会话恢复](../tests/harness/dispatch/test_session_recovery.py) |
| 基础验收、评审目标、规则路由和 QA 交接 | [qa/](../tests/harness/qa/) |
| Git 工作树交付与原生用量回执 | [delivery/](../tests/harness/delivery/) |
| 宿主安装、发现、能力与派发回执 | [hosts/](../tests/harness/hosts/) |
| 运行时、物理资源与精选依赖加载 | [runtime/](../tests/harness/runtime/) |
| 会话范围、插件工作流与跨阶段收口 | [integration/](../tests/harness/integration/) |
| 工作流与维护规则、角色、PM 任务评估及共享写入的历史对照 | [contracts/](../tests/harness/contracts/) 与[脱敏场景](../tests/harness/fixtures/task_assessment/) |

稳定性复核先比对 `--list current` 和 `--list full` 的模块集合，确认交付组同时收集 `test_source_freeze`、`test_inflight_upgrade`。构建与逐字节比对期间保持输入不变。宿主数据根、回环服务与保护存储隔离到临时目录。实际分发测试共用临时构建结果。历史交接和原型样本用于核对在途数据兼容。新增格式复用场景夹具，分别验收各自的输入和结果，不把一个测试方法当作另一个测试的执行入口。

运行时延取同组首末原生事件的时间差，保留长尾或中断记录。Codex 按线程和响应去重，非缓存输入扣除缓存读取。分别记录全程和正式委托起的用量、PM 回合、等待调用及 Writer 工具窗口交集。统计普通参考时，将工具输出解包后与对应运行版本的原文逐项比对。同一线程对同一文件重复返回全文单独计数。搜索标题、节选和必读 Skill 不计作普通参考整篇返回。Claude 只读最后一份累计 `modelUsage`，单列 PM 是否重读任务输出及脚本如何传入包内指令。详见[安装前稳定性复核](plans/workflow-closure.md#安装前最终稳定性复核)。

按影响可选 `plugin`、`native-config`、`prototype`、`plans` 或 `packaging`。`current` 覆盖两个当前产品、原型及交付合同，`full` 独立递归枚举 `tests/` 下的实际测试，排除夹具树。

在 `bash scripts/test_workflow.sh` 后可传入完整模块名，如 `tests.documents.test_document_links` 或 `tests.harness.project.test_profile_context`。名称唯一时，后者也可写成 `tests.harness.test_profile_context` 或 `tests.test_profile_context`。旧 `tests.workflow` 路径会被拒绝。每种写法都支持追加测试类名及方法名。混合选择时同一用例只执行一次，`--list` 显示实际限定名。纯文档整理以受影响引用、链接、原型静态合同及独立文档复核为准，不重复无关全量回归。

离线包清单、来源 SHA、静态配置和安装发现只证明各自层次。默认 PM、fresh/handoff_only、新 Agent 模型与推理生效、持续接单、同 ID 追加和独立 QA 收口需要对应真实宿主事件。包内 `runtime_verified:false` 不因构建成功自动改为 true。

### 三宿主修复后复测

任何一端修复后，Codex、Claude Code 和 Antigravity 都须更新到用同一份冻结源码构建的最新候选。先收尾或交接活动任务，为三端保留旧候选的回滚点，再按官方插件管理流程或已有的受管流程加载同一候选清单中各自的包。[本地构建与加载](#本地构建) · [官方更新、旧来源与卸载](../plugins/INSTALL.md#更新旧来源与卸载)

正式复测前，逐端清理 `xy-workflow` 已失效且无活动引用的旧测试缓存，以及确认可以回收的本轮临时材料。先核对插件名称、来源、版本、物理路径、登记状态和活动会话引用，确认相关测试会话已退出。停用、卸载与移除来源分别使用官方入口。保留会话及历史、登录、用户配置、原生角色、权限与 Hook 信任、其他插件、回滚材料和验收日志。

逐端记录实际运行的客户端及版本、候选标识、插件加载入口、实际来源或物理根、归档或载荷的 SHA-256、启用与 Hook 等实际生效状态及回滚点。用这些证据与冻结候选清单逐端比对，三端均确认加载正确后再并行复测。任一端不一致或无法精确核验时，该端保持待验，本轮正式三端复测暂停。

每端指定一个原生主会话做连续接单测试。在服务审计仍运行时，用户在同一主会话追加 Web 审计和实施请求，验证主会话保留已有任务范围、独立派发新增工作、后台结算，并在收口时覆盖全部任务。辅助复测优先按测试方向复用已有会话或工作区。若首次加载、权限或配置恢复需要独立初态，或不同复测条件会相互干扰，可按需追加原生测试会话或工作区。记录各测试会话的验证对象、会话 ID 和实测结果。追加时同时记录原因，新增工作区时一并记录工作区标识。跨候选仅在宿主证据确认该会话实际加载新候选、任务状态及其归属清楚时复用，否则只替换受影响的测试会话。源码回归可独立用于定位。旧日志留作历史对照，本轮验收以该候选上新取得的宿主证据为准。

历史宿主安装、模型运行、失败及未验证范围在[原生验收记录](archive/plugin-v3-native-acceptance.md)和[发行主题](plans/stable-product-release.md)中按实际版本保留。插件与独立组件共享版本号，历史单项成功不能扩大为新版本实际运行通过。Windows 暂停，活动任务跨插件更新自动保留协议尚未实现，更新前先收尾或交接。

## 交付与文档维护

### 在本仓库定位文档

| 当前要回答的问题 | 从哪里读 |
|---|---|
| 应该先读哪段代码？ | 进入[代码架构的模块目录](ARCHITECTURE.md#模块与目录)，找到职责对应的小节，再打开链接中的代码和测试。 |
| 插件怎样使用、配置或维护？ | 按主题进入[使用手册](usage.md)、[原生 Agent 配置](agent-configuration.md)或本页的小节。产品行为由[工作流定义](../product/WORKFLOW.md)和对应 Skill 维护。 |
| 一项需求正在做什么、此前交付了什么？ | 在 `docs/plans/` 按稳定主题 ID 定位。恢复工作看「当前进展与恢复入口」，核对已交付行为看「验收结果与当前已交付行为」。长节同时含历史时，进一步定位当前小节。 |
| 要实现或核对哪项页面交互？ | 从需求或任务包给出的具体 `docs/standards/prototype/*.html` 和状态锚点进入。只有定位到的交互依赖共享 CSS 或脚本时，才继续查看相关实现；视觉验收仍覆盖约定的页面和状态。 |
| 为什么旧版这样做？ | 只有当前决策确实依赖历史时，才沿主题中的证据引用进入 `docs/archive/` 或 Git。 |

业务项目使用自己所选 adapter 的 `docs.*` 路径。本仓库的 [PROJECT 模板](../templates/docs/PROJECT.md)和[规范索引模板](../templates/docs/STANDARDS.md)供项目接入使用。模板不能提供本项目的基线或批准依据。派发给独立开发者和 QA 时，文档读取按[受控文档合同](../platforms/shared/skills/xy-workflow/references/dispatch.md)执行。

生产职责实例完成必要验证后，普通 Full 可按就绪范围分批验收。Full 最终交请求级唯一独立综合 QA。返工由原职责作者处理，增量复核沿用原 Reviewer。QA 通过后的顺序仍为受控文档投影、PM 提交评估、记忆收口、最终报告。PM 根据已有授权决定 Git 操作与发布范围。候选附件、独立组件预发行、插件公开市场、源码合并和本机安装分别记录。

旧渠道与旧计划执行记录可从 Git 追溯。当前导航不保留退役 TUI、旧项目绑定式运行时或旧同步说明；有效的确认、PM 调度、原型、QA、交付、主题文档与 notes 归属要求已归入使用手册和文档指南，执行权威仍由产品与 Skill 源维护。

两个独立产品按原字节交付 `product/command_identity.json`，由加载器核对冻结身份。该文件包含配套组件发行时的别名快照。工作流当前提供的精选入口由 `lib/skills/role_skills.py` 决定，打包时逐项核对实际适配器。配置业务不导入工作流服务。组件状态以 `plugins/maintenance/component.json` 为准；正式候选先从实际独立 ZIP 生成 unpublished 描述，经成功 CI、真实发布与下载核验后才更新为 published。

0.4.4 跨宿主原型兼容重点回归包含官方根双向选择、未知或错误显式根拒绝、原挂载节点保留、精确 live/离线修订定位、旧模板与生成验证命令迁移。独立 browser QA 的测试应覆盖实际宿主 SandboxPolicy、专用 scratch、原件前后摘要、原批准命令和独立验收报告，以及错权限、未结算、伪回执和越权写的拒绝。真实浏览器与原生宿主用例应区别于源码夹具。

#### 0.4.52 定向故障回放

以下为重构前 0.4.52 的历史夹具、取证方式与测量结果，供对照故障。现行验收依据见[七项职责与四项原则](plans/workflow-closure.md#0452-七项职责与四项原则的验收要求)。

运行 `python3 -B -m tests.harness.test_452_faults --evidence-dir <同次原运维证据目录>`。未指定目录时仅运行隔离宿主夹具，真实原件回放跳过。指定目录时从原启动／绑定回执及已核验包资源重建缺失的紧凑 profile 字段，验证初次原生名称与原子线程一致，再隔离复制原生事件，以新测试令牌重放同一逻辑 owner、修订及代次。原计划不读取、不修改。比较实际大交接的字节、段数及最大段，构造缺失、篡改和在途负例。双宿主正式验收使用隔离原生事件夹具；与既有真实原件及主动安装证据分别报告。

交接格式由已绑定的原激活及原生读取／输入事实确定。旧共享内联发送自动绝对原件子集，当前验收重建其精确旧索引并继续核查全部原始回执。旧隔离内联、旧单包、当前完整内联、共享及隔离分页分别走相应合同；新激活固定 `review_originals_contract`，新大交接额外固定索引路径与摘要，新隔离续接小包采用 `packet-originals` 合同，固定完整包摘要及原始回执索引，验收需要核实包与每份原件的原生完整首读。针对旧生成器同形回放、混合成员、两宿主原生激活、清单和绑定字段删除、原件恢复后的正式验收分别检查，不以缺失字段作为旧格式的单独证明。
本轮机械交接的短定向验证使用 `python3 -B -m tests.harness.test_452_handoff_projection --evidence-dir <同次原运维证据目录>`。原资料 2,653 项机械文件和两份原始命令回执（9,567 B、2,102 B），仅用授权原件隔离回放。按同一回放的 v1 分页合同与新 v2 索引合同比较，包含激活、Skill、必读索引和所有实际命令回执的模型强制读取如下。

| 路径 | v1 份数 / B | v2 份数 / B |
| --- | ---: | ---: |
| Codex 共享 | 96 / 1,141,660 | 9 / 66,786 |
| Claude 共享 | 96 / 1,142,375 | 9 / 67,419 |
| Codex 隔离 | 166 / 1,913,481 | 17 / 74,535 |

另以合成文件与输入快照的机械枚举各从 100 项增长到 5,000 项，必读索引与业务页保持 6 份，4,605 B → 4,614 B；异常原值仍保留。

0.4.52 本轮重构后的独立 Native Agent Config 离线 ZIP 含 54 个成员，221,567 B，SHA-256 `612e5b4b09ed57c31bab8634363c861b0738887d10f42b8b70621358b7ff77f5`，状态为 `unpublished`。完整七包由同一源码重新构建，以对应的 `candidate-manifest.json` 和 `SHA256SUMS` 为准。
