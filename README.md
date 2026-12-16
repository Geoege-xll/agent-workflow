# xy-workflow

面向 Codex、Claude Code 和 Antigravity 的原生多 Agent 工作流。主会话作为 PM 持续接收需求，按依赖和文件占用协调原生子代理，并组织原型确认、独立 QA 与交付。

本源码为 **xy-workflow 0.3.28**。插件和 Native Agent Config 现在共用[一个版本源](product/PLUGIN_VERSION)，分别构建、安装和校验。当前为未发布候选，可从工作树离线构建。[发行记录](docs/plans/stable-product-release.md)

## 当前版本

- **任务证据与项目知识分开保存。** Codex 和 Claude Code 用 Harness 续办当前请求、核对每次验证的原始日志和指定产物。清理临时目录前先核实原件。长期文档只更新变化的主题事实和必要依据，记忆默认不写入。已有材料保留原样，缺少登记时文档基线的旧任务沿原版本核对。[证据查询和恢复](platforms/shared/skills/xy-workflow/references/runtime-records.md#request-evidence)
- **分批验收和追加。** Codex 和 Claude Code 的普通 Full 请求可将已自查且前置条件满足的功能先交给同一位独立 QA。其他功能和已获授权的独立追加可同时推进。沿用需求、方案及适用的原型确认，变更影响的部分需复验。最终仍须覆盖全部当前需求并通过集成验收。[分批交接](platforms/shared/skills/xy-workflow/references/runtime-records.md#ordinary-full-batches)
- **Codex 执行名额回收。** 原 PM 恢复或调度时，系统核对已签收任务的最新完成回合后自动归还执行名额，保留原绑定、文件和语义锁。未签收或状态不明时保留占用。[核对与续办](platforms/shared/skills/xy-workflow/references/runtime-records.md#codex-writer-execution)
- **调度与自查。** PM 负责需求、计划、派发、进度、证据核对、文档与交付。专业角色调查、实施和自查，Full 由一名独立只读 QA 验收。仅在插件或宿主异常、正常恢复不可用且用户明确授权本次范围时，才可能[局部接手](product/WORKFLOW.md#implementation-ownership)。当前只支持可验证的 Codex 启动异常。
- **恢复与补测。** 恢复视图按任务列出下一步，已退出请求的报告可按请求编号追溯。独立 QA 可按检查项核对原始验证，复用仍有效的结果并定位需要补查的输入和日志。
- **独立 QA 签收。** 修复跨进程生成任务包时因字段顺序不同而拒收同一份审核任务的问题。签收后仍须由独立 QA 复核并通过验收。
- **Codex 停止提醒。** 已报告的阻断在状态不变时不再反复提醒。请求、阶段或关键证据变化后重新检查待办。
- **Claude Code 工具授权。** 同一实例的并行工具调用可以同时核验当前任务。每次调用仍须匹配原件中的有效绑定和执行目录。
- **只读与取证任务。** PM 可凭请求和任务编号查询缺失证据，核对原生完成事件和结果后提交结算。[结算与恢复](docs/development.md#只读与取证任务结算)
- **统一发行。** 三端插件和独立配置包使用相同版本。插件中的[组件描述](plugins/maintenance/component.json)绑定离线 ZIP 摘要，未发布时不提供下载地址。
- **配置与任务记录。** 仅使用当前命令身份、已核验来源和现行任务池格式。旧库存与未识别的原生定义保留原样。
- **任务池持久化。** 任务原件、文件占用和必要回执保存在 `~/.xy-workflow/task-pools/`。清理系统临时交接目录后，原会话仍可凭持久原件继续。全新测试使用空任务池。
- **绑定后交付。** Codex 子代理首轮只回启动确认，不调用工具。绑定后，PM 将 Harness 首次签发的 `delivery_command` 原样发给同一实例，由 Harness 选择 Python 并核验签收。Claude Code 仍通过私有标准输入接收凭据。[首次交付、重试与未签收核销](docs/development.md#原生绑定与首次交付)
- **实施范围与验收。** 源码补丁按实际受影响路径核对归属，实施者提交当前改动的验证证据。Full 由本请求的独立 QA 验收。[使用说明](docs/usage.md#原型验证与独立-qa)
- **派发与恢复。** PM 从[恢复视图](docs/development.md#任务池持久恢复)逐项核对绑定、取包、实施交付和独立 QA 的进度。Codex 会话恢复后可分批核对宿主日志原件。
- **异常领取核销。** 创建参数尚未发放时可取消准备。发放后若创建结果未知，保留占用。已启动、已结束且未绑定的领取，由原 PM 核验原领取、原实例及宿主终态后核销，凭正式回执释放占用。
- **原型评审。** 新评审使用当前目录和格式。旧原型可显式通过 `archive-inspect` 只读核验和查找原 HTML 入口。[原型评审说明](docs/usage.md#原型验证与独立-qa)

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
