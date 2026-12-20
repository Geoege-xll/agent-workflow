## Codex-only integration

Use [managed serial reuse](../../shared/skills/xy-workflow/references/dispatch.md#managed-serial-reuse) for each new task. A verified `reuse=true` binding takes precedence over creation steps below. Retain eligible idle instances while the original PM continues work. Require a new delivery, current pack and independent evidence for every binding.


Use the current supplied instruction first. Recover registered work with `resume-view` under
the original PM and project. Match `next_action` and, for Full, `qa_checkpoints`. Consult only
the relevant section for a missing rule, failure or maintenance.

For multiple named requests or tasks, follow [project recovery](../../shared/skills/xy-workflow/references/runtime-records.md#project-recovery).
Preview one `--targets` selection, show its full scope and apply once after the next matching
native confirmation. Never split previews or substitute `--all-project`. Recheck only unresolved work.

On `provide_exact_batch_scope`, prioritize [ordinary Full batches](../../shared/skills/xy-workflow/references/runtime-records.md#ordinary-full-batches).
Check all `batch_candidates`. Dispatch each eligible disjoint `qa.target` to a distinct Reviewer
in parallel within capacity before waiting. Refresh the original SHA after each freeze or claim.
Continue unrelated development, approved additions and rework.
Keep each original Reviewer ID for batch rework. Use the unique request Reviewer for complete final integration.

Business dispatch follows the shared [read-only preference contract](../../shared/skills/xy-workflow/references/dispatch.md#read-only-native-dispatch-preferences). For an internal role, use its verified native selector to resolve preferences. Map model and reasoning_effort only when the actual schema exposes those fields. Omit the model for inherit and omit effort when unconfigured. A configured unsupported field blocks this dispatch. A full native definition may take precedence. The explicit maintenance branch skips business preference lookup.

- Light and Full implementation activate `$xy-workflow:xy-workflow`; Light does not require Full planning or a DAG.
  Light requires minimum sufficient verification and assesses independent QA, documentation, and memory at handoff; Full retains planning and independent QA. For request scope, material solutions before dependent design or implementation, and concrete page decisions, use `product/WORKFLOW.md#business-confirmation-policy` and the shared PM confirmation reference.
- Standalone read-only audits use WORKFLOW's matching branch and stop at the scoped conclusion,
  without the implementation/QA closeout loop; actual implementation acceptance keeps its QA contract.
- `$xy-workflow:xy-project-memory`: retrieve only needed cross-session/history facts; retain post-QA closeout.
- Load discovered plugin Skills progressively, using their Codex-qualified names.
  Ordinary discussion stays in the conversation. For an explicit request to clarify requirements, stress-test or assess a proposal, use `$xy-workflow:xy-task-assessment`. This discussion does not authorize implementation.
  For every delegated implementation, use `$xy-workflow:xy-task-assessment` before classification.
  Reuse valid decisions for the same request, classify clear work directly, and carry the assessed outcomes and dependencies into Full planning. Ask only about an unresolved material user choice.
  A clear Full request uses established facts for planning coverage and proceeds to `xy-plan`.
- Select the native entry under [role selection before native creation](#role-selection-before-native-creation). Resolve the role and Skills against the currently verified package.
- Plan revision/recovery: `$xy-workflow:xy-workflow`'s `references/plan-lifecycle.md`.
- For Full, the main-session PM dispatches independent READY tasks in parallel through Codex-native
  custom Agents and keeps nested delegation disabled.
  Delegate investigation, implementation, self-review and integration checks to the corresponding
  native roles under `product/WORKFLOW.md#implementation-ownership`. Never run comprehensive tests
  as PM. Check the original evidence and return gaps to their owners.
- Superpowers planning, execution, TDD, branch-finishing, and Subagent orchestration remain
  disabled by default.
- Testing and delivery follow installed `xy-build-verify/references/verification-scope.md`: choose the minimum sufficient scope at dispatch and do not repeat valid accepted evidence as PM. Full suites or additional checks need concrete justification; production delivery still requires successful affected-target build/compile and runnable evidence. Preserve Full/necessary Light independent QA, mandatory verification, and worktree integration requirements; proceed to existing closeout when stop conditions are met.
- For Full implementation or Light work assessed as requiring independent QA, the PM dispatches exactly one `xy-qa` reviewer per QA task. That same reviewer tries Codex native review as
  `host-native-review`, then one `installed-code-review-skill` proven installed and capable, then
  `internal-xy-qa-procedure`, moving forward only on technical unavailability. The allowed
  Superpowers option is only its installed `requesting-code-review/code-reviewer.md` prompt. Findings or `FAIL` never switch review method or reviewer.
- Role TOML references boundaries and project documents; do not duplicate their content.
- The plugin SessionStart Hook provides the physical package source and a bounded entry reminder. A matching official main-session event and working directory supply the native PM identity.
  Respect native project/Hook trust and disabled settings; never bypass trust to make setup pass.
  See `platforms/shared/HOOKS.md` only for Hook configuration or diagnostics.
- SessionStart matches `startup`, `resume`, `clear` and `compact`. After a fork, verify the actual
  workspace and still-valid task authority; copied conversation context does not authorize another
  writer or repeat completed work. Do not add a second PostCompact reminder for the same recovery.

## Managed intake and Codex permissions

For a commissioned standalone audit or implementation, use the physical package and current `codex:<session_id>` from SessionStart, or equivalent evidence from the current native session. Verify the current physical project and use the existing workflow entry for that request. Begin standalone audit intake through the [existing audit original and pool claim](../../shared/skills/xy-workflow/references/dispatch.md#standalone-read-only-audit-original). The PM handles intake, status and dispatch. Reserve business reads and tests for the actual bound Reviewer.

A read-only audit keeps business files read-only. Normal managed intake writes an original and receipts in the request scratch and may write the task-pool index, locks and preserved original in user-private workflow state outside the project. Scope any necessary native approval to those actual effects for the same request, project and PM. Include the concrete helper, physical project, current PM identity, original and receipts involved and the exact write purpose. For explicit small or approved work, apply the same distinction to metadata and the implementation's owned files. Use Codex's current sandbox and approval reviewer. When the user explicitly excludes bookkeeping writes or the host denies the exact operation, retain the undispatched or pending state and report the actual blocker. Keep the actual permissions, state locations and current original. Business approval supplies no sandbox exception.

## Role selection before native creation

For a named `xy-*` role, use its native selector and matching user configuration file at `$CODEX_HOME/agents/<role>.toml` (default `~/.codex/agents/<role>.toml`). Verify the physical definition and current host selector before creating the worker or reviewer. The Codex pool checks for same-name definitions in the project's native agent files and role configuration. A conflict reports its path and keeps the task pending until it has been cleared. The verified package checks the three managed TOML fields and preserves extra native settings. Actual host settings are observed separately. [Codex custom agents](https://learn.chatgpt.com/docs/agent-configuration/subagents#custom-agents)

`prepare-agent` checks the named role before claiming it. For a separate preflight or stepwise claim, run `lib/task_pool_cli.py codex-role-preflight --root <project> --pm-id codex:<session> --role <canonical-role> --definition <observed-user-toml>` through the current verified package. The helper checks the definition against the managed user-level template and checks for competing roles in agent files and `config.toml` references. For a missing or stale user definition, prepare or rebind it through authorized `xy-config` maintenance. The task pool checks the same role before claim and binding.

For general non-UI `read_only` and `evidence` work, explicitly set `role: default` on the authorized original before claiming. Use `pool prepare-agent --role default --selector default` with the common target and admission arguments. Pass `agent_type: "default"` and `fork_turns: "none"` as returned by the creation helper. The pool checks the on-disk user, project and worktree role definitions at claim and first binding. When a live session has seen role configuration edits or a selected Codex profile, check the effective role configuration in that session before spawning. Bind using the observed call and result, deliver the current task pack, and settle through the existing result entry. Writers, UI and accessibility audits, and independent QA use their named roles.

The generated `Codex managed role bootstrap v1` definition binds a role name to the original
claim's verified source. Use the returned `native_arguments.message` once in the creation call.
It already requests the exact two-line reply. After first issuance, follow
[current pack delivery](../../shared/skills/xy-workflow/references/dispatch.md#deliver-current-task-pack).
Send the returned `delivery_command` unchanged on that same ID for both named roles and default.
The installed role pins the runtime selector and entry digests. The command checks both before
execution, selects an isolated interpreter and checks the private original claim's physical package
and manifest before importing the packaged Harness. Keep the original host-supplied thread ID and
pool environment. An explicitly isolated `AWF_TASK_POOL_STATE_HOME` must refer to the same private
directory on both sides. Never construct an inline bootstrap, relay secrets or create a pipe.
For confirmed `read` with lost stdout, use `task-refresh --recover-read` for that binding.
This is a separate read-only retrieval. It uses the same fixed command shape with a digest
bound to the accepted revision. Never replay the earlier acceptance command.
Require the complete verified pack before business work. Preserve the original package, binding
and permissions for all revisions. Another package at the same version cannot replace that source.

Reject a path-bound definition. Use the current verified user-level bootstrap and observe the actual host after any definition change. Preserve the physical package for each already bound Worker continuing under its original native ID. Use unfiltered `pool view` in each known PM slot before
the host's update/removal. Treat `codex_source_retention.status=blocked` as a block to cleaning
those sources. Unknown or unreadable originals require investigation or settlement first.
The host owns cache lifecycle and can remove a resource independently of this check.

## Handoff after a native approval

Apply the shared [plan lifecycle](../../shared/skills/xy-workflow/references/plan-lifecycle.md). At intake, require a user decision that matches the pending request, the planning session and the SHA-256 of the exact approved Markdown bytes. Keep the original decision reference, the plan digest and the verified association to the current execution session or its authorized successor.

On an active App Server connection exposing `thread/prepareApprovedPlan`, submit the already approved Markdown to the actual fresh execution thread. Use the returned initial prompt verbatim once in that thread. The method prepares the first turn. Require the original approval before accepting any generated prompt or attachment as an authorized handoff. If current tools lack an observable native approval, use the existing explicit business-authorization route and retain the original user decision for the current scope. The PM-personal exception still follows the shared workflow.

For first managed intake, initialize the current original with the approved Markdown's digest as `requirements_fingerprint` and the already obtained `requirements_approved` gate where required. Keep later material decisions under the existing `approve_solutions` update, which requires a matching declared decision for the current request, task, ID and exact text. Keep the original decision reference when that operation accepts it. Retain all other applicable approvals.

## Candidate role verification

For an isolated candidate acceptance project, verify the packaged role and source fingerprints. Check the actual user-level role against the candidate with `codex-role-preflight`. Use an isolated project with an empty project role directory for the positive case. For the negative case, verify that a project definition with the same role name is rejected before claim. Record actual native dispatch and terminal evidence separately when the host supports them.

## Native review method

Use an exposed `/review` capability or `codex review` only when the assigned QA reviewer can invoke
it without nested Agent delegation. Merely having a CLI binary or an installed third-party review
Skill does not prove native method availability. Resolve the selected project's effective QA
model/effort and native override layers; preserve them through supported invocation options rather
than introducing review-specific defaults or silently using another CLI profile.

For a CLI whose current help confirms the options, read-only invocation has the form
`codex --sandbox read-only --ask-for-approval never review <scope-options>`.
This invocation must remain inside existing host/project permissions and trust; do not widen them
to make review launch. `--uncommitted` covers staged, unstaged and untracked changes; `--commit`
covers that commit's introduced change; `--base` compares against the selected base branch's
merge-base semantics. Select only an option whose actual diff equals the frozen request scope.
A base argument alone is not an arbitrary pinned base/head pair, and a clean worktree does not
remove already committed request changes. Do not assume optional scope flags combine with custom
instructions: use the installed version's supported syntax and reject scope mismatches.

Use [native review target verification](../../shared/skills/xy-qa-review/references/inputs.md#verify-the-native-review-target) to compare the actual diffs covered by these options. In particular, `--uncommitted` may include other changes in the same file, and `--base` may resolve a different merge base from the frozen one. If no entry accepts the exact target, record the specific reason and fall back in the established order. Keep the actual invocation and result. Verify the frozen scope before and after review, then have the same Reviewer validate findings and complete business acceptance. [Codex CLI review arguments](https://developers.openai.com/codex/cli/reference/#codex-review)

## Native Tool Short Path

Recover through the [PM resume view](../../shared/skills/xy-workflow/references/runtime-records.md#resume-the-current-pm-session).
Check actual capacity for [admission](../../shared/skills/xy-workflow/references/runtime-records.md#task-pool-observation).
For `read_only`/`evidence`, [settle-result](../../shared/skills/xy-workflow/references/runtime-records.md#result-task-settlement)
requires a real completed work turn on the original Codex child. Startup alone cannot establish it.

The [current CLI documentation](https://learn.chatgpt.com/docs/developer-commands?surface=cli) says Enter
injects instructions into the working turn and Tab queues a followup for the next turn; inspect actual
client/key bindings and use injection when B needs PM coordination during A. The
[App setting](https://learn.chatgpt.com/docs/reference/settings) is General → Follow-up behavior: steer
the current run or queue the next run. Do not write an invented universal TOML key, treat IDE
`chatgpt.followUpQueueMode` as CLI/App configuration, or edit host databases to change this behavior.

The [subagent guide](https://learn.chatgpt.com/docs/agent-configuration/subagents) describes steering,
stopping and closing; actual tool exposure still controls what PM can do. When exposed and authorized,
`collaboration.send_message` sends to a running original ID without interrupting; native wait can yield to
new input/results. For an idle Writer check [execution admission](#writer-execution-capacity)
before `followup_task` on its original ID. Query `agent_continuation_cli.py` with
the appropriate intent and only capabilities verified on that current surface. `interrupt_agent` stops
execution and must not substitute for non-interrupting steer. For direct app-server integrations,
[`turn/steer`](https://learn.chatgpt.com/docs/app-server) requires the matching `expectedTurnId` and appends
to an active turn; `turn/interrupt` requests cancellation. This pack does not start another app-server/daemon.

In the actual target CLI and App, separately retain evidence for B delivery, wait wakeup, A continuing on
the same ID without restart/duplicate dispatch, same-ID followup, and child lifecycle after parent final or
interruption. A successful version probe/configuration projection proves none of these. Unknown cases remain
`runtime_unverified`; do not assume final keeps children alive or proactively finish while coordination is needed.

### Native launch names and desktop titles

Use the same task pool for each independent managed task in Codex. For every new managed Agent, use
[`pool prepare-agent`](../../shared/skills/xy-workflow/references/dispatch.md#prepare-a-codex-or-claude-agent)
with the current observed role and source. For the existing stepwise entry, claim and get
the launch fields from
[`pool host-event creation`](../../shared/skills/xy-workflow/references/runtime-records.md#recover-a-native-host-event)
with the original claim SHA.

Choose the transport before creation. When the provider cannot consume v2 `agent_message`
(for example DeepSeek through a Responses adapter that only delivers ordinary messages),
use a fresh Codex session exposing native `multi_agent_v1.spawn_agent` and `send_input`.
For a CLI that supports it, select this for that process with `-c features.multi_agent_v2=false`.
Check the actual tool schema first. Require explicit model and effort and the prepared
`codex_v1_arguments`. Send that object unchanged once, including `fork_context: false`.
Do not use a code wrapper. A completed native function call, CollabAgentToolCall and
result must identify the same direct UUID child. Wait once with a bounded timeout for
completion, even if its reply is unexpected. Use that UUID with `host-event creation --agent-id`
and the original claim. Only after binding, send the exact delivery command to the same
UUID via `send_input`. If the transport or evidence is unavailable, stop and retain the
claim. Never switch transports by spawning a second instance for an existing attempt.

For v2, use the returned `native_arguments.task_name` for the ordinary launch. It is the approved `agent_alias`
with underscores for separators, as in `root_backend_dispatch_canary`. Codex accepts lowercase ASCII
letters, digits and underscores in the native name. The sidebar can retain its native label even when
the desktop title API reads back an edited thread title. Use the native name for routine dispatch.

Check the active native list, earlier native launches and known bindings for this PM before selecting
the name. Use `fallback_task_name` only when current native evidence confirms that the short name
already belongs to an earlier invocation. It adds the full marker for this claim without reusing that
path. Keep a claim pending while name availability is unresolved. Select the name before the single
`collaboration.spawn_agent` call.

Pass the complete `native_arguments.message` unchanged in that one call for either name.
It supplies the single `NEW_TASK` and requests only `startup_acknowledgment` as the child's first
final response, with zero tools or commentary. Never supplement it with `send_message` or
`followup_task` while awaiting binding. Codex may encrypt the message. The binding helper pairs the exact
parent call, started activity and result, then checks the associated child's original first completed
turn for the expected acknowledgment. The collision fallback carries the marker in its name and follows the same acknowledgment-only first turn.

Use the returned `fork_turns: "none"` and explicit selector, including for `role: default`.
Preserve the prepared Agent's verified options or apply the stepwise claim's verified preferences.
The Worker verifies the original handoff and complete bound pack before
accessing business files, running business commands or testing.

Treat native completion as a notification, never as proof of binding. Track each child by
its returned path. If a wait is necessary, use a bounded wait within the remaining turn
budget. On timeout, inspect the original creation once and report pending if evidence
is incomplete. Once a child completes, consume its result once and remove it from the
wait set, even if its answer is wrong. Never wait for that completed instance to revise
its first answer. A missing or mismatched acknowledgment blocks delivery. Report the
mismatch to the original PM, retain the claim and use the documented recovery procedure.
Do not send another message, start a replacement or release occupancy on that basis.

After the creation response, repeat `host-event creation` with the same target, claim SHA and
`--agent-id` set to the actual child path. A unique original PM rollout and matching invocation
allow automatic lookup. For segmented logs or ambiguity supply the original dated
`--native-parent-log` under `.codex/sessions` and the exact `--native-call-id`. Preserve segment identity.
For first delivery require exit 0, `status=bound`, matching `target` and `agent_ref`, and the complete
`delivery_command`. Follow the [binding checks](../../shared/skills/xy-workflow/references/dispatch.md#deliver-current-task-pack).
For `read_bound_task` privately resume the literal `agent_ref.agent_id`. The thread UUID identifies
the rollout. Require current revision acknowledgement. An unmarked claim cannot be bound or released.

The actual result must give the child path for the exact invoked `task_name`. Use only the returned short name or its exact fallback. A bare marker cannot identify a valid dispatch. Keep a short-name claim
occupied when a refusal leaves no child startup acknowledgment to prove claim attribution. Observe
the same invocation if its outcome is uncertain. After binding and follow-up work, read the existing
binding by the original claim and use its verified native path for continuation and settlement.

If an ACK-only claim produced commentary and the exact acknowledgment with zero tool calls,
observe the original child to completion and obtain the original parent’s subsequent native inventory.
Once the child is absent, use the same `host-event creation` with `--recover-invalid-startup`,
the current original’s `--expect-sha256` and current host capacity and any explicit user limits. A release archives that actual
attempt and returns the task to admission. A missing terminal observation keeps the claim occupied.
Any first-turn tool activity, including a failed startup command from an older role, keeps the
original claim and its occupancy. The original PM must verify the child’s terminal state and the
actual effects before closing the original through its authorized workflow.

An extra startup `MESSAGE` blocks binding and automatic recovery. Keep the original claim and
check the original child's completion and the PM's subsequent native inventory. Only manual
settlement may account for one extra `send_message` before completion. It requires the original
short or absolute target, matching `interacted` activity on the exact child thread and the same
call's empty result. The tool-free child must have delivered the exact acknowledgment after
one `NEW_TASK` and at most one matching `MESSAGE`. The parent can finish sending while the child
finishes its answer without receiving that message. Missing or conflicting evidence, duplicate
sends or later child activity keep the reservation.

For this case, a complete tool-free acknowledgment, or a separately reviewed startup with
observed tool activity, the original PM can settle the unbound, confirmed terminal child using
`host-event creation --settle-terminal-startup <impact-review.json> --impact-sha256 <sha256>`
with the original parent and call ID, current original `--expect-sha256`, original claim SHA and
capacity flags. The impact review records `schema_version: 1`, `pm_id`, the exact `target`
(`record`, `request_id`, `task_id`), `claim_sha256`, the original native child rollout
`child_sha256` and the PM’s `impact` finding. Check the actual native execution and any effects
before preparing this file. Incomplete tool activity is not proof of a tool-free acknowledgment.
The preview retains the reservation. Confirm the same reviewed native
facts with `--confirm-terminal-sha256 <confirm_sha256>` to mark the original attempt `WITHDRAWN`.
The receipt identifies the real child and preserves the claim’s history. A withdrawn attempt does
not report delivery acceptance or authorize another launch.

### Writer execution capacity

After an abnormal turn call `list_agents` without filters after the latest completion. Run
`recover` and inspect `execution_recovery`. Original PM recovery and `prepare-agent` or `claim`
admission automatically reclaim only a verified latest completed turn with `delivery_status=read`,
the original binding and a matching answer. Preserve uncertain and unread reservations.
For an explicit release use [release-execution](../../shared/skills/xy-workflow/references/runtime-records.md#codex-writer-execution)
on its original claim. `active=true` keeps ownership and semantic locks. `execution_active=false`
allows other nonconflicting admissions within observed host limits. Accept existing evidence
normally. Never infer thread closure or task success.

For an unsettled Writer, readmit before revising or continuing. If the PM accepted the released
Writer directly and Full QA then failed, first submit [`rework_from_qa`](../../shared/skills/xy-workflow/references/runtime-records.md#writer-qa-rework)
at `BUILD_VERIFIED`. Recheck prerequisites and return that instance from `DECLARED` to `RUNNING`.

Run `resume-execution` with the current record SHA, latest unconsumed `--execution-sha256` and
fresh host availability and any explicit user limits. On `execution_resumed`, `followup_task` permits ordinary
continuation on the returned ID. For `refresh_bound_task`, run `task-refresh` first, then use
`followup_task` to deliver the new command unchanged to that ID. Verify acceptance and record
`task-ack` for the revision. Keep the reservation until the host starts the turn. On refusal wait.
On lost output verify the original turn and reservation before sending anything.

### Resolve an undelivered bound child

Check `pool resume-view --request-id REQUEST` for the actual delivery state after a failed
continuation. For a recoverable pre-acceptance failure with `delivery_status=issued`, retain the
original binding. Resolve the specific runtime or access issue and retry the exact same command on
the same instance. If the first command was lost, the original PM can retrieve it through
`pool task-refresh --request-id REQUEST --task-id TASK --agent-id ID`. If publication itself was
interrupted before the grant committed, recheck the original creation with its original native call.
An unknown state keeps the reservation. A committed `read` persists even when the child loses stdout.
Keep that delivery and verify the actual result and evidence before proceeding. Never reset it.

On `qa_checkpoint_unavailable`, recheck the frozen scope, Writer evidence and approvals. On
`delivery_projection_changed`, identify the changed inputs since issuance and follow the authorized
revision procedure. On `original_pack_unavailable`, restore only the trusted original verified
against its issuance digest. Never reconstruct it from the current graph. Unverified identity
or authority still requires checking the original binding before any retry.

For an abandoned first delivery still marked `issued`, review the original bound child's completed
continuation, the actual commands and their effects. Preserve its original rollout, the parent's
original call and subsequent native inventory. After confirming no work remains active, the original PM
can preview withdrawal through the same packaged pool helper:

```text
settle-undelivered --root ROOT --pm-id codex:PM --record RECORD --request-id REQUEST --task-id TASK
  --expect-sha256 CURRENT --claim-sha256 ORIGINAL --agent-id ID
  --native-parent-log PARENT --native-call-id SPAWN --codex-rollout CHILD
  --impact-review REVIEW --impact-sha256 SHA
```

Use the current record SHA and the original claim's `previous_sha256`. The review JSON contains
`schema_version: 1`, `pm_id`, the exact `target` (`record`, `request_id`, `task_id`), `claim_sha256`,
`child_sha256` covering the entire child rollout, and the PM's `impact` finding (1–2500 characters).
The `review_ready` preview retains occupancy. Check the returned facts, then repeat the exact
arguments with `--confirm-sha256` set to the reviewed `confirm_sha256`. Only a verified withdrawal
(`status=withdrawn`, `outcome=bound_undelivered`, `active=false`) releases occupancy. Any intervening
read, replacement grant, changed evidence or unresolved activity prevents this withdrawal.
It conveys no task success or automatic redispatch authority.

Run `pool recover` with the original `codex:<native-session>` to refresh registrations in its durable PM slot. Use `pool claim-receipt` with the original `record`, request ID and task ID to read its retained claim. If the current slot is missing the receipt, retain the reservation and report the missing claim evidence. Verify the actual spawn response before binding. Query `storage_path` is for byte verification. Updates and handoffs use `record` from the original receipt.

<a id="codex-项目写入分工"></a>

### Codex project write responsibilities

Use [request evidence](../../shared/skills/xy-workflow/references/runtime-records.md#request-evidence)
with the original Codex PM. Resume one current handoff and use `evidence-view` for captured attempts.
Keep execution history and QA receipts in Harness. After final acceptance, project only changed
facts and essential references under PM authority and apply the read-only `memory-screen` policy.

Codex manages authorization, sandboxing and approval for file edits, Shell and other native tools. The original plugin task record governs internal workflow ownership and acceptance. The PM claims a task under the user's commission, confirmed scope and current approvals, then uses `pool host-event creation` with the exact native invocation and outcome before the Worker starts. The Writer checks the worktree and `owned_paths` before implementation and preserves actual commands, exit codes and results under the task's verification requirements. Independent QA observes read-only role constraints.

The PM may prepare project plans and handoff files. Never initiate takeover. Only a verified startup
failure with normal recovery unavailable and explicit user authorization for this task can permit
[limited PM execution](../../shared/skills/xy-workflow/references/dispatch.md#limited-pm-execution).
Require a successful `pm-takeover` receipt before editing and `pm-return` before redispatch.
Preserve applicable approvals, Writer build and self-review, and independent QA. For explicit
`xy-config` maintenance, use the fixed packaged launcher and corresponding preview confirmation.

<a id="codex-原生结果收尾"></a>

### Codex native result closeout

For new registrations take the current native main-session identity as `--pm-id codex:<session_id>` and use that session's physical working directory as the project root. Recover tasks registered under another authorized identity from their original pool. On pause or an unavailable pool, preserve occupancy and verify under the shared recovery rules.

For an implementation Writer or Reviewer, use the [shared host result entry](../../shared/skills/xy-workflow/references/runtime-records.md#recover-a-native-host-event) with `--codex-rollout` pointing to the original bound child's dated rollout in the system account's `.codex/sessions` store. The helper checks the actual parent, child ID or native agent path, execution root, and most recent completed turn's final answer. `SubagentStop` can arrive before that turn completes. Retain the existing binding and wait for the completed current turn and exact verification or formal QA reference. Use only the specific child rollout and retain the narrow completion locator.

For an implementation Reviewer, call [shared QA result settlement](../../shared/skills/xy-workflow/references/runtime-records.md#qa-result-settlement) with the corresponding original Review rollout as `--codex-rollout`. The verified final answer must identify the actual formal QA handoff SHA and verdict. Preserve the bound Reviewer and task occupancy while the current turn remains incomplete.

On receiving a bound Worker's native completion result, the PM goes directly to the result acceptance above. Before the main-session turn ends, a trusted [Codex Stop Hook](https://learn.chatgpt.com/docs/hooks#stop) reads registrations for the same project and session. It prompts the PM to check pending Full work and bound `read_only` or `evidence` results separately. Use the SessionStart `resume-view` command and follow [the current checkpoint](../../shared/skills/xy-workflow/references/runtime-records.md#resume-the-current-pm-session). Respect pauses, withdrawal and authorization. Trusted historical originals retain their existing occupancy. An unreadable or untrusted original produces a diagnostic and preserves occupancy.

If blocked, include the matching `blocker_report` or `blocker_report_en` as a complete line in the final answer. Stop checks only the current PM answer for that exact line. An unchanged reported blocker stays quiet across turns and recovery. A nested Stop may observe the report but never continues the turn. The independent QA receipt and user-visible batch confirmation remain separate.

When Stop is unavailable, verify completion through the same native ID and pool. Wait when permitted.
Preserve occupancy without evidence. After settlement recheck actual capacity including open threads
and dispatch eligible work. Keep Writer, QA, cancellation and reclamation separate.

After settlement use [the shared `batch-report` entry](../../shared/skills/xy-workflow/references/runtime-records.md#recover-pm-batch-reports) in the same Codex PM pool. Pass the intended member selection and use the returned facts and next action. Recover the exact `report_id` after compaction, reopening or interruption. The original PM composes and sends the user summary and can record an actual publication attempt. User-visible confirmation requires a trusted native observation for the exact Codex parent thread, request and report version. Stop runs before it can observe delivery. If `verify_native_delivery` reports the observation unavailable, preserve the unresolved report and continue independently eligible work.

Independent dispatch requires `schema_version: 2`, `instance_policy: fresh`, `context_policy: handoff_only`
and `fork_turns: "none"` in collaboration.spawn_agent. Block if independent context is unavailable.
Verify the exposed selector and effective settings. Neither a task name nor file proves native adoption.

Continuous same-task implementation, recent short rework, and same-round Reviewer delta checks may reuse the original ID. After the feedback window, PM acceptance, necessary verification/QA, and safe results/logs, use the currently exposed authorized termination capability. If this session exposes only interrupt_agent, it stops current execution without clearing context or proving closure/thread-capacity release; without close/kill or when execution fails, record agent_retired and prohibit continuation, with native termination unconfirmed. Retirement releases no still-running task locks. Record stop, retirement, closure, and permanent history deletion separately; do not delete history without authority. Use [the shared closeout and cleanup steps](../../shared/skills/xy-workflow/references/closeout.md#回收已验收的原生实例) for the registered request and exact target. Verify an unload using the original same-thread App Server `thread/closed` notification. Verify an execution stop using `turn/completed` with `turn.status: interrupted`. Match the exact registered native thread ID on the original host connection and verify the latest run and scratch use before submitting. For a registered native path such as `/root/worker`, attach `codex_agent_evidence` as a path and SHA-256 reference to the child's original `session_meta` record. Its PM parent, native path and child thread ID must match. Use the single native metadata record without transcript contents. If the association is unavailable or the only evidence is an unsubscribe response, `notLoaded`, or ordinary completion, keep the native outcome unconfirmed. An unload preserves native history. Closeout retains request scratch. Use the shared preview and confirmation procedure for manual cleanup. [Codex App Server lifecycle events](https://learn.chatgpt.com/docs/app-server#unsubscribe-from-a-loaded-thread) Observe running and open-thread counts separately using actual host definitions; under pressure reclaim accepted instances with sufficient handoff first, retain executing instances, undelivered evidence, and necessary reviewers, and reserve capacity for later necessary QA/integration. resume/compact restores only original context, not prepareForReuse; create no Agent pool or second state machine.

Where the current App Server exposes `thread/loaded/list`, compare the relevant thread IDs before and after authorized unload on the same current connection. Its loaded-thread inventory and an actual limit or native availability observation establish capacity for that surface. An individual `thread/closed` proves that thread unloaded. It cannot by itself establish the total slots currently available. Leave additional work pending when the host's capacity observation is unavailable and required for admission.

Before [same-instance follow-up](../../shared/skills/xy-workflow/references/dispatch.md#deliver-current-task-pack),
verify a current running/idle observation and exposed capability with `continuation`. Report gaps.
Never revive cancelled, retired, invalid, unknown or cross-host instances or substitute a new chat.

See `xy-qa-review/references/inputs.md` for structured QA output: when supported, use `codex exec --output-schema <schema-file>` in the same authorized invocation, obtain the final object with `--output-last-message <native-result.json>`, then run `qa_handoff_cli.py extract --host codex --input <native-result.json> --task-pack <current-qa-pack.json>`. `codex review` does not support this schema flag; do not change the original method order, model/effort, or permissions to obtain structured output. Deduplicate native usage by response, disclose sample scope and missing values truthfully, and infer no costs or savings rates.

Use the official Codex marketplace for updates. Resource checks remain `runtime_unverified` until an actual native invocation exercises the role and model.
