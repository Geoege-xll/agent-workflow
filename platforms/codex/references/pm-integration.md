## Codex-only integration

For C+ read the [session protocol](../../shared/skills/xy-workflow/references/runtime-records.md#current-session-protocol)
and [native handoff](../../shared/skills/xy-workflow/references/dispatch.md#session-handoff).
Use the verified SessionStart Harness from the original project and query `read --compact session-view`.
Use `read session-view` for the full view when details are missing. A resumed parent may also receive SessionStart
for a child copy. Keep the original physical project and its matching record for all Harness
commands. After reinstall, resume the original PM with SessionStart enabled. Use the fresh
command for all actions. A stale locator cannot write the workflow.
Never adopt a copy's record or use a compact view as approval or evidence.
The PM verifies explicit user decisions from natural language or verifiable upstream
authorization, records source and scope, and clarifies only unresolved choices. Preserve
approval limits, protected paths, approved pages, actual capacity and independent QA.

Use `session-start` for the task handoff. Report only fields the actual creation tool
supports. For `spawn_agent` use `fork_context: false` or `fork_turns: "none"` to
avoid inheriting parent history. Use the assigned task name when supported.
Associate the actual child identity returned by Codex with the task via `session-bind`.
Keep the original child identifier and thread when available.

Keep the PM identity and Harness operations anchored to the original project. Ordinary launches
default to the physical project root. Check the assigned workspace and inherit
host approval, network and filesystem settings.
Dispatch independent reviewers and consultants directly in the current project
with the same native mechanism as Writers. Read-only describes their duties.
Do not switch the parent policy, start another CLI or change project trust for QA.
Keep the common project root even when only its subdirectories are Git repositories.
Verify the original evidence and unchanged delivery before accepting a review.
The bound Writer [edits directly](../../shared/skills/xy-workflow/references/dispatch.md#shared-writer-changes).
SessionStart and silent Stop cannot intercept arbitrary PM shell, patch or browser calls.
Keep the PM on coordination and authorized document or template work. Never run a missing test or review on behalf of a child.

For an isolated binding require the host to start the direct child with its native
cwd set to the exact isolated `workspace` from `session-start`. Block dispatch if the host cannot
confine the child there. Never fall back to the original checkout or substitute a tool cwd.

Use `agent_type` only when present in the returned creation arguments. Without that field,
Codex auto mode requires role injection on a generic direct child.
Confirm `isolated_workspace: true` only for host-enforced confinement. Report observed
`native_fields`. Give the child the current role, scope, Skills and verification requirements.

### Concurrent Writers on one Codex PM

On a resident connection dispatch independent tasks within actual capacity and project
limits. Use the original PM, one workspace and identity per assignment, and distinct
instances for concurrent work. For isolated resume with inherited cwd use `codex_resume: true`
only when the host can preserve confinement. Keep each returned `app_server_turn` on
its matching connection. Never overlap parent turns.

If B is approved while A runs, dispatch only B. Leave A active. Reuse an eligible idle
Writer only serially with a new assignment and binding. Give each Reviewer a fresh
independent context and the actual delivery, original evidence and applicable standards.

### Native completion events and recovery

Codex manages child lifecycle. On completion match the actual result to its task,
identity, scope and revision. A parent return or notification alone cannot prove delivery.
For a delayed response or disconnection check the existing assignment before redispatch.
Restore only missing or changed material. Preserve the original isolated workspace.
Use `interrupt_agent` only for an authorized stop of the intended target. Follow
[interruption and release](../../shared/skills/xy-workflow/references/dispatch.md#interruption-and-release)
to reconcile writes and actual conflicts before releasing protection.

The PM records real results under [session closeout](../../shared/skills/xy-workflow/references/closeout.md#session-closeout).
Use `session-deliver` for Writer evidence and `session-review` for the independent
`verdict`, `report` and command receipts. Use `auto_evidence` or manual `runs`.
For consultation use `session-consult` with the specialist's `report`.
After independent QA the PM checks each criterion, decides acceptance, handles required
`session-documents` updates and decides when to use `session-close`. Closed tasks are
read-only history. Start an explicit recheck separately.

### Serial CLI handoff

When the CLI inherits cwd and supports native `task_name`, request `codex_resume: true`
without a cwd field. Use the same PM UUID. Pass the returned `cli_arguments` as an argv
array to `codex exec` on every launch and follow-up, preserving role configuration.
Enable subagents on the initial PM session. Pass `--cd` before `resume`.
Keep QA independent and the reviewed files unchanged. Run Harness operations from
the original PM project. Serialize resumes of a single PM.

### Scope and closeout

Internal orchestration records are not user-facing output.
Never paste raw workflow YAML or DAG JSON into user messages.
Use ordinary language to describe the decision, affected scope, risks and remaining checks.
Route professional assessments by domain through [read-only consultation](../../shared/skills/xy-workflow/references/dispatch.md#read-only-design-consultation).
Use `xy-uiux` with `xy-ui-design` for visual assessment and `xy-qa` for independent quality review.
Ordinary discussion stays in the conversation. An explicit request to clarify requirements, stress-test or assess a proposal uses `$xy-workflow:xy-task-assessment` and does not authorize implementation.
For every delegated implementation, use `$xy-workflow:xy-task-assessment` before classification. Standalone read-only audits end with their scoped conclusions. Reuse explicit approval for unchanged
scope and obtain only unresolved material decisions, including solution choices and applicable
page approvals.

For Full, follow the [plan lifecycle](../../shared/skills/xy-workflow/references/plan-lifecycle.md)
to establish planning coverage from known facts and resume from verified project records. Use `xy-plan` with `plan_state: draft`
and record the post-QA controlled-document projection decision before dispatch.
Bind `requirements_approved` to the actual user commission. Reopen affected decisions when
scope changes. Preserve accepted project facts until integrated QA PASS. Light work uses
minimum sufficient verification and assesses independent QA, documentation and memory at handoff.

For Full and Light requiring independent QA, assign exactly one independent read-only
`xy-qa` Reviewer per review. Check the frozen scope, actual role and Skill sources,
required command results and business acceptance. A Skill read alone cannot establish execution.
Full requires a final integrated QA PASS. After acceptance the PM reconciles the reviewed topic
and project index with actual changes under the selected adapter. Follow
[session closeout](../../shared/skills/xy-workflow/references/closeout.md#session-closeout)
for protected synchronization, link checks and recovery. Report pending updates separately.
The PM commit assessment checks accepted scope, unrelated changes and current Git authorization.
Leave the index and history untouched when authorization is absent or the user prohibits commits.
Push and release require separate authority.

For a `schema_version: 2` handoff retain `instance_policy: fresh` and
`context_policy: handoff_only` as the creation defaults. Treat `agent_retired` as terminal
for that instance. Preserve the evidence and require fresh observation on replacement.
Keep nested delegation disabled.

## Native review method

The assigned Reviewer tries Codex native review as
`host-native-review`, then one `installed-code-review-skill` proven installed and capable,
then `internal-xy-qa-procedure`, moving forward only on technical unavailability.
The only Superpowers fallback is the installed `requesting-code-review/code-reviewer.md` prompt.
Record that prompt under `review_method` when used. A prompt reference alone
does not execute its parent Skill. Report applied guidance, actual coverage and any gaps.
Findings or `FAIL` never switch review method or reviewer. Record any unavailable capability
and return defects to the Writer before a fresh independent review of corrected work.

Use an exposed `/review` capability or `codex review` only when the assigned QA reviewer can invoke
it without nested Agent delegation. Merely having a CLI binary or an installed third-party review
Skill does not prove native method availability. Resolve the selected project's effective QA
model/effort and native override layers; preserve them through supported invocation options rather
than introducing review-specific defaults or silently using another CLI profile.

For a CLI whose current help confirms the options, read-only invocation has the form
`codex review <scope-options>`.
This invocation must remain inside existing host/project permissions and trust; do not widen them
to make review launch. `--uncommitted` covers staged, unstaged and untracked changes; `--commit`
covers that commit's introduced change; `--base` compares against the selected base branch's
merge-base semantics. Select only an option whose actual diff equals the frozen request scope.
A base argument alone is not an arbitrary pinned base/head pair, and a clean worktree does not
remove already committed request changes. Do not assume optional scope flags combine with custom
instructions: use the installed version's supported syntax and reject scope mismatches.

Use [native review target verification](../../shared/skills/xy-qa-review/references/inputs.md#verify-the-native-review-target) to compare the actual diffs covered by these options. In particular, `--uncommitted` may include other changes in the same file, and `--base` may resolve a different merge base from the frozen one. If no entry accepts the exact target, record the specific reason and fall back in the established order. Keep the actual invocation and result. Verify the frozen scope before and after review, then have the same Reviewer validate findings and complete business acceptance. [Codex CLI review arguments](https://developers.openai.com/codex/cli/reference/#codex-review)
