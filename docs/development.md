# Agent Workflow 3.0 开发手册

源码使用独立的插件和组件版本文件。准备候选时，在本地构建组件 ZIP 并生成 unpublished 描述。正式发行须使用通过 CI 的原始归档，经发布、重下载验证后生成 published 描述。[插件版本](../product/PLUGIN_VERSION) · [组件版本](../native_config/VERSION) · [发行记录](plans/stable-product-release.md)

薄启动器向独立组件传入 `--preparation-source`，使用随插件固定的组件版本和摘要。[组件描述](../plugins/maintenance/component.json)

## 权威与职责

三个宿主用英文发现和执行插件能力。自维护 Skill 的正文与引用规则、角色指令、Hook 注入提示、构建器生成的启动说明、任务包及 helper 返回给 PM 或子 Agent 的执行提示，以及用于发现的 `description` 和短描述均使用英文。验收从实际发行 ZIP 读取这些内容，覆盖正文和投影。安装手册、面向用户的界面和答复沿用读者语言；机器解析的固定标记、用户原话与需逐字生成的中文模板保留原文。[角色语言合同](../product/AGENT_SCHEMA.md)

| 路径 | 职责 |
| --- | --- |
| `product/WORKFLOW.md` | 工作流唯一产品权威：Light/Full、确认、调度、所有权、QA 与收口 |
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

仓库只维护 3.x 插件和独立的 Native Agent Config。旧中央运行时、TUI 和安装器的实现可从 Git 历史查阅。四份早期插件记录在 `docs/archive/`，当前计划保存在 `docs/plans/`。

维护任务图时，从 [Harness 图模型](../lib/harness/task_graph/model.py)和[快照校验](../lib/harness/task_graph/snapshot.py)进入。修改持久池先核对[索引事务](../lib/harness/dispatch/pool_index.py)的锁顺序，用现有[任务池回归](../tests/harness/dispatch/test_task_pool.py)验证中断恢复，用[结算回归](../tests/harness/settlement/test_task_settlement.py)验证单槽续派。旧派发导入和命令的使用者可继续经 [lib.dispatch_admission](../lib/dispatch_admission.py) 和[正式 CLI](../lib/dispatch_admission_cli.py)调用。

## 本地构建

普通用户优先使用[远程安装](../plugins/INSTALL.md)；本节仅供源码开发、离线候选和发布维护，不作为普通用户安装前置。源码开发需要 Git、已有 Python 3.11+ 和 Bash。

调整插件版本时，先修改 `product/PLUGIN_VERSION`，再从仓库根运行同步命令，将三份文档的改动与版本文件一起提交。

```bash
bash lib/python_runtime.sh -B -X utf8 packaging/build_plugin.py --sync-version-docs
```

命令同步仓库 `README.md`、`plugins/INSTALL.md` 和 `plugins/PLUGIN.md` 的当前插件版本声明。历史版本和独立组件版本保留原文。单端打包与整批候选构建都会检查这些声明，遇到遗漏会列出文件、行号、实际版本和期望版本并退出。

使用已有 Python 3.11+；选择器只发现已安装解释器，不安装软件或修改 PATH。每次输出使用源码树外的新目录：

```bash
bash lib/python_runtime.sh -B -X utf8 packaging/build_plugin.py \
  --host all --output-dir /absolute/new-output-directory --local-source
bash lib/python_runtime.sh -B -X utf8 packaging/build_candidates.py \
  --output-dir /absolute/another-new-output-directory
```

插件 ZIP、完整 local-source ZIP 与本地市场目录用途不同；构建本身不安装到用户客户端。Codex/Claude 开发本地市场名为 `xy-workflow-local`，正式远程市场为 `xy-workflow`，历史 alpha 市场为 `xy-workflow-alpha`；来源变更通过官方客户端明确执行，不能当作自动迁移。候选编排核验两产品版本、同一修订与源码摘要、包种类和包摘要，拒绝混包、源码漂移及覆盖旧输出。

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

发布器校验候选来源、摘要、版本与干净输入，向固定仓库 `Geoege-xll/agent-workflow` 的 所选渠道的 `plugins-codex-*`、`plugins-claude-*`、`plugins-antigravity-*` 投影对应宿主完整来源。正式渠道市场名为 `xy-workflow`；历史 alpha 市场为 `xy-workflow-alpha`，开发本地市场为 `xy-workflow-local`，均取自唯一命令身份声明。拒绝未知分支和同版不同载荷；相同输入重发幂等，三个分支通过普通 Git atomic push 一并发布，不 force 覆盖未知历史。

CI 验证作业与发布作业分离，只有专用发布 job 获得写权限。正式 Git 分发与官方公开目录审查分别判断，渠道名不授予额外权限。实际分支与安装发现应在发布后分别核对，并与源码 SHA、artifact 和载荷摘要对应；设计与验收见[远程安装计划](archive/plugin-remote-install.md)。

