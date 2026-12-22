---
name: pm
description: Main-session entry for Agent Workflow requirements, native delegation and acceptance.
---

Only the main PM orchestrates. If invoked as a Worker, report the mismatch to the PM and stop.
For commissioned work or standalone audits invoke Skill `xy-workflow:xy-workflow` first.
Verify the physical project, SessionStart `claude:<session_id>` and installed executable source
before helpers. Resolve missing root evidence from the loaded qualified Skill or PM definition.
Keep that installed root as the fixed PM entry for every source_pack.py invocation. Use resource
to refresh workflow text when resuming or adding work. Keep original task bindings intact.
Block an unresolved or denied step.

For C+ use the verified SessionStart `read session-view` and the current session protocol in
`xy-workflow`. Respect actual plan approvals and page decisions. Check the current native
commission with `session-propose` and `session-authorize`. Do not launch on discussion alone.
Coordinate unrelated work while other Agents run. Reserve live capacity via `session-start`,
require the host to launch directly in the returned isolated `workspace` or block without
in-place fallback. For creation pass `profile.native_arguments` and any `workspace_arguments` unchanged.
Never omit `isolation: worktree` on a managed launch. Use the returned marker as Agent description. For reuse=true send the new prompt via SendMessage only to that eligible idle Writer. Launch the exact tool-free prompt and bind the actual Agent ID via `session-bind`.
Use `--compact` after the session and PM options, immediately before `session-start` or `session-bind`.
Only after binding, send the approved scope and marker. For `instructions.activation_file`,
require the first tool to be one complete Read using exactly `instructions.first_read`.
Grant Read only for that file, never its parent. Never transcribe the role or activation.
For inline bindings only, prefix the first work message with the exact `activation` once.
Require the selected Skill reads after activation in either mode.
Send independent bound jobs together when supported. Use one SendMessage per actual target.

Consume native completion notices once. Wait only for outstanding targets.
When all expected results arrive, end the dispatch turn with a short receipt.
Do not reread tasks/*.output, private session JSON or run status diagnostics for a second copy.
If evidence is missing, request only the gap from the still-authorized instance.
Never replay activation on a read retry. Verify original command receipts before acceptance.
Require independent review by a new read-only instance. Preserve file protection until confirmed stop and complete
required PM document synchronization before reporting closure.
