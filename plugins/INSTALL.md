# 安装 xy-workflow 正式插件

本页对应 `xy-workflow 0.3.17` 。配套 Native Agent Config 的版本和发行状态见包内 `plugins/maintenance/component.json`。正式安装使用 Git stable 来源和 GitHub Release，维护入口通过包内组件描述校验 ZIP，实际安装范围与版本以客户端回执为准。Windows 分发暂停。 [插件载荷](PLUGIN.md) · [发行记录](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/plans/stable-product-release.md) · [使用手册](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/usage.md)

本页 `xy-workflow` 身份由 `product/command_identity.json` 唯一维护；使用下列命令时核对匹配的远程分发资产与客户端回执，
不能仅凭源码版本或命令说明判断本机已经切换。活动任务使用原物理资源完成后再按官方客户端切换。

## 前置条件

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
`xy-workflow`（stable）、`xy-workflow-alpha`（历史预发行）／`xy-workflow-local`，GitHub仓库地址和宿主分发分支保留。

## Codex CLI

```bash
codex plugin marketplace add https://github.com/Geoege-xll/agent-workflow.git --ref plugins-codex-stable
codex plugin add xy-workflow@xy-workflow
codex plugin list --json
```

安装后在官方 `/hooks` 中审阅并信任当前 SessionStart（主会话入口）和 Stop（登记结果任务的收尾提示），再开始新会话。安装或启用不授予 Hook 信任，不直接写 trust 记录，不以全局或项目指令文件替代官方审阅。Codex 包保留单一 `.codex-plugin/plugin.json` 清单，避免已发现的 portable 根清单漏载 Hook 问题。停用 Hook 或尚未信任 Stop 时，PM 仍可通过原生完成结果与任务池核对结果。详见 [Codex Hook 审阅规则](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)。

## Claude Code

在已安装官方 Claude Code CLI 和 Python 3.11+ 的 macOS 或 Linux 电脑上，可从当前源码仓根目录运行 `python3 scripts/install_claude.py`。也可将这个文件单独复制到另一台电脑，审阅后在文件所在目录运行以下命令。

```bash
python3 install_claude.py
```

安装器通过 Claude 官方 CLI 核对正式市场的 Git 地址、分支和用户级启用状态。同源重跑可复用现有安装，同名市场的来源不符时会报告冲突。旧版安装器添加过的 Claude Auto 来源说明由用户在宿主设置中管理。

也可使用官方 `/plugin install` 或以下 CLI 命令安装。

```bash
claude plugin marketplace add 'https://github.com/Geoege-xll/agent-workflow.git#plugins-claude-stable'
claude plugin install xy-workflow@xy-workflow --scope user
claude plugin list --json
```

安装后开始新会话。Claude 的 PostToolUse 仅观察 Agent 和 Task 的结果，Stop 观察当前 PM 的收尾事件。插件主会话默认 PM 低于用户自有默认设置优先级；发现插件不证明模型已经接管。

## Antigravity CLI

```bash
agy plugin install https://github.com/Geoege-xll/agent-workflow/tree/plugins-antigravity-stable
agy plugin enable xy-workflow
agy plugin list --json
```

AGY 使用 GitHub `tree/分支` URL，不能使用 Claude 的 `#分支` 写法。严格校验与构建继续保护每个 Skill 正文的 24,000 字节上限。安装、登录、模型执行分别判定。

## Antigravity App

