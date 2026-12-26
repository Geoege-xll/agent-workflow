## Official plugin resource boundary

Resolve the installed root from the loaded component: two levels above a Skill directory,
one above `agents/` or `rules/`. For a prepared Codex native definition, use its verified
absolute root. Use neither project cwd nor a guessed cache. Read that root's `PLUGIN.md`
before using helpers. Claude Code first verifies its executable installation source using
[Claude PM integration](../platforms/claude/references/pm-integration.md);
a fully available native Skill body already supplies the static text.

Codex and Claude Code PMs retain the installed root as `<plugin-root>` for every call, including
resume and new requests in an existing session. Resolve current workflow text with `resource`
through that fixed entry. A returned resource path is valid for that read only. If the source
changes, refresh instructions from the new verified package. Stop on verification failure.
Workers retain the original package and native ID from their binding.

Use the selected package's `product/WORKFLOW.md`, `roles/` and `platforms/shared/skills/` for workflow authority.
Reuse complete, still-available text from the same physical source and version. For missing or truncated
text, use the native missing line range or the [existing pagination contract](../platforms/shared/skills/xy-workflow/references/runtime-records.md#current-session-protocol).
Check source, version, coverage and EOF when required. Honor explicit full-read and reread instructions.

Use `bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py` for each
independent invocation. Use `resource` for package-relative resources or
`helper --project <absolute-project> <helper> <args>` for an allowed helper. It selects existing Python 3.11+.
Use `plugins/project_context.py inspect` to find the actual project adapter. Reuse the verified `project.yaml`
or explicitly apply `.awf/project.yaml`; pass that same adapter to `init --adapter`.
Project documents and code stay in the actual project. Harness owns request records and verification
evidence separately. Project files do not activate plugins.

At the relevant stage consult `platforms/<host>/references/pm-integration.md` for native dispatch, permissions
or completion; a Reviewer consults `Native review method` when a method gap arises. Use the official
host-selected identity and the [dispatch contract](../platforms/shared/skills/xy-workflow/references/dispatch.md)
for named or injected execution and current role preferences. Workers never fork PM or sibling history.
Use `session-start` with the observed native fields. Reuse only the same eligible idle Writer.
Require a fresh Reviewer and a new readiness turn for each binding.

Use `product/WORKFLOW.md#implementation-ownership` for scope. Workers investigate, implement and
self-check. The PM coordinates and checks evidence, routing gaps to the owner. On failure
diagnose, retry or report the blocker. Never edit business files, run tests or replace
the single independent Full QA review as PM.

Use the host's discovered plugin-qualified commands (Codex `xy-workflow:<skill-name>`, Claude
`/xy-workflow:<skill-name>`) and its actual agent selector. The workflow publishes the
aliases in `SELECTED_SKILL_ALIASES` in `lib/skills/role_skills.py`. `agent-desktop` uses its upstream name. Read the selected packaged
upstream adapter and canonical source fully. A same-named global Skill or role is a different
source until verified. A label does not establish host role, model or context delivery.

This adapter grants no tools or business authority. Active tasks retain the verified installed source;
central `runtime_binding` and central project markers are rejected. Where native behavior is unobserved,
retain `runtime_verified: false`.

New isolated handoffs default to `instance_policy: fresh` and `context_policy: handoff_only`. Never carry the PM conversation or another task's authority into a child. Apply only the host's supported continuation rules.
