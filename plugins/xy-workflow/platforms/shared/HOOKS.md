# Host entry points for xy-workflow

The current host manages tool permissions, sandboxing, approvals and user-owned Hooks. Dispatch and acceptance use the approved scope, role, worktree and verification requirements in the approved session revision. Native tool calls follow the host's permission decisions.

- For C+ use the authenticated SessionStart `read session-view` and [session protocol](skills/xy-workflow/references/runtime-records.md#current-session-protocol). The Codex package declares `SessionStart` and `Stop`. Once the user reviews and trusts them in official `/hooks`, new sessions can receive the main-session entry prompt. The PM checks each native result on return and verifies the current scope before acceptance and delivery. [Codex closeout](../codex/references/pm-integration.md)
- Claude Code uses PreToolUse for the dedicated PM and managed children. The PM check verifies
  the original SessionStart identity and limits tools to coordination, scoped documents,
  package resources and verified evidence. A shared launch requires a fresh named role and
  matching native preflight receipts for creation and child tool calls. A failed dispatch gives no right to implement or
  test. PostToolUse on ExitPlanMode supplies context only. Consult [Claude completion evidence](../claude/references/pm-integration.md).
- Antigravity managed dispatch is pending host support. See [current limitations](../antigravity/references/pm-integration.md).

Codex has no plugin-wide PM PreToolUse check. Ordinary host tools outside managed entry
points remain subject to host permissions. On Codex and Claude Code the PM Stop hook silently checks the current session.
It never continues a turn, scans other sessions, archives evidence, accepts a result or frees a lock.
Check pending work at dispatch, result intake, explicit recovery, review and delivery.

Verify installation, trust, event execution and actual PM activation separately. For initial business tasks, appended tasks and independent QA, verify through the actual entry point of the current host. See the packaged `INSTALL.md` for installation commands and platform differences.