按 [Antigravity 官方手动安装说明](https://antigravity.google/docs/plugins#manual-plugin-installation)，将 [正式分发分支](https://github.com/Geoege-xll/agent-workflow/tree/plugins-antigravity-stable) 的完整插件目录放到 `~/.gemini/config/plugins/xy-workflow/`。如果当前目录已经跟踪同一 Git 分发分支，先结束该插件中的活动任务，再从该分支快进更新。重新打开 App，从 Customizations → Installed → XY Workflow 核对版本和启用状态。

## 检查安装与来源

先通过客户端官方列表确认实际 installed/enabled 状态、版本、来源及安装范围；不同客户端暴露字段不同，缺失项保持未知，不根据缓存存在补写成功。Codex/Claude 可进一步查看其官方 marketplace 列表，核对 `xy-workflow` 指向本页对应分支。

需要只读资源健康检查时，从官方安装信息中取得当前实际插件物理目录，将下列 `<plugin-root>` 和 `<absolute-project>` 替换为明确路径：

```text
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py resource product/WORKFLOW.md
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py helper --project <absolute-project> plugins/project_context.py inspect
```

resource 检查打包权威路径与摘要；inspect 检查明确项目及 adapter，不创建文件、不改配置、不启动模型或配置服务。资源可读、安装成功和状态列表均不代表新会话实际进入 PM，默认 PM 与原生子代理运行需要独立的真实宿主证据。

## 更新、旧来源与卸载

先收尾或交接活动任务，再更新插件。Codex PM 可在每个相关 PM 槽使用现有、未过滤的 `pool view` 检查 `codex_source_retention`。如果回执为 `blocked`，保留对应的原始物理包和任务原件，先处理未知来源或仍在占用的任务。已绑定会话续办使用原包及原生 ID，插件不复制整个历史缓存。Codex 自己管理自动回收，工作流无法拦住宿主自动清除。保留官方登录、权限和 Hook 信任流程，更新后检查实际来源、版本、启用状态并开始新会话。

- Codex：`codex plugin marketplace upgrade xy-workflow` 刷新 Git 市场快照。该命令的帮助只承诺刷新来源，不据此宣布已安装插件更新完成；随后检查 `codex plugin list --json`，按当前客户端提供的插件安装/更新流程处理实际版本。不要编造 `codex plugin update`。
- Claude：先执行 `claude plugin marketplace update xy-workflow` 刷新目录，再执行 `claude plugin update xy-workflow@xy-workflow --scope user` 更新已安装插件；完成后重启会话。市场刷新与插件更新是不同操作。
- AGY：本机 1.5.6 的 `agy plugin` 帮助没有 `update` 子命令。通过官方插件管理确认来源和版本，按客户端实际提供的安装/替换流程处理相同 Git 目标；不承诺重新执行 install 会热更新活动会话。

旧 `xy-workflow-local` 是开发本地来源，与远程 stable／历史 alpha 不是同一市场。已有 alpha.4 测试安装不会自动迁移；先在官方客户端确认旧来源与范围，停用旧候选或按其卸载流程移除，再启用所选 stable 来源，避免两个同名插件同时生效。不要删除共享用户 Hook、改写信任记录或批量清理其他项目。

停用与卸载使用各官方客户端的插件管理；Codex 提供 `plugin remove` 和 `plugin marketplace remove`，Claude 提供 `plugin disable/uninstall` 和 `plugin marketplace remove`，AGY 提供 `plugin disable/uninstall`。移除市场来源与卸载插件不是同一行为，按实际来源/范围确认后操作，不手工删客户端缓存当作卸载。

## 当前验收边界

各版本的 CI、发布、安装、发现与失败记录见[发行主题](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/plans/stable-product-release.md)、[远程安装记录](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/archive/plugin-remote-install.md)和[原生验收记录](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/archive/plugin-v3-native-acceptance.md)。安装或发现不证明主会话接管、指定模型响应或完整工作流运行，按实际宿主、版本及证据范围分别判断。

自有 Git 分发不绕过许可证、官方公开目录审核或客户端信任。正式版本及三端 stable 分支必须在实际发布后才可安装；历史 alpha 分支保留审计，不能替代当前正式入口；源码构建与临时本地加载见[开发手册](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/development.md)。

## 安装后的模型配置入口

维护 Skill 名为 `xy-config`，省略动作即 open。Claude 使用 `/xy-workflow:xy-config`；Codex 在原生 `/skills` 或 `$` 选择器中选择实际发现的插件 Skill；AGY 当前载荷使用 `/xy-config`，以实际发现项为准。可加 `status` 或 `doctor` 只读检查。Codex 也识别主会话当前用户的完整 `$xy-workflow:xy-config doctor` 命令（包括整条命令的单个 Markdown 内联代码写法）。在 Codex 中显式调用 `xy-config rebind` 可预览当前项目范围内的用户级受管角色更新，核对候选并确认本次预览后才会写入。

平台由当前插件构建固定，项目来自会话明确的绝对目录；已知唯一项目必须传递，未明确项目才进入用户级。插件物理资源目录与本地项目目录分开，不能用 AGY 项目 ID/name 推导文件路径。

缺少独立组件时先报告准备信息，经用户确认才调用固定准备参数。正式安装使用已发布且实际核验的独立发行包，安装到用户级版本目录；插件只包含薄入口，不夹带核心、网页、组件 ZIP 或 MCP。显式离线包也必须匹配固定摘要。服务与浏览器分别报告状态，浏览器失败保留 ready 服务及私有打开入口。

status/doctor 不准备组件、创建连接或权限记录，不启动 HTTP、浏览器或模型查询。普通业务无需组件或 MCP；显式维护不读取整份 WORKFLOW、不建业务任务图或派发子代理。插件缓存角色只读，各平台可写原生字段和覆盖范围见[原生配置说明](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/agent-configuration.md)。

既有组件功能提供本机模型目录、用户／项目调用偏好和工作流项目启停；准确发行状态以 Release 资产与固定描述为准，不从源码版本推断已经安装。配置页默认进入“调用偏好”，原生定义文件为独立模式；Codex 零原生文件或 Claude 仅有只读插件角色时仍有通用偏好入口。纯只读解析器随插件交付，不需要常驻配置服务。

从完整 Codex 插件显式执行 `xy-config open` 会按来源校验和 CAS 自动补齐缺失的用户级内置原生定义，实际回读后打开控制台。项目同名文件在回执中单独报告。升级后先运行 `xy-config doctor` 查看当前包的版本、摘要，以及每个角色的当前、可迁移、未知来源或其他状态。正式 3.1.4／3.1.5 原定义可以通过发行模板摘要核实，即使旧缓存已回收。已核验的 3.1.6 本地候选原定义可以在原本地市场系列内迁移，诊断会区分同路径内容变化。执行 `xy-config rebind` 预览，再明确确认本次摘要。重绑仅写入预览列出的受管身份和正文，保留其模型、推理和额外字段。随后在新会话核实角色发现及实际启动。新版受管定义按各任务的原始领取获得已核对来源，后续新任务无需为每个插件版本改写该定义。

启动器按插件固定描述校验配套组件。开发候选使用与固定摘要匹配的显式离线包，已发布版本可按描述中的地址下载。插件使用运行账户的 `~/.xy-workflow/` 作为用户级数据根，操作需要时建立对应目录。

- `task-pools/` 保存可恢复的任务池原件、占用和必要回执，仍按物理项目和 PM 宿主会话区分。
- `prototype-reviews/` 保存当前原型评审数据。普通离线 4、活动 5、准备交付及状态检查只访问 `~/.xy-workflow/prototype-reviews/` 或本次明确指定的私有 `--data-dir`，不探测、比较或迁移旧根。3.1.3 的历史根在 macOS 为 `~/Library/Application Support/agent-workflow/prototype-reviews/`，在 Linux 为 `$XDG_DATA_HOME/agent-workflow/prototype-reviews/`，未设置有效的绝对 XDG 路径时使用 `~/.local/share/agent-workflow/prototype-reviews/`。历史离线包 2／3／4 可显式指定归档根及项目、请求、评审 ID，以 `archive-inspect` 只读核验并取得原 HTML 入口；旧反馈 2／3、旧迁移操作不再进入现行流程。原文件、链接、迁移事务和草稿都保留。跨根或已退役格式的现有挂载明确报错，不自动改写、换链或迁移；不要将归档根作为新的工作根。调用见[反馈消费合同](https://github.com/Geoege-xll/agent-workflow/blob/main/platforms/shared/skills/xy-ui-design/references/prototype-feedback.md)。
- `components/native-agent-config/` 保存经固定摘要验证的组件发行包、版本载荷和活动登记。历史库存位于 `~/.local/share/agent-workflow/components/native-agent-config/`。`status` 和 `doctor` 可以检查匹配当前固定发行的历史库存，首次迁移由已确认的组件准备完成。插件重新验证活动登记与原包后发布，保留历史库存。同版摘要冲突或历史根存在更新登记时停止并报告。
- `state/native-agent-config/<host>/<组件版本>/source-<插件物理根SHA-256>/` 存放配置控制台状态。独立组件通过现有 `--data-dir` 接收本路径并按其正常握手确认实例。同一身份重复打开复用服务。旧连接记录、锁和凭据留在旧目录，已运行的旧服务按其生命周期退出。

调用偏好由独立组件和随插件分发的纯读取器共同使用，各自宿主的实际配置根下仅有一份 `native-agent-config/dispatch-preferences.json`。原生定义、安装登记和信任记录继续由各宿主管理。单独运行 Native Agent Config 时仍使用它的发行默认路径。项目原稿和正式验收证据归项目。

组件首次准备仍须单独确认，在线准备只采用实际下载核验的固定地址与摘要。它不代表工作流已上架公开目录或成为稳定发行；停用后的独立恢复、字段支持和实际运行边界见[配置工具说明](https://github.com/Geoege-xll/agent-workflow/blob/main/docs/agent-configuration.md)。
