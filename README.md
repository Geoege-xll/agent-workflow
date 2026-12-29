# xy-workflow

**在一个会话里讨论需求、并行开发、评审原型和验收交付。**

xy-workflow 是 Codex、Claude Code 和 Antigravity 的工作流扩展。你在主会话决定做什么、何时开始。主会话负责协调专业 Agent，跟踪每项任务的修改、测试和独立验收结果。

本源码为 **xy-workflow 0.4.52** 开发版。当前正式版为 [0.4.5](https://github.com/Geoege-xll/agent-workflow/releases/tag/v0.4.5)。[正式版变化](docs/releases/0.4.5.md) · [安装与验证](#安装与验证) · [使用手册](docs/usage.md) · [接入已有项目](docs/usage.md#项目接入)

0.4.52 开发版新增[独立离线维护](docs/usage.md#0452-独立工作流维护)与[异常恢复和清理说明](docs/releases/0.4.52.md)。Codex 与 Claude Code 的原 PM 可在工作流入口故障时，从另存的可信同源包核对原计划、补录原生回执、修复已知存储权限，并在本次用户授权后回收已核实的无引用对象。

## 0.4.5 有哪些变化

| 使用场景 | 现在的工作方式 |
|---|---|
| 多模块开发 | Codex 和 Claude Code 默认在项目根目录派发任务。开发前核对已有修改，同一文件的冲突修改按顺序集成。 |
| 独立验收 | 宿主管理沙箱与工具权限。独立 QA 不得修改交付内容。证据缺失时先补证，保留仍然有效的交付。 |
| 会话中断 | 恢复时核对当前修订、运行状态和文件保护。未确认停止的任务继续保留保护。 |
| 原型评审 | 首次制作时同步通用画布。本机打开具体 HTML 即可进入对应评审，复制完整目录可离线浏览。 |

> Codex 和 Claude Code 支持受管派发与独立 QA。Antigravity 提供插件与 Skill，暂未开放受管派发。

## 在同一会话推进两个需求

以订单看板为例。你可以在第一个任务执行时继续讨论第二个需求。

| 你在主会话中说 | PM 如何处理 |
|---|---|
| “按确认的方案开发订单列表，保留现有筛选条件。” | 核对范围、验收条件和已有批准，给负责实现的 Agent 分配工作区与文件范围。 |
| “再考虑加一个统计面板，先讨论指标。” | 继续讨论指标和方案。列表开发可以继续，面板仍处于讨论阶段。 |
| “指标确认了，按这个方案追加开发。” | 检查依赖、独占资源和宿主容量。同文件可并行，写前复核最新内容，冲突修改按顺序集成。 |
| “两项都完成了吗？” | 分开报告实现、验证、QA 及文档状态。缺少原始验证记录时继续补证。 |

范围独立的任务可以并行。实际并发量取决于宿主容量和资源占用。需要通过常驻连接恢复的并行任务，在不支持该能力的环境中按顺序恢复。[派发与恢复](docs/usage.md#c-新委托)

## 从原型进入评审

1. **在本机评审。** 确认先做原型后，打开主会话交付的 HTML。通过左侧目录切换页面，在画布上缩放、平移和操作控件。
2. **提出修改。** 点击右上角「进入评审」，在新标签页查看同一份原稿。服务过期时选择「恢复评审」。设计 Agent 根据意见修改，最终确认由你决定。
3. **分享给他人。** 复制整个原型目录，保留 `xy-viewer` 和页面依赖。对方可以离线浏览和操作原型，无法从副本进入你的本机评审中心。分享前请检查原型中的示例数据。

[原型交付与恢复说明](docs/usage.md#原型验证与独立-qa)

## 安装与验证

使用 macOS 或 Linux，准备对应的官方客户端、Bash 和 Python 3.11+。Windows 原生分发暂停。按所用宿主选择一组命令。已使用本地候选、`xy-workflow-local` 或 alpha 的用户，请先[核对安装来源并交接在途任务](plugins/INSTALL.md#更新旧来源与卸载)，避免同时启用同名插件。

### Codex

```bash
codex plugin marketplace add https://github.com/Geoege-xll/agent-workflow.git --ref xy-workflow-codex-stable
codex plugin add xy-workflow@xy-workflow
codex plugin list --json
```

在官方 `/hooks` 中审阅本插件的 SessionStart 和 Stop。确认信任后新开会话。

### Claude Code

```bash
claude plugin marketplace add 'https://github.com/Geoege-xll/agent-workflow.git#xy-workflow-claude-stable'
claude plugin install xy-workflow@xy-workflow --scope user
claude plugin list --json
```

在新会话中核对插件与 PM 入口。已有的用户设置可能覆盖插件默认设置。

### Antigravity CLI

```bash
agy plugin install https://github.com/Geoege-xll/agent-workflow/tree/xy-workflow-antigravity-stable
agy plugin enable xy-workflow
agy plugin list --json
```

安装后核对客户端列出的来源、版本与启用状态。需要离线安装时，选择对应宿主的 `local-source.zip`，解压到持久目录后按[本地构建与加载](docs/development.md#本地构建)操作。

## 专业角色与交付

七个内置角色按范围选择 Skill。PM 负责确认和协调，宿主管理子代理、权限和沙箱。Harness 核对本次委托、文件范围及交付证据。

| 职责 | 内置角色 |
|---|---|
| Apple 与 Android | `xy-apple`、`xy-android` |
| Web、服务端与桌面 | `xy-web`、`xy-backend`、`xy-desktop` |
| 设计与原型 | `xy-uiux` |
| 独立验收，禁止改动交付内容 | `xy-qa` |

- **按需读取。** 必需 Skill 由执行实例完整读取。普通参考可按章节查阅，缺失、变更或适用范围不明确时补读原文。了解[角色与复用](docs/usage.md#专业角色与实例复用)和[Skill 选择](docs/usage.md#按需选用-skill)。
- **交付与恢复。** Full 流程由新的 QA 实例独立验证。涉及项目资料的变更同步更新对应文档与索引。换会话时从项目资料恢复范围，重新核实授权和运行证据。参阅[工作流规范](product/WORKFLOW.md)。
- **升级与回滚。** 两端分别维护运行时。升级前预检在途任务与文件保护，清理前核对独立备份和占用情况。参阅[用户级运行时](plugins/INSTALL.md#用户级运行时)。

## Agent 管理

[Native Agent Config 正式版 0.4.5](https://github.com/Geoege-xll/agent-workflow/releases/tag/native-agent-config-v0.4.5) 配套同版插件。开发构建使用源码中的[统一版本号](product/PLUGIN_VERSION)，组件单独安装和校验。普通工作流无需启动配置服务。

在主会话选择插件的 `xy-config open`。可用界面取决于当前连接的 MCP Apps 或交互表单能力。需要独立浏览器控制台时显式选择 `xy-config browser`。模型和推理偏好保存后，仍需核对实际派发记录。

[配置与入口排查](docs/agent-configuration.md) · [项目接入](docs/usage.md#项目接入) · [架构设计](docs/ARCHITECTURE.md) · [开发与测试](docs/development.md) · [项目索引](docs/PROJECT.md)
