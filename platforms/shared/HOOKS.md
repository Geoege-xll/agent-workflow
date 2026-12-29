# Host entry points for xy-workflow

The current host manages tool permissions, sandboxing, approvals and user-owned Hooks. Dispatch and acceptance use the approved scope, role, worktree and verification requirements in the approved session revision. Native tool calls follow the host's permission decisions.

- For C+ use the authenticated SessionStart `read session-view` and [session protocol](skills/xy-workflow/references/runtime-records.md#current-session-protocol). The Codex package declares `SessionStart` and `Stop`. Once the user reviews and trusts them in official `/hooks`, new sessions can receive the main-session entry prompt. The PM checks each native result on return and verifies the current scope before acceptance and delivery. [Codex closeout](../codex/references/pm-integration.md)
- Claude Code uses SessionStart for PM context. PostToolUse on ExitPlanMode supplies
  context only. Claude controls tool access and approvals. The PM associates actual
  Agent identities with assignments and checks results against the approved scope.
  Failed dispatch grants no implementation or testing authority. See [Claude PM integration](../claude/references/pm-integration.md).
- Antigravity managed dispatch is pending host support. See [current limitations](../antigravity/references/pm-integration.md).

On Codex and Claude Code the PM Stop hook silently checks the current session.
It never continues a turn, scans other sessions, archives evidence, accepts a result or frees a lock.
Check pending work at dispatch, result intake, recovery, review and delivery.

When `status=stopping` and `resource_pending=true`, `recorded_status` preserves the
business result. Keep the affected resource protected. Once the PM verifies that the
host stopped writes or never dispatched work and that no conflict remains, resume via
`session-stop` with `release` containing the current handoff `marker` and factual
`evidence`. Do not repeat delivery or review just to release a resource.

Verify installation, trust, event execution and actual PM activation separately. For initial business tasks, appended tasks and independent QA, verify through the actual entry point of the current host. See the packaged `INSTALL.md` for installation commands and platform differences.
