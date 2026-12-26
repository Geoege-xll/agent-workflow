# xy-workflow

**让主会话持续接收需求，让专业 Agent 并行交付。** xy-workflow 复用 Codex、Claude Code 和 Antigravity 的原生插件能力，为开发团队补充立项确认、文件保护、独立 QA 和项目文档同步。

本源码为 **xy-workflow 0.4.5**，正在开发[原生会话与故障恢复](docs/plans/workflow-closure.md#045-原生会话与故障恢复)，延续 [0.4.3 原型交付与评审](docs/releases/0.4.3.md)的工作。[下载正式版 0.4.2](https://github.com/Geoege-xll/agent-workflow/releases/tag/v0.4.2) · [版本说明](docs/releases/0.4.2.md) · [安装指南](plugins/INSTALL.md) · [使用手册](docs/usage.md)

## 在同一会话推进两个需求

以订单看板为例。你可以在第一个任务执行时继续讨论第二个需求。

| 你在主会话中说 | PM 如何处理 |
|---|---|
| “按确认的方案开发订单列表，保留现有筛选条件。” | 核对范围、验收条件和已有批准，给负责实现的 Agent 分配工作区与文件范围。 |
| “再考虑加一个统计面板，先讨论指标。” | 继续讨论指标和方案。列表开发可以继续，面板仍处于讨论阶段。 |
| “指标确认了，按这个方案追加开发。” | 检查依赖、独占资源和宿主容量。同文件可并行，写前复核最新内容，冲突修改按顺序集成。 |
| “两项都完成了吗？” | 分开报告实现、验证、QA 及文档状态。缺少原始验证记录时继续补证。 |

0.4.2 取消全局任务池。Codex 和 Claude Code 各自由当前 PM 调度，跨会话协调独占资源。0.4.5 开发版默认向真实项目根派发，包括原型任务。双端继承宿主权限。绑定的开发代理先复核工作区和暂存区，再直接修改和验证，独立 QA 核对原始证据并复验。隔离续接的并行追加仍需常驻连接，仅支持串行恢复时按顺序执行。[派发与恢复](docs/usage.md#c-新委托) · Antigravity 暂未开放受管派工。

## 从原型进入评审

在 Codex 和 Claude Code 中确认先做原型后，打开 PM 提供的具体 HTML。使用页面目录切换原稿，在画布中缩放、平移并操作业务控件。右上角的「进入评审」在新标签页打开同一份稿件。评审意见交回设计 Agent 整改，最终确认仍由你决定。[交付与恢复说明](docs/usage.md#原型验证与独立-qa)

## 安装与验证

使用 macOS 或 Linux，准备对应的官方客户端、Bash 和 Python 3.11+。Windows 原生分发暂停。按所用宿主选择一组命令。已使用 `xy-workflow-local` 或 alpha 的用户，请先[核对安装来源并交接在途任务](plugins/INSTALL.md#更新旧来源与卸载)，避免同时启用同名插件。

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
| 独立只读验收 | `xy-qa` |

- **按需读取。** 必需 Skill 由执行实例完整读取。普通参考可按章节查阅，缺失、变更或适用范围不明确时补读原文。了解[角色与复用](docs/usage.md#专业角色与实例复用)和[Skill 选择](docs/usage.md#按需选用-skill)。
- **交付与恢复。** Full 流程由新的 QA 实例独立验证。涉及项目资料的变更同步更新对应文档与索引。换会话时从项目资料恢复范围，重新核实授权和运行证据。参阅[工作流规范](product/WORKFLOW.md)。
- **升级与回滚。** 两端分别维护运行时。升级前预检在途任务与文件保护，清理前核对独立备份和占用情况。参阅[用户级运行时](plugins/INSTALL.md#用户级运行时)。

## Agent 管理

[Native Agent Config](https://github.com/Geoege-xll/agent-workflow/releases/tag/native-agent-config-v0.4.2) 与插件共用[版本号](product/PLUGIN_VERSION)，单独安装和校验。普通工作流无需启动配置服务。

在主会话选择插件的 `xy-config open`。可用界面取决于当前连接的 MCP Apps 或交互表单能力。需要独立浏览器控制台时显式选择 `xy-config browser`。模型和推理偏好保存后，仍需核对实际派发记录。

[配置与入口排查](docs/agent-configuration.md) · [项目接入](docs/usage.md#项目接入) · [架构设计](docs/ARCHITECTURE.md) · [开发与测试](docs/development.md) · [项目索引](docs/PROJECT.md)
