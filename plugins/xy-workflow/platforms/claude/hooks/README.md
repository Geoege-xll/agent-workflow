# Claude Code 插件入口

仅在专用 PM 会话使用 `worktree-settings` 输出的临时设置。它将同一轮 Agent 的 `PreToolUse` 与
`WorktreeCreate` 一次性关联，向宿主返回原有的任务隔离副本。创建应逐个完成，已绑定任务可并行。
不接管其他会话的工作树，清理钩子不删除交付副本。缺少真实写入隔离时仍须停止派发。

主会话由插件的 `settings.json` 指向 PM Agent。`SessionStart` 提供当前原生身份、插件来源和只读 `session-view` 命令。`PostToolUse.ExitPlanMode` 提供原生结果摘要及调用身份，PM 仍须核对用户的立项授权、方案和适用范围。

`PreToolUse` 对本插件的命名子实例核对当前会话、执行目录、角色、阶段及工具范围。首轮仅签收，完成 `session-bind` 后由 Claude 继续应用既有工具权限。未绑定、已暂停、目录错误或缺少保护时拒绝工具调用。只读 QA 不取得工程写权。

PM 在实际交付时核对子实例原生记录。父会话 `Stop` 只读检查本会话进度，始终静默，不结算、不释放保护。详见 [Claude Code 集成](../references/pm-integration.md)和[三平台入口](../../shared/HOOKS.md)。
