# xy-workflow 开发手册

插件与 Native Agent Config 只从 [product/PLUGIN_VERSION](../product/PLUGIN_VERSION) 读取版本。文件使用 ASCII 编码，格式为 `X.Y.Z` 或 `X.Y.Z-alpha.N`，以单个 LF 结尾，最长 100 字节。两种 ZIP 都在同一路径保留原文件。独立组件继续单独安装和校验 CLI、服务协议。当前是未发布候选，正式发行须使用通过 CI 的原始归档。[发行记录](plans/stable-product-release.md)

薄启动器向独立组件传入 `--preparation-source`，使用随插件固定的组件版本和摘要。[组件描述](../plugins/maintenance/component.json)

## 升级前的检查

每个涉及工作流或宿主集成的变更都要对照[架构边界](ARCHITECTURE.md#宿主与工作流的边界)。把适用项放入现有方案和独立 QA 范围，沿用现有确认步骤。

1. **先核对复用方案。** 查看目标宿主当前官方文档和实际可用的插件、Skill 及项目已有入口。记录能直接复用的能力、缺口和证据。能直接使用就调用原入口，能组合就复用现有接口。只有剩余缺口需要代码，并说明未来何时可以删掉它。
2. **检查数据归属。** 共用规则只实现一份，宿主差异放在适配层。列出每项写入的所有者、目录、生命周期和清理条件。拒绝新增共享任务池、全局运行时指针、跨宿主服务和隐式旧路径回退。
3. **验证自动化与稳定性。** 分别用两端的隔离会话验证原生创建、签收、恢复、开发自查、独立 QA、结算和 Stop。另测一端缺失、退出或升级时另一端能否独立运行。核实本端原件与在办任务，禁止用清空任务池代替升级验证。
4. **核算实际开销。** 分开报告需求与方案确认、首次信任、预配置授权及执行中新增审批。分别统计重复调用、规范读取范围与 Token 用量。宿主未提供的指标标为未测，不能把预授权等同于零授权。能用结构化结果和摘要完成的步骤，避免反复读取整份源码、日志或规范。
5. **复核维护成本。** 删除重复实现和失效说明。把长期约束写回相关主题，过程、原件和验收证据由 Harness 保存。独立 QA 要对照用户需求和真实产物复核，明确尚未验证的风险。

**交接时减少重复读取。** PM 应直接给出当前角色可用的入口、输入、已有证据及下一步。开发者通过 `run-verification` 留下验证原件。独立 QA 先审查需求、差异和覆盖，再通过 `check-verification` 核实原件。证据匹配、覆盖充分时复用结果，保留自己的审查结论。只有存在覆盖缺口、环境漂移或明确要求复跑时，再安排已经登记的独立验证。禁止将缺少授权、命令被拒或未执行写成验证成功。

遇到授权拒绝时，区分真正发给用户的请求、自动审批和权限通道错误。只读查询也要保留原宿主的权限边界。通道已关闭时先停下，核对命令格式和原领取状态，禁止不变重试或放宽整个 Shell 的权限。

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

仓库维护 xy-workflow 插件和独立的 Native Agent Config。当前运行时的选择和任务恢复见[任务池持久恢复](#任务池持久恢复)。早期插件记录保存在 `docs/archive/`。查阅已移除的迁移计划及盘点清单时，使用[历史查阅](PROJECT.md#历史查阅)中的 Git 基线。

维护任务图时，从 [Harness 图模型](../lib/harness/task_graph/model.py)和[快照校验](../lib/harness/task_graph/snapshot.py)进入。修改持久池先核对[索引事务](../lib/harness/dispatch/pool_index.py)的锁顺序，用现有[任务池回归](../tests/harness/dispatch/test_task_pool.py)验证中断恢复，用[结算回归](../tests/harness/settlement/test_task_settlement.py)验证单槽续派。准入规则由 [lib.harness.dispatch.admission](../lib/harness/dispatch/admission.py) 提供，可经其 Python 入口和[正式 CLI](../lib/dispatch_admission_cli.py)调用。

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

CI 验证作业与发布作业分离，只有专用发布 job 获得写权限。正式 Git 分发与官方公开目录审查分别判断，渠道名不授予额外权限。实际分支与安装发现应在发布后分别核对，并与源码 SHA、artifact 和载荷摘要对应；设计与验收见[远程安装计划](archive/plugin-remote-install.md)。

发布作业在 `RUNNER_TEMP` 下为每次候选下载创建独立目录，下载 ZIP 和解压副本在步骤成功或失败退出时一并清理。发布 JSON 回执与 GitHub 作业摘要存放在候选目录外，CI 原始候选附件和正式包按发行流程保留。用 `bash scripts/test_workflow.sh tests.packaging.test_plugin_source_publication` 可在临时本地 Git 仓库复现发布与清理检查。

独立工具的源码命令、HTTP 生命周期、包结构和恢复资料边界见[原生配置说明](agent-configuration.md)。组件发行描述只登记实际发布且下载校验过的资产，不猜测 URL，不把本地构建成功写成公开稳定发行。

正式发布先取通过 CI 的独立组件原始 ZIP。发布后，通过 `packaging/build_config_distribution.py --artifact <ZIP> --url <已发布资产地址> --output plugins/maintenance/component.json` 实际下载、校验并生成 `published` 描述，再由最终插件 CI 固定绑定。最终候选的 Native ZIP 必须与已发布正式包同字节，之后才能发布插件及三个 stable 来源。任何已发布载荷的改动都要提升统一版本。

Codex 七个角色的原生模板生成到插件非发现目录 `native-agent-templates/codex`。模板保留身份和固定引导，绑定后按原领取核验插件来源，读取同包 `roles/` 中的完整角色正文；插件安装和更新本身不向用户或项目根自动写入。从完整 Codex 插件显式执行`xy-config open`时，按来源校验和 CAS 自动补齐用户级缺失定义。启动回执单独列出项目同名文件。已有定义、正文、模型与推理字段保持，重复打开及升级不重写。网页不再提供手动准备入口，模型与偏好保存仍须预览确认。[控制台状态目录](agent-configuration.md#插件内打开)按宿主、已校验组件版本和解析后的插件物理来源隔离连接状态，同一身份复用服务；实际宿主配置根仍唯一，不复制或迁移模型、原生定义和调用偏好。旧`state`服务不自动停止或删除。

原生文件创建、发现、宿主加载、按名称调用与实际模型分别验收。项目信任不足或会话未暴露 `agent_type` 时，保留实际能力边界；不能将该限制替代功能 QA 的通过或失败证据，也不能改写用户信任或功能开关补造运行结论。

## 项目与原型边界

### 工作台视觉参考

工具外壳的视觉参考为 [Solid Glass（deeplethe/solid-glass）](https://github.com/deeplethe/solid-glass)，本轮固定参考[提交 6e8903e494a15491ceda38fafea5056c95a74d44](https://github.com/deeplethe/solid-glass/tree/6e8903e494a15491ceda38fafea5056c95a74d44)。采用其材质层次和控件风格，覆盖 Agent 配置控制台、原型交付外壳与评审工具；画布内业务原型的字体、色彩、布局和交互保持独立。上游使用 [MIT 许可证](https://github.com/deeplethe/solid-glass/blob/6e8903e494a15491ceda38fafea5056c95a74d44/LICENSE)，改编代码须保留版权、许可与固定来源记录。

用户已确认三页交互原型，具体范围、依赖指纹和实施状态见[工作台工具外壳视觉统一](plans/workbench-solid-glass-style.md)。上游更新只作为后续评估输入，不在运行时加载远程样式，不因更新参考自动重写业务稿件或恢复发行。

画布尺寸与手势分别归`canvas-presentation.js`和`review-camera.js`，file／HTTP子稿桥复用该边界。普通滚动留给原型内部，到边界也不接续相机平移；空格加拖动／中键平移，Ctrl／Cmd加滚轮或工具按钮缩放，画布聚焦时保留方向键操作。固定视口按明确声明取值，响应式稿按画布可用视口展示，不能用业务内容的整页高度撑大iframe再缩成一张长图。右侧评审清单独立滚动，工具不能改写业务内部滚区或全局禁用触摸。

插件资源从同一安装版本精确解析，helper 在明确的实际项目目录执行；项目 adapter 与插件权威分开。inspect 只读，显式 apply 仅创建缺失的最小 `.awf/project.yaml`。不能写全局或项目指令替代官方发现、Hook 信任和权限审阅。

原型工具必须接收任务已选择的同一adapter，沿其`docs.plans`和`docs.standards_root`读取。计划仅维护Markdown；具体 HTML 保存业务设计与必要的开发说明，校验业务资产和视觉依赖指纹。Antigravity 直接交付通过静态验证的具体 HTML。Codex 和 Claude Code 交付前先从物理插件解析`templates/prototype/page.html`，再通过白名单helper执行`prepare-delivery --root --adapter --pages`，最后以相同项目／adapter及本轮需求、request-id、明确pages执行`open`。正式入口是项目具体HTML的file URI；文件页提供默认收起的浮动目录、可缩放画布与开发说明弹窗，“进入评审”新开同一页。评审进入即批注，无目录、预览切换和开发说明。缺少准备准确报`preparation_required`；file按钮不负责启动Python，服务由Agent在交付时准备并启动。

业务HTML只增加固定受管入口，不复制业务稿或通用工具；`.xy-prototype-entry`连接到用户级共享工具，唯一`delivery.html`投影中央shell。目录最多256页，单次open仍只绑定同一已批准需求的最多16页，其他页可有独立请求绑定。已有index及旧壳属于历史资料，不作为新交付入口；只有明确证明纯导航／工具、保留可恢复原件并获得对应项目清理授权后才清理，不按文件名删除业务首页或共享CSS／JS。维护规则见[文档与原型指南](plans/workflow-document-lifecycle.md)。

Harness 在原请求扩员登记、领取和交付时沿用初次登记的文档基线。`.gitignore` 字节和模式未变时允许时间变化或同内容替换。重建受管链接须核对原目标摘要、当前项目的可信准备态和原有页面。旧基线没有目标摘要时，原节点仅时间变化仍可核验，换节点后不能从现状推断旧目标。缺少证据时保留原件、领取和文件保护。首次准备或实际改写仍需受权设计页，免原型决定不授予写入权。

反馈入口 `lib/prototype/feedback_cli.py` 复用`lib/documents`与`templates/prototype`的现有白名单打包。`prototype_file_entry.py`管理受管入口、公开目录与共享缓存；`prototype_live.py`、`prototype_service.py`和`prototype_server.py`分别负责活跃来源、生命周期及受限HTTP；来源定位、反馈消费与历史不可变包沿原模块分工。当前live反馈为5，控制凭据不进入文件页或业务iframe。离线 `prepare` 生成不可变包 4。现行 `validate` 只处理离线反馈 4 和活动反馈 5，复核来源后输出精简修订输入，不产生需求或批准。历史离线包 2／3／4 可用 `archive-inspect` 只读核验，旧反馈 2／3 已停止接收。完整命令与安全合同只在[反馈消费合同](../platforms/shared/skills/xy-ui-design/references/prototype-feedback.md)维护，避免此处复制第二套格式权威。

## 任务池持久恢复

新 PM 使用当前 SessionStart 给出的物理入口和本次会话参数，在 `write` 下执行 `project-recovery`。入口校验宿主当前会话身份。无参数时检查本端本项目的其他 PM。能证明启动许可尚未发出的领取可自动撤回。

检查 `automatic`、`retained` 和 `released`。收到 `preview` 时先展示所涉原件、任务、路径和原因，核对是否停写。用户在同一会话发送返回的完整 `user_message` 后，保持原选项并加 `--apply`。新消息、原件或执行证据变化后须重新检查。每份原件单独提交，中断后重新扫描剩余项。

明确要求[全部释放或释放并继续](usage.md#执行中断后怎样继续)时，用 `--mode release` 或 `--mode release-continue` 及 `--all-project`。这两种操作包含当前 PM。指定需求时改用 `--request-id` 并按需限定 `--task-id`，不能扩大为全项目。

对 `parked` 请求使用 `project-recovery --mode continue --request-id REQUEST`。若显示 `check_siblings`，先处理同一原件中仍受保护的绑定。转入当前 PM 后重新读取 `resume-view`，使用当前摘要和常规 `prepare-agent` 流程。旧身份、签收和验收结论不能替代新执行的凭据。参见[随包操作说明](../platforms/shared/skills/xy-workflow/references/runtime-records.md#project-recovery)。

对于 `released` 中仍有 `protected` 的隔离记录，按[项目恢复](../platforms/shared/skills/xy-workflow/references/runtime-records.md#project-recovery)用原 owner 摘要、请求和任务精确查询。只读 `inspect-recovery` 返回 `eligible` 时租约仍在。写入口 `project-recovery --mode recheck` 仅复核已授权的撤销，核实原件、封存证据和登记代次后按任务回收。核对 `automatic`、`retained` 和最新 `inspect`。出现 `stop_unverified` 时记录原因和剩余保护，勿重复申请释放或手改登记。

默认恢复视图只列当前登记。查已退出请求的历史交付时加 `--request-id`。需要减少重复字段时用 `--display concise`，结合相同任务的执行行读取检查点。同一查询保留了完整结果时，才可带上一次的 `--known-fingerprint`。

原 PM 看到 Writer 已结束时，先区分是否已签收。已签收的 Codex 回合按[执行名额](#codex-writer-执行名额)核实终态和写租约。没有签收的实例要先审查原始启动和实际影响，再预览核销。每次执行后都用返回的查询参数刷新。只凭列表中看不到实例、工具退出码或上轮成功记录均不得释放。

Codex 与 Claude Code 的正式任务池分别位于 `$PLUGIN_DATA/task-pools/` 与 `$CLAUDE_PLUGIN_DATA/task-pools/`。项目以物理路径定位并核对文件系统节点。PM 槽绑定宿主和会话。不同宿主对同一工作区独立运行，不能跨端复用领取或据另一端的空池判定文件空闲。隔离验证分别传入两个真实宿主的专用目录，检查另一端的目录和旧共享池均无变化。

原 PM 用 `resume-view` 查看当前阶段、证据缺口和下一步。需要排查登记时用 `view`，需要刷新持久槽内已登记原件的占用信息时再运行 `recover`。旧临时索引不参与当前任务池，`recover` 不导入旧登记或外部回执。维护时使用原项目物理路径和原宿主 PM 身份，从同一已安装包的 `source_pack.py helper --project <project-root> lib/task_pool_cli.py` 调用下列子命令。

```text
resume-view --root <project-root> --pm-id <host:session>
view --root <project-root> --pm-id <host:session>
recover --root <project-root> --pm-id <host:session>
claim-receipt --root <project-root> --pm-id <host:session> --record <record> --request-id <request> --task-id <task>
```

`recover` 返回 `absent` 表示未找到该 PM 的持久索引，返回 `blocked` 时按 `errors` 核查原件。若领取后回包丢失，用 `claim-receipt` 取回尚未绑定的原领取回执。证据缺失或冲突时保留未核实的占用并报告，不能从空目录重造历史。

派发回执的 `target.record` 是 task、update、绑定和收口使用的原始定位。查询返回的 `storage_path` 用于核验当前权威字节。更新须按原定位和期望 SHA 执行，不能直接编辑持久文件。后续交接仍需真实宿主创建与绑定证据。

三端共用的原件及回执写入工具在成功和异常路径自行回收本次写入的临时文件。验收下载与解压副本由创建者用专用临时目录托管，完整验收日志和交付证据存放在目录外。收口只消费本请求已核实的临时观察批次。没有待回收状态时报告 `cleanup.status=skipped` 和零个删除文件。手工快照清理继续复核登记、当前收口和引用；隔离验收使用专用任务池。

### 原生绑定与首次交付

开发、只读、证据采集和 QA 均从 `prepare-agent` 发起。按当前宿主观察提供 `--host-available-subagents`。仅在项目明确收紧时增加 `--configured-subagents` 或 `--configured-writers`。不能确认可用数量时先核实宿主。候选列表提供一次并行建议。明确领取会在锁内重新检查目标、真实名额、依赖、审批、路径和语义锁，未领取的相邻建议不会消耗本次机会。

Codex 的 PM 在领取具名角色前，先确认宿主提供该角色，再用同一物理插件包的 `codex-role-preflight` 检查用户级定义和项目内的同名冲突。子代理首轮只回复指定的两行启动确认，不读文件、不调用工具。启动确认不代表签收。

两端使用 `prepare-agent` 返回的原生参数创建一次。首轮只确认启动，禁止调用工具。宿主的 `SubagentStart` 提供实例和角色，但同角色并发时，单凭这些字段无法确认对应的项目、领取与创建调用。待原生返回后，使用同一目标、`--claim-sha256`（准备结果的 `claim_sha256`）与实际 `--agent-id` 提交 `host-event creation`。原 PM 日志与调用均唯一时，省去手工查找日志路径和调用 ID。分步领取使用原回执的 `previous_sha256`。分段或歧义时保留占用，核对原件后显式提供 `--native-parent-log` 和 `--native-call-id`。绑定成功后仅向原实例交接。先检查退出码，再读取对应输出流。下表只适用于绑定提交。

| 退出码 | 结果 | PM 下一步 |
| --- | --- | --- |
| 0 | 标准输出为 `status=bound` 且 `next_action=read_bound_task` | 核对 `target`、`agent_ref` 与原领取、原生调用和结果一致，再按宿主使用首次签发的命令或凭据。 |
| 3 | 标准错误返回 `retryable=true`，包括证据未齐的 `waiting` 或任务池暂忙 | 依 `next_action` 等待证据或稍后重试原调用的核验。保留占用，不补发消息或另启实例。 |
| 2 | 拒绝，或回读已有绑定且 `delivery_status=already_issued` | 停止交付，查看标准错误并核对原件。不得凭历史 `bound` 再次交付。 |

- **Codex** 的具名角色和默认角色都在原 `agent_ref.agent_id` 上执行完整的 `delivery_command`。PM 原样转交命令，不传凭据、不加重定向、不改线程身份或任务池位置。Harness 自动选择 Python，核验原包、私有授权和实际子线程后登记签收。
- **Claude Code** 仍由同一实例通过 `task-read` 取包。只通过私有标准输入传入一行 `delivery_credential`，不得将明文写进消息、命令参数或日志。

两端都要收到 `status=verified`，读完整份 `task_pack` 并核对来源、身份、角色、范围和修订后才能开工。详见[任务包交付约定](../platforms/shared/skills/xy-workflow/references/dispatch.md#deliver-current-task-pack)。

签收时优先原子写入本宿主的私有回执。沙箱明确拒写且原授权仍未读时，原实例只在预留的一次性槽提交证明。Codex 父会话 Stop、Claude SubagentStop 或父会话 Stop 核验原绑定、原包和当前修订后归档。具有原会话身份的 `recover` 也会保全待归档的证明。只读查询和切换预检均不归档。若在首次成功归档前系统已经清除临时槽，无法判定当时是否签收，保留原登记、占用和文件保护，不要重签或核销。

运行时预检中的 `missing_acceptance_slots` 统计签收证明缺失且其他原始证据仍通过核验的任务。它们的 `delivery_status` 保持 `unavailable`。预检仍会拒绝损坏的现存证明、来源、回执或原件。`occupied_executions` 与 `leases` 分别统计执行占用和保护租约。`fixed_entry_claims` 非零时仍有任务依赖原固定物理入口，勿覆盖或清除对应宿主缓存。

若同一请求的新成员已写入原图但尚未显式登记，预检只统计无执行痕迹的待办声明（`unregistered_members`）。原 PM 仍须核对当前原件摘要并显式登记后才能派发。旧成员身份变化、新成员已有领取或执行证据、账本投影不一致时，切换仍会被阻断。

签收或验证受阻时，查看标准错误中的 `reason`、`stage`、`retained_state`、`next_action` 和 `recovery`。其中 `unchanged` 只说明本次未改写状态。身份或凭据无法核实时，回到原绑定检查，切勿在消息或日志中附带凭据。遇到 `acceptance_unknown` 先查 `resume-view`，遇到 `revision_changed` 先核对最新授权和修订，再由原 PM 换发。

- `qa_checkpoint_unavailable` 要求原 PM 复核冻结的审查范围、Writer 验证原件及批准。
- `delivery_projection_changed` 要求核对签发后变化的输入，按原修订流程处理。
- `original_pack_unavailable` 仅允许按签发时的摘要恢复可信原件，不得从现图重建。

**Codex 交接中断时**，原 PM 沿用原项目的 `--root` 和原会话的 `--pm-id`，先用 `resume-view --request-id REQUEST` 核对原绑定和 `delivery_status`。

- `issued` 表示尚未签收。修复运行时或权限问题后，仅让原实例重试原命令。命令丢失时，原 PM 可用 `task-refresh --request-id REQUEST --task-id TASK --agent-id ID` 取回同一修订的未签收命令。
- `read` 表示已签收。如果签收成功后标准输出丢失，Codex 原 PM 通过 `task-refresh --recover-read` 获取只读重取命令，交给原实例。Claude Code 原实例通过 `task-read --recover-read` 和原凭据重取。须核对 `verified`、`recovered=true` 和当前修订。原签收继续有效。
- 状态不明时保留占用。若首次签发在提交前中断，用原调用 ID 重新核验创建结果。

若决定放弃仍为 `issued` 的首次交付，原 PM 须核对父子日志原件、原创建调用和最后一次交接的完成记录，再用完整的 `list_agents` 结果确认该实例已结束。启动确认或工具退出码都不能单独证明终态。审核实际命令及其影响，确认没有工作仍在运行后，按[未签收核销步骤](../platforms/codex/references/pm-integration.md#resolve-an-undelivered-bound-child)向 `settle-undelivered` 提交影响审核文件及其摘要。

`review_ready` 预览仍保留占用。核对证据后，保留原参数，追加 `--confirm-sha256` 并传入预览返回的 `confirm_sha256` 再提交。期间发生签收、授权更换或证据变化时须停止核销。只有回执同时满足 `status=withdrawn`、`outcome=bound_undelivered`、`active=false` 才确认释放占用。核销不代表任务成功，也不自动授权重派。

### Codex Writer 执行名额

Codex 原 PM 调用 `recover`、`prepare-agent`、`claim` 时，Harness 会复核签收和最新宿主回合。只读查询不修改占用。根据 `execution_recovery` 核验已有交付、重新准入或审查未签收的终态。Claude Code 沿用本端结算流程。

开发、QA 和设计的临时交接副本随领取登记。请求完成验收且全部相关实例有可信终态后，按登记位置和文件身份回收副本，并复查同一 PM 下满足条件的游标。缺少定位、内容变化或状态未知时保留现场。领取原件、任务包、验证证据和回执继续保留。

同端切换构建前，维护入口校验将成为回滚点的当前包。当前包损坏时停止升级，仍可通过 `rollback` 恢复到校验通过的上一包。升级不会替换在办领取固定的来源。

`active` 表示领取仍待结算，`execution_active` 表示准入时仍计入执行名额。两者都不能证明宿主正在运行。已签收且父子原生日志可核实最新回合时，无需为归还名额额外调用 `list_agents`。列表缺席本身不能证明停写，若列表仍显示运行中或身份冲突，保留保护。对 `RUNNING`、`delivery_status=read` 且尚待验收的 Writer，按原领取的定位和当前原件 SHA 调用 [`release-execution`](../platforms/shared/skills/xy-workflow/references/runtime-records.md#codex-writer-execution)。启动不明、未签收或终态证据过期时保留占用。

`execution_released` 保持 `active=true`、`execution_active=false`。新回执 `file_protection=false` 表明路径和语义租约已归还。旧回执只归还名额时仍有保护，按 `inspect` 核实。原 PM 可直接核验已有交付。续派前检查文件和依赖是否变化，`resume-execution` 复核最新回合、容量和资源冲突后原子取回名额与写租约。冲突时不得唤醒原实例。

对仍待交付的 Writer，普通修订或续派前先重新准入。若原 PM 直接验收后 Full QA 给出正式 FAIL，先在 `BUILD_VERIFIED` 提交 [`rework_from_qa`](../platforms/shared/skills/xy-workflow/references/runtime-records.md#writer-qa-rework)。返工修订进入 `DECLARED` 后，按原依赖、批准和资源约束让原实例回到 `RUNNING`，再重新准入。

`resume-execution` 使用当前 `--expect-sha256`、最新未消费的 `--execution-sha256` 和三项容量 `--configured-subagents`、`--configured-writers`、`--host-available-subagents`。收到 `execution_resumed` 后按 `next_action` 执行。普通续派用 `followup_task`。遇到 `refresh_bound_task` 先用 `task-refresh` 换发，再通过 `followup_task` 将新命令原样交给同一实例，核实签收后登记 `task-ack`。宿主启动下一回合前，`pending_resumes` 持续预留名额。准入失败则等待，回包丢失先核查原实例和预留状态。

### 谁能临时接手

主会话按[职责分工](usage.md#pm-持续接单与调度)继续处理需求、派发和交付。受管执行遇到异常时，先核实原任务、签收与宿主终态。原实例可恢复、还有正常的专业派发路径或只是名额暂满时，继续原流程。

当前 [PM 例外入口](../lib/harness/task_graph/pm_exception.py)只处理能由原 PM 证明已核销启动异常、同一具名角色的正式预检仍失败的 Codex 任务。先用 `pm-takeover` 预览并展示本次路径、任务及授权原文。只有原用户在原会话明确同意这一次范围，才提交原生日志复查。缺少证据或已有冲突时不得接手。完成局部工作后用 `pm-return` 归还，再由专业角色复核实施并交独立 QA。该例外不赋予直接签发验收的权限，不适用于 Claude Code。

### 任务证据与长期知识

开发自查和独立 QA 分别保留自己的验证记录。调用 `run-verification` 时让已批准的测试程序从环境变量 `AWF_VERIFICATION_ARTIFACT_DIR` 取得本次输出目录。用 `--artifact` 指定需要保留的文件。测试程序先对业务数据脱敏。不要把截图、数据库比对、运行日志和一次性脚本作为长期文档交付。

用任务池的 `evidence-view` 定位原始证据。先按项目、原 PM 和请求筛选，再用 `--task-id` 选任务，用 `--evidence-sha256` 展开某次运行的原件位置。可按[请求证据说明](../platforms/shared/skills/xy-workflow/references/runtime-records.md#request-evidence)读取保全路径。缺失结果和摘要不符都不能用于签发通过。恢复时先读当前任务和未验范围，只有核对问题才读取相应原件。

在任务池登记时保留受控目录的初始状态。派发、交付和收口时检查实际变化，包括未纳入 Git 的文件。项目手册等需要独立交付的文档要明确写入范围。这些检查不会阻止其他进程直接写文件，检测到异常时应先保护原件再协调处理。没有原始基线的在办请求不能把当前目录直接当作原始状态。应沿原绑定版本核实，恢复原件或另行规划。

对已通过独立验收的行为，PM 只更新现有业务主题中的变化和必要的证据引用。项目记忆候选通过 `memory-screen` 按项目身份、来源文件摘要和行号筛选，正文取自核实的来源。筛选本身不会写入记忆服务。调用方仍需核实服务的项目隔离能力、来源与复用价值。未指定候选时跳过，筛选失败时不转存自由文本。

参见[连续测试时记录放在哪里](usage.md#连续测试时记录放在哪里)。

### 怎样避免重复验证

独立 QA 可用 [证据检查入口](../lib/delivery/qa_handoff_cli.py) 的 `check-verification --writer-evidence --summary` 取得各项原始验证引用与复用判断。核实实际命令、日志及覆盖面。没有声明的依赖必须另行核实。输入或环境改变、日志缺失时，查清影响并只安排相关补测。此前成功的记录不能代替当前范围的独立判断。

### 普通 Full 请求的分批独立验收

在 `host-event writer` 或 `resume-view` 的检查点看到 `provide_exact_batch_scope` 时，核对 `batch_candidates` 中的 Writer、依赖和已有批次。选取已经交付且可以单独核验的功能组，按该组实际修改提供范围证据。对 `writer-to-qa` 使用原有的 `--scope` 和 `--scope-sha256`，在范围文件中加入 `batch_writer_ids`。例如先审商品模块时，可将它设为 `["catalog"]`。范围还要覆盖依赖闭包中实际参与交付的 Writer，保留原 `scope_ref.repositories` 和适用的 `diffs`。不得混入其他请求的任务、未验证的交付或与本批无关的文件。

普通 Full 的分批入口适用于没有 Foundation 阶段和隔离集成工作树的任务图。每批使用返回的 QA 任务 ID，以 `qa-ready --task-id` 核对该批，按返回的 `qa.target` 领取或续办。`qa.next_action` 和 `qa.claim_blockers` 只指当前批。若同时返回 `qa.parallel_next_action=provide_exact_batch_scope`，继续检查 `qa.batch_candidates`。恢复或收到 Stop 提醒后，核对 `resume-view` 中各项 `qa_checkpoints` 的 `next_action` 和完整候选列表。

逐组更新同一原件，每次冻结或领取后刷新摘要和候选列表。核对领取条件、文件保护及剩余名额，先为所有可并行的独立组派齐各自的只读 QA，再等结果。按可单独验收的功能分组，避免按文件拆批。某组等待或返工期间，其他就绪组和无关开发照常推进。QA 核实冻结范围并交回正式结果，原 PM 用 `settle-qa-result` 核验。批次回执不替代请求级独立 QA。查看 `qa_checkpoints` 的 `batch_reviews`，仅使用仍然有效的结果。若返回 `recheck_required`，先确认具体变化及需复验的范围。失败沿用原开发者返工、原 Reviewer 复验的处理方式。

在审期间追加工作仍经 `replan` 预检、提交并以新摘要登记，独立追加不扩大原来的签收范围。若原包按完整请求冻结，新增独立工作后原包仍可显示 `kind: request`，该次回执按 `stage: batch` 结算。最终验收使用全量范围，省略 `batch_writer_ids`，检查全部有效交付、跨模块影响和集成证据。只有本请求当前正式验收通过才能结算交付。

### 实施交付与独立验收

恢复 Full 请求时，按 `resume-view` 中的任务逐项核对。未绑定的先查原调用，已绑定未签收的按[首次交付](#原生绑定与首次交付)处理。对已交付的 Writer，先核对宿主终态、当前任务包和验证原件，再用 `writer-to-qa` 登记。缺少可信终态时保留占用。Stop 提示只指向待办，不会代派、结算或释放实例。

Codex 的 Full 请求确实无法继续时，原 PM 将当前 `qa_checkpoints` 中的 `blocker_report` 或英文 `blocker_report_en` 原样单列一行放入最终答复，另行说明原因和恢复办法。Stop 匹配到完整行后，同一阻断在后续回合与恢复视图中标为 `blocker_reported=true`。只查状态、收到提示、输出一般性摘要都不会触发去重。新请求、签收、修订或相关证据变化须重新核对。后台结果、正式汇报和独立验收继续各走原入口。

提交源码补丁时，登记实际改动路径，包括重命名前后的路径及删除项。仅登记补丁文件不能代替源码归属。纯文档或仅交付补丁材料按实际交付物核验。对源码实施，`git diff --check` 和 `git apply --check` 只能补充格式与可应用性检查。

签收后，原 Writer 通过 [`run-verification`](../platforms/shared/skills/xy-workflow/references/runtime-records.md#verification-runner) 验证当前交付。Codex 自动核验已绑定的子线程和签收授权，Claude Code 仍通过私有标准输入传入当前凭据。

- 有文件改动时，每个交付文件传一个 `--changed-path`，多仓使用相对实际执行工作区的路径，如 `api/src/main.py`。单仓、子仓和非 Git 目录都可核验，无须在父目录建仓。重放会复核增删改和路径边界。
- 无文件改动时，`--outcome no_change --reason '具体理由'` 需要实测现有行为。已授权的配置或数据操作使用 `--outcome operation`，最后一条成功检查的合并输出须为单个脱敏 JSON 对象，`before`、`after` 和 `result` 都是非空字符串，前后状态须不同。两类结果都须保持签发时的文件基线并提交真实验证原件，不能用空清单交付代码。
- 区分工具退出码和检查的 `status`、`exit_code`。命令不匹配时核对签收包的原文，范围过期时核对授权和输入。失败或超时保留原日志，不能凭工具退出 0 或存在回执判定通过。若操作结果不明，先核对实际状态，避免重复写入。

普通 Full 请求进入最终验收时，先确认所有有效 Writer 的验证已齐备，再核对本请求实际差量并提交 QA 范围。混合交付由同一位独立 QA 核对代码差量与 `writer_outcomes` 中的原始证据。已派发的回到原 Reviewer 核对收件，失败由原职责实例返工、原 Reviewer 复核。用 `settle-qa-result` 核实本请求的正式回执。PM 自测、其他请求的 PASS 或图上已声明 QA 都不能代替本次验收。

若受审操作的 `reviewed_paths` 为空，QA 单列阻断发现，用 `evidence_refs` 唯一指向本轮冻结的 `verification` 或 `runs` 原件，例如 `verification-run:<run.path>@<run.sha256>`。文件缺陷另列。原 PM 核实正式 FAIL 后用从 0 起算的 `finding_index` 和该项的 `affected_outcome`（原 `task_id` 与完整 `verification` 引用）返工，不填 `affected_path` 或 `rule_id`，也不重复执行操作。

### 只读与取证任务结算

原 PM 通过上述 `lib/task_pool_cli.py` 入口处理 `read_only` 和 `evidence` 任务。先用第一条命令查看 `waiting` 回执列出的缺项。绑定实例签收任务包后，第二条命令会定位实际交付的原件，并预览结算结果。

```text
settle-result --root ROOT --pm-id PM --request-id REQUEST --task-id TASK
settle-result --root ROOT --pm-id PM --request-id REQUEST --task-id TASK --completion EVENT --result FILE [--check EXIT LOG ...]
```

每项检查按声明顺序用一组 `--check` 提供实际退出码和完整日志路径。收到 `preview` 后，PM 核对同一实例的真实完成事件、实际交付的任务包和结果是否满足要求，再把 `submit_args` 按原顺序逐项传回同一入口。成功回执为 `settled`，且 `active=false`。

**提交后回包丢失时，先重复第一条只读查询。** 仅传原项目物理路径、原 PM 身份、请求编号和任务编号。不要重发旧 `submit_args`，其中的原件摘要和确认参数在结算后已经过期。按查询回执处理：

- `replayed` 表示已核验原结算证据。确认 `active=false` 后按 `next_action` 恢复调度，无需再次提交。
- `waiting` 表示尚未结算。按 `missing` 补齐本次交付材料，重新预览，核对后只提交新预览返回的参数。
- `blocked`（退出码 2）时，按 `reason` 和 `next_action` 排查并重新查询。占用状态未知时保留占用。

实施交付仍走 `writer-to-qa`，独立 QA 结论使用 `settle-qa-result`。普通只读审查不能替代独立验收。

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
| 派发准入、任务池和 Agent 实例续用 | [dispatch/](../tests/harness/dispatch/) |
| 任务结算 | [settlement/](../tests/harness/settlement/) |
| 基础验收、评审目标、规则路由和 QA 交接 | [qa/](../tests/harness/qa/) |
| Git 工作树交付与原生用量回执 | [delivery/](../tests/harness/delivery/) |
| 宿主安装、发现、能力与派发回执 | [hosts/](../tests/harness/hosts/) |
| 运行时、物理资源与精选依赖加载 | [runtime/](../tests/harness/runtime/) |
| 会话范围、插件工作流与跨阶段收口 | [integration/](../tests/harness/integration/) |
| 工作流与维护规则、角色、PM 任务评估及共享写入的历史对照 | [contracts/](../tests/harness/contracts/) 与[脱敏场景](../tests/harness/fixtures/task_assessment/) |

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
