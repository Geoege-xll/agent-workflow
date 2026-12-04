# Claude Code 插件入口

主会话由插件的 `settings.json` 指向 PM Agent。`SessionStart` 向主会话提供当前原生身份及已校验的插件来源。`PostToolUse.ExitPlanMode` 提供原生结果的准确摘要和调用身份。PM 核对实际工具结果、本会话待派请求和获批版本后，沿用现有接单入口。`PreToolUse` 核对本插件子代理与同项目同 PM 的有效原件绑定，绑定成立后由 Claude 继续应用现有工具权限。

结果观察仍沿用 `PostToolUse.Agent`、`SubagentStop` 与 `Stop`。Claude Code 管理插件信任及用户和项目另配的 Hooks。详见 [Claude Code 集成](../references/pm-integration.md)和[三平台入口](../../shared/HOOKS.md)。