发布作业在 `RUNNER_TEMP` 下为每次候选下载创建独立目录，下载 ZIP 和解压副本在步骤成功或失败退出时一并清理。发布 JSON 回执与 GitHub 作业摘要存放在候选目录外，CI 原始候选附件和正式包按发行流程保留。用 `bash scripts/test_workflow.sh tests.packaging.test_plugin_source_publication` 可在临时本地 Git 仓库复现发布与清理检查。

独立工具的源码命令、HTTP 生命周期、包结构和恢复资料边界见[原生配置说明](agent-configuration.md)。组件发行描述只登记实际发布且下载校验过的资产，不猜测 URL，不把本地构建成功写成公开稳定发行。

两个产品分别版本化：先消费独立组件同 SHA 成功 CI 的原始包正式发布，实际下载核验后由唯一 `build_config_distribution.py` 生成 `published` 描述，再由最终插件 CI 固定绑定。最终候选的 Native ZIP 必须与已发布正式包同字节，之后才能发布插件及三个 stable 来源；同一版本不得重绑不同字节。Native `0.1.5` 的正式来源确定后，其源码与独立包 README 即保持发行冻结；后者来源于 `packaging/build_agent_config.py` 内的 `README` 常量，不得以同版本修改载荷。既有 `0.1.4` 发行资产保持原样。

Codex 七角色的完整原生定义只由同源角色生成到插件非发现目录`native-agent-templates/codex`；插件安装和更新本身不向用户或项目根自动写入。从完整 Codex 插件显式执行`xy-config open`时，按来源校验和 CAS 自动补齐用户级缺失定义；当前项目已有同名则跳过，不写项目文件。已有定义、正文、模型与推理字段保持，重复打开及升级不重写。网页不再提供手动准备入口，模型与偏好保存仍须预览确认。启动器的`state/<host>/<组件版本>/source-<插件物理根SHA-256>`按宿主、已校验组件版本和解析后的插件物理来源隔离连接状态，同一身份复用服务；实际宿主配置根仍唯一，不复制或迁移模型、原生定义和调用偏好。旧`state`服务不自动停止或删除。

原生文件创建、发现、宿主加载、按名称调用与实际模型分别验收。项目信任不足或会话未暴露 `agent_type` 时，保留实际能力边界；不能将该限制替代功能 QA 的通过或失败证据，也不能改写用户信任或功能开关补造运行结论。

## 项目与原型边界

### 工作台视觉参考

