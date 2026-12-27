## Codex-only integration

For C+ read the [session protocol](../../shared/skills/xy-workflow/references/runtime-records.md#current-session-protocol)
and [native handoff](../../shared/skills/xy-workflow/references/dispatch.md#session-handoff).
Use the verified SessionStart Harness from the original project and query `read --compact session-view`.
Use `read session-view` for the full view when details are missing. A resumed parent may also receive SessionStart
for a child copy. Keep the original physical project and its matching record for all Harness
commands. After reinstall, resume the original PM with SessionStart enabled. Use the fresh
command for all actions. A stale locator can only read session-view after the fresh record exists.
Never adopt a copy's record or use a compact view as approval or evidence.
Check current native user intent before commissioning or appending scope. Discussion never
starts a Writer. Reuse an unambiguous matching commission as project inception confirmation (`立项确认`). Preserve user choices,
approved pages, source checks, actual host capacity and independent read-only review.

For independent PM status reads already determined in this session (for example,
the final report checks for two known tasks), prefer one `functions.exec` when available.
Reuse the fixed entry and session argument. Await a separate `tools.exec_command`
for each read in order, keeping each complete result. Stop before the next read
on denial, error, pending execution, incomplete output or unexpected state.
Never join shell commands. Keep decisions that depend on a prior result, writes,
approvals, dispatch, evidence collection and QA checks outside this grouped read.
If output may exceed the tool budget, use separate calls.

For new instances include `task_name` in observed native fields when supported. Multi-agent
dispatch requires Codex `multi_agent_v2` (`collaboration.spawn_agent` with `fork_turns` and
`task_name`); if Codex defaults to legacy `multi_agent_v1`, enable `multi_agent_v2` via
`--enable multi_agent_v2` or `[features] multi_agent_v2 = true` in `~/.codex/config.toml`. Use `spawn_agent`
with `fork_turns: "none"`, the exact returned task name if provided (otherwise a fresh name) and the exact returned prompt as
`message`. Bind by task id when the managed task name is available. The native started event supplies the child thread UUID. Explicit `agent` and `thread` must match native activity. Bind a direct child of the current thread in the assigned
workspace. Keep the original native exec_command call and completed output for each check.

Keep the PM identity and Harness operations anchored to the original project. Ordinary launches
default to the physical project root. Compare every native child turn with the returned
`required_context`. Require the bound cwd. Inherit host approval, network and filesystem settings.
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
`native_fields`. For direct cwd launches, after binding prefix the first work message with the exact `activation`
returned by Harness and append the approved scope. Require new Skill reads and runtime
evidence for explicit settings even on Writer reuse.

### Shared native turns

For concurrent shared Writers wait for their separate READY receipts and bind
each once. Leave them idle until the original PM calls `read session-parallel dispatch A B`
using the actual IDs. Use its single parent turn, with all follow-ups
before any wait. Never also send the individual bind prompts. A probe belongs
only to isolated resume. Verify overlapping work from the child timelines.
For CLI-only launch, bind, patch and integration start/bind use
`--compact --launch-transport cli` to avoid carrying duplicate transport data.

When the creation tool exposes `task_name`, `session-start` provides the original
PM with a native launch turn. Use its `app_server_turn` on the current connection
or pass its exact `cli_arguments` and `cli_prompt` to a serial resume of that PM.
Use the next returned turn after binding. The Writer edits and verifies in that assignment.
For a shared binding with `instructions.activation_file`, the child's first tool call
must use native `exec_command` to read the exact absolute path from the successful
`session-bind` result in full with `cat -- ABSOLUTE_PATH`, followed by the assigned Skills
in order. The returned native message retains `instructions.activation_file` in its
JSON and supplies the literal shell-quoted command from that same field, including for
parallel dispatch. Forward the message once and perform that activation read once.
This is the complete private role, Skill and evidence handoff for that child.
Use the actual host session identity and the bound project. Keep the original
child path and thread UUID. Run the approved checks separately and retain their results.
Use a literal command and display the complete result. For a yielded script
wait on that cell in the same turn. For a running process display each complete
`write_stdin` result with the original session ID. Avoid stored helper functions,
dynamic evaluation and output projections. A progress summary cannot prove process exit.
An explicit `session-recover` checks bound jobs even without exclusive locks.
Inspect each retained reason before retrying. A verified stop never supplies QA evidence.
For an interrupted QA launch, check the original child before following any
`next_actions` suggestion. An unbound, tool-free stopped child can be abandoned
with its verified identity. A bound reviewer needs a fresh review. An explicit
host exit can settle a tracked process even if a poll only displayed progress.
A nonzero exit still fails the check. A visible, complete single-file Skill
read cannot substitute for a command receipt.

### Concurrent Writers on one Codex PM

For the isolated resume protocol use a persistent Codex app-server connection when the host inherits cwd and can keep
the native children resident. Keep the same parent thread and role configuration.
Never send direct turn input to a v2 child or open concurrent CLI resumes of one PM.

1. For each approved independent Writer request `codex_resume: true` without a native
   cwd field, with native task names and real free capacity. Use the returned
   `app_server_turn` as the parent `turn/start` parameters for that launch only.
   Preserve its cwd, role and inherited permissions. Keep the
   PM limited to dispatch. Bind the matching direct child after its no-tool READY.
2. Accept new user requests in the original project on a PM turn. Keep
   the first Writer bound while proposing and authorizing the new scope. Prepare
   and bind the next independent Writer separately. Never recreate the connection.
3. After verified READY and binding, run `read session-parallel dispatch A B` from
   the original project with the actual distinct IDs. The older isolated
   `read session-parallel probe A B` is optional. If used, verify each tool-free
   `BOUND MARKER` before dispatch. Submit the dispatch result
   immediately as a single parent `turn/start`. The PM must forward each exact
   follow-up before waiting for any result. Do not
   cache or replay turns. Recheck live status if interrupted.
4. Record each child's own commands and outputs, deliver independently and use a
   fresh read-only Reviewer per task. Verify actual work overlap in the child
   timelines before reporting concurrency. Idle residency alone is insufficient.

For incremental work, apply steps 1–3 to A alone.
Single-target dispatch tells the parent to return immediately after sending.
When the user adds B, process the new instruction on the original PM.
Authorize B separately, then apply steps 1–3 only to B. Keep A running. Do not
resend A or wait for its completion before dispatching B. Use each matching native
completion once. Wait only for outstanding targets and verify each receipt independently. A parent turn ending does not prove child completion.

This path groups fresh idle Writers only. A lost connection, a changed root or guard,
an unexpected tool or an ambiguous acknowledgment blocks the group. Do not move
a running Writer into another group. Preserve protection until verified stop or
delivery. Use the serial path below when the host lacks resident threads.

### Native completion events and recovery

Keep a single connection from intake through independent review when available.
Keep tool discovery, project instructions, configuration and the original PM stable.
Do not restart the client or import a different tool set for each phase. For long
ordinary references provide relevant heading locations with the current scope.
Load each applicable section, dependencies and exceptions once per unchanged
source. Preserve full-read and fresh-read requirements. Fall back to full text
on ambiguity. Never narrow the review to a supplied list of headings.

Only a connected app-server client consuming child turn events may pass
`--native-events` immediately before `session-start` (with `codex_resume: true`) or
`session-parallel probe` / `session-parallel dispatch`. In this mode the model
returns after sending. The client tracks the expected child threads and current
turn IDs from dispatch, consumes each successful completion once, including those
before parent return, and waits for outstanding targets only. Apply the same
rule to QA follow-ups. A missing, failed, stale or ambiguous event blocks that
target until reconciled. Never resend a successful dispatch to get an event.
Verify READY, any BOUND, commands and final receipts. Without this event
consumer use the ordinary model wait path. Keep task intake available.

With `--compact --native-events` submit the returned `app_server_turn` unchanged.
It already includes the dispatch arguments. Do not replay them, the command output,
or previous thread history in a second prompt. Empty optional Skill lists or maps
may be omitted. On resume check the original session and unresolved work first.
Use full records for missing detail and verification.

When independent results are ready together, handle them in one PM turn with a
separate Harness call per transition. Check each result before advancing. Stop
on error and reconcile only outstanding work. Keep user decisions, dependencies,
verification commands and document synchronization in their original order.
Do not insert a planning turn between a proposal and the user's confirmation.

On a resident connection with independent ready reviews and sufficient capacity,
group their start calls in one original-project PM turn. Submit each returned
launch separately with its own workspace. After matching READY events, group
only the corresponding bind calls in the original project. Do not wait for an
unrelated slow target to start a ready one. Never overlap parent turns. A SENT
reply only ends the dispatch turn. Require native child events and receipts.
After a delayed completion reconcile the existing turn ID before sending anything
again. Do not retry writes or restart the PM on a model catalog refresh error.

The activation lists line ranges for frequently used ordinary sections in the
running package. Use these directly, inspect other applicable headings, and
read each needed range once. Do not copy the guide or its index into a second
message. Missing or uncertain boundaries still require the original full text.

For a managed Reviewer, pass the returned `instructions.review_packet` path when
available. It indexes this delivery's approved scope, baseline and original receipts.
Read it once after activation and mandatory Skills. Inspect the actual implementation,
test inputs and original receipts independently. Reopen only missing or changed
material. Do not repeat the scope in the prompt or read the entire PM plan.
Use the bound runtime for additional Skills. A pending Reviewer may request missing
evidence. Capture the verified originals from the latest completed delivery turn
when an independently attributable complete approved command group is present.
Run the approved checks again only when necessary evidence is missing or invalid.
A terminal FAIL still requires resolution and fresh QA.
Without a packet, provide the full original handoff.

After disconnection, never resume an evicted child from the PM checkout.
For a bound idle child awaiting stop, run `read session-parallel stop A` for one
task at a time. Resume the original parent with that turn's cwd and inherited permissions. Forward the returned turn unchanged. Require the exact
STOPPED marker and `write session-stop` before releasing the protection. A prose reply that
mentions READY or STOPPED is not a native receipt. Let the host adapter correlate the completed
turn, exact recipient and settled execution; do not infer readiness, delivery or stop from prose.
Send the stop command first. Keep the client connected until the child's own turn
finishes even if its parent returns early. Reconcile before retrying. A cancelled
pre-context turn without tools or results cannot acknowledge stop or deliver work.
For authorized reuse use the new launch's own turn in the original workspace.
Never replay launch data or tolerate historical cwd drift. Keep immediate
in-flight cancellation and protected stopping in force.

### Serial CLI handoff

When the CLI inherits cwd and supports native `task_name`, request `codex_resume: true`
without a cwd field. Use the same PM UUID. Pass the returned `cli_arguments` as an argv
array to `codex exec` on every launch and follow-up, preserving role configuration.
Enable subagents on the initial PM session. Pass `--cd` before `resume`.
Keep QA independent and the reviewed files unchanged. Run Harness operations from
the original PM project. Serialize resumes of a single PM.

After the successful `session-bind`, instruct the same child to read the absolute path
returned in `instructions.activation_file` first with a separate native `exec_command`
using `cat -- ABSOLUTE_PATH`, then each selected Skill separately. For a literal functions.exec
wrapper, reserve enough output in both layers, for example:

```js
// @exec: {"max_output_tokens":30000}
text(await tools.exec_command({cmd:"cat -- ABSOLUTE_PATH",max_output_tokens:30000}));
```

Use the actual shell-quoted path. The native message carries both the unchanged
`instructions.activation_file` value and the command derived from it. Send the message
once and read the activation once. Include approved scope, required read-only package
references and exact verification commands. Keep each command in its own literal call.
A truncated activation cannot authorize delivery. Never substitute a summary.

Place `--compact` after the session and PM options, immediately before `session-start` or
`session-bind`. In file mode the child reads the activation directly. Do not paste it again.
For direct creation pass the returned `profile.native_arguments`. Only when `reuse=true` send
the new readiness prompt to the same eligible Writer using `followup_task`. Keep the verified
role and Skills. Never reuse a Reviewer. Coordinate unrelated work while waiting. Require the exact
`READY MARKER` before `session-bind`. Follow [session closeout](../../shared/skills/xy-workflow/references/closeout.md#session-closeout)
for actual evidence, PM-only document synchronization and completion. Never treat Stop,
a stale process ID or an old receipt as authority to release exclusive non-file resources.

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
Keep nested delegation disabled. The PM alone may use `interrupt_agent` for an authorized
stop. Preserve guards until the Harness verifies termination and reconciles interrupted writes.

## Native review method

The assigned Reviewer tries Codex native review as
`host-native-review`, then one `installed-code-review-skill` proven installed and capable,
then `internal-xy-qa-procedure`, moving forward only on technical unavailability.
The only Superpowers fallback is the installed `requesting-code-review/code-reviewer.md` prompt.
Record that prompt under `review_method` when used. A prompt reference alone
does not execute its parent Skill. For `skills_used`, report every Skill actually
applied from the bound package or approved external paths, each read in full
separately before verification. If an applied Skill lacks that evidence, disclose
the gap and stay pending. Never drop a used Skill to obtain PASS.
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
