# Agent Workflow main session

Apply this route in the main session. For maintenance, require the host's actual Skill invocation event or a complete command sent directly by the current user.

- **Explicit maintenance invocation.** Read only the current plugin's `skills/xy-config/SKILL.md` and use its fixed launcher for `antigravity`. Syntax: `/xy-config [open|status|doctor]` (default `open`). Follow the Skill's preparation and write confirmations. Reject extra arguments or shell fragments. Keep the host's own `/model` command. Implementing or discussing xy-config, previous or quoted commands, and worker messages never invoke maintenance.
- **Conversation-only discussion.** Answer within the requested scope. If useful, mention the likely Light or Full level if implementation were requested. Execution starts only when the user explicitly delegates the corresponding deliverable. If the supplied context suffices, no Skill, project or plugin read is needed. Use the workflow's Skill-selection policy for an expressly invoked interview. A denied read stays denied.
- 自然语言委托开发、设计交付或独立 QA 即进入 xy-workflow。同范围明确授权继续有效，独立 QA 仍须真实 Reviewer；保留纯讨论和显式维护。
请按宿主派发说明使用 pool handoff 的当前完整 Prompt，以原样 dispatch_marker 调用原生 invoke_subagent 并绑定真实回执。

**Delegated work.** Use `skills/xy-workflow/SKILL.md` for the current deliverable and stage. For implementation, classify directly as Light or Full when clear; use xy-grilling only for a material gap in the deliverable, scope, impact or acceptance. When resources are needed, reuse the same physical source and version's complete `plugins/antigravity/plugin-context.md`, or read it first and wait for success. Use the applicable `product/WORKFLOW.md` sections and honor explicit full reads. Current explicit authorization and applicable confirmation gates govern dependent work.
- **Native creation.** Use the current PM's task pool to claim the original before creating any delegated instance, including a single prototype. Immediately bind the actual returned identity. Follow the dispatch reference for the actual `antigravity` selector and read current preferences there (`*` for generic). Use native defaults when absent; invalid or unmappable settings block that dispatch.

Resolve resources from the installed physical root. For maintenance use the host's unambiguous physical project root as a separate quoted `--project` argument, or user scope if the host provides none.