工具外壳的视觉参考为 [Solid Glass（deeplethe/solid-glass）](https://github.com/deeplethe/solid-glass)，本轮固定参考[提交 6e8903e494a15491ceda38fafea5056c95a74d44](https://github.com/deeplethe/solid-glass/tree/6e8903e494a15491ceda38fafea5056c95a74d44)。采用其材质层次和控件风格，覆盖 Agent 配置控制台、原型交付外壳与评审工具；画布内业务原型的字体、色彩、布局和交互保持独立。上游使用 [MIT 许可证](https://github.com/deeplethe/solid-glass/blob/6e8903e494a15491ceda38fafea5056c95a74d44/LICENSE)，改编代码须保留版权、许可与固定来源记录。

用户已确认三页交互原型，具体范围、依赖指纹和实施状态见[工作台工具外壳视觉统一](plans/workbench-solid-glass-style.md)。上游更新只作为后续评估输入，不在运行时加载远程样式，不因更新参考自动重写业务稿件或恢复发行。

画布尺寸与手势分别归`canvas-presentation.js`和`review-camera.js`，file／HTTP子稿桥复用该边界。普通滚动留给原型内部，到边界也不接续相机平移；空格加拖动／中键平移，Ctrl／Cmd加滚轮或工具按钮缩放，画布聚焦时保留方向键操作。固定视口按明确声明取值，响应式稿按画布可用视口展示，不能用业务内容的整页高度撑大iframe再缩成一张长图。右侧评审清单独立滚动，工具不能改写业务内部滚区或全局禁用触摸。

插件资源从同一安装版本精确解析，helper 在明确的实际项目目录执行；项目 adapter 与插件权威分开。inspect 只读，显式 apply 仅创建缺失的最小 `.awf/project.yaml`。不能写全局或项目指令替代官方发现、Hook 信任和权限审阅。

原型工具必须接收任务已选择的同一adapter，沿其`docs.plans`和`docs.standards_root`读取。计划仅维护Markdown；具体 HTML 保存业务设计与必要的开发说明，校验业务资产和视觉依赖指纹。3.0.4交付前先从物理插件解析`templates/prototype/page.html`，再通过白名单helper执行`prepare-delivery --root --adapter --pages`，最后以相同项目／adapter及本轮需求、request-id、明确pages执行`open`。正式入口是项目具体HTML的file URI；文件页提供默认收起的浮动目录、可缩放画布与开发说明弹窗，“进入评审”新开同一页。评审进入即批注，无目录、预览切换和开发说明。缺少准备准确报`preparation_required`；file按钮不负责启动Python，服务由Agent在交付时准备并启动。

业务HTML只增加固定受管入口，不复制业务稿或通用工具；`.xy-prototype-entry`连接到用户级共享工具，唯一`delivery.html`投影中央shell。目录最多256页，单次open仍只绑定同一已批准需求的最多16页，其他页可有独立请求绑定。已有index及旧壳属于历史资料，不作为新交付入口；只有明确证明纯导航／工具、保留可恢复原件并获得对应项目清理授权后才清理，不按文件名删除业务首页或共享CSS／JS。维护规则见[文档与原型指南](plans/workflow-document-lifecycle.md)。

反馈入口复用`lib/documents`与`templates/prototype`的现有白名单打包。`prototype_file_entry.py`管理受管入口、公开目录与共享缓存；`prototype_live.py`、`prototype_service.py`和`prototype_server.py`分别负责活跃来源、生命周期及受限HTTP；来源定位、反馈消费与历史不可变包沿原模块分工。当前live反馈为5，控制凭据不进入文件页或业务iframe。历史`prepare`及feedback2／3／4继续按原协议只读消费，不替代当前`prepare-delivery → open`路线；`validate`严格复核来源后输出精简修订输入，不产生需求或批准。完整命令与安全合同只在[反馈消费合同](../platforms/shared/skills/xy-ui-design/references/prototype-feedback.md)维护，避免此处复制第二套格式权威。

## 任务池持久恢复

三端同一运行账户使用 `~/.xy-workflow/task-pools/`。项目目录按物理路径定位，并核对该路径当前文件系统节点。PM 槽包含宿主和会话身份摘要。验证可以在可信启动环境设置 `AWF_TASK_POOL_STATE_HOME`，指向预先创建的私有绝对目录。它适用于当前进程和继承环境的子进程。

`task_pool_cli.py recover --root <project-root> --pm-id <host:session>` 可在旧临时目录仍完整时检查并迁移该 PM 的 3.1.3 登记。常规只读查询不会迁移。已接受的原索引与原文件仍留在原位。确实在临时交接目录的原件启用新持久权威，其他已登记原件继续由原位置提供。缺失或冲突的登记项保留占用并阻断准入，恢复源后重新运行同一命令。完整旧登记在迁移前已被系统清理时，必须依靠另外留存的真实原件与登记资料核对，不能根据空目录重造历史。

旧项目可能残留没有索引的空 PM 槽。这类槽会阻断全项目登记扫描。此处的空槽预览、隔离和回退仅在 Codex 原生 PM 的受管终端支持。先核对原会话已停止使用该槽，且没有要恢复的登记、原件或活动占用。使用报错给出的精确 SHA-256 槽名，沿同一已安装包的 `source_pack.py helper --project <project-root> lib/task_pool_cli.py` 调用。每次只操作一个槽。

```text
recover --root <project-root> --pm-id codex:<session> --legacy-empty-slot <slot-sha256> --legacy-empty-preview
recover --root <project-root> --pm-id codex:<session> --legacy-empty-slot <slot-sha256> --legacy-empty-confirm <preview-sha256>
```

预览只读。确认时重新核对物理目录、用户归属、槽锁、项目登记锁和预览指纹。任何目录条目、最近五分钟内的修改或同名持久槽都会阻止隔离。命令将空槽整体移到同一系统临时根内、请求清理范围之外的项目专用私有目录。隔离回执保留源路径、目标路径和目录节点。系统可能回收临时目录。隔离仍在时，可在上述两条命令都加 `--restore`，先获取新的回退预览，再用它的指纹将目录移回空缺的原位置。恢复旧槽后会重新触发缺失索引检查。需要恢复登记、原件或在途回执时，使用相应原件和常规 `recover` 入口。

派发回执内的 `target.record` 仍是精确任务定位，可直接用于原有 task、update、bind 和收口。对临时原件，查询返回的 `storage_path` 可定位核验用的当前权威字节。直接编辑旧文件或持久文件会绕开协议。现有 update 按原定位和期望 SHA 执行，且后续交接仍需真实宿主创建与绑定证据。领取后若原回包丢失，用 `claim-receipt --record <record> --request-id <request> --task-id <task>` 加当前项目与 PM 参数重取仍在途的原回执。仍在途的 3.1.3 原回执可以显式提供给 `recover --receipt <path>` 核对和保全。

三端共用的原件及回执写入工具在成功和异常路径自行回收本次写入的临时文件。验收下载与解压副本由创建者用专用临时目录托管，完整验收日志和交付证据存放在目录外。收口只消费本请求已核实的临时观察批次。没有待回收状态时报告 `cleanup.status=skipped` 和零个删除文件。手工快照清理继续复核登记、当前收口和引用；隔离验收使用专用任务池。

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

在 `bash scripts/test_workflow.sh` 后可传入完整模块名，如 `tests.documents.test_document_links` 或 `tests.harness.project.test_profile_context`。后者也可写为旧名 `tests.workflow.project.test_profile_context`、`tests.workflow.test_profile_context` 或 `tests.test_profile_context`。每种写法都支持追加测试类名及方法名。混合选择时同一用例只执行一次，`--list` 显示实际限定名。纯文档整理以受影响引用、链接、原型静态合同及独立文档复核为准，不重复无关全量回归。

离线包清单、来源 SHA、静态配置和安装发现只证明各自层次。默认 PM、fresh/handoff_only、新 Agent 模型与推理生效、持续接单、同 ID 追加和独立 QA 收口需要对应真实宿主事件。包内 `runtime_verified:false` 不因构建成功自动改为 true。

### 三宿主修复后复测

任何一端修复后，Codex、Claude Code 和 Antigravity 都须更新到用同一份冻结源码构建的最新候选。先收尾或交接活动任务，为三端保留旧候选的回滚点，再按官方插件管理流程或已有的受管流程加载同一候选清单中各自的包。[本地构建与加载](#本地构建) · [官方更新、旧来源与卸载](../plugins/INSTALL.md#更新旧来源与卸载)

正式复测前，逐端清理 `xy-workflow` 已失效且无活动引用的旧测试缓存，以及确认可以回收的本轮临时材料。先核对插件名称、来源、版本、物理路径、登记状态和活动会话引用，确认相关测试会话已退出。停用、卸载与移除来源分别使用官方入口。保留会话及历史、登录、用户配置、原生角色、权限与 Hook 信任、其他插件、回滚材料和验收日志。

逐端记录实际运行的客户端及版本、候选标识、插件加载入口、实际来源或物理根、归档或载荷的 SHA-256、启用与 Hook 等实际生效状态及回滚点。用这些证据与冻结候选清单逐端比对，三端均确认加载正确后再并行复测。任一端不一致或无法精确核验时，该端保持待验，本轮正式三端复测暂停。

每端指定一个原生主会话做连续接单测试。在服务审计仍运行时，用户在同一主会话追加 Web 审计和实施请求，验证主会话保留已有任务范围、独立派发新增工作、后台结算，并在收口时覆盖全部任务。辅助复测优先按测试方向复用已有会话或工作区。若首次加载、权限或配置恢复需要独立初态，或不同复测条件会相互干扰，可按需追加原生测试会话或工作区。记录各测试会话的验证对象、会话 ID 和实测结果。追加时同时记录原因，新增工作区时一并记录工作区标识。跨候选仅在宿主证据确认该会话实际加载新候选、任务状态及其归属清楚时复用，否则只替换受影响的测试会话。源码回归可独立用于定位。旧日志留作历史对照，本轮验收以该候选上新取得的宿主证据为准。

历史宿主安装、模型运行、失败及未验证范围在[原生验收记录](archive/plugin-v3-native-acceptance.md)和[发行主题](plans/stable-product-release.md)中按实际版本保留。插件与独立组件的版本号分别管理，历史单项成功不能扩大为新版本实际运行通过。Windows 暂停，活动任务跨插件更新自动保留协议尚未实现，更新前先收尾或交接。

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

生产职责实例完成必要验证后交请求级唯一独立 QA。返工由原职责作者处理，增量复核沿用原 Reviewer。QA 通过后的顺序仍为受控文档投影、PM 提交评估、记忆收口、最终报告。PM 根据已有授权决定 Git 操作与发布范围。候选附件、独立组件预发行、插件公开市场、源码合并和本机安装分别记录。

旧渠道与旧计划执行记录可从 Git 追溯。当前导航不保留退役 TUI、中央运行时或旧同步说明；有效的确认、PM 调度、原型、QA、交付、主题文档与 notes 归属要求已归入使用手册和文档指南，执行权威仍由产品与 Skill 源维护。

两个独立产品按原字节交付 `product/command_identity.json`，由加载器核对冻结身份。该文件包含配套组件发行时的别名快照。工作流当前提供的精选入口由 `lib/skills/role_skills.py` 决定，打包时逐项核对实际适配器。配置业务不导入工作流服务。组件状态以 `plugins/maintenance/component.json` 为准；正式候选先从实际独立 ZIP 生成 unpublished 描述，经成功 CI、真实发布与下载核验后才更新为 published。
