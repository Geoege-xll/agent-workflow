# 3.x 插件的宿主入口

工具权限、沙箱、审批和用户自有 Hook 由当前宿主管理。插件任务原件中的批准范围、角色、工作树和验证要求用于任务派发与验收。原生工具调用遵循宿主的权限决定。

- Codex 包声明 `SessionStart` 与 `Stop`。用户在官方 `/hooks` 审阅并信任后，新会话可收到主会话入口提示。Stop 在本轮结束前只读查询当前物理工作目录与原生 PM 会话对应的任务池。有已绑定且仍占用的只读或证据任务时，提示 PM 核对原生结果和验收证据。结算与后续领取由 PM 执行。[Codex 收尾说明](../codex/references/pm-integration.md#codex-原生结果收尾)
- Claude Code 使用插件的 PM Agent 和原生默认设置。`PostToolUse` 仅观察 `Agent`、`Task` 的结果，`Stop` 观察同一 PM 的收尾事件，为登记的任务留存完成凭据。[Claude 完成凭据](../claude/references/pm-integration.md#claude-正常完成凭据)
- Antigravity App 和 CLI 使用包内规则和原生 Agent。首次绑定时插件核对派发回执，结算时核对登记的任务和验证证据。[Antigravity 派发与验收](../antigravity/references/pm-integration.md)

安装、信任、事件执行和 PM 实际接管分别核验。首次业务任务、追加任务及独立 QA 使用当前宿主的实际入口验证。安装命令和平台差异见随包的 `INSTALL.md`。
