# xy-workflow 开发手册

插件与 Native Agent Config 只从 [product/PLUGIN_VERSION](../product/PLUGIN_VERSION) 读取版本。文件使用 ASCII 编码，格式为 `X.Y.Z` 或 `X.Y.Z-alpha.N`，以单个 LF 结尾，最长 100 字节。两种 ZIP 都在同一路径保留原文件。独立组件继续单独安装和校验 CLI、服务协议。正式发行使用通过 CI 的原始归档。[发行记录](plans/stable-product-release.md)

薄启动器向独立组件传入 `--preparation-source`，使用随插件固定的组件版本和摘要。[组件描述](../plugins/maintenance/component.json)

## C+ 源码开发入口

[第二轮精简](plans/workflow-closure.md#第二轮架构精简)提供精简的 PM 回执。已核实的 `--session-data` 和 `--pm-id` 之后、`session-start` 或 `session-bind` 动作之前可加 `--compact`。启动回执省略 `profile.resources`，绑定回执省略重复的 `instructions.role_text`。存在 `instructions.activation_file` 时省略内联激活正文。默认回执字段和持久化绑定不变。核对恢复时同时检查 `skill_read_failures`、完整读取顺序和后续命令回执。

[第三轮专项](plans/workflow-closure.md#第三轮-token-与执行效率专项)还支持在已核实的身份参数后使用 `--compact session-view`。该只读视图标记 `compact=true`，保留所有任务及阻塞，只投影当前绑定的角色、标记、实例、线程、工作区、种类与复用状态。原件核查、冲突处理和恢复仍使用默认完整回执。比较真实用量时按 Codex 线程与响应 ID 去重，对照每个线程的终值。Claude 恢复会话只取最后的累计 `modelUsage`，不要累加中间快照。

只有持续接收子线程原生事件的 Codex app-server 客户端可在动作前加 `--native-events`。适用于 `write` 下启用 `codex_resume` 的 `session-start`，以及 `read` 下的 `session-parallel probe` 和 `session-parallel dispatch`。在容量足够且多个独立审核已就绪时，PM 可在一个回合逐项调用启动命令。每次派发仍使用各自的工作区和启动参数。收到匹配的 READY 后，已就绪任务可在一个回合分别绑定，逐项检查，遇错停止并核对未完成项。无需为凑批等待无关目标。SENT 只表明发送回合结束。客户端从派发开始收集各目标当前回合，去重并等齐成功通知，再核验原始 READY、BOUND 或交付回执。断线后对已结束当前回合的绑定实例使用 `read session-parallel stop A`，将返回的工作区和沙箱用于原 PM 恢复，按原样送出该回合。已有 STOPPED 时直接核验 `write session-stop`，不能重发、改写历史或通过此选项跳过停止确认。详见 [Codex PM 约定](../platforms/codex/references/pm-integration.md#native-completion-events-and-recovery)。

0.4.2 已功能冻结，仅对照[前轮基线](plans/workflow-closure.md#最新候选优化专项)验证本轮最新候选，已进入[本机双宿主安装验证](plans/workflow-closure.md#双宿主安装验证)，不扩大到跨版本测试。参见[安装前源码审计](plans/workflow-closure.md#042-安装前源码审计)。仅查打包源码引用和双端 Harness 分发可运行 `python3 -B -m unittest tests.packaging.test_source_freeze`。该模块不生成归档。比较测试登记时分别使用 `bash scripts/test_workflow.sh --list current` 和 `bash scripts/test_workflow.sh --list full`。省略 `--list` 会执行包含构建与候选步骤的测试。

选择纯源码用例前还需检查基类、初始化、共享夹具和间接调用。`tests.native_config.test_version_view` 通过 `RuntimePair` 构建、解包并激活隔离候选，只能在允许候选验证的阶段执行。

参见[真实宿主专项](plans/workflow-closure.md#真实宿主兼容性专项)和 [Claude 会话设置](../platforms/claude/references/pm-integration.md)。使用真实进程的在途升级测试为 `tests.packaging.test_inflight_upgrade`。系统不能确认进程占用时应保留旧包，不能据此宣称清理通过。

复验[受管交付](plans/workflow-closure.md#双宿主受管写入与真实交付)时，分别使用 [Codex 恢复参数](../platforms/codex/references/pm-integration.md)和 Claude 专用会话参数。每轮只授予当前副本，绑定前禁止工具操作。Codex 长正文同时预留外层和命令输出额度。向执行者说明可读的同包规范引用。独立 QA 使用不同实例和副本，分别核对落地内容、命令原件、最终状态和共享保护释放。

[安装前综合验收](plans/workflow-closure.md#安装前综合验收)按原生子日志分别核对 READY、激活、工具调用、交付与复审。并行证据须保留同一 PM 的追加顺序和两个工作时段。Claude CLI 测试应让宿主、工作树钩子、验证器使用同一隔离配置及插件数据根。启动回执不明确时先放弃未绑定的预留，换新标记重新派发。禁止放宽受管工具权限来完成验收。

复核 Codex 调度成本时，保留同一原生 PM 及其直接子线程。分别统计从会话创建和首个明确委托到最终状态检查的时间，按原生响应 ID 去重。重新启动、等候和补证都计入，记录缓存命中与非缓存输入。只批量处理已经就绪且互不依赖的结果，每个状态变更保留独立调用与回执。紧接提案的人工确认、文档同步和原始证据核验不能合并省略。

隔离回归在临时目录验证版本页与运行时存储，使用独立配置、插件数据和测试工程，不写入正式安装。本机安装验证单独执行，必须区分固定插件入口和受管运行时。记录清单摘要、之前版本和在途任务，先预检再激活，保留回滚来源。真实 CLI 登录验证与隔离配置发现分别记录。只核对本轮父子线程的角色、回执、模型和强度，未报告的字段保持未知。检查同一消息分段回执时须保留工具调用和原始事件。构建期间冻结来源，校验七份 ZIP 及清单；构建通过不会自动写入运行验收。禁止提交时连同在临时仓库创建提交的夹具一起排除。

先读[开发计划](plans/workflow-closure.md#c-会话内多任务并行与跨会话文件保护)和[架构说明](ARCHITECTURE.md#c-会话调度)。源码级回归可定向运行以下模块，使用临时项目、隔离存储和宿主格式日志，不启动客户端或构建插件。

```bash
bash scripts/test_workflow.sh tests.harness.dispatch.test_session_inception tests.harness.dispatch.test_session_confirmation tests.harness.dispatch.test_session_protected tests.harness.task_graph.test_scheduler_boundaries.ProtectedOwnershipBoundaryTest tests.harness.dispatch.test_session_flow tests.harness.dispatch.test_session_native tests.harness.dispatch.test_write_guard tests.harness.dispatch.test_session_workspace tests.harness.qa.test_session_delivery
```

恢复回归需覆盖旧写锁仍在时的独立复验、无写权、日志丢失、输入变化、暂停继续和同请求决定冲突。用两个不同 PM 的 Codex 与 Claude 格式日志核对同一项目仅继承上游限制。人工确认覆盖额外决定、原型预览、过期回复与依赖变化。操作见[会话确认和复验](../platforms/shared/skills/xy-workflow/references/runtime-records.md#confirmation-and-reverification)。

多仓回归在临时 Git 父仓及嵌套仓核对索引、检出身份、未跟踪文件与联合证据。复测时分别移走联合日志、修改子仓、重复声明受控文档，核对补证和阻断时机。只读咨询核实原生读取、输入变化和越界拒绝。例外测试分别核对普通开工、错误编号、授权补丁落盘和独立复审。详见[联合验收步骤](../platforms/shared/skills/xy-workflow/references/closeout.md#joint-acceptance)。

按需加载回归还需覆盖 [Skill 选择](../lib/harness/dispatch/session_skills.py)、宿主回执、权限以及 Native 摘要。先在临时目录中模拟完整读取、分页、缺失、并发和返工。不得把临时回执解释为真实客户端证据。

```bash
bash scripts/test_workflow.sh tests.harness.dispatch.test_session_roles tests.harness.dispatch.test_session_receipts tests.harness.hosts.test_claude_authorization tests.harness.contracts.test_workflow_authorities tests.native_config.test_native_preferences.NativePreferencesTest.test_skill_feedback_round_trip_groups_dynamic_sources_commands_and_privacy
```

## 升级前的检查

每个涉及工作流或宿主集成的变更都要对照[架构边界](ARCHITECTURE.md#宿主与工作流的边界)。把适用项放入现有方案和独立 QA 范围，沿用现有确认步骤。

1. **先核对复用方案。** 查看目标宿主当前官方文档和实际可用的插件、Skill 及项目已有入口。记录能直接复用的能力、缺口和证据。能直接使用就调用原入口，能组合就复用现有接口。只有剩余缺口需要代码，并说明未来何时可以删掉它。
2. **检查数据归属。** 共用规则只实现一份，宿主差异放在适配层。列出每项写入的所有者、目录、生命周期和清理条件。拒绝新增全局运行时指针、跨宿主服务和隐式旧路径回退。
3. **验证自动化与稳定性。** 分别用两端的隔离会话验证原生创建、签收、恢复、开发自查、独立 QA、结算和 Stop。另测一端缺失、退出或升级时另一端能否独立运行。核实本端原件与在办任务，禁止用删除活动记录代替升级验证。
4. **核算实际开销。** 分开报告需求与方案确认、首次信任、预配置授权及执行中新增审批。分别统计重复调用、规范读取范围与 Token 用量。宿主未提供的指标标为未测，不能把预授权等同于零授权。能用结构化结果和摘要完成的步骤，避免反复读取整份源码、日志或规范。
5. **复核维护成本。** 删除重复实现和失效说明。把长期约束写回相关主题，过程、原件和验收证据由 Harness 保存。独立 QA 要对照用户需求和真实产物复核，明确尚未验证的风险。

**交接时减少重复读取。** PM 提供当前角色的可用入口、输入、证据及下一步。开发者和独立 QA 分别在各自工作区执行本轮所有批准命令。PM 逐项核验原生命令及结果。

遇到授权拒绝时，区分真正发给用户的请求、自动审批和权限通道错误。只读查询也要保留原宿主的权限边界。通道已关闭时先停下，核对命令格式和当前绑定状态，禁止不变重试或放宽整个 Shell 的权限。

官方入口见 [Codex 插件](https://developers.openai.com/plugins/build/plugins) 和 [Claude Code 插件清单](https://code.claude.com/docs/en/plugins/manifest-reference)。升级时核实目标版本的实际能力，避免按历史行为作推断。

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

业务HTML只增加固定受管入口，不复制业务稿或通用工具；`.xy-prototype-entry`连接到用户级共享工具，唯一`delivery.html`投影中央shell。目录最多256页，单次open仍只绑定同一已批准需求的最多16页，其他页可有独立请求绑定。已有index及旧壳属于历史资料，不作为新交付入口；只有明确证明纯导航／工具、保留可恢复原件并获得对应项目清理授权后才清理，不按文件名删除业务首页或共享CSS／JS。维护规则见[文档与原型指南](plans/workflow-document-lifecycle.md)。

Harness 在各次交接与验收时核对本轮审定的文档基线。`.gitignore` 字节和模式未变时允许时间变化或同内容替换。重建受管链接须核对原目标摘要、当前项目的可信准备态和原有页面。旧基线没有目标摘要时，原节点仅时间变化仍可核验，换节点后不能从现状推断旧目标。缺少证据时保留原件、领取和文件保护。首次准备或实际改写仍需受权设计页，免原型决定不授予写入权。

反馈入口 `lib/prototype/feedback_cli.py` 复用`lib/documents`与`templates/prototype`的现有白名单打包。`prototype_file_entry.py`管理受管入口、公开目录与共享缓存；`prototype_live.py`、`prototype_service.py`和`prototype_server.py`分别负责活跃来源、生命周期及受限HTTP；来源定位、反馈消费与历史不可变包沿原模块分工。当前live反馈为5，控制凭据不进入文件页或业务iframe。离线 `prepare` 生成不可变包 4。现行 `validate` 只处理离线反馈 4 和活动反馈 5，复核来源后输出精简修订输入，不产生需求或批准。历史离线包 2／3／4 可用 `archive-inspect` 只读核验，旧反馈 2／3 已停止接收。完整命令与安全合同只在[反馈消费合同](../platforms/shared/skills/xy-ui-design/references/prototype-feedback.md)维护，避免此处复制第二套格式权威。

## 会话派工与证据

Codex 常驻客户端使用 `--compact --native-events session-start` 且获得 `app_server_turn` 时，直接提交该完整回合。此时精简结果省略重复的 `profile.native_arguments` 和为空的可选 Skill 字段，具体包括 `external_skills`、`skill_commands`、`optional_unavailable`。非空声明仍需核验。直接创建、普通精简模式和完整结果保留原字段。连接中断后先核对原线程和未决事件，不重复派发成功的任务。

长参考资料的交接可给出标题和行范围。以单项实现复核为例，按当前绑定版本定位宿主的 Native review method、验收的 Bound Reviewer decisions 和 Fixed receipt construction，以及 Session closeout。Reviewer 仍需自行查找遗漏，读取适用条款的完整上下文及例外。按规范路径、当前指纹和覆盖区间复用同一审核中的普通资料。要求全文、来源变化、边界不清或输出截断时补齐原文。不得合并激活、必读 Skill 或验收命令的原生回执。

[会话协议](../platforms/shared/skills/xy-workflow/references/runtime-records.md)给出立项、追加及中断处理步骤。[原生派工](../platforms/shared/skills/xy-workflow/references/dispatch.md)约束隔离、角色、模型和复用。按[交付验收](../platforms/shared/skills/xy-workflow/references/closeout.md)核对实际命令、独立 Reviewer、项目文档和当前修订。

REQ-462 至 REQ-467 的源码复核须覆盖两种启动方式。验证无角色选择字段时的 Codex 通用实例和 Claude Code 的 `general-purpose` 身份，确保都执行同一份获准角色。核对完整激活消息、本轮逐文件读取、实际模型和推理档位。显式值无法核实时不能通过验收。配置页应能区别已请求、实测、阻断和证据不足。复用时更换标记，旧输入或旧读取记录不能证明当前轮次生效。

源码复核应分别检查技术栈选择、命名角色缺失、Skill 内容漂移、宿主字段不支持、并发满额、同一实例重复占用及旧消息重放。源码夹具不能证明客户端已实际加载模型、角色或隔离配置。

验证 Codex 同一 PM 真并行时，按 [Codex 对接说明](../platforms/codex/references/pm-integration.md) 保持一个 app-server，初始化 experimentalApi 后恢复原 PM。先用 A 的 app_server_turn 启动并绑定 A。单项 probe 和 dispatch 后等到首次工具调用，再追加并批准 B，单独对 B 执行相同步骤，验证 A 不被重复派发。另测批量模式，先分别绑定再一起开工。依次提交 Harness 生成的 `read session-parallel probe A B` 和 `read session-parallel dispatch A B` 结果。对照两个子线程工作轮次的起止时间、工具交错、目录和验收记录。只统计实际工作，不把等待 READY 或多个 PM 同时运行计入。逐项检查独立 QA 及保护释放。

验收中断后先查原进程、原生子线程、交付摘要和保护记录。已交付的任务不重复派发。向各自的只读 QA 提供批准范围、交付文件及命令回执，等待期间处理补证请求。若 QA 声明使用了补充 Skill，核对其读取的是同包 `skills/<name>/SKILL.md` 完整入口。只读了共享源码时，由同一审查实例补读并重跑验收命令，使用新回合的原始命令与输出。检查两项均已关闭且共享保护为空，禁止手动删锁。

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
bash scripts/test_workflow.sh current
```

`prototype` 及继承它的 `current` 包含 `prototype_workspace_runtime`、`prototype_feedback` 与 `prototype_review` 的真实模块，runner 隔离样本和独立 expected 同步维护。runtime 用例消费生产模板，不是业务原型自动化授权。三宿主独立包的 prepare／validate 集成由 `plugin_delivery` 覆盖；浏览器、CLI、静态证据与宿主模型运行分层报告。

测试按职责放在 `tests/harness/`、`tests/documents/`、`tests/prototype/`、`tests/native_config/` 和 `tests/packaging/`。入口自测和共享辅助留在 `tests/`，夹具放在使用方目录。工作流测试可按下表定位。

| 要验证的行为 | 测试目录 |
| --- | --- |
| 项目发现、上下文与项目身份初始化 | [project/](../tests/harness/project/) |
| 任务图初始化与记录、调度边界、任务修订与撤回 | [task_graph/](../tests/harness/task_graph/) |
| 会话准入、共享保护和 Agent 实例续用 | [dispatch/](../tests/harness/dispatch/) |
| 任务结算 | [settlement/](../tests/harness/settlement/) |
| 基础验收、评审目标、规则路由和 QA 交接 | [qa/](../tests/harness/qa/) |
| Git 工作树交付与原生用量回执 | [delivery/](../tests/harness/delivery/) |
| 宿主安装、发现、能力与派发回执 | [hosts/](../tests/harness/hosts/) |
| 运行时、物理资源与精选依赖加载 | [runtime/](../tests/harness/runtime/) |
| 会话范围、插件工作流与跨阶段收口 | [integration/](../tests/harness/integration/) |
| 工作流与维护规则、角色、PM 任务评估及共享写入的历史对照 | [contracts/](../tests/harness/contracts/) 与[脱敏场景](../tests/harness/fixtures/task_assessment/) |

稳定性复核先比对 `--list current` 和 `--list full` 的模块集合，确认交付组同时收集 `test_source_freeze`、`test_inflight_upgrade`。构建与逐字节比对期间保持输入不变。宿主数据根、回环服务与保护存储隔离到临时目录。历史独立图测试使用封存登记夹具，缺登记仍须拒绝。

运行时延取同组首末原生事件的时间差，保留长尾或中断记录。Codex 按线程和响应去重，非缓存输入扣除缓存读取。分别记录全程和正式委托起的用量、PM 回合、等待调用及 Writer 工具窗口交集。统计普通参考时，将工具输出解包后与对应运行版本的原文逐项比对。同一线程对同一文件重复返回全文单独计数。搜索标题、节选和必读 Skill 不计作普通参考整篇返回。Claude 只读最后一份累计 `modelUsage`，单列 PM 是否重读任务输出及脚本如何传入包内指令。详见[安装前稳定性复核](plans/workflow-closure.md#安装前最终稳定性复核)。

按影响可选 `plugin`、`native-config`、`prototype`、`plans` 或 `packaging`。`current` 覆盖两个当前产品、原型及交付合同，`full` 发现 `tests/` 根部、上述五个目录及已登记的 `harness/` 子目录中的测试。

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
