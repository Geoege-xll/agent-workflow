# Claude Code 插件入口

主会话由插件的 `settings.json` 指向 PM Agent。`SessionStart` 提供当前原生身份、插件来源和只读 `session-view` 命令。`PostToolUse.ExitPlanMode` 提供原生结果摘要及调用身份，PM 仍须核对用户的立项授权、方案和适用范围。

所有专业子代理均通过官方 Agent frontmatter 的 `disallowedTools` 禁止嵌套调用 `Agent`，其中只读 `xy-qa` 额外声明 `disallowedTools: [Agent, Write, Edit, NotebookEdit]`。插件 `PreToolUse` 通过官方正则 `matcher` 仅拦截 `Agent|Bash|Write|Edit|MultiEdit|NotebookEdit|mcp__.*`，普通只读定位工具直接由宿主执行，无需冷启动 Python Hook。

专用 `xy-workflow:pm` 父会话的 `PreToolUse` 按原生 PM、物理项目和已登记的 SessionStart 入口核验。仅允许只读定位、需求和调度、固定命令、受控文档及真实证据复制。业务修改、原生测试和浏览器验收由绑定的专业角色负责。绑定失败不放宽权限。普通会话和其他插件继续由宿主管理。

`PreToolUse` 对本插件的命名子实例核对当前会话、执行目录、角色、阶段及工具范围。首轮仅签收，完成 `session-bind` 后由 Claude 继续应用既有工具权限。未绑定、已暂停、目录错误或缺少保护时拒绝工具调用。共享子实例须先查明绑定状态。目录锁忙、计划原件缺失或读取异常时拒绝本次工具调用。即使项目目录名不含 `workflows`，或事件没有给出可识别的 `agent_type`，也须完成查验。普通父会话与确认未受管的调用保留原入口。只读 QA 不取得工程写权。共享项目根使用全新的命名子实例，逐条核对 PM 启动、原生 Agent 调用和子实例工具的前置回执。缺失或不符时禁止采纳对应修改或验收结果。共享 Writer 继承宿主工具权限，在已批准范围内直接开发并验证。独立 QA 保持受审文件不变。

PM 在实际交付时核对子实例原生记录。父会话 `Stop` 只读检查本会话进度，始终静默，不结算、不释放保护。详见 [Claude Code 集成](../references/pm-integration.md)和[三平台入口](../../shared/HOOKS.md)。
