# xy-workflow

面向 Codex、Claude Code 和 Antigravity 的原生多 Agent 工作流。主会话作为 PM 持续接收需求，按依赖和文件占用协调原生子代理，并组织原型确认、独立 QA 与交付。

本源码为 **xy-workflow 0.4.2**。插件和 Native Agent Config 现在共用[一个版本源](product/PLUGIN_VERSION)，分别构建、安装和校验。当前为未发布候选，可从工作树离线构建。[发行记录](docs/plans/stable-product-release.md)

七个内置角色沿用[按需 Skill 选择](docs/usage.md#按需选用-skill)。PM 在立项时区分开发与复核的必要依赖，专业 Agent 可在执行中补读适用技能。Native 展示实际读取、缺失及命令核验情况。

## Agent 管理

在 Codex 或 Claude Code 主会话显式调用插件的 `xy-config open`。支持 MCP Apps 时使用嵌入页，Claude Code 使用交互表单。可管理模型与推理偏好、查看共享文件保护或旧版登记、核对版本及预检本端回滚。缺少界面能力时使用 `xy-config browser`。详见[管理入口与范围](docs/usage.md#agent-管理)。

## 设计原则

**统一工作流和源码，宿主、运行时和数据各自独立。** 需求确认、方案确认、任务交接和独立 QA 使用同一套规则。Codex 与 Claude Code 分别管理自己的会话、角色、权限和插件数据。一个宿主停用、升级或回滚，不需要另一个宿主配合。

优先使用官方原生能力、已有插件和 Skill。只有现有能力不能满足明确需求时才扩展 Harness。设计取舍以自动化、稳定性、低 Token 消耗和易维护为准。参见[架构边界](docs/ARCHITECTURE.md#宿主与工作流的边界)和[升级检查](docs/development.md#升级前的检查)。

## 当前版本

[0.4.2 版本说明与验收范围](docs/releases/0.4.2.md) · [使用手册](docs/usage.md)

**C+ 已进入功能冻结。** Codex 和 Claude Code 新委托通过 Harness 会话计划派工，取消全局业务登记和跨 PM 领取。开发 A 时可继续讨论 B，B 明确开工后在容量允许时并行执行。保留立项、共享文件保护、独立 QA 及项目文档同步。详见[会话调度](docs/usage.md#pm-持续接单与调度)与[验证边界](docs/plans/workflow-closure.md#c-会话内多任务并行与跨会话文件保护)。双宿主已完成隔离交付验收，正式安装后的运行验证仍待进行。

### 原生专业角色与并行开发

PM 根据模块和授权范围选择内置 `xy-*` 专业角色。Harness 核对角色、Skill 和模型偏好后交由宿主启动。0.4.2 开发源码支持命名角色及向通用实例注入专业指令两种方式。两者都要求独立隔离。Native Agent Config 可区分已保存偏好与最近一次可核验的执行结果。在同一会话中，互不冲突的工作可动态并行。符合条件的空闲 Writer 可以按需续用，独立 QA 始终使用新实例。具体约束见[角色与复用](docs/usage.md#专业角色与实例复用)。

## 安装与验证

### 从源码本地安装

在仓库根目录运行。需要对应的宿主客户端、Bash 与 Python 3.11+。构建输出请使用一个全新的绝对路径。

```bash
build_dir="$(mktemp -d)"
bash lib/python_runtime.sh -B -X utf8 packaging/build_plugin.py \
  --host codex --output-dir "$build_dir" --local-source
bash lib/python_runtime.sh -B -X utf8 packaging/build_plugin.py \
  --host claude --output-dir "$build_dir" --local-source
```

将生成的 `local/codex` 和 `local/claude` 移到不会被清理的目录，再使用各宿主的原生命令安装。安装前先收尾在途任务，同一宿主只启用一个 xy-workflow 来源。

```bash
codex plugin marketplace add /absolute/path/to/local/codex
codex plugin add xy-workflow@xy-workflow-local
codex plugin list --json

claude plugin marketplace add /absolute/path/to/local/claude
claude plugin install xy-workflow@xy-workflow-local --scope user
claude plugin list --json
```

安装后用上述列表确认实际版本。在 Codex 的 `/hooks` 中审阅并信任当前构建的 SessionStart 和 Stop，然后在对应宿主中新开会话。[构建与验证指南](docs/development.md#本地构建)

Codex 和 Claude Code 从 0.3.26 起可用同一份已核验候选更新用户级运行时。已加载新版入口的会话在下次调用时采用当前版本，原任务保留领取时的来源。0.3.25 会话须先经宿主重新加载入口。详见[接入与回滚](plugins/INSTALL.md#用户级运行时)。

### 远程 stable 渠道

本版的正式分支为 `xy-workflow-codex-stable`、`xy-workflow-claude-stable`、`xy-workflow-antigravity-stable`。旧分支不提供本版。请在发布后按[三端安装说明](plugins/INSTALL.md)核对实际来源与版本。

## 工作流与配置

- **持续接单。** PM 在任务执行中仍可接收新需求，按依赖决定并行、追加或等待。Light 和 Full 按需确认方案与原型，Full 由独立只读 QA 验收。[使用指南](docs/usage.md)
- **原生执行。** 同一任务的短返工可由原实例继续。宿主管理工具权限、沙箱和审批，Harness 核对任务原件、派发绑定和验收回执。[工作流规范](product/WORKFLOW.md)
- **Native Agent Config。** 这是独立组件，用于模型、推理强度、调用偏好与工作流启停。通过 `xy-config` 打开，配套版本与下载状态以组件描述为准。[配置工具说明](docs/agent-configuration.md) · [组件描述](plugins/maintenance/component.json)
