# Claude Code 插件入口

主会话由插件的 `settings.json` 指向 PM Agent。`SessionStart` 提供当前原生身份、插件来源和只读 `session-view` 命令。`PostToolUse.ExitPlanMode` 提供原生结果摘要及调用身份，PM 仍须核对用户的立项授权、方案和适用范围。

所有专业子代理均通过官方 Agent frontmatter 的 `disallowedTools` 禁止嵌套调用 `Agent`，其中只读 `xy-qa` 额外声明 `disallowedTools: [Agent, Write, Edit, NotebookEdit]`。工具权限、派发和生命周期由 Claude Code 管理。插件不在每次工具调用前重放父子会话。PM 确认实际角色和交接范围，登记交付、用户决定及独立审核。核对真实成果、资源冲突和仍在运行的写入后才能释放保护。

父会话 `Stop` 只读检查本会话进度，始终静默，不结算、不释放保护。详见 [Claude Code 集成](../references/pm-integration.md)和[三平台入口](../../shared/HOOKS.md)。
