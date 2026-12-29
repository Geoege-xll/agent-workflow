# 安装 xy-workflow 正式插件

0.4.52 本轮重构后的独立 Native Agent Config 离线 ZIP 含 54 个成员，221,567 B，SHA-256 `612e5b4b09ed57c31bab8634363c861b0738887d10f42b8b70621358b7ff77f5`，状态为 `unpublished`。完整七包由同一源码重新构建，以对应的 `candidate-manifest.json` 和 `SHA256SUMS` 为准。

本页对应 `xy-workflow 0.4.52`。该源码尚在开发，以下正式分支和下载链接对应已发布的 0.4.5。插件与 Native Agent Config 共用版本。从下文的正式分支安装，或参考[源码本地构建](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/development.md#本地构建)。组件状态与 ZIP 摘要见包内 `plugins/maintenance/component.json`。正式安装使用 Git stable 来源和 GitHub Release，维护入口通过包内组件描述校验 ZIP，实际安装范围与版本以客户端回执为准。Windows 分发暂停。 [插件载荷](PLUGIN.md) · [发行记录](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/plans/stable-product-release.md) · [使用手册](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/usage.md)

本页 `xy-workflow` 身份由 `product/command_identity.json` 唯一维护；使用下列命令时核对匹配的远程分发资产与客户端回执，
不能仅凭源码版本或命令说明判断本机已经切换。活动任务使用原物理资源完成后再按官方客户端切换。

## 如何选择下载包

直接执行下文的官方客户端命令即可从 Git 安装。手动下载时，请在 [0.4.5 发行页](https://github.com/Geoege-xll/agent-workflow/releases/tag/v0.4.5) 选择对应宿主。

| 文件 | 用途 |
|---|---|
| `xy-workflow-<宿主>-0.4.5.zip` | 单个宿主的插件目录 |
| `xy-workflow-<宿主>-0.4.5-local-source.zip` | 完整本地来源，供本地加载或验证。Codex 与 Claude 的本地市场名为 `xy-workflow-local` |
| `SHA256SUMS` 与 `candidate-manifest.json` | 校验下载字节，核对构建提交、宿主和包类型 |

需要管理模型时再按[配置入口](#安装后的模型配置入口)准备 [Native Agent Config](https://github.com/Geoege-xll/agent-workflow/releases/tag/native-agent-config-v0.4.5)。GitHub 自动生成的源码压缩包供源码查阅和开发使用。

## C+ 迁移检查

0.4.5 在 Codex 与 Claude Code 中按会话调度。新会话需分别核对固定入口、活动运行时和配套组件。默认在项目根目录派发。切换安装来源前，请保留在途任务使用的插件路径、工作目录和运行记录。切换前分别检查 Codex 与 Claude 的旧执行者、未完成发布及隔离工作区。确认停写或有效隔离后再切换。两个宿主共用当前系统账户的 `.xy-workflow-guards`。旧运行时不认识这些保护，检测到非空或不可信保护记录时禁止切换到不兼容版本。不能通过删除记录解决占用。

0.4.52 开发版从原生宿主账户的插件数据父目录定位会话。新的物理计划位于该目录的 `.xy-workflow-history/workflows`；已有合法计划留在原市场的 `workflows`，保留其目录节点、所有权、历史和证据路径。通过当前已信任的 SessionStart 恢复原 PM，使用新生成的定位器执行 `session-view`、`session-recover` 和后续派发。旧定位器可以核对原历史，过期代次的写入被拒绝。不要移动、复制或手工清理这些目录。切换到不识别定位合同的旧包前须保留并核实全部原件；旧包本身的历史行为仍由该旧程序及宿主管理，不能把新入口的拒绝写入视为已撤销任意旧程序的运行权限。

## 前置条件

首次迁离前保留在办任务绑定的物理包。迁离后仍须保留在办记录、来源证明和原始证据。新请求登记时 Harness 才能记录文档基线。旧请求缺少该基线时，沿原版本核实并完成交接，不能用现在的项目文件补作登记时快照。无需搬迁历史文档或批量导入记忆。

已有对应宿主的官方客户端、Python 3.11+ 和 Bash。helper 使用包内解释器选择器发现现有 Python，不安装软件或改变 PATH。模型运行需完成宿主登录与实际权限确认；普通工作流不要求配置组件、配置 HTTP 服务或 MCP。三端的工具授权、沙箱和审批由各宿主管理，插件只在自身的任务派发和验收中核对任务原件。

以下命令只管理对应客户端当前安装范围，不自动替换其他用户、业务项目或旧来源。Codex/Claude 的正式远程市场名为 `xy-workflow`，插件名为 `xy-workflow`。三个 Git 分支分别提供对应宿主的已构建载荷，不要使用 main 源码目录充当插件来源。

## 随包精选 Skill

项目自有评估入口为 `xy-task-assessment`。设计和浏览器入口为 `xy-impeccable`、`xy-playwright`，桌面 Skill 使用上游名称 `agent-desktop`。配置入口为 `xy-config`。固定来源、版本、逐文件清单、许可
和资产署名见当前包的 `third_party/selected-skills.lock.json` 与 `third_party/selected-skills/`。

从官方客户端取得实际插件物理目录后，可只读区分资源齐备与现有运行环境：

```text
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py selected-skills check
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py selected-skills diagnose
```

`check` 核对整包资源锁。`diagnose` 只读检查已有 Node >=22、浏览器与可选 ffmpeg。Impeccable 的设计方法可按需离线使用，
选中后的全文读取见物理插件根的 `platforms/shared/skills/xy-workflow/references/skill-selection.md`。
PM 通过项目评估 Skill 核实事实，仅在用户需要决定交付、范围、影响或验收时追问。

同一物理插件内置 UI UX Pro Max 专题库，使用已有的 Python 标准库运行。有具体设计问题时按照上述共享规则的 `Design topic query` 调用，无需额外安装或服务。

macOS 可从当前插件物理目录直接调用 `agent-desktop` v1.3.1，按实际运行环境选 `arm64` 或
`x86_64`，CLI 使用同目录随装的 helper。`status` 报告权限及支持的界面：

```text
"<plugin-root>/third_party/selected-skills/agent-desktop/runtime/macos/<arm64-or-x86_64>/agent-desktop" status
```

系统权限依当前宿主与用户授权。桌面交互验证按上述共享规则选用、定位及回读取证；安装和状态输出
只提供资源与环境证据。

Playwright只读诊断入口为：

```text
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py xy-playwright -- doctor
```

doctor是本项目诊断，不是上游CLI命令。CLI原版固定版本与Node>=20、匹配浏览器分别诊断；
三份发布包不含浏览器可执行文件。缺少浏览器且已有准备授权时，按adapter通过固定官方
`install-browser chromium` 和宿主审批准备，复用官方缓存、不改PATH、不清理旧版本缓存。
资源齐全、版本输出及静态doctor均不等于真实open/snapshot/close通过。所有公开别名/namespace
以 `product/command_identity.json` 为唯一命名权威；当前插件 `xy-workflow`、市场
`xy-workflow`（stable）、`xy-workflow-alpha`（预发行）／`xy-workflow-local`，宿主分支使用 `xy-workflow-<host>-<channel>`。

## Codex CLI

```bash
codex plugin marketplace add https://github.com/Geoege-xll/agent-workflow.git --ref xy-workflow-codex-stable
codex plugin add xy-workflow@xy-workflow
codex plugin list --json
```

安装后在官方 `/hooks` 中审阅并信任当前 SessionStart（主会话入口）和 Stop（当前主会话的静默只读检查），再开始新会话。安装或启用不授予 Hook 信任，不直接写 trust 记录，不以全局或项目指令文件替代官方审阅。Codex 包保留单一 `.codex-plugin/plugin.json` 清单，避免已发现的 portable 根清单漏载 Hook 问题。停用 Hook 或尚未信任 Stop 时，PM 仍可通过原生完成结果与在办记录核对结果。详见 [Codex Hook 审阅规则](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)。

### Codex 升级和 Hook 复核

升级前检查原安装的在途任务、来源、版本和回退材料。相同 ID 和版本只复用载荷完全一致的安装。内容不同的候选使用独立临时市场和隔离工程验证，正式更新使用新版本和官方安装流程。不要直接覆盖插件缓存或夹带其他安装的信任记录。

在新会话里用官方 `/hooks` 核对当前来源。接入 App Server 的维护者可用 `hooks/list` 检查两条声明，再核对同一线程和安装路径的 `hook/completed` 通知。SessionStart 和 Stop 均应实际完成。若界面显示已信任而运行失败，保留原安装和在途任务，检查版本及来源，停止升级验收。不得通过修改信任配置、重放旧事件或自动同意来消除错误。

## Claude Code

在已安装官方 Claude Code CLI 和 Python 3.11+ 的 macOS 或 Linux 电脑上，可从当前源码仓根目录运行 `python3 scripts/install_claude.py`。也可将这个文件单独复制到另一台电脑，审阅后在文件所在目录运行以下命令。

```bash
python3 install_claude.py
```

安装器通过 Claude 官方 CLI 核对正式市场的 Git 地址、分支和用户级启用状态。同源重跑可复用现有安装，同名市场的来源不符时会报告冲突。旧版安装器添加过的 Claude Auto 来源说明由用户在宿主设置中管理。

也可使用官方 `/plugin install` 或以下 CLI 命令安装。

```bash
claude plugin marketplace add 'https://github.com/Geoege-xll/agent-workflow.git#xy-workflow-claude-stable'
claude plugin install xy-workflow@xy-workflow --scope user
claude plugin list --json
```

安装后开始新会话。0.4.52 开发版的 Claude Code 插件使用 SessionStart 提供会话入口，PostToolUse 仅处理 ExitPlanMode。工具权限、沙箱和审批由 Claude Code 管理。主会话 Stop 只做静默只读检查，不唤醒模型或释放资源保护。插件主会话默认 PM 低于用户自有默认设置优先级。发现插件不证明模型已经接管。

## Antigravity CLI

```bash
agy plugin install https://github.com/Geoege-xll/agent-workflow/tree/xy-workflow-antigravity-stable
agy plugin enable xy-workflow
agy plugin list --json
```

AGY 使用 GitHub `tree/分支` URL，不能使用 Claude 的 `#分支` 写法。严格校验与构建继续保护每个 Skill 正文的 24,000 字节上限。安装、登录、模型执行分别判定。

## Antigravity App

按 [Antigravity 官方手动安装说明](https://antigravity.google/docs/plugins#manual-plugin-installation)，将 `xy-workflow-antigravity-stable` 分支的完整插件目录放到 `~/.gemini/config/plugins/xy-workflow/`。如果当前目录已经跟踪同一 Git 分发分支，先结束该插件中的活动任务，再从该分支快进更新。重新打开 App，从 Customizations → Installed → XY Workflow 核对版本和启用状态。

## 检查安装与来源

先通过客户端官方列表确认实际 installed/enabled 状态、版本、来源及安装范围；不同客户端暴露字段不同，缺失项保持未知，不根据缓存存在补写成功。Codex/Claude 可进一步查看其官方 marketplace 列表，核对 `xy-workflow` 指向本页对应分支。

需要只读资源健康检查时，从官方安装信息中取得当前实际插件物理目录，将下列 `<plugin-root>` 和 `<absolute-project>` 替换为明确路径：

```text
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py resource product/WORKFLOW.md
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py helper --project <absolute-project> plugins/project_context.py inspect
```

resource 检查打包权威路径与摘要；inspect 检查明确项目及 adapter，不创建文件、不改配置、不启动模型或配置服务。资源可读、安装成功和状态列表均不代表新会话实际进入 PM，默认 PM 与原生子代理运行需要独立的真实宿主证据。

## 日常命令与授权

在项目根目录使用 SessionStart 给出的固定入口。Codex 使用当前宿主线程，Claude Code 沿用会话给出的 `--pm-id claude:…`。下面的示例省略了宿主给出的绝对路径，实际调用时保留该路径，不从业务仓库寻找同名脚本。

| 场景 | Codex 入口后的参数 | 影响 |
| --- | --- | --- |
| 核对当前实体和项目目录 | `read source`、`read permissions` | 只读，不创建任务 |
| 首次准备目录 | `write prepare-permissions` | 只准备缺失的私有目录，不授予权限 |
| 查看当前工作 | `read session-view` | 只读，不归还执行名额 |
| 提案和授权 | `write session-propose`、`write session-authorize` | PM 核对用户自然语言或可核对的上级授权，记录来源、范围和条件 |
| 交接与身份 | `write session-start`、`write session-bind` | 关联宿主返回的真实身份。独立工作按容量并行 |
| 结果与审核 | `write session-consult`、`write session-deliver`、`write session-review` | PM 登记真实报告和命令回执，独立 QA 逐项给出结论 |
| 文档与关闭 | `write session-documents`、`write session-close` | PM 在独立 QA 后决定验收，按需同步受控文档并决定收口 |

Claude Code 保留 SessionStart 的原 PM 参数，Codex 沿用当前线程。宿主管理实例和工具权限。Harness 辅助记录与保护必要资源。普通当前指令可按任务 ID 登记，高风险和架构正文需明确登记决定。受保护修改和原型页面验收须核对各自授权。

首次准备前核实 `project`。只有宿主支持并且用户允许时，才为该项目会话添加 `writable_roots` 中的任务状态目录。共享锁目录只需预先存在。目录就绪只说明结构完整，实际写入仍由宿主决定。不要放开整个用户目录、在办记录、插件目录或 Shell。独立 QA 继续保持业务代码只读。

使用支持会话权限的客户端时，在项目会话初始化时核对一次权限清单。Codex 只把返回的两个项目路径加入本次工作区授权，保留宿主原有的工程与临时目录权限。Claude Code 使用原生工具权限，PM 核对任务归属和证据。若需要预先批准恢复查询，按本次会话的真实路径、原 PM、项目和请求限定到完整的只读命令。不要授权通用解释器、通配的写操作或其他项目。宿主没有提供相应能力时，目录准备本身不会减少它强制要求的确认。

若宿主拒绝授权，停止当前写入并保留已有保护。授权范围变化后先查看会话和绑定状态，避免重复派发或重放已经成功的写入。更换项目、宿主不支持会话授权或访问范围发生变化时，可能需要重新授权。需求确认和方案确认沿用原流程。

## 恢复与验收

用同一工程的 `read session-view` 核对本会话。宿主各自保管会话状态和模型偏好，跨宿主只协调冲突的非文件资源。迁移前确认旧执行已停写或已隔离，保留归属未知的文件。不得把一个宿主的数据根重定向到另一端。详见[会话协议](../platforms/shared/skills/xy-workflow/references/runtime-records.md)。

返回 `status=stopping`、`resource_pending=true` 时，`recorded_status` 表示已登记的业务结果。保留原件和相关保护。PM 核实宿主已停写或从未派发且无冲突后，可用 `session-stop` 携带 `release` 续接，`marker` 取当前交接标识，`evidence` 写明实际依据。无需重复交付或审核，释放保护不改变原结论。

已关闭任务只读保留当时的验收结论。明确要求核查当前实现时，另发只读复验。

## 独立离线工作流维护

0.4.52 的 Codex、Claude Code 候选提供独立维护入口。取得目标宿主真实候选 ZIP、原始候选清单及从可信记录取得的清单 SHA-256。完整展开本端 ZIP 至不会被宿主更新替换的物理目录 `P`，保留原清单 `M`、摘要 `S` 和原宿主私有数据目录 `D`。`H` 为 `codex` 或 `claude`，`D` 应在宿主正常工作时从本端 `PLUGIN_DATA` 或 `CLAUDE_PLUGIN_DATA` 记录。`doctor` 同时核对本账户稳定历史和旧市场原件；`cleanup --history`、`permissions --history` 与 `recover-cleanup --history --transaction <ID>` 在同一授权流程中明确选择稳定历史根，旧市场物理原件的维护仍指定其原 `D`。独立包、数据目录、业务项目必须各自独立。没有可信来源时先补齐原件。

```sh
bash "$P/lib/python_runtime.sh" -I -B -X utf8 "$P/plugins/maintenance/workflow_maintenance.py" --host "$H" --manifest "$M" --manifest-sha256 "$S" --data-root "$D" doctor
```

上述前缀保持，末尾动作可用 `recover --project "$PROJECT" --pm "$PM"`、`permissions`、`guard-permissions`、`cleanup`、`runtime-preflight` 等。完整参数和动作由该独立入口的 `--help` 提供，原宿主已有的 Hook 进入故障状态时也可运行。恢复只使用原 PM 的计划及可核实的原件。独立恢复不需要最新 SessionStart，须核对所选宿主账户、原 PM、原物理项目及原计划节点，保持运行时活动指针兼容性。原计划（含旧单体 `plan.json`）缺失时停止，不能从空计划重建。依据已登记结果和实际资源占用恢复未完事项；证据缺失时保留原节点与保护。独立副本与当前活动候选摘要不一致时，先核对兼容运行时。

原型交付兼容性可由同一独立入口只读执行 `prototype-doctor --project <实际项目> --adapter <选定适配器> --pages <具体原稿>`。历史实际私有根明确时可加 `--review-data-dir <旧根>`。诊断返回当前格式、可信工具及迁移条件；需更新时由原项目获准交付流程执行 `migrate-delivery`，保留旧评审、批注和原确认记录。

项目清理预检 `project-cleanup-check` 的已有完整 JSON 可作为原 PM 的历史归档等价定位输入。在原 SessionStart 的 `read` 前缀和身份参数之后使用 `--archive-equivalence-from-receipt TASK RECEIPT session-pm-check report TASK`，其中 RECEIPT 是物理绝对 JSON 文件路径。它重核本次确切的冻结归档和原审核回执，一次返回原审核摘要及实际缺失目录的等价事实。双宿主清理仍须各自预检，定位参数不授予任何删除权限。详见[清理前核对](../docs/usage.md#已关闭交付与清理前核对)。

清理和权限修改可在一个命令末尾加 `--interactive`，由系统本地确认窗口展示并授权实际对象。Agent 使用 `xy-maintenance` 时，也可通过原 PM 的原生同步问答生成和消费唯一 `--native-decision`。没有真实的匹配决定时拒绝写入。持锁复核原计划及物理节点，更新后的预览需新决定。清理中断时以系统返回的事务目录 ID 使用 `recover-cleanup --transaction` 核对隔离区和原位置。活动保护、受系统或 ACL 保护的权限、未知所有者、损坏原件及历史引用会留待核对。目录已可以读取但缺少所有者写权限时，维护只补足该已验证目录的写位。

`runtime-preflight` 和 `runtime-activate` 复用原有候选与来源检查。`runtime-preview-rollback` 和 `runtime-rollback` 核对上一实体。`runtime-preview-cleanup`、`runtime-cleanup` 接受 `--active "$S" --backup "$B" --backup-sha256 "$OLD"`，完整方案由本次命令预览、真实用户授权和锁内复核。对被授权回收且归属确定的旧运行时，在必要时先补足其目录写位，再清理。`runtime-restore` 只在活动指针可信、原候选归档完整且整个活动实体缺失时重建该实体，原指针保持。现有损坏目录保留，需核实来源后处理。

## 用户级运行时

0.4.51 私有计划保存采用 `plan.json` 提交指针和同一物理计划目录内的 `plan-objects/`
不可变原件。当前状态与追加历史各有独立引用，交付及审核的大块相同内容按摘要复用。
每件原件及提交均受 4 MiB 上限约束。已有单体 JSON 保持 64 MiB 的只读兼容，首次正常保存
才发布新指针。旧格式或原件不可信时保留现有目录及指针进行恢复。已经迁移的计划禁止切换
至不支持该格式的运行时，即使当前没有在途任务。旧目标对超过 4 MiB 的单体计划也采取
保守拒绝；不得用删除计划、覆盖指针或恢复旧单体正文绕过预检。回退前保留整个原计划目录。新绑定记录真实的运行时来源摘要，升级预检核对原件且仅按当前状态判断在途占用。历史引用继续保留原实体；缺少完整来源索引的旧计划保守保留已登记旧版本。

在目标宿主的插件环境内执行维护。使用本端实际数据根和已核验的物理插件根 `P`，不要猜测目录、创建共享指针或自行授予权限。缺少宿主数据目录时，请先检查当前插件来源和 SessionStart。

1. 核对候选清单路径及其独立 SHA-256，分别记为 `M` 和 `S`。预检通过且已批准切换时才可激活。
2. 只在目标宿主执行下列步骤。首次迁离须在宿主替换旧缓存前，使用经核验的新版工具预检和激活。若使用独立源码工具，以下命令中的 `P` 指新版源码根，每条维护命令附 `--host codex` 或 `--host claude`。若本端曾直接从未登记的旧固定入口领取，预检和激活均附 `--origin-root "$OLD_ROOT" --origin-sha256 "$OLD_SOURCE"`，多份按对应顺序重复。摘要取自独立可信记录中的旧 `sources.json` SHA-256，不能仅按历史记录中的路径自认来源。

```bash
bash "$P/lib/python_runtime.sh" -I -B -X utf8 "$P/plugins/runtime_store.py" preflight --manifest "$M" --sha256 "$S"
bash "$P/lib/python_runtime.sh" -I -B -X utf8 "$P/plugins/runtime_store.py" activate --manifest "$M" --sha256 "$S"
bash "$P/lib/python_runtime.sh" -I -B -X utf8 "$P/plugins/runtime_store.py" status
```

预检的 `current`、`source`、`references`、`keep`、`remove` 和 `cleanup` 分别列出当前实体、新来源、在办来源、保留原因、预计回收对象及实际节点与字节数。若已具备第 5 步的独立回退归档，预检和激活均附 `--backup "$B" --backup-sha256 "$OLD"`，激活再附 `--expect-revision "$R"`，其中 `R` 取自此次预检。涉及删除时，0.4.52 在实际系统原生确认通过后才清理对应且空闲的旧实体。检查 `removed` 和 `cleanup_deferred`，遇到延迟清理时先核对生效版本，再按第 5 步复查。缺少归档的版本继续保留。

若提示发布未完成，请由原 PM 用当前版本恢复发布。若缺少任务原件、已登记的基线或尚未核验的原实体，保留旧指针并从可信原件核实。只有旧格式的文件而没有对应登记时，不得按当前工作树补签。若有并发写入，在安全节点重新预检。预检本身不改写业务任务。

3. 核对 `active` 与 `S` 一致，并在本端核对返回的资源路径和摘要。激活会将本端在办来源的路径、版本、摘要和 Codex 启动资源摘要随指针原子保存。然后通过官方客户端安装并刷新入口，重新取得当前物理根 `P`。由原 PM 用 `read source`、`read session-view` 复核生效来源、原请求、签收及资源占用。运行中的命令继续完成。新调用、恢复和追加使用生效实体，活动委托保留其来源和证据。切换无需清空在办记录，也不会替宿主重载原生角色或授予权限。
4. 若 `status` 有 `previous`，先用 `preview-rollback` 让上一包核验当前在办记录。检查目标、在办任务和 `other_origins`。旧包无法核实新的租约状态或签收证据时，保留当前指针、原件和保护，在当前版本核实并结算相关任务。不要清池或修改回执。预览通过且已明确批准回退后，将返回的 `revision` 记为 `R`，执行回退并复查状态和资源。预览失效时重新核对。

```bash
bash "$P/lib/python_runtime.sh" -I -B -X utf8 "$P/plugins/runtime_store.py" preview-rollback
# 核实以上预览并取得授权后单独执行
bash "$P/lib/python_runtime.sh" -I -B -X utf8 "$P/plugins/runtime_store.py" rollback --expect-revision "$R"
```

5. 升级前在插件数据目录外保留一份独立回退 ZIP（`B`），根目录含上一代 `candidate-manifest.json` 和清单列出的全部原路径归档。以独立记录的上一代**清单**摘要为 `OLD`。升级后的实际业务复验通过、旧命令已结束，再用新版物理入口预览。宿主插件缓存仍由宿主管理。未激活运行时的宿主无需创建指针或执行以下步骤。

```bash
bash "$P/lib/python_runtime.sh" -I -B -X utf8 "$P/plugins/runtime_store.py" preview-cleanup --sha256 "$S" --backup "$B" --backup-sha256 "$OLD"
# 核对 keep 和 remove，获得本次清理授权后将预览的 revision 记为 R
bash "$P/lib/python_runtime.sh" -I -B -X utf8 "$P/plugins/runtime_store.py" verify-upgrade --sha256 "$S" --backup "$B" --backup-sha256 "$OLD" --expect-revision "$R"
```

`verify-upgrade` 先展示实际清理对象并取得系统原生确认，再在同一宿主锁内复查活动摘要、回退归档、任务原件及来源，清除预览中已核验且无进程占用的完整旧运行时。`--expect-revision` 用于匹配预览，摘要本身不授予删除权限。业务验收由原 PM 核对，命令只确认技术核验与清理结果。切换版本后需重新预览。在办领取和隔离保护以原件、签收和本端来源证明核验，保留全部证据和租约。清理前停止使用旧入口，等待旧命令退出。除目录锁外，预览和执行还检查当前用户进程的路径与工作目录。占用或无法归属的旧命令会使对应包留在 `keep`，进程核对受限或内容异常时同样保留。核实停用后重新预览。固定入口、未登记目录、会话、任务证据均不纳入删除范围。被移除的上一代不再显示为 `previous`，回退时从独立归档解出候选，用原清单与 `OLD` 重走预检及激活。归档完整仅证明可还原载荷，缺少独立来源证明协议的旧包无法接管已迁离来源的在办记录。

清理中断后，查看 `status` 的 `pending_cleanup`。对其中的旧摘要 `OLD`，沿用原独立回退归档 `B`，将 `S` 更新为当前生效摘要。重新执行上面的 `preview-cleanup`，核对范围后用新返回的 `revision` 执行 `verify-upgrade`。即使旧目录已经消失，也需完成这一步以撤销待清记录。旧版本仍被引用或占用时会保留。剩余文件被替换、修改或目录中出现未知内容时，整包保留待核对。没有待清记录的未登记残片不自动删除，不要强制递归删除。

## 更新、旧来源与卸载

在办任务先按上节完成来源核验及激活，再替换官方插件。首次激活前必须能验证相关旧包。旧缓存被移除后，先核验当前状态及授权范围，再按新入口继续。保留官方登录、权限和 Hook 信任流程，更新后检查实际来源、版本、启用状态并开始新会话。

- Codex：`codex plugin marketplace upgrade xy-workflow` 刷新 Git 市场快照。该命令的帮助只承诺刷新来源，不据此宣布已安装插件更新完成；随后检查 `codex plugin list --json`，按当前客户端提供的插件安装/更新流程处理实际版本。不要编造 `codex plugin update`。
- Claude：先执行 `claude plugin marketplace update xy-workflow` 刷新目录，再执行 `claude plugin update xy-workflow@xy-workflow --scope user` 更新已安装插件；完成后重启会话。市场刷新与插件更新是不同操作。
- AGY：本机 1.5.6 的 `agy plugin` 帮助没有 `update` 子命令。通过官方插件管理确认来源和版本，按客户端实际提供的安装/替换流程处理相同 Git 目标；不承诺重新执行 install 会热更新活动会话。

`xy-workflow-local`、`xy-workflow-alpha` 和正式市场是独立来源。已有安装不会自动迁移。先在官方客户端确认来源与范围，停用旧候选或按其卸载流程移除，再启用所选来源。不要删除共享用户 Hook、改写信任记录或批量清理其他项目。

停用与卸载使用各官方客户端的插件管理；Codex 提供 `plugin remove` 和 `plugin marketplace remove`，Claude 提供 `plugin disable/uninstall` 和 `plugin marketplace remove`，AGY 提供 `plugin disable/uninstall`。移除市场来源与卸载插件不是同一行为，按实际来源/范围确认后操作，不手工删客户端缓存当作卸载。

## 当前验收边界

各版本的 CI、发布、安装、发现与失败记录见[发行主题](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/plans/stable-product-release.md)、[远程安装记录](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/archive/plugin-remote-install.md)和[原生验收记录](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/archive/plugin-v3-native-acceptance.md)。安装或发现不证明主会话接管、指定模型响应或完整工作流运行，按实际宿主、版本及证据范围分别判断。

自有 Git 分发不绕过许可证、官方公开目录审核或客户端信任。正式版本及三端 stable 分支必须在实际发布后才可安装；历史 alpha 分支保留审计，不能替代当前正式入口；源码构建与临时本地加载见[开发手册](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/development.md)。

## 安装后的模型配置入口

维护 Skill 名为 `xy-config`，省略动作即 open。Claude 使用 `/xy-workflow:xy-config`；Codex 在原生 `/skills` 或 `$` 选择器中选择实际发现的插件 Skill；AGY 当前载荷使用 `/xy-config`，以实际发现项为准。可加 `status` 或 `doctor` 只读检查。Codex 也识别主会话当前用户的完整 `$xy-workflow:xy-config doctor` 命令（包括整条命令的单个 Markdown 内联代码写法）。在 Codex 中显式调用 `xy-config rebind` 可只读核验当前模板。检查完成后查看 `checked` 回执里的 `native_rebind.inspection`，逐角色了解来源和未匹配原因。检查不会重写任何角色。

平台由当前插件构建固定，项目来自会话明确的绝对目录；已知唯一项目必须传递，未明确项目才进入用户级。插件物理资源目录与本地项目目录分开，不能用 AGY 项目 ID/name 推导文件路径。

缺少独立组件时先报告准备信息，经用户确认才调用固定准备参数。正式安装使用已发布且实际核验的独立发行包，安装到用户级版本目录；插件只包含薄入口，不夹带核心、网页、组件 ZIP 或 MCP。显式离线包也必须匹配固定摘要。服务与浏览器分别报告状态，浏览器失败保留 ready 服务及私有打开入口。

status/doctor 不准备组件、创建连接或权限记录，不启动 HTTP、浏览器或模型查询。普通业务无需组件或 MCP；显式维护不读取整份 WORKFLOW、不建业务任务图或派发子代理。插件缓存角色只读，各平台可写原生字段和覆盖范围见[原生配置说明](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/agent-configuration.md)。

0.4.5 的运行反馈由配套 Native 组件显示。安装或读取偏好不会验证实际模型。请按宿主和项目查看最近调用的证据状态，区分命名派发和通用实例加载专业角色。

既有组件功能提供本机模型目录、用户／项目调用偏好和工作流项目启停；准确发行状态以 Release 资产与固定描述为准，不从源码版本推断已经安装。配置页默认进入“调用偏好”，原生定义文件为独立模式；Codex 零原生文件或 Claude 仅有只读插件角色时仍有通用偏好入口。纯只读解析器随插件交付，不需要常驻配置服务。

从完整 Codex 插件显式执行 `xy-config open` 会按来源校验和 CAS 自动补齐缺失的用户级内置原生定义，实际回读后打开控制台。项目同名文件在回执中单独报告。用 `xy-config doctor` 查看当前包的版本、摘要和角色来源。`current_definition` 表示与当前模板一致；`compatible_managed_template` 表示完整引导与已知历史受管来源可核验且兼容当前派发。两种检查只读，保留用户模型、推理及额外字段。遇到未知定义或来源冲突先检查原文件。磁盘回读、宿主发现和实际启动分别核验。

启动器按插件固定描述校验配套组件。开发候选使用与固定摘要匹配的显式离线包，已发布版本可按描述中的地址下载。在本端官方插件数据目录中按需保存以下内容。独立组件显式指定的维护目录由调用者单独管理。

- `templates/prototype/` 保存经校验的本端原型资源。
- `prototype-reviews/` 保存本端原型评审数据。显式传入私有 `--data-dir` 时只使用指定位置。
- `components/native-agent-config/` 保存经固定摘要验证的组件发行包、版本载荷和活动登记。只读取当前目录，旧库存不参与发现或迁移。未发布时需要同版、同摘要的显式离线 ZIP。降级及同版异包会被拒绝。
- `state/native-agent-config/<host>/<组件版本>/source-<插件物理根SHA-256>/` 存放配置控制台状态。独立组件通过现有 `--data-dir` 接收本路径并按其正常握手确认实例。同一身份重复打开复用服务。旧连接记录、锁和凭据留在旧目录，已运行的旧服务按其生命周期退出。

调用偏好由独立组件和随插件分发的纯读取器共同使用，各自宿主的实际配置根下仅有一份 `native-agent-config/dispatch-preferences.json`。原生定义、安装登记和信任记录继续由各宿主管理。单独运行 Native Agent Config 时仍使用它的发行默认路径。项目原稿和正式验收证据归项目。

组件首次准备仍须单独确认，在线准备只采用实际下载核验的固定地址与摘要。它不代表工作流已上架公开目录或成为稳定发行；停用后的独立恢复、字段支持和实际运行边界见[配置工具说明](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/agent-configuration.md)。
