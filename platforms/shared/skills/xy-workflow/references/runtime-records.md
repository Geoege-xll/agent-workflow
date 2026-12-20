# Reuse runtime record tools

Use the verified [helper](dispatch.md#workflow-helper-execution), original project, adapter and
task identity. Follow `next_action` first. Consult the relevant section for gaps or maintenance.
Schema 2 Light needs no second ledger or Full graph.

## Project resource maintenance

Use the same verified helper, project and native PM arguments as for `resume-view`.
`inspect [--request-id REQUEST]` reads executions, path and semantic leases, and pending
publications. A released execution can still hold files. A review deadline calls for checking
the native result. It never proves termination. For an interrupted publication use `recover`
with the original PM. Unknown originals retain both possible sets of resources.

Only the current Codex PM can preview and confirm these whole-request operations.

- `takeover --from-pm-id ORIGINAL --request-id REQUEST --reason REASON` transfers
  unstarted work. It does not transfer native grants or pending preparations.
- `abandon [--from-pm-id ORIGINAL] --request-id REQUEST --reason REASON` retires
  eligible work. For a running Writer, only its original PM with a verified terminal
  execution release can proceed. Resolve unbound starts through the startup protocol.

Review the returned originals, tasks, resources and reason with the user. Only after explicit
approval, repeat the command with `--confirm-sha256` and that exact preview digest.
If anything changed, obtain a fresh preview and approval. The maintenance receipt does not
grant execution or independent QA acceptance. Preserve evidence and report unresolved cases.

## Project recovery

Project registrations survive PM sessions on the same host. The original PM remains in the audit history.
For a continuation, use `read inspect-recovery --discover [--request-id REQUEST]` to locate other sessions’
unsettled requests, task IDs, revisions and protection. Use existing verified topics for business context.
A blocked or empty personal view cannot rule out project work. Keep owner digests internal.

**Release in the current project.** Use the SessionStart `write` entry as the current Codex or
Claude Code PM. Keep its identity and session arguments. Select the mode and scope independently.

| Current user instruction | Action after `write` and the session arguments |
| --- | --- |
| 全部释放 | `project-recovery --mode release --all-project` |
| 全部释放并继续 | `project-recovery --mode release-continue --all-project` |
| One request or task | Replace `--all-project` with `--request-id REQUEST [--task-id TASK]`. Narrow by `--owner-sha256 OWNER` if needed. |
| Several requests or tasks | Replace `--all-project` with `--targets /absolute/selection.json`. |

For either release mode, put all named work in **one** JSON array, for example
`[{"request_id":"A"},{"request_id":"B","task_id":"api"}]`.
Each entry requires `request_id`. Only `task_id` and `owner_sha256` are optional. Omit unused
keys. Never mix a whole request with its tasks, duplicate selections or add other scope flags.
Order does not matter. Preview once without `--apply`. Show the single combined plan, including
blocked work. One confirmation covers that snapshot only. Never loop over individual previews.
Different previews under the same native input invalidate each other. On `conflicting previews`,
stop and explain. After a new user request, preview one combined selection. A changed snapshot
or intervening user input requires a fresh preview and confirmation. For these two release modes,
the confirmation alone may have surrounding whitespace or one pair of Markdown bold markers
(`**确认释放**` or `**确认释放并续办**`). No quotes, attachments or additional text.
After partial success recheck only `retry_targets`. Never repeat completed releases.

`--all-project` includes the current PM and other PMs on this host and physical project. Never
expand a named selection. For an exact, fresh native user instruction matching the whole-project
scope and mode, use `--apply` once. If timing is uncertain, preview without `--apply`. For
`status=preview`, show affected work and retained reasons. After the next native user message
matches `user_message`, repeat the same arguments with `--apply`. Never infer consent from quoted,
forwarded or stale text. Recheck any changed selection. Do not replay a consumed instruction.

Check `records`, `retained` and `continued`. Release alone does not dispatch. Review edits and pending
QA in `resume-view` before ordinary `prepare-agent`. Preserve originals and QA history. Never
transfer grants or verdicts to new work.

**Isolated records.** Even with no executions, check `released[].protected`. For `verify_isolation`,
use `read inspect-recovery --owner-sha256 OWNER --request-id REQUEST --task-id TASK` per task.
Take OWNER from that released record and keep the current PM's session arguments.
Report reason, detail and path/lock counts.
`eligible` still holds the lease. Use `write project-recovery --mode recheck` with those selectors
to complete the authorized revocation without new confirmation. Check `automatic`, `retained` and
`inspect`. Keep unverified siblings protected. On `review_original_then_register_new_record`,
review the sealed original and register authorized work separately under the same request.

**Resumed Codex sessions.** Discovery, inspection and a recheck of prior revocation verify
the current PM and project without requiring a new user message. A new release still requires
verifiable native input for the selected scope. Never choose a log by recency or supply a creation
call ID for these recovery actions. For a bound Writer the original PM's creation evidence and
subsequent activity are checked independently of the current PM's identity. Preserve all original
segments. A missing list entry or a business result of BLOCKED alone cannot establish that
writing stopped. If evidence conflicts, retain the affected protection and report the diagnostic.

For a stopped task of the **current PM**, use
`project-recovery --mode release-continue --request-id REQUEST --task-id TASK` without `--apply`.
Only this exact single-task operation with verified terminal evidence can automatically restore
the pending task. Keep the prior claim and receipts as history. A missing instance, timeout
or stale result cannot substitute for that evidence.

**Continue a selected request or clean up older sessions.** For 全部清理, 安全释放并续办 and
强制解绑 keep the following narrower operations.

For a selected request use `write project-recovery --mode continue --request-id REQUEST`. Idle registrations
or verified finished turns can transfer directly. This preserves the scope and approval gates. Review the
existing work and use normal admission with a fresh claim. A new PM cannot act as an active instance.
As the new native PM, use the current physical project and the SessionStart Harness command. Keep its
literal launcher, session data and current identity. The PM operates the tool. Do not ask the user to run shell commands.

- To inspect one claim use `read` with action `inspect-recovery --owner-sha256 OWNER --request-id REQUEST --task-id TASK`.
  OWNER is the original PM slot digest. Keep the launcher’s current identity. This read-only check
  returns counts and a verified eligibility or a retained reason without releasing anything.
  `eligible` is not authorization. On `blocked` preserve the claim. Check the original source, record,
  baseline, grant, permit or native terminal evidence identified by the reason.
  For blocked tasks, optional `evidence` describes only checks reached. A unique Codex child
  does not prove completion. Ordinary cleanup preserves revised or reused bindings.
  Only use explicit detachment for a verified Writer claim. Reused instances stay protected.
- To clear that claim use `write` with action `project-recovery --mode cleanup` and all three selectors.
  Never drop a selector or expand a limited request. This preview releases nothing automatically.
  A legacy launch without a permit requires its exact original preparation, source and unbound
  registration. A lost modern permit stays blocked. A signed Codex delivery without a parent log
  requires the original private binding, a unique matching child, its initial acknowledgment and
  completed followup history. UUID transports also need the parent’s final wait. Never infer consent
  from another PM or a forwarded message. Use the confirmation procedure below.
- For several named claims use the same action with `--targets /absolute/selection.json` instead
  of individual selectors. Supply a nonempty array of unique objects with exactly `owner_sha256`,
  `request_id` and `task_id`. Resolve the original slots internally. Never ask the user for digests.
  Review every selected target including omissions and blocked claims. Never expand to all claims.
- For explicit **强制解绑** use `write project-recovery --mode detach` with those exact selectors
  or the selection file. This can detach a revised Writer after checking the original claim, source,
  current delivery, revision and retained packs. Preserve the full prior record and receipts.
  Revocation returns scheduling capacity immediately. Actual host availability still applies.
  File and semantic locks remain until proven safe. On `stop_unverified` run
  `write project-recovery --mode recheck --owner-sha256 OWNER --request-id REQUEST --task-id TASK`
  without another confirmation. This only completes a previously authorized revocation. A unique archived
  Codex child still needs its original handshake and latest completed followup. If child logs are absent,
  supported local macOS sessions can record the current kernel boot identity after revocation. On
  `await_verified_kernel_restart`, retain locks and recheck after a normal restart. Never initiate a restart.
  Missing system access, the same boot, ambiguous evidence and elapsed time cannot authorize release.
- For a current user's exact single-line instruction such as `释放 api ui` or `强制解绑 api`, use
  the corresponding cleanup or detach selectors with `--apply` directly. Require all IDs to be
  unique active tasks in this project and the timestamp to follow registration and changes.
  Use preview if timing or identity is ambiguous. Do not infer approval from other text.
- For project-wide cleanup use `write` and the following action.

- `project-recovery` checks other PM slots on this host and project. No old PM or task ID is needed.
  It automatically cancels verified unissued Writer launches and returns execution capacity for
  accepted Codex Writers with verified final turns. Returning capacity preserves file and semantic
  locks. Report `automatic`, `retained` and `released`. A parked request has no active PM.
  Distinguish `cleaned` for the selected scope from `partial` with retained claims and `blocked`
  with no release. A preview is pending. If `parked=false`, siblings remain protected. New requests
  may use released resources through ordinary admission. Do not transfer the original request yet.
- For a `preview`, show the affected requests, tasks, original versions, paths, locks, initial deliveries
  and reasons. Check actual work, stop further dispatch and verify no writes continue. Unbound and
  unread instances never received task authority. Read instances require matching terminal evidence
  for file release. Explain the effect and offer the single-line `user_message` once.
  When the next native user input matches the sole preview, repeat the identical action with
  `--apply` immediately. Cleanup also accepts `确认释放` and detach accepts `确认解绑`.
  Keep the snapshot internal. Do not request a second confirmation.
  Match the single confirmation line exactly. One trailing LF or CRLF from pasting is allowed.
  Spaces, attachments, extra lines and quoted or mixed messages invalidate confirmation.
  A changed snapshot, new message or incomplete evidence requires a fresh check. Never synthesize
  consent. Each original commits independently. After interruption recheck the remaining records.
- Cleanup alone never claims work. For **安全释放并续办**, select the requested ID, using `released`
  if needed. Use `project-recovery --mode continue --request-id REQUEST`. A parked request transfers
  directly. A pending exception requires its own scoped preview and native user confirmation. If
  `check_siblings` remains, keep unresolved bindings protected and recheck after their original
  settlement. On `continued`, use `resume-view` and ordinary `prepare-agent` with the returned record
  SHA, current capacity and existing approvals. Inspect prior edits and preserve outstanding QA and
  rework. No previous Agent credential or acceptance is issued to the new PM.

Missing logs, timeout, deleted sessions and a user's statement alone never prove a writer stopped.
Preserve unresolved file protection, reused instances, active reviewers, pending publication and unsupported
records. Never issue commands as the missing PM, clear private storage or treat recovery as QA PASS.

## Resume the current PM session

After a pause, compaction or reopen, start with one `resume-view` using the actual physical project
and original native PM identity. By default it reads only currently registered requests. Use
`--request-id REQUEST` for one exact request, including pending and confirmed reports after archive.
Omission from the default view proves nothing about an archived report's delivery.

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<project-root>" lib/task_pool_cli.py resume-view --root "<project-root>" --pm-id "<host:native-pm-id>"
```

A fresh PM uses its own native identity and the unfiltered query. The normal `scope: current_pm`
rows cover that PM only. On a verified Codex or Claude Code session, inspect `other_pms.requests`
for the same host and physical project. Each row groups an original PM and request by opaque
references. Read verified relative `topics` for approved scope and amendments. Match revisions,
acknowledgements, QA failures, pending rework and document counts against that original.
A topic provides context only. Return to the original PM for execution, evidence and settlement.
Never reuse a fingerprint as an identity, claim another session's work or repeat an amendment.
Missing discovery, missing topics, a partial or truncated result and an empty personal list cannot
establish project-wide completion. Report the gap and retain the original assignment.

On `status: observed` match the request and task IDs. Use `phase`, `missing` and `next_action`
from the current `in_flight` row. Check native state, current approvals and capacity before acting.
With `--display concise`, recover omitted duplicate QA Writer fields from the same record, request
and task in `in_flight`. Request full output if any fact is unclear. Use a known fingerprint
only for the same display and request while the complete prior observation remains available.

For Codex, pass a selected row's `action_args` as separate arguments to the verified
`lib/task_pool_cli.py` helper. The view never releases occupancy. Check the current SHA and
native evidence through the original operation. When `after_each_action=refresh_resume_view`,
use `recheck_args` after **each** action before selecting another. Never replay a batch of old
arguments or remove a stale check. If evidence is missing, retain occupancy and inspect the
bound instance. A waiting dependency still needs its predecessor's actual result.

| Phase | Evidence and action |
| --- | --- |
| `prepared` | No occupancy. Only the original PM may [issue or cancel](dispatch.md#stepwise-claim-and-marker). For `preparation_stale` prepare again. |
| `issued` | Recover the unbound `claim-receipt`. Verify the same native call. Keep unknown outcomes occupied. |
| `bound` | Follow `delivery_status`. On `read_bound_task` use [private delivery](dispatch.md#deliver-current-task-pack). On confirmed `read` with lost output use only the supplied `lost_output_action` on this same binding. |
| `working` | Inspect the same child. If capacity blocks other work, check the [Codex Writer's latest turn](#codex-writer-execution). |
| `terminal_verified` | For `release_execution` keep `--expect-turn-id` in the returned `release-execution` arguments. Recheck the execution and lease status separately. |
| `terminal_undelivered` | For `review_undelivered` the `settle-undelivered` arguments only start a preview. Complete the impact review and supply both `required_flags` (`--impact-review` and `--impact-sha256`). Review the actual preview and confirm separately under the original rules. |
| `pm_execution` | Follow `pm_return` under [limited PM execution](dispatch.md#limited-pm-execution). Never bind a child, revise or accept the task during this temporary assignment. |
| `execution_released` | Follow `verify_original_writer_result` for pending delivery or `resume_execution` for [Codex Writer rework](#codex-writer-execution). |
| `settlement` | Check the indicated result evidence or request QA barrier. |
| `accepted` | Use verified outcomes under `accepted`. Check reporting separately. |

For Full implementation, match `qa_checkpoints` by `request_id` and `kind`. Inspect
`pending_writer_ids` and each `writers` row by original record and task ID. Stop reminders point
here. They grant no authority to resume paused work, dispatch, accept or release.
Codex and Claude Code avoid repeating an emitted QA reminder for the same project, PM,
request and unchanged checkpoint across turns. A changed checkpoint or observed reopening
can prompt again. A silent Stop never proves acceptance or even delivery of a reminder.
Inspect the current view before claiming completion. If original evidence cannot be
verified, report the blocker once and preserve occupancy until the evidence can be checked.
An incomplete QA view or unreadable reminder state produces a diagnostic without requesting
another QA turn. Recheck the original scope after recovery. No diagnostic grants acceptance.

| Checkpoint or Writer phase | Authorized next check |
| --- | --- |
| `writers_pending` | On `provide_exact_batch_scope`, [send a ready group to QA](#ordinary-full-batches) first. Otherwise inspect the listed Writers individually. |
| `binding_pending` / `task_read_pending` | Check the original call or outstanding private delivery to the bound ID. Never launch again on uncertainty. |
| `writer_verification_pending` | Check that Writer's actual terminal result, revision, original verification and logs before [Writer handoff](#writer-to-qa-readiness). Wait if unproven. |
| `qa_scope_required` / `qa_dispatch_pending` | Supply the exact review scope when missing. Check `qa-ready`, admission and capacity before claiming or continuing the assigned Reviewer. |
| `qa_receipt_pending` / `qa_failed` | Verify the original Reviewer's [formal result](#qa-result-settlement) or follow [bounded rework](#writer-qa-rework) with that Reviewer. |
| `qa_passed` | Check the current request receipt. A Foundation PASS, PM check or another request's PASS cannot close this request. |

On recovery and Stop, `acceptance_basis: settled_snapshot` identifies the preserved result of a
retired request. For an earlier ordinary Full request, `successor_snapshot` means each changed
file, including deletion or executable mode, matches a later verified Writer delivery and final
independent PASS under this same project and PM. Publication order comes from the project ledger.
Both explain historical outcomes only. Check current receipts for dependencies, reporting,
release and cleanup. On `qa_receipt_invalid`, inspect the originals and uncovered changes.
Keep pending or failed reviews with their assigned Reviewers.

For a **blocked Codex Full request**, first check whether the next action is authorized and feasible.
If progress must stop, use that request's current `blocker_report` (Chinese) or `blocker_report_en`
(English) verbatim on a separate line of the final answer, without a bullet. Explain the cause and
recovery separately. Only a complete matching line in the main PM's Stop event sets
`blocker_reported` for this checkpoint. Reading the view or receiving a reminder leaves it unchanged.
On recovery, skip repeat reporting of that same obstacle unless requested. Reassess changed evidence,
remaining requests and new user instructions. This flag affects reminders only. It cannot establish
message delivery, accept a result, release occupancy or change any approval.

Follow `host_event` for implementation and [settle-result](#result-task-settlement) for result tasks.
Inspect `blockers` via their original locators. Preserve unresolved occupancy and block an unknown scope.
For `pending_reporting`, use `batch-report --report-id` and verify native visibility. Select unfrozen
membership explicitly. `confirmed_reports` locates saved evidence. An unreadable report leaves verified
task facts intact. Use `report_record` after archive if request identity is missing.

For identical scope pass `observation_sha256` as `--known-fingerprint` only while the complete
prior view remains available. `unchanged` omits the rows. Omit the flag after context loss.
Observation is read-only.

<a id="task-pool-observation"></a>

## Observe the task pool and retain receipts

To recover a request, check progress or select pending work, query by the current physical project, verified host PM identity and actual question. `--query` narrows display only. To determine admission, also supply the current `--host-available-subagents` observation and only the project limits explicitly set by the user. Verify connection, instance liveness, approval, permissions and release with the current host and original records under their respective owners. Observation only queries task state. The original receipt may be retained at the current request's evidence location.

Use short output when the current PM has registered this request and its dedicated scratch already exists. Pass the registered request ID with `--request-id`. `--receipt` must name an absolute, nonexistent file within that request slot. It preserves the complete JSON verbatim.

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<project-root>" lib/task_pool_cli.py view --root "<project-root>" --pm-id "<host:native-pm-id>" --query "<query>" --display concise --request-id "<request-id-registered-by-current-pm>" --receipt "<absolute-request-receipt>"
```

Omit `--known-fingerprint` on the first observation or when the previous complete observation is unavailable. On repeat observation by the same instance, use the prior result's `fingerprint` only if it remains readable and the physical source, version, project, PM, request and query scope still match. `receipt.path`, `receipt.sha256` and `receipt.exit_code` identify the complete output and its actual exit status. Use `receipt.sha256` to check receipt bytes. For `status: unchanged`, report only that nothing changed. On first observation or change, report the current state, actual host and observed capacity, exit status and original location as needed. For claims, binding, changes, settlement or independent QA requiring exact fields, check the full receipt or current original. On `status: diagnostics`, preserve the complete error and original receipt, give the location and necessary context, and retain actual unresolved reservations and unknown states.

For an unregistered request, uncertain ownership or no dedicated evidence location for this request, use the default full `view` to narrow the scope and locate the original. The default query writes no receipt. Observe again in response to an actual wait or new input. Retain real evidence from other commands under the [tool receipt rules](#tool-output-handoff).

Task pool intake, observation and admission use the single durable project inventory. Request scratch can be removed after its required inputs are preserved. Old temporary pool indexes stay outside the current task inventory.

The original PM can run `pool recover --root "<project-root>" --pm-id "<host:native-pm-id>"` to recheck registered originals and save changes to verified occupancy in that durable PM slot. A missing slot returns `absent`. For `blocked`, inspect `errors` and retain unresolved reservations. Use `resume-view` for a read-only check.

### Prototype mount recovery

For an unrelated backend addition, try ordinary registration first. On macOS, a verified
workspace can retain its baseline when only the mount and ignore file's device number
changes together and their other attributes match. If a replaced legacy
`.xy-prototype-entry` lacks target evidence, only the original PM may retry the same
`write register --record "$record" --expect-sha256 "$record_sha"` with `--preview-mount`.
Show the exact request, affected scope and prospective protection to the user. Only after a
new native user reply of **确认恢复原型挂载保护** replace the preview flag with
`--confirm-mount <confirm_sha256>` from that preview. Never ask the user to type a hash.
If evidence or scope changes, stop and preview again. Keep all original claims and evidence.
This protects the verified current mount going forward. It grants no design approval or
write access. Never recreate the link or edit the baseline to make registration pass.

### Codex Writer execution

In `view` and `resume-view`, `active` tracks an outstanding claim. `execution_active`
tracks execution occupancy. Neither establishes native liveness.

Only the original Codex PM can reclaim verified resources on `recover`, `prepare-agent` or `claim`.
After a failed turn run `recover`, inspect `execution_recovery` and refresh `resume-view`.
Keep uncertain, interrupted and newer turns reserved. Check `terminal_blocker` against parent
contacts, child completion and available inventory. A queued PM MESSAGE requires matching parent
interactions before NEW_TASK and cannot wake a Writer. Keep the startup delivery unique.
Each later NEW_TASK, including several in one turn, needs a distinct ordered parent call,
matching interaction and result. A sibling MESSAGE requires an original sibling start and
the matching recipient and turn. It never grants execution or replaces a parent contact.
After revocation, recheck the original binding and latest completion without readmitting the
Writer. Missing or conflicting evidence and later unfinished activity retain protection. For unread delivery follow
`review_undelivered` and the separate impact review.

On `verify_original_writer_result`, check the original receipt and logs through `writer-to-qa`.
The response digest alone cannot grant delivery. On `resume_execution`, use the returned
`resume_args` with fresh capacity as described below. Never wake a released Writer directly.

On a capacity rejection, inspect `capacity_snapshot` from that exact attempt. The host's
available count already excludes running children. Subtract unbound claims and pending resumes
once, then apply any configured limits. Only the original PM pool lists up to eight reservations.
Check `reservations_truncated` and `reservations_omitted` before using those IDs to locate originals.
The explicit manifest CLI reports counts without reservation IDs.
Use the original pre-claim SHA with `prepare-agent --recover` after interruption. Verify the
original native call before binding. `--recover` never grants a launch. If the original
preparation stopped before issuing permission, the original PM can explicitly use
`prepare-agent --resume-unissued` with that same SHA, source, role and fresh host capacity.
Only `invoke_native_once` permits the first call. Its one-time proof is consumed before the
reply. Never retry creation after lost output, missing proof or a legacy claim. For a pending resume,
check the original child's next turn. Never inflate host capacity or drop an unknown reservation.

For an accepted turn, use the original parent contacts and matching child completion. A missing
list entry alone proves nothing. Conflicting inventory blocks release. Unread settlement still
requires unfiltered `list_agents` after the latest turn. For a `RUNNING` Writer with
`delivery_status=read` awaiting handoff, use the original target and current row's `sha256`.
Harness checks the claim, binding, accepted revision and latest parent and child events.
Missing, stale or uncertain evidence keeps the reservation.

```text
release-execution --root ROOT --pm-id codex:PM --record RECORD --request-id REQUEST --task-id TASK
  --expect-sha256 CURRENT
```

On `status=execution_released` the task stays `RUNNING` with `active=true`, `execution_active=false`.
`file_protection=false` confirms return of path and semantic leases. Earlier slot-only receipts
can still hold leases. Check `inspect`. Keep the binding and QA requirements. Check changed files
and dependencies before reusing work. Readmission atomically reserves capacity and write leases.
On a conflict, wait and refresh the current state before retrying. The PM may still
[accept existing evidence](#writer-to-qa-readiness) without waking the Writer.

Readmit only the original `RUNNING` Writer. The order depends on whether the PM accepted delivery.

- **Still awaiting delivery.** Run `resume-execution` before an ordinary revision or followup.
- **Accepted directly, then Full QA failed.** At `BUILD_VERIFIED`, first submit
  [`rework_from_qa`](#writer-qa-rework) against the formal FAIL. Once the revision moves to
  `DECLARED`, recheck approvals, dependencies and resources. Return the same bound Writer to
  `RUNNING` before `resume-execution`. An ordinary revision cannot use this route.

Use the current record SHA after any transition, the latest unconsumed `execution_sha256` from
the release or `resume-view`, fresh host availability and only user-specified limits.

```text
resume-execution --root ROOT --pm-id codex:PM --record RECORD --request-id REQUEST --task-id TASK
  --expect-sha256 CURRENT --execution-sha256 EXECUTION
  --host-available-subagents AVAILABLE [--configured-subagents THREADS] [--configured-writers WRITERS]
```

Require `status=execution_resumed` and the original `agent_ref`. Follow the returned `next_action`.

- `followup_task` allows same-ID continuation under the [current contract](dispatch.md#deliver-current-task-pack).
- `refresh_bound_task` requires `task-refresh` first. Send the new `delivery_command` unchanged
  via `followup_task` to that ID. Verify acceptance of the new revision and [record `task-ack`](#modify-withdraw-or-stop-a-task)
  before repair. Never continue rework on the prior pack.

Keep the Writer paused on refusal. Until the new turn starts, admission counts
`execution_pending=true` in `pending_resumes` and reserves host capacity. On lost output check
the reservation and native activity. Only a new completed turn can be released again.

## Recover a native host event

Use `pool host-event creation|writer|qa` for one exact `--root`, `--pm-id`, `--record`,
`--request-id` and `--task-id`. `resume-view` provides the current task locator and the relevant
`host_event` while it is in flight. Follow the actual native tool and current permissions for
creation, stop, continuation and delivery.

- **Creation.** Pass `--claim-sha256` from the original claim receipt's `previous_sha256`.
  On Codex, pass the complete `native_arguments.message` once in `spawn_agent`. The only first-turn
  response is the exact `startup_acknowledgment`, with zero tools. Keep the claim if an extra
  `MESSAGE` blocks binding. Only the original PM can [review and confirm terminal withdrawal](../../../../codex/references/pm-integration.md#native-launch-names-and-desktop-titles)
  with `--settle-terminal-startup` and the current original evidence. The preview retains occupancy.
  On Claude, use the returned `dispatch_marker` as `description` and request only `READY` with zero tools.
  After `prepare-agent`, reuse its exact native arguments and submit the returned `--agent-id`
  with the target and original claim SHA. For ambiguous logs or stepwise dispatch provide
  `--native-parent-log` and `--native-call-id` for that exact call. The helper derives the child ID and verifies the current claim, role and
  native parent. Apply the [binding exit and first delivery checks](dispatch.md#deliver-current-task-pack).
  An optional `--agent-id` checks the returned ID. Keep the claim when the outcome is
  unknown. A verified pre-launch refusal supports `--definitely-not-created` with all the existing
  limits and current host capacity flags. Other errors leave the claim in place. New packaged
  Codex and Claude claims record the required native host on the original at admission. The
  verified route owns their first binding and release. On Antigravity, follow its existing native
  dispatch entry. `claim-receipt` recovers a still-unbound current claim.
- **Writer.** Use the [Writer handoff arguments](#writer-to-qa-readiness), including the exact
  `--expect-sha256` and current references. Before the terminal arrives, keep the actual bound
  instance. A verified failing check returns its original evidence and the PM's next action.
  Reopen on the current original to recover the recorded failure and its evidence.
  Progress through the existing Writer and QA readiness checks when verification succeeds.
- **QA.** Use the [formal settlement arguments](#qa-result-settlement). The original bound
  Reviewer's current formal PASS or FAIL determines the existing settlement and batch decision.
  An already published result can be recovered from the same settlement using the original
  or current SHA. Supply new native evidence when a genuine conflict needs to be checked.

For queries use `--known-fingerprint` only when this PM retains the same complete observation.
Binding submissions always return the current decision. A query may return `unchanged`.
Run without the fingerprint after context loss. Record SHA values remain required by the
underlying transitions. Keep the original receipt and evidence references when blocked or
waiting. Follow `next_action` for the affected decision and reassess independent admission
using its own current conditions. A conflicting ID, old claim, incompatible terminal or
unreadable proof leaves the original available for explicit review. Native closure, resource
cleanup and proof of user-facing report delivery retain their dedicated entries.

<a id="任务池中的修改撤回和停止"></a>

## Recover PM batch reports

Use `pool batch-report --request-id "$request_id"` with the same physical project and native PM identity as settlement. When the members are clear, prepare in that call using one of the following:

- `--select settled --settlement "$settlement"` uses the candidate list from the existing request-level `settle-qa-result` response. Use it only when that list is the intended membership.
- `--select all-current` uses all currently reportable outcomes when that selection policy is authorized for this batch.
- `--members "$members"` uses an explicit JSON array of `record`, `task_id` and current original `sha256` values.

The pool verifies the registered originals and current QA conditions during preparation. Keep the returned `report.report_id` for this exact version. `ready` with `compose_user_report` provides the selected facts for the original PM to compose and send. If the scope needs a decision, call with no selector to read choices without freezing. Use `--report-id "$report_id"` for read-only recovery after interruption, compaction, reopening or archive. For an unchanged same-scope repeat, pass the previous `observation_sha256` as `--known-fingerprint` only while the complete observation is available. Use `batch-reports` to retrieve complete saved records, candidate SHA values and diagnostics when needed.

After an actual publication attempt, call `pool record-batch-attempt --request-id "$request_id" --report-id "$report_id"` if visibility remains unresolved. A recovered pending or attempted version can have an interrupted publication. On `verify_native_delivery`, use the owning host's trusted observation of the exact visible message for this PM, request, batch and report version. The CLI exposes the pending reason when it lacks this verifier. A trusted observation that establishes no publication allows the current version to continue while that observation remains current. A later recorded attempt invalidates it even when the report was already `attempted`. A superseded or historical version remains readable and may be reconciled against existing visible delivery. Prepare new results only from current members. Independent eligible work continues under its own admission rules.

## Modify, withdraw or stop a task

If a Full request omitted a separately deliverable task or its dependencies change, use a [`replan` update](implementation-and-qa.md#correct-task-splits-and-dependencies) on the same original.

For user changes or withdrawal, [locate the original](dispatch.md#continuous-intake-dispatch) in this PM's project pool. Check the title, goal and authorization. For a released Codex Writer, [distinguish ordinary changes from QA rework](#codex-writer-execution). Match `record`, `task_id` and `sha256` to the [current observation](#task-pool-observation) or original. Update only that version.

```bash
bash "$plugin_root/lib/python_runtime.sh" -B -X utf8 "$plugin_root/plugins/source_pack.py" \
  helper --project "$project_root" lib/task_graph_cli.py update --input "$record" \
  --expect-sha256 "$record_sha" --patch "$patch_file"
```

The table illustrates individual task operations under `{"tasks":{"<actual-task-id>":{…}}}`. For a source, cite a retrievable current user message, host delivery, explicit acceptance by the same instance, or execution result. The PM checks the facts against the source event. The returned `sha256` may be used for a subsequent independent operation. If the file changed after the version the user saw, reread the current object and confirm intent before acting. Do not replay a stale operation.

| User or host event | Operation on the original record |
| --- | --- |
| The user changes the same task's delivery contract | `{"revise":{"set":{"goal":"导出增加日期列","controlled_document_projection":{"project_docs_update":"required","change_type":"updated","affected_features":["docs/plans/export.md"],"project_index_update":"not_required","reason":"导出列发生变化，目录入口不变"}},"source":"user:current-change-message"}}`. Check approval under the original gates and retain paths and role. Use [registered replan](#preflight-a-replan-patch) for additional files in the same Full responsibility. Split independent work and role changes into separate tasks. |
| The original instance receives a revision | On Codex and Claude Code, [refresh and deliver the complete pack](dispatch.md#deliver-current-task-pack). After checking the same instance's explicit native acceptance of this revision, the original PM runs `pool task-ack --request-id REQUEST --task-id TASK --agent-id ID --revision N --ack-source SOURCE`. Codex verifies the original PM and private grant automatically. Only Claude Code takes the current delivery credential on private stdin. Use the original's `task_revision` and actual native receipt. The helper applies `ack_revision` through the existing CAS. Antigravity keeps its original delivery and acknowledgement operation. |
| The same instance submits a result for this revision | Use the task type's existing Writer build verification, result settlement or QA acceptance operation. Include `"revision_result":{"revision":2,"agent_ref":{"host":"codex","agent_id":"actual-bound-id"},"source":"native:result-for-this-revision"}` alongside it in the same task operation. Check original approval, evidence and revision separately. Keep a late result for an older revision as history. |
| The user withdraws pending work or asks a running instance to stop | `{"withdraw":{"reason":"用户撤回导出改动"}}`. A pending original becomes `WITHDRAWN`. A claimed task enters `STOP_REQUESTED` and retains the relevant resources. The main session uses a supported stop mechanism for the actual instance and preserves existing changes, unique logs and receipts. |
| The host explicitly observes that the bound instance stopped | `{"confirm_stop":{"agent_ref":{"host":"codex","agent_id":"actual-bound-id"},"observed_state":"stopped","source":"native:stop-receipt-for-this-instance"}}`. If the outcome is unknown, only a stop request was sent, or the instance was logically retired, retain the reservation and continue checking. Independent work continues under existing admission rules. |

When a user withdraws several tasks, identify the tasks actually affected first. On the same graph, one `tasks` patch may include multiple `withdraw` entries. Across originals, use each one's own SHA. Distinguish completed withdrawals, those awaiting verification and unaffected tasks when reporting.

### Handle Full QA findings that require rework

If the latest independent `FAIL` for the same request explicitly identifies applicable rules omitted from the original QA pack, the current native PM uses the task pool's `supplement-qa-standards --root <physical-project> --pm-id <current-pm> --request-id <request> --record <original-graph> --task-id <original-reviewer> --expect-sha256 <original-graph-sha> --evidence <original-pack-and-handoff-refs.json>`. The reference JSON contains only `task_pack` and `handoff`, each with original `path` and `sha256`. This entry uses CAS on the original graph to append rule sources, controlled reading for the current Reviewer and the basis for failure. Each source must already be declared authoritative in the graph with the same fingerprint. Preserve original approvals, locks, state and Reviewer identity. Use the existing scope freeze, re-review by the same Reviewer and PASS acceptance steps after supplementation.

For an independent supplementary original registered under the same physical project, request and PM slot, the original Reviewer's Full request scope may include exact files from its completed Writer. The PM-verified `BUILD_VERIFIED` original must have this run's original claim, native Writer identity and `Build verification receipt: {"path":"<original-json>","sha256":"<byte-sha256>"}`. The JSON contains `schema_version: 1`, `request_id`, `task_id`, `agent_ref`, `revision` (initial claim is `null`), `claim_basis_sha256`, `files` (project-relative files with current byte hashes) and `checks`. Each check contains the `command` registered on the original task, an integer `exit_code: 0`, and an absolute path and SHA reference in `output`. Save the evidence and each command's actual original output separately in this request slot. A revised task's `revision_result.source` points to the same receipt. Formal scope freeze and acceptance verify originals, files, evidence and engineering clauses at the same fingerprints. If the original Reviewer was not assigned those clauses, supplement them first using the original review evidence. The review pack's `qa_supplemental_writers` supplies read-only evidence.

<a id="writer-qa-rework"></a>

Verify this request's [settled Full FAIL](#qa-result-settlement) and each affected Writer's blocking
finding. Submit `rework_from_qa` on the original Writer with `reviewer_id` (QA task ID), original
`task_pack` and `handoff` references (each with `path` and `sha256`) and one of these targets.

- **Reviewed file.** Use the Writer's project-relative `affected_path` and zero-based
  `finding_index`. A failed hard rule covering that path may supply `rule_id` instead of the index.
- **No reviewed paths.** Match the [finding's unique reference](../../xy-qa-review/references/inputs.md#pathless-findings)
  to one frozen `writer_outcomes` row. Use its blocking `finding_index` (zero-based) and
  `affected_outcome` with exactly that row's `task_id` and `verification` object (`path`, `sha256`),
  even when the finding cites a run. Omit `affected_path` and `rule_id`. Never replay the operation.

For multiple Writers, supply each one's own evidence in the same update. Recheck prerequisites
and reservations after `DECLARED`. Return the original instance to `RUNNING`. For a released
Codex Writer, [readmit before refresh](#codex-writer-execution). Verify the new revision's
acknowledgement and repair. Freeze the current scope for the same Reviewer, who acknowledges any
revision before returning results. Foundation and integrated worktrees retain their stage entries.

For a current packaged Codex or Claude claim, recover uncertain creation through [`host-event creation`](#recover-a-native-host-event). Retain the reservation until the original native call can be verified. If its verified result establishes pre-launch refusal, use that same event entry with `--definitely-not-created` and the current capacity flags. Antigravity uses its existing native release entry.

The current pool requires an exact registration, its conflict footprint and the original claim. Reopen a durable request by its registered locator after scratch cleanup. A retired index field, a retired built-in standards digest or a missing managed host cannot establish authority for a new binding or release. Leave the original untouched and report the specific blocker.

Once every task in the original is terminal, reservations have cleared and evidence has been handed off, the PM may remove the index entry with `pool archive --record "$record" --expect-sha256 "$record_sha"`. Keep the original for handoff and audit.

## Prefer the existing tool

- Use the installed `task_graph_cli.py` commands below instead of creating fresh `prepare-*`,
  `amend-*`, `authorize-*`, `verify-*`, or `save-checkpoint-*` Python programs for the same mechanical
  operations. Do not merely move equivalent programs into large inline Python or shell commands.
- Native build/test/run commands remain the evidence for production delivery. A genuinely missing
  behavioral regression may need a project test; a one-off adapter or complex evidence format may
  justify a temporary helper. Keep it task-scoped, reuse it during that task, and do not turn it
  into a default deliverable or an additional acceptance gate.
- Internal records stay in the current resolved execution workspace, not the business source tree
  or a new controlled-document layer. Allocate this request's unique path with `scratch` below only when
  temporary files are actually needed, reusing it in place across retries, rework and QA. Light without
  that need creates no scratch or empty record.
  Do not invent dated or random `/tmp/<project>-*` folders, clone source trees (`work/`, `replay/`,
  `before/`, `packages-qa*`), or redirect global dependency/build caches (`Maven`, `Gradle`, `npm`,
  `Cargo`, `DerivedData`) into task scratch directories. Reuse the current graph and available
  receipts. Do not create a second task-state source, a receipt per step, or a new checkpoint script
  just to update metadata.
- For temporary resources needing reclamation, use the read-only preview, selective retention and
  snapshot-bound cleanup below. The caller first stops relevant writers and verifies ownership, active
  use and necessary references. First transfer mandatory complete logs to readable durable locations and
  repair references; otherwise retain exactly necessary files. Summaries or paths inside a directory about
  to be deleted cannot replace complete evidence. The tool neither infers semantic references nor authorizes
  cleanup of shared environments, databases, system caches, user material or other tasks' resources.

<a id="tool-output-handoff"></a>

### Receipts for common tools

For calls and handoffs, use the tool's existing original stdout, stderr, exit status, output file or independently readable native tool record. When persistence is necessary, reuse this task's evidence location. If the tool or host preserves the full result and only a few fields are needed now, use its existing short response or expand it on demand. Avoid loading the full result into the current model merely to restate it. Give the current model and next role the verified assertion or change, actual exit status and original location. Include the digest when available. Add the actual host and observed capacity only for dispatch admission. Use an already concise result directly. Native tools and downstream programs requiring exact fields continue to use the original format. Independent QA opens original evidence as needed.

- For `validate`, use the existing concise result and retain the current pack or original graph that was validated and the exit status. Dependent tools still read the fields they need.
- For Writer builds and tests, follow the [verification evidence contract](../../xy-build-verify/SKILL.md#evidence-contract). Hand off the assertion actually verified, exit code and full log location. Retain the actual command and original output.
- After a successful `bind` or settlement, report the native identity or state change actually confirmed and the original location. Subsequent operations still read the current original, accepted complete pack, claim receipt or other exact fields their contracts require.

For failure, permission restrictions, conflict, cancellation or timeout, keep the original error received, host receipt and necessary location information. Assess exit status and business state independently from their actual results. When creation, stop or settlement is unconfirmed, follow the existing verification and reservation rules.

## Initialize a task graph

`init` mechanically assembles PM's explicit decisions into a new schema_version:2 graph. Existing schema 2
graphs still use `update`, retaining existing read/query/validation contracts. Input requires `request_id`,
`capacity`, `standards` and non-empty `tasks`, supplied with `--input <file>` or stdin. The call below
reuses a prepared decisions file in current scratch, without another task-state source. Declare top-level
schema_version:2 and provide each task's workflow_level, normalized module, role, agent_alias,
instance_policy:fresh and context_policy:handoff_only:

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py init \
  --root "${project_root:?set actual project root}" \
  --input "${workflow_decisions:?use PM decisions JSON}" \
  --output "${workflow_graph:?set new graph path}"
```

- `standards` explicitly lists `required_engineering_rule_ids`, `required_design_rule_ids`,
  `leaves: [{path, domain, rule_ids}]` and `protected_paths`. Protected entries include `path`, `rule_id`
  and `allowed_paths`. Omitted `direct_edit` becomes fixed `forbidden_without_exception`; reject other values.
  PM must list all applicable required rules, leaves and protected boundaries, not one sample rule or a guess
  left to the tool.
- Use the selected real project adapter. Source development can explicitly supply paired index/root paths. Read only the selected built-in or project-specific standards leaves. An absent index has a null fingerprint. An existing index uses its real SHA. Built-in rules come from the verified plugin, project rules from the project root.
- Each Writer retains its actual `id`, `task_type`, `role`, `surface_kind`, `goal`, `gates`, `owned_paths`,
  input/output contracts, acceptance evidence and `verification_commands`. List the leaves selected for the current task in `selected_standards`. A path string defaults to targeted reading by the leaf's `rule_ids`. When several Writers share a file, each object may specify its own nonempty `rule_ids` subset. Keep required and protected rules. Select by actual paths, behavior and approved design authority. Inspect the complete configured index and use `lib/documents/context_read.py <relative-leaf.md> --rule-map` for headings and stable IDs without preloading that leaf. Confirm scope, exceptions and cross-file dependencies in the originals. A map alone cannot establish applicability. To include related sections, use `{"path":"…","mode":"targeted","reason":"…","sections_or_queries":["applicable scope"]}` and retain every selected rule ID. When the whole leaf governs the task, explain why with `{"path":"…","mode":"full","reason":"…"}`. Check an existing project standards index in full to discover other applicable leaves and exceptions. PM still provides dependencies, locks and other applicable
  business fields; UI, protected-path exceptions and confirmations remain subject to the original validator.
- Optional top-level `requirements_fingerprint`, `approved_gates`, `active_paths` and `active_semantic_locks`
  accept only PM-established facts. The last three default empty, without inferred approval. The tool
  mechanically adds current SHA, standards-access references, `standards-conformance`, `DECLARED`, request-level
  QA and empty dependency/block/lock defaults. `controlled_document_access.adapter` records the actual adapter path selected for this request.
  Completion states, execution identities and receipts are not accepted as a way to fabricate completed work.

The tool first reuses original graph/standards/READY validation, then atomically publishes to the explicit
new file. Existing output, invalid authorization, missing standards coverage, unsafe paths or changes during
reading fail without publication. Success returns only `initialized`, `path`, `sha256`, `task_count`, not
the full graph. Initialization already validates current bytes; do not immediately repeat `validate`.
Query `ready` when dispatch is needed and `qa-ready` separately when scheduling QA. Success does not mean
a task is READY, requirements approved, verification passed or QA PASS.

## Update the current snapshot

`update` requires an existing `--input`, an explicit old `--expect-sha256`, and a patch from
`--patch <file>` or `--patch -` (stdin). For structured patches, write the JSON to a file in the current
request scratch using a JSON serializer or an editor. Keep that file available to review and pass its
quoted path as `--patch "$patch_file"`. The helper parses the bytes as JSON. Keep the contents out of
shell interpolation, command substitution and `eval`. Use a variable such as `patch_file` for a path,
since `path` in zsh is tied to `PATH`. Reuse the digest returned by the previous successful update;
if it is unknown, use `fingerprints` on just this graph file, not a whole-project scan.
The patch supports:

- Use separate `approve_solutions` or `revoke_solutions` operations to record or revoke verified solution decisions. See the [solution handoff](dispatch.md) for fields and sources. Use a separate [`approve_visuals` operation](ui-design.md#record-visual-approval-for-concrete-pages) for initial page approval or rebinding after actual prototype rework.
- After ordinary Full QA passes, use a single [`record_qa_projection` task operation](closeout.md) to register the document update, preserving the original review pack and receipt.

- `tasks`: an object keyed by existing task ID. Each operation may contain `set`, `append`,
  `documents`, and `checkpoint`, or the exclusive result-task `settle` below. New-project Foundation
  QA also supports the exclusive checkpoint accept operations described below. `set` accepts `state`, `owned_paths`, `semantic_locks`, `input_contracts`,
  `output_contracts`, `acceptance_evidence`, `verification_commands`, and
  `controlled_document_access`, and optional `agent_ref`, `agent_retired`, `handoff_assessment`; `append` supports their existing arrays,
  except non-array fields; agent_ref, agent_retired and handoff_assessment cannot be appended.
- `documents`: within a task operation, map an existing document path to the owned paths that
  should be appended to its `applies_to`. Select actual applicable documents; the tool does not
  silently broaden every document. Existing standards coverage and write-boundary validation apply.
- `checkpoint`: within an existing isolated Writer operation, record its PM-verified full Git object
  ID in `execution_workspace.head_revision`. It may be combined with the actual completion state in
  one update; it cannot create/change a workspace, root or base. Null is allowed only while the
  original worktree validator permits a pending head.
- `integrations`: an object keyed by existing isolated request ID. Update only that record's
  `head_revision` and/or `verification` using the original evidence schema (exact command, exit code,
  resolvable log reference and verified head). Root, target branch and target base stay protected.
  A new head never rewrites old verification heads. Missing, failed or stale integration evidence
  continues to block the original `qa-ready` gate. This operation runs no Git, build, QA or merge.
- `capacity`: the PM's explicit current available capacity. It is not inferred from task count.
- `refresh_documents`: explicitly selected existing controlled-document paths. With `--root` set
  to the actual project root, recompute their bytes and refresh existing task references. This does
  not adopt new standards/visual authority, change rule IDs, grant approval or invalidate unrelated
  build evidence. A standards change still follows the ordinary adoption and affected-evidence rules.

### Preflight a replan patch

Use the current package's `lib/task_graph_cli.py` helper for the physical project. Preflight applies to
a patch whose sole operation is `replan`. For a registered Full graph on Codex or Claude Code,
include `--pm-id "$pm_id"` for the original native PM in both preview and update. This route can
resolve the original SHA during preview. Keep the returned `sha256` as `--expect-sha256` when
applying the reviewed patch. Other updates still need an explicit original SHA.

To extend one bound Writer's responsibility use `change_writers` keyed by its task ID. Retain
every existing `owned_paths` entry, include the new files, synchronize `controlled_document_access`
and reassess `controlled_document_projection`. Check dependencies, gates and conflicting leases.
After publication, [deliver the complete revision](dispatch.md#deliver-current-task-pack) with
`task-refresh` and verify `task-ack` on the same instance. Never transfer a running Writer's files
to another instance through a path edit.

```bash
bash "$plugin_root/lib/python_runtime.sh" -B -X utf8 "$plugin_root/plugins/source_pack.py" \
  helper --project "$project_root" lib/task_graph_cli.py update --root "$project_root" \
  --input "$record" --expect-sha256 "$record_sha" --patch "$patch_file" --dry-run
```

The preflight reads the original and reports grouped `diagnostics`. A validated response includes the
original `sha256` and a normalized `patch`. A blocked diagnostic response exits 2 and is written to
stderr. Ordinary argument and stale SHA errors retain the existing error form. Fix problems in the
same patch file. To submit a validated proposal, save the normalized `patch` object as JSON, then
run the same `update` without `--dry-run` using that patch file and the current original SHA. The
actual update still uses the original compare-and-swap and current authorization and graph checks.

### QA result settlement

For the registered, native-bound Reviewer, use `task_pool_cli.py settle-qa-result` from the current
package with the physical `--root`, original `--pm-id`, `--record`, `--request-id`, `--task-id`,
and the observed `--expect-sha256`. Supply the formal schema 2 receipt as
`--handoff PATH --handoff-sha256 SHA`. For Codex and Claude Code the helper resolves the separate
accepted Review pack from the verified delivery. Antigravity retains the explicit
`--task-pack PATH --task-pack-sha256 SHA`. When preparing the
handoff, ask the bound Reviewer to begin the actual native final response with these two lines:

```text
[Audit result] PASS
QA handoff SHA-256: <original formal handoff byte SHA-256>
```

Use `FAIL` in the first line for a failing receipt. The host supplies its current completion
evidence. For Codex add `--codex-rollout PATH`. Claude uses its current armed native observation
batch. For Antigravity add `--agy-inbox native-inbox:<bound-child>/<parent-step-index>`.

`waiting` preserves the current original and its occupancy until evidence arrives. `blocked`
identifies the authority, scope, approval, or original SHA to recheck. `settled` and `replayed`
return the matched state, stage, evidence references, and a next action. Retry the same original
and compared SHA after a lost response. A published result can be read back using the same
comparison SHA or the current original SHA, without supplying the evidence again. Completion
alone leaves the task unchanged until the original QA operation accepts the exact receipt.

The entry reuses final `accept_request`, intermediate `accept_foundation` and `accept_batch`, Light `record_qa_fail`,
and the Full failed-review scope and rework contract. Full records retain the exact native FAIL
receipt alongside the task graph. A Foundation PASS restores feature eligibility and does not
appear as a final accepted batch candidate. A final PASS discovers current accepted candidates
through `batch-reports`. Use the separate reporting, rework, dispatch and native closeout operations
for any subsequent activity. On `review_writer_rework`, check authorization and match each proposed
[`rework_from_qa`](#writer-qa-rework) to the original Writer and affected path or outcome.

### Read-only release QA verification

Run `lib/delivery/qa_handoff_cli.py verify-release --record <absolute-original-graph> --request-id <exact-release-request>` through the installed source-pack `helper --project <physical-review-root>`. Provide the frozen `{"repositories":[...]}` scope on stdin. The command checks the current final QA receipt and exact repository scope and returns `status`, `handoff_sha256` on success or `status`, `reason` on rejection. Rejection exits with code 2. The caller retains its own release authority and Git provenance checks.

### Cross-platform acceptance

Before dispatch, put each observable outcome in the Writer's `output_contracts`. Include page or API,
important states and any shared journey across clients. Split work by platform when controls differ.
Record the applicable engineering and design rules, actual paths and approved design authority.
A Full checkpoint projects these obligations as `acceptance_targets`, including supplementary Writers.
A Light review uses the original same-request Writer captured by the verification runner.

For existing Light copy eligibility, keep the resolved design baseline and engineering and design
checks. A single platform with zero design delta and no planned probe can use a real resource
loading or runnable smoke check. Record `state`, `observed` and `baseline`, verify keys, placeholders
and display risks, and run the affected build when required. A diff alone is insufficient.
Retain every planned probe. Escalate behavior or design changes to Full.

For other production UI, freeze an authorized project check with a `probe` in `verification_commands`.
Use the exact, distinct success lines from its interaction, visual and accessibility assertions.
For example, a project test that checks the rendered control against its approved baseline can report

```json
{"run":"npm run test:checkout","expected":"exit 0","probe":{"platform":"web","tool":"project-e2e","interaction":"PASS order submitted","visual":"PASS checkout matches approved mobile layout","accessibility":"PASS focus returns to cart"}}
```

Separate tools can contribute different assertions. Give each probe only its own assertion fields.
Supply `visual_run_sha256` and `accessibility_run_sha256` for separate captures, using the interaction
run digest again for any assertion covered by that run. Include every cited run in the same delivery.
The runner matches complete lines in the original combined log. An exit code, DOM dump or printed
claim cannot establish visual conformance. Inspect the real assertions, actual rendering, baseline
and state. Never manufacture output to satisfy a marker. Preserve existing screenshot, device,
account and read-only restrictions. If required access or evidence is missing, report the blocker,
retain the other results and get a revised authorized check before claiming success.

| Platform | Eligible tools | Check in the affected runtime |
| --- | --- | --- |
| web | `project-e2e`, then `playwright`, then `browser-fallback` | Flow, viewports, layout and keyboard focus. A fallback requires `alternative` and `fallback_reason` with the actual tool, capability or permission constraint and equivalent coverage. |
| wechat | `wechat-devtools`, `wechat-device` | Page stack, permissions, native controls, safe areas and recovery. Use a device for device-only behavior. |
| apple | `xcuitest`, `apple-device`, `apple-simulator` | Navigation, text scaling, assistive technology and system controls. |
| android | `espresso`, `compose-ui`, `android-device`, `android-emulator` | Back navigation, permissions, font scale and screen sizes. |
| desktop | `electron`, `tauri`, `desktop-native` | Real shell, window, focus, shortcuts, scaling and native integration. |
| design | `prototype-review` | Compare rendered prototype states with the applicable design rules during implementation review. |
| backend | Project verification without a UI probe | API and business behavior, authorization boundaries, errors and regression. |

For each Writer, platform and exact output contract supply one acceptance row. Use a real
`run-verification` evidence SHA, never the output file SHA. Reuse the same run when it genuinely
covers several outcomes. For UI supply a `baseline` matching the approved authority ID, or the
design rule when no authority is declared. Include distinct `visual` and `accessibility`
observations except for the single-platform Light copy smoke check described above.

```json
{"writer_id":"checkout","platform":"web","requirement":"Submit order","state":"mobile, valid cart","observed":"One confirmation shown","run_sha256":"<original run SHA-256>","baseline":"checkout-v1","visual":"Approved cart layout matched at 390 px","accessibility":"Keyboard focus returned to cart"}
```

The Writer adds `self_review` to the returned `writer_verification` before hashing the final file.
Use `self_review_required` for exact targets. Supply `acceptance` rows and `rule_checks` groups.
Writer self-review and QA `compose` can omit routing fields when the remaining fields identify
exactly one Writer, platform and requirement. Omit `run_sha256` only for a single verified run.
Supply each observation yourself. QA composition expands the rows before returning the formal
receipt. Direct receipt validation requires the full identifiers.
Each group lists `rule_ids`, actual `paths` and an `observation` from inspecting the source.
Cover every delivered path and required rule. Use empty paths only for a pathless operation.
The independent Reviewer supplies their own `review_details.acceptance` and `verification_runs`
with the original run references for compose. Verify each cross-client journey across the affected
targets. The PM cannot fill in either judgment. A FAIL still needs an actionable blocking finding.

### Writer to QA readiness

For a native-bound implementation Writer on a registered Full graph or Light single pack, run the
current package's `task_pool_cli.py writer-to-qa` with the physical `--root`, original `--pm-id`,
`--record`, `--request-id`, `--task-id`, and observed `--expect-sha256`. The command records successful
Writer verification using the original CAS, then reports the current checkpoint, evidence and next
action. It does not start a Reviewer or accept a QA result. For a prototype or read-only result use
its existing handoff. Light uses the original handoff assessment and, when QA is required, its
same-request registered independent Reviewer single pack.

Supply `--verification PATH --verification-sha256 SHA` for the original receipt. On Codex and
Claude Code select the [Writer outcome](#verification-runner) and save the returned
`writer_verification` object with [completed self-review](#cross-platform-acceptance). For multiple commands retain
one identity, scope and delivery and combine returned checks in declared order. The PM verifies
the actual logs, build, execution and expected diagnostics. Publication rechecks identity, inputs
and delivered files. Retain original outputs, including each `run_evidence`.

For implementation, register the actual files in `owned_paths` before edits and report each
delivered path, including removals and both sides of a rename. A `.patch` cannot stand in for
source paths. Check the diff against the starting baseline and delivered worktree. Review a
commissioned patch or document as that artifact only. A structural check alone cannot verify
an implementation. Inspect the actual build and runnable evidence before recording it.

After a revision, verify the cumulative delivery, including historical paths. Keep the original
acceptance and prior seals. If an ordinary Full Writer's first submission reports unproven
cumulative paths after an upgrade, preserve the entire receipt. Never switch to `no_change`
or drop paths. Only the original Codex or Claude Code PM can request historical review.

1. Check each repository's base, current contents and full path list. Include untracked files
   using the exact scoped patch and `diffs` references below. Add `--preview-history` to the same
   `writer-to-qa` command with the current verification, native result and `--scope` / `--scope-sha256`.
   Show the user the Writer, complete delivery, repository bases and unresolved historical paths.
2. Preview one Writer at a time. Conflicting previews under one user input invalidate all choices.
   Wait for a new native user input before restarting a conflicted preview. After a valid preview,
   wait for the next native user message to equal `确认历史差异送审`. Replace
   `--preview-history` with `--apply-history`. The original PM's ledger checks the digest. A changed record,
   evidence or intervening input requires a fresh review. Finish this handoff before the next preview.
3. Retain the approved bases and all files in independent QA, including when a different Writer
   triggers the final freeze. Review the historical differences explicitly. Authorization records
   uncertainty about authorship and never grants QA PASS. Missing current signed file evidence,
   a stale verification or an unverifiable diff remains blocked.
4. After a QA FAIL, keep the original historical authorization across every rework revision.
   Include files added during earlier repairs and keep each repository's frozen base for the original Reviewer.
   A delta-only receipt or non-file outcome cannot replace the authorized delivery.

For inspection, schema 1 binds project, PM, record, request, task, native agent, claim basis,
revision and accepted pack. `files` maps delivered paths to `[byte_sha256, execute_bits]` or null
for removal. Each check binds command, exit and complete output, plus declared inputs and expected
outcome when present. Require exit zero unless the frozen command explicitly expects another code.

For verified non-file outcomes the helper derives `qa_scope_ref.writer_outcomes` from the original
Writer receipts. If these are the only results in an ordinary review, omit the diff operand.
For mixed requests supply the exact code diff as usual. The same Reviewer checks both the diff
and the [separate outcome evidence](../../xy-qa-review/references/inputs.md#current-pack-and-scope).
Keep applicable projection paths, Foundation and integrated candidate checks.

The bound Writer's delivered native response starts with `## Build-verify` and a second line
`Writer verification SHA-256: <receipt SHA>`. Use the current host's authorized native observation.
The marker relates the artifact to a native response after the host adapter verifies the original
child and delivery. A copied result, human-readable success line, launch acknowledgment or stopped
signal alone cannot satisfy this observation.

Supply `--scope PATH --scope-sha256 SHA` with the existing `freeze_qa_scope` operand when a new exact
diff is required. The helper compares the Git target when it represents the exact requested changes.
For a scoped patch from a dirty worktree with a pinned Git baseline, supply `{ "scope_ref": {…},
"diffs": { "<repository path>": { "path": "…", "sha256": "…" } } }` with the original patch bytes
and the same scope, including `projection_paths` when required. The helper checks the patch against
the pinned Git before-image and the current worktree after-image. If the approved before-image
cannot be reproduced from Git, retain the build result and use the original review-scope evidence
method for that baseline. Foundation and isolated integration supply their own scope. The helper
uses the current Writer and Reviewer mappings for [standards preflight](#qa-standards-preflight).
Supply `--standards PATH --standards-sha256 SHA` for an explicit selection when the approved
scope leaves an applicability question. The PM can repeat the command using the current original SHA and omit
the already registered verification on recovery. Preserve an already committed result if a scope or
standards input is missing. If Reviewer standards are updated for the same diff, supply that exact
scope again against the current original SHA. Material changes to the diff, approvals or Writer
evidence follow the original confirmation or refresh procedure before resuming.

`qa.status: ready` references a prospective pack. `next_action` distinguishes claiming with fresh
capacity, awaiting capacity or resources, and binding or continuing the original Reviewer. Supply
current host availability and any user-specified project limits. During actual review,
continue with the established claim, native creation, durable binding and current verified delivery.

### Ordinary Full batches

For Codex and Claude Code ordinary Full without Foundation or isolated integration, inspect all
`qa_checkpoints` in `resume-view`. On `provide_exact_batch_scope`, dispatch eligible disjoint groups
in parallel within capacity before waiting, even while other Writers are pending. Group by independently
verifiable behavior and its dependencies. Never split mechanically by file or start
overlapping reviews. Keep the integration Reviewer unclaimed until the complete scope is ready.

For each `batch_candidates` row, use its `batch_writer_ids` as selectors and check the entire
`writer_ids` closure, including transitive prerequisites. Verify current approvals, original
Writer receipts, actual changed files and inputs. Candidates confer no authority.

For a group with a verified independent scope, repeat
[`writer-to-qa`](#writer-to-qa-readiness) for a verified Writer in that group with the latest
graph SHA. Supply `--scope PATH --scope-sha256 SHA` for an operand like this, using real values:

```json
{"batch_writer_ids":["api"],"scope_ref":{"repositories":[{
  "path":".","base_revision":"BASE","head_revision":"HEAD",
  "diff_fingerprint":"<actual-diff-sha256>","changed_paths":["src/api.py"]
}]}}
```

Include the same top-level `diffs` evidence for dirty baselines when needed. Reserve
`projection_paths` for final review. Check the returned checkpoint, standards and `qa-ready`.
Harness derives a separate batch QA task. Its `qa_batch_parent` references the unique integration
QA task. Check `qa-ready --input GRAPH --task-id BATCH_TASK_ID` for that exact group. Omitting
`--task-id` checks final request readiness. Use the returned `qa.target` verbatim for preparation, binding,
delivery and settlement. Never assume a fixed QA ID or supply your own batch task.
Read `qa.next_action` and `qa.claim_blockers` for that target only. On `claim_reviewer`,
[prepare](dispatch.md#prepare-a-codex-or-claude-agent) its own independent read-only Reviewer.
Follow [managed serial reuse](dispatch.md#managed-serial-reuse) or fresh creation as returned.
Concurrent batches require separate active instances. On `bind_original_reviewer_claim`, recover
the original claim. On `await_claim_conditions`, keep this target pending and check the next group.
On `continue_original_reviewer`, check the existing assignment first. If a new checkpoint
is ready, readmit the same ID with current capacity and refresh the complete delivery.
Serialize changes to the same original. Refresh the graph SHA, remaining candidates and available
capacity after each freeze or claim. When a ready `writer-to-qa` handoff also returns
`qa.parallel_next_action=provide_exact_batch_scope`, inspect all remaining `qa.batch_candidates`.
On recovery or a Stop reminder, check each `qa_checkpoints` entry’s `next_action` and full
`batch_candidates` list in `resume-view`.
Dispatch the next eligible group without waiting for earlier verdicts, including when the last
independent Writer becomes ready. Preserve active scopes and locks. Revisit deferred groups on
capacity or scope changes. Keep unrelated development and bounded rework moving.

For authorized independent additions, [preflight and submit the replan](#preflight-a-replan-patch)
on the original, register the new SHA and dispatch eligible Writers without waiting for QA.
On `qa_batch_in_review`, finish that review unchanged. On a stale CAS, reread the original
and recheck the scope before settlement. A full review frozen before an addition may still
say `kind: request` in the signed pack. Its PASS settles only at `stage: batch`.

Use [native settlement](#qa-result-settlement) for each checkpoint. A batch PASS returns QA
to `DECLARED` and preserves its ID. Match `batch_reviews` by `task_id`, `agent_ref` and Writer closure. Continue `pending` reviews and
resolve `failed` reviews before integration. Reuse current `passed` evidence and send affected
`recheck_required` groups back to their original Reviewer. Return bounded rework to the same batch Reviewer after a FAIL.
On `batch_already_reviewed` or `continue_request_review`, refresh outstanding work. Once all
Writers are verified and all existing batches have current PASS receipts, use the **complete**
current scope without `batch_writer_ids` and dispatch or resume
the unique request Reviewer for integration. Require final `QA_PASSED` with a current `request_receipt`
before closeout. Intermediate results never authorize final reporting through `batch-reports`.

### Full QA acceptance

For ordinary Full, once Writers meet handoff conditions, the PM determines scope from each repository's actual commits, the Writer's starting baseline and the delivered diff. For a file with pre-existing uncommitted changes, distinguish this request's changes and retain readable diff evidence. Ask the original Writer for evidence first if ownership is unclear. Hashing the whole workspace or a file list cannot establish ownership. Freeze the actual repository, base/head, SHA-256 of the diff bytes and complete project-relative paths. Use `update --input GRAPH --expect-sha256 GRAPH_SHA --patch -`
with only the `freeze_qa_scope` operation and reuse the returned graph SHA for subsequent writes:

```json
{"tasks":{"qa":{"freeze_qa_scope":{"repositories":[{
  "path":".","base_revision":"BASE","head_revision":"HEAD",
  "diff_fingerprint":"<actual-diff-sha256>","changed_paths":["src/current-file.py"]
}]}}}}
```

For a Full topic to be updated after QA, ensure the original has a substantive `## 需求与验收` and retain its approved original for this iteration. If the PM's single-tree document is untracked or its working-copy bytes differ from the reviewed Git commit, pass both `"scope_ref"` and `"projection_paths"` in the same `freeze_qa_scope` object before exporting the Reviewer pack. Use the scope object above for the former and the actual project-relative paths to update for the latter. After QA passes, `record_qa_projection` uses `reviewed` to reference that original and its SHA-256.

Start or resume the original Reviewer. Codex and Claude Code use the current
[verified delivery](dispatch.md#deliver-current-task-pack) after binding. Final Full review projects
`qa_checkpoint.kind: request`, the actual reviewed Writer IDs, the frozen `task.qa_scope_ref`,
and `qa_checkpoint_fingerprint`. The Reviewer returns the complete frozen scope in
`review_method.scope_ref`. The fingerprint incorporates the Writer contracts, build evidence, exact
changed-file contents and applicable authority. Changes to these inputs require a fresh freeze.
For isolation, actual Git integration scope supplies this binding directly. Foundation keeps its
checkpoint contract.

<a id="qa-standards-preflight"></a>

Before claiming for a new Reviewer, use the prospective `task` export for the frozen request. Run
the packaged helper `lib/delivery/qa_handoff_cli.py preflight-standards --task-pack <prospective-pack>
--record <original> --pm-id <original-native-pm>` at the physical project root. It matches actual
reviewed files with the current controlled-document mappings and frozen required rules. Each candidate
identifies its rule, source anchor, digest, affected paths and reason for selection. A suffix or index
listing alone gives a location to inspect. Exit 1 reports an unresolved scope, source, mapping or
approval. Resolve it and repeat against the current original. Exit 2 indicates untrustworthy input.

For independently identified applicable sources, supply `--input <applicable-leaves.json>` using
the existing `path`, `content_fingerprint` and `rule_ids` fields. Known omissions and changed
bytes still block dispatch. When providing the selection manually, check the actual Web, design,
engineering and project authorities before claiming. Send the complete current bound pack after
native creation and durable binding using the current host's verified delivery.

### Project standards reading

After `task-read`, before implementing or reviewing, use the same bound instance and the
[verification runner](#verification-runner) transport. Each managed Writer and independent
Reviewer calls the existing helper `lib/delivery/qa_handoff_cli.py` with these arguments.

```text
read-standards --pm-id HOST:PM --agent-id NATIVE_ID --request-id REQUEST --task-id TASK
  [--limit 6000] [--offset NEXT_OFFSET --reading-version VERSION]
```

Read the returned `text` in order. For each non-final page pass its own `next_offset` and
`version` together. Restore truncated pages and never combine versions. The final page
supplies the instance-specific `sha256` and `unselected` paths. Only when this same instance
retains every page may it pass `--known-reading SHA` on a fresh check. `unchanged` saves a
second copy. After context loss restore the missing originals. A different task or Reviewer
must obtain its own reading. For `no_project_index`, omit `project_read` or use null.

The text includes the full configured index, explicit full reads, selected project clauses,
their enclosing introductions and matching local rule references. Keep the returned source
lines. Check applicability against actual changed paths, callers, exceptions and approved UI
authority. Inspect referenced sources and dependencies outside the excerpt as needed. Keep
built-in rules and required prototype reads separate. Light QA uses its registered review
plan. Include applicable Writer selectors and full reads when preparing that plan.
Do not infer a standard from a file name or use the digest as a substitute for reading.

Record the following object at `self_review.project_read` for a Writer and
`review_details.project_read` for a Reviewer. Group only unrelated paths with the same
concrete reason. Cover each unselected path exactly once. Use an empty array when none remain.

```json
{"sha256":"<own final reading SHA>","excluded":[{"paths":["docs/standards/DATABASE.md"],"reason":"Only keyboard focus changes. No data model or query changes."}]}
```

If a relevant source or rule is missing, return it to the PM for correction. A Reviewer
reports the gap via the existing FAIL and supplement path. Never dismiss an applicable
source to complete the exclusion list. Check every selected project rule at its original
severity before PASS. Use the current reading after revision or reassignment.

### Request evidence

For registered Codex and Claude Code work, use the verified package helper from the actual project.
Read the original PM's current request handoff on pause, recovery and rework. Refresh it after
changes. Keep pending work, blockers and next action in this request. Do not create another
summary, project file or memory for each handoff, batch or attempt.

```text
lib/task_pool_cli.py resume-view --root PROJECT --pm-id HOST:PM --request-id REQUEST --display concise
lib/task_pool_cli.py evidence-view --root PROJECT --pm-id HOST:PM --request-id REQUEST [--task-id TASK] [--evidence-sha256 RUN_SHA]
```

`evidence-view` is read-only. It lists sealed attempts including failures. Match task and revision.
Select the exact `evidence.sha256` returned by the runner to inspect the run, combined output and
selected artifacts. The `retained` map resolves their logical paths to verified private originals
even after scratch cleanup. Use the original references for replay. A missing selection, damaged
file or mismatched identity cannot prove success. Stop the affected handoff, preserve the originals
and report the gap. Never infer acceptance from listing order, a digest or a successful command.
Reuse still requires `check-verification`, source and dependency review and the existing QA gates.

The registered document baseline covers the project `docs/` tree, including ignored and untracked
files. Keep task originals and exports outside it. Use the selected adapter for topic and standards
locations. Preserve existing material. Keep only approved requirements, standards, authorized
prototype files and durable facts with necessary references. An external project manual needs
explicit write scope. A directory grant or a Markdown suffix alone grants no authority to write
execution records. Registration and delivery checks complement the independent review of actual
changes. They cannot judge every sentence or prevent external edits. For older active requests
without a baseline use the original bound version and evidence. Never treat today's files as the
original registration snapshot or rewrite old records to pass a check.

### Verification runner

Use the current verified reader on the original host. Preserve the original task pack, approval,
source proof, native identity and verification receipts through upgrades. A new run uses the
active reader root. When checking a sealed run, the Harness compares the environment with
the root recorded for that run and never executes a historical path. Changes to business
variables, reviewed files, rules or approvals still require investigation.

From the physical project root, the bound Writer or Reviewer uses the existing packaged
`lib/delivery/qa_handoff_cli.py` helper. After verified `task-read`, stay on the same native instance.
Codex verifies the actual child thread and the accepted private grant without stdin. Claude Code
requires the current credential on private stdin. Select one frozen command:

```text
run-verification --pm-id HOST:PM --agent-id NATIVE_ID --request-id REQUEST --task-id TASK
  --check-command 'EXACT FROZEN COMMAND' [--timeout SECONDS] [--artifact FILE ...]
```

For a bound implementation Writer on Codex or Claude Code append one of these argument sets.
Keep the same selection across all declared checks. A run without delivery arguments collects
evidence only. Omit delivery arguments for review and Antigravity.

| Writer arguments | Evidence required |
| --- | --- |
| `--changed-path api/src/main.py --changed-path web/src/main.ts` | File delivery (default `--outcome code`). List every delivered path once, including deletions and both rename paths. An empty list cannot deliver code. |
| `--outcome no_change --reason 'The parser already rejects duplicate keys'` | Give the actual reason and demonstrate the requested behavior. |
| `--outcome operation` | For an authorized configuration or data operation, verify actual state before and after. The final successful check's entire combined output must be one sanitized JSON object with nonempty string fields `before`, `after` and `result`. The states must differ. |

Use paths relative to the registered physical execution workspace, including each repository prefix.
The runner resolves Git directories within that workspace, including nested repositories, and
checks non-Git files directly. No Git repository is needed at a shared parent. Keep commands
rooted in the assigned workspace. Symlinks, Git metadata and escaping paths are invalid.
On replay, check for additions, edits and removals throughout the selected scope.

Both non-file outcomes require an unchanged baseline from issuance, no `--changed-path`, the
original run evidence for every check and a substantive check with exit 0. Use exact owned files
for non-Git or dirty directories. Keep the full returned `outcome.reviewed_paths` separate from
the empty `files` map. If the baseline is missing or changed, return to the PM and account for
actual file changes. Never manufacture a baseline or replay a side effect to recreate a log.
Standalone audits stay on [result settlement](#result-task-settlement).

Use the same identity and host-specific input for `check-verification` or `compose`. Supply review decisions
to `compose` via `--input FILE`. The helper resolves the accepted pack and digest. For Antigravity
retain `--record ORIGINAL --task-pack PACK --task-pack-sha256 SHA` in place of the request/task pair.

For a bound Writer or Reviewer on Codex or Claude Code, repeat `--artifact FILE` for each required
verification output. Freeze a command that writes each file directly in
`"$AWF_VERIFICATION_ARTIFACT_DIR"`, the runner's fresh directory for that attempt. Select up to
32 distinct simple filenames, each starting with an ASCII letter or digit and containing only
ASCII letters, digits, periods, underscores or hyphens (128 characters maximum). No paths, links,
credentials or screenshots. Without a selection, omit this variable. A missing or unsafe selected
file blocks delivery even at exit 0 (`artifact_unavailable`). Keep the original log for diagnosis.

The helper verifies the original claim, binding, approval and current command before starting the
process at its registered execution workspace. Harness preserves the run, combined stdout/stderr
and selected outputs in the private task pool. Scratch is temporary. Check the durable originals
via [request evidence](#request-evidence) before cleanup. The response provides the actual exit and evidence
references even for a collected failure, timeout or interruption. A timeout or interruption has
no successful exit result. The wrapper exits zero for a collected result and reports an invalid
authority or failed capture separately. Keep every original reachable for review and replay.

When blocked, inspect stderr and the [delivery diagnostics](dispatch.md#deliver-current-task-pack).
For selection errors check the frozen command and delivery arguments. For scope errors check
workspace, authority and inputs. Even with `writer_verification`, inspect `status`, `exit_code`
and the log. Recheck scope on `stale`. Only a current `passed` result can support acceptance.

Freeze critical verification commands as individual checks. The runner starts non-interactive Bash
with `pipefail`. In a check that has ordered prerequisites, use `&&` or explicit error handling so
a later successful command cannot hide an earlier failure. Send the command as one quoted
`--check-command` argument and read the result's `status`, `exit_code`, and original output. For an
optional lookup, handle only the tool's documented no-match exit explicitly and record the outcome.
For example, `rg` exit 1 means no match while exit 2 is an error. If the match is required, preserve
the nonzero exit. Use the check's own output for failure diagnosis and the runner's original combined
log for review.

For a service smoke check, record the launched process and its resolved executable or command,
then match the actual listener process, address and port to that candidate before sending requests.
If the intended port is owned by an earlier instance, record the mismatch and use an isolated port
or the existing authorized lifecycle procedure. Check health and the expected anonymous and authorized
outcomes only after the identity matches. Use the project's existing smoke entry as the frozen check
and keep credentials out of the command, evidence and output.

Use `check-verification` with the same identity and current pack flags, and `--input RUN_JSON
--evidence-sha256 RUN_SHA` in place of `--check-command`. Reuse checks the command, target, relevant
file bytes, declared inputs, standards and execution environment. A matching declaration covers
only the named inputs. When inputs are incomplete, the Reviewer checks remaining dependencies and
actual diagnostics before citing the output. A Reviewer can reuse a Writer run in the current
checkpoint after the same log was accepted in that Writer's native verified delivery.

#### Review Writer evidence

The bound independent Reviewer can check the current checkpoint through the same physical
`lib/delivery/qa_handoff_cli.py` helper and native transport. Use the Reviewer's identity.
On Codex and Claude Code use `qa_guidance.check_writer` from the verified delivery. The PM should
request additional execution only for concrete gaps or mandatory checks registered on this QA task.
Missing QA commands do not prevent read-only verification of Writer evidence.

```text
check-verification --writer-evidence --summary --pm-id HOST:PM --agent-id REVIEWER_ID
  --request-id REQUEST --task-id REVIEW_TASK
```

Omit `--summary` for full check details. Both views verify the same original evidence. Do not
combine this mode with `--input`, `--evidence-sha256` or `--check-command`. Use the Writer ID,
revision, check position and original references to locate the command and complete log.

| Check result | Reviewer action |
| --- | --- |
| `matched` | The declared inputs match. Verify actual coverage, environment and implicit dependencies before reuse. |
| `review_required` | Inputs were undeclared. Trace actual dependencies from the command and assess the original output. |
| `recheck_required` | Follow that check's reason and next action. Inspect the gap or failed log, retain unaffected evidence and return necessary Writer verification to the PM for dispatch. |

A recheck exits 1. Exit 0 can still require review. On an invalid identity or unreadable scope,
recover the binding or evidence before proceeding. This read-only check runs no tests and grants
no acceptance. Inspect the original logs, record findings and issue the independent verdict.

For [bound Reviewer decisions](../../xy-qa-review/references/inputs.md#bound-reviewer-decisions)
use `qa_guidance.compose` and include the accepted `verification_runs`
references as a top-level array in the existing decisions. Still supply the explicit applicability,
review method, skill evidence, findings and verdict. The helper adds the original execution evidence
to the schema 2 receipt and validates it. The PM handles the separate native result and CAS
settlement.

For required Light review, the Codex and Claude delivery resolves both the complete QA pack with
Writer authority for checks and the separate formal QA pack for composition and settlement.
For explicit export on Antigravity, run checks with the complete bound QA export from
`task --source <registered-writer-original>`. For formal composition and settlement, use the
bound QA original's standalone `task` export with its own byte SHA. The receipt references the
unchanged run captured with the complete export. Both exports must identify the same assigned
Reviewer and scope, and the complete export must carry the current registered Writer approvals.

After validating the handoff and observing actual native completion, use
[QA result settlement](#qa-result-settlement). For diagnosis, the underlying exclusive PASS
operation has this shape:

```json
{"tasks":{"qa":{"accept_request":{
  "task_pack":{"path":"/absolute/current-qa-pack.json","sha256":"<original-byte-sha256>"},
  "handoff":{"path":"/absolute/current-handoff.json","sha256":"<original-byte-sha256>"}
}}}}
```

Keep both original files readable as independent evidence. The update validates the current graph and
original bytes and writes the protected `request_receipt` together with `QA_PASSED`. Ordinary
`set state: QA_PASSED` is forbidden for Full. Writer rework or affected contract/evidence changes
reopen obsolete acceptance and preserve the original Reviewer identity and retirement state. Resume
that Reviewer with a newly exported pack after the affected Writers are verified. A historical
ordinary `QA_PASSED` without a receipt neither satisfies dependencies nor authorizes delivery.
Light continues through its single-pack acceptance.

### Recover a completed historical Codex FAIL

When the original ordinary Full Reviewer is still recorded as active and the checkout has moved
past its frozen scope, the registered Codex PM can use the existing `update --root PROJECT --input
GRAPH --patch PATCH --expect-sha256 GRAPH_SHA` command. Review the current original graph and use
its byte SHA. In the patch name only the original Reviewer and include the exact request and PM IDs.

```json
{"tasks":{"qa":{"recover_historical_fail":{
  "pm_id":"codex:<native-pm-id>","request_id":"<registered-request-id>",
  "task_pack":{"path":"/absolute/original-bound-pack.json","sha256":"<byte-sha256>"},
  "handoff":{"path":"/absolute/original-fail.json","sha256":"<byte-sha256>"},
  "completion":{"path":"/absolute/original-native-thread-response.json","sha256":"<byte-sha256>"},
  "codex_agent_evidence":{"path":"/absolute/original-child-session-meta.json","sha256":"<byte-sha256>"},
  "standards_sources":{
    "platforms/shared/skills/xy-code-standards/references/rules.md":{
      "path":"/absolute/preserved-old-engineering-rules.md","sha256":"<original-frozen-leaf-byte-sha256>"
    }
  }
}}}}
```

Use the original read-only Codex `read_thread` first page or App Server `thread/read` result
with turns. Verify native provenance, the original PM and Reviewer, and that the completed turn is
the latest run for this reviewed pack. The tool checks that the thread is idle or unloaded and that
the latest turn's final answer contains the complete structured handoff or the original `compose`
decisions that reproduce that handoff with the old pack. For a native path such as `/root/reviewer`,
include the original child `session_meta` to tie the PM parent, native path, and child thread ID
together. For a directly bound thread ID, omit `codex_agent_evidence`. Retain the evidence in
the request's approved evidence location. The references must identify separate original files.

If a built-in standards leaf has changed, provide its preserved original Markdown bytes in
`standards_sources`, keyed by its canonical source-pack path. The referenced byte SHA must match
the corresponding leaf in the registered original graph. Recovery checks the original pack and
the FAIL's rule IDs, severity and source fingerprints against those bytes. Omit `standards_sources`
when the current built-in sources still match the original contract.

If the original pack includes supplemental Writers, keep their registered originals, build receipts,
command outputs and reviewed file bytes available. Recovery uses the verified historical rules for
the exact supplemental originals named by that pack. It rechecks their project and PM registration,
original byte SHA, Writer claim and revision, build evidence and file hashes.

Recovery checks the PM's registered original, frozen scope, round, bound identity, complete pack
contract, and historical FAIL again under the existing publication lock. It records `FAILED` and
references to the original evidence. This resolves the graph's recorded execution occupancy.
Current QA acceptance, rework and standards supplementation still require their own current
evidence. Ordinary pool view, admission and archive still require a current catalog for registered
graphs. A graph recovered with an older catalog can therefore still block admission or archive in
that pool. Native capacity and closure use the existing host observation and closeout contracts.
If the original package, final result, claim, scope, exact standards bytes, or independently
attributable completion is missing, preserve the available history and leave the graph pending
reconciliation.

### Foundation checkpoint acceptance

Only a Full QA node with immutable `foundation_task_id` uses these operations. Initialize that reference
with the original graph; feature writers depend on Foundation, while QA dependencies stay in its closure.
`qa-ready` and `task` derive the current Foundation/request checkpoint; never hand-edit checkpoint scope.
After a current PASS and successful native execution have actually been checked, use exactly one task
and one operation in the existing update patch:

```json
{"tasks":{"qa":{"accept_foundation":{
  "task_pack":{"path":"/absolute/current-qa-pack.json","sha256":"<original-byte-sha256>"},
  "handoff":{"path":"/absolute/current-handoff.json","sha256":"<original-byte-sha256>"}
}}}}
```

`accept_foundation` reuses the handoff validator, checks the current graph-derived checkpoint, exact
original Reviewer identity, closure fingerprint and integration evidence, and atomically saves protected
`foundation_receipt` while returning QA to `DECLARED`. It preserves `agent_ref` and never retires the
Reviewer or grants final `QA_PASSED`. Actual native completion and host occupancy remain PM observations.
Foundation contract/build/content/authority changes invalidate this receipt; normal feature edits and
integration HEAD advancement alone do not. Ordinary `set` cannot create a receipt.

After every request writer is `BUILD_VERIFIED` and current integration evidence is available, resume the
same QA node/Reviewer and export the complete `request` checkpoint. Use the same reference shape under
exclusive `accept_request` to validate the final current-byte PASS and record `QA_PASSED` with protected
`request_receipt`. Old Foundation packs and mixed phases are rejected.
The existing three-round recovery limit is shared; no additional business gate is created.

For example, after the PM has established a task's actual ready/dispatch decision:

Save `{"tasks":{"api":{"set":{"state":"RUNNING"}}}}` in the request scratch patch file.

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py update \
  --input "${workflow_graph:?set actual graph path}" \
  --expect-sha256 "${workflow_graph_sha:?reuse observed graph digest}" --patch "$patch_file"
```

Replace the example ID with the existing task ID; do not infer one from its business label.
The command preserves other fields and external locks, derives only known running task locks
(including explicit QA nodes in their existing `QA` or `RUNNING` state),
validates with the existing graph/standards/worktree rules, and atomically writes only changed bytes.
An old digest, invalid patch, detected concurrent edit or busy cooperative writer lock fails instead
of overwriting the newer record. Publication uses a same-directory temporary file and atomic replace;
it never moves the current graph away or creates permanent lock files. The PM remains the single
writer for this record. Pause its automatic updates before manually editing the same file; advisory
locks cannot protect against an external editor ignoring them in the final check/replace window or
writing an already open old inode. If directory advisory locking is unavailable, writes fail closed.
Do not silently retry a rejected patch against new inputs; inspect only the conflict first.

Only record states established by actual work and the existing handoff. A file match or successful
update is not compilation, runnable-result evidence, independent review, `BUILD_VERIFIED` or QA PASS.
Entering RUNNING, entering an explicit QA node's QA state, or changing running paths/locks respects dependencies,
approved gates and locks; QA still uses the existing request QA barrier. Changing a completed task's
owned scope, input/output contracts, solution decisions, verification commands, locks or controlled-document contract
requires an explicit pending state and the existing affected-work/verification branch, not silent
reuse of its old completion. Appending actual evidence references or refreshing an unchanged-scope
plan checkpoint does not by itself invalidate completed builds or grant review approval.
Pure changes to a document reference's `reason` also preserve completion when its other fields and
implementation contracts stay unchanged. New functional requirements belong in input/output contracts,
not hidden in a reason. Changes to paths, read mode, query selection, rules or reference authority
still use the existing affected-work branch. Recording worktree heads/checks does not establish
input equivalence: PM/QA must inspect actual revisions, evidence and scope under the original policy.

`update` already validates the resulting snapshot. Reuse that result instead of calling `validate`
again on unchanged bytes. Recompute `ready` when state, gates, capacity or locks change; query
`qa-ready` separately at the existing request QA point. Neither query substitutes for the other:
QA readiness does not imply an empty READY queue. Avoid repeated identical queries only while their
relevant inputs are unchanged. Queries remain read-only and never dispatch an Agent.

<a id="result-task-settlement"></a>

## Result-task settlement

For `task_type: read_only|evidence`, including an audit assigned to `xy-qa`, use the
[pool helper](dispatch.md#continuous-intake-dispatch) in the physical project and original PM session.
Use `writer-to-qa` and `settle-qa-result` for the separate implementation and QA operations.

```bash
pool settle-result --request-id "$request_id" --task-id "$task_id"
pool settle-result --request-id "$request_id" --task-id "$task_id" \
  --completion "$event_file" --result "$result_file"
```

The first call is optional and recovers a published result after interruption. Both calls are
read-only. The pool supplies the current original SHA. Never hash `target.record`, which is a
logical locator. Re-preview a conflict using the IDs and current evidence.

1. The pool resolves the exact accepted `task-read` delivery. An unread or stale pack blocks
   submission. Antigravity retains its actual `--export-receipt FILE` or explicit pack and SHA.
2. Give the real terminal event and each result as absolute paths. Repeat `--result FILE` as needed.
   A single native export containing both the completion and work result may serve both arguments.
   For each declared command in order append `--check EXIT LOG` with the observed exit and absolute
   complete log. Omit checks for observation-only work. Optional `--retire` means logical non-reuse.
3. `waiting` lists missing inputs. For `preview`, the original PM independently checks the exact
   child, actual completed work turn, accepted pack SHA, current scope and acknowledgement, findings,
   command outcomes and original evidence. Only after acceptance run
   `pool settle-result --request-id "$request_id" --task-id "$task_id" --accept-preview < "$reviewed_preview"`
   using the exact reviewed preview. Alternatively pass the returned `submit_args` unchanged as
   separate arguments to the same packaged `lib/task_pool_cli.py` helper.
   Do not evaluate a shell string, infer completion from the preview or auto-submit it.
4. The helper rechecks the current original and evidence, assembles the exclusive `settle` update
   and any required revision result, and uses the original CAS. `settled` returns the new SHA and
   `active: false`. After a lost response repeat the IDs-only lookup. `replayed` rechecks the published
   evidence without writing. `blocked` exits 2 with the reason and next action. Resolve the cause and
   recheck current inputs before any new confirmation. Unknown occupancy stays unknown.

The PM verifies completion in the actual host. A supplied evidence file or a matching SHA alone
cannot establish native execution. Use the complete pack actually delivered and acknowledged.
Keep necessary accepted-pack bytes and evidence readable for review. The helper compares the complete
current implementation contract/authority separately from runtime/closeout `state`, `agent_ref`,
`agent_retired`, `handoff_assessment` and `acceptance_evidence`, plus omitted empty Light graph fields.
Only a host with pre-binding full Prompt delivery may omit the not-yet-known native ID. Any included `agent_ref` must match
the current immutable binding, and `settle.agent_ref` plus `completion.agent_ref` always match it exactly.
Legitimate metadata updates do not authorize changed task/request/role, ownership, contracts, validation,
standards or approvals. Changed scope, approvals, standards, resource authority, wrong identity or old result SHA rejects.
Use the explicit complete Task Pack snapshot actually delivered/acknowledged, physically separate from
the mutable original record. Existing `task` export supports the task artifact; retain its delivered bytes
and SHA. A Light record cannot serve simultaneously as the accepted snapshot being preserved and the
record being overwritten. No new report or second ledger is required.

Evidence references reuse explicit existing task-owned native exports/results/logs. Each is an absolute
single-link regular file with exact SHA and the existing safe-reader 4MiB limit; do not scan histories or
replace raw evidence with summaries. A large native export may use an already exported scoped native
result; no new per-task report or mandatory ledger is introduced. PM verifies the actual latest-scope
acknowledgement and meaning of the source; file shape/SHA alone cannot prove native execution.

`verification` follows the current declared commands in order, exactly once. Ordinary string commands
require actual exit 0 and their real logs. A frozen `{run, expected}` command additionally requires matching
`expected` text in its verification item, allowing an explicitly expected negative-control result; PM
verifies that the observed exit/output actually satisfies that contract. An observation-only task may
declare no shell commands and use `verification: []`; its real result/native evidence remains required.
Do not manufacture shell success for a native observation or human audit.

Success publishes RESULT_VERIFIED,
the compact settlement/evidence references in existing acceptance_evidence, and optional retirement in
one original CAS. It releases record execution occupancy and owned locks; actual native close/capacity is
still unknown until observed separately. A stale original SHA, failed check or busy publication lock leaves
the original unchanged; inspect conflicts before retry. Plain `set.state=RESULT_VERIFIED`, mixed settle/set,
multi-task settlement and Writer/QA settlement reject. Existing Writer build and QA handoff gates remain.
Current result records reject legacy Writer success values BUILD_VERIFIED, QA_SCOPE_READY and QA;
only evidence-bound RESULT_VERIFIED completes read_only/evidence work. Historical files remain ordinary
read-only audit material without migration or fabricated settlement evidence. At publication,
the original locked CAS boundary rechecks this round's new receipt sources and rejects every accepted-pack,
completion, result or verification source physically aliasing the target record. Independent copies with the same bytes remain valid; unrelated updates do not rescan old receipts.
Refresh the admission manifest SHA after success, then use `view` only when its relevant inputs changed.
Old runtime bindings are rejected, not migrated; never mutate old cores or hand-edit historical native
failure fixtures to make current settlement pass.

## Export a complete changed Task Pack

For routine Codex or Claude Code delivery use [task-read](dispatch.md#deliver-current-task-pack)
after binding, including after a revision. Explicit export is for other transports, preflight or
authorized inspection. It does not establish a managed child's receipt.

Use `task --input <graph> --task-id <existing-id>` to return the complete current task object.
If the recipient can read the existing request handoff location, use explicit
`--output <task-pack.json> --expect-sha256 missing`. For an existing output, pass its observed digest.
The exact pack stays in the file and the short result supplies `exported`, `sha256` and `graph_sha256`.
Check the target and share its path and `sha256` with the recipient. The graph cannot be the output.
Without `--output`, the current full pack remains the original stdout result. A scope/contract change requires complete affected
handoff under the plan lifecycle; a state-only change does not require rebuilding every Task Pack.
The exported shell contains schema_version:2, current task, applicable standards_contract and necessary
approval/UI authority, without sibling tasks, the full graph or PM/sibling history. Export preserves the recorded state; it never resets work,
changes acceptance or messages a worker.

Light uses a same-shape single pack: `task --input PACK` without --task-id validates/returns the current
shell. Add `--pm-id` with the current PM identity for a standalone `prototype_only` pack. Explicit output
retains `--output` and `--expect-sha256`. `update --input PACK --expect-sha256 SHA --patch PATCH`
retains the `{tasks:{current-id:{set/append/...}}}` patch for this task. To record the user’s approval of its exact current solution after a pause, use the separate `approve_solutions` patch described in [dispatch](dispatch.md). Light retains current task.state but does not require a Full graph, dependencies, planning
or QA fields. continuation still includes current --task-id.

Optional `handoff_assessment` records only an actual handoff judgment:
`{independent_qa: required|not_required, documentation: required|not_required, reason: <non-empty grounds>}`.
Omit it when no assessment record is needed; add no mandatory Light ledger. Full must not use not_required
to skip independent QA. Memory persistence still follows existing on-demand principles; create no empty memory.

Use the [current pack delivery](dispatch.md#deliver-current-task-pack) for supported transport and
same-instance follow-up. An unchanged contract needs no regeneration merely for transport.

## Native capability observations, usage and same-Agent continuation

Use the entries below on demand, without a new Full graph, report or gate for ordinary read-only/Light work.
They reuse current-host capabilities without starting a runner, daemon, MCP or second Agent scheduler.
Installation/diagnosis does not automatically enable native capabilities, boost, teamwork or other optional modes.

Use the same verified plugin and actual project for a read-only capability report:

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" \
  helper --project "<absolute-project>" lib/hosts/capabilities.py --platform antigravity
```

`documented` means only documented capability, `source_observed` only that explicit source bytes were
observed, and `runtime_unverified` that current-session behavior remains unverified. By default no host
process starts; explicit `--probe-version` runs only that host's `--version`, without login, model invocation or
`/skills`. Verify the physical source of the Skill used in the current session. A discovered file
alone does not establish that the host loaded it.

`continuous_intake` keeps separate `runtime_checks` for message delivery, native wait wakeup, original
task continuity, same-ID followup and parent-final/cancellation lifecycle. Each stays `runtime_unverified`
with no evidence reference until actual target-session evidence exists; doctor does not ingest proofs or
change these records. `observed_capabilities` remains unknown, never inferred from versions/configuration.
`not_found` means only that this probe's PATH did not find that executable, not that the user has not installed
the product. Use the current-host integration for official client controls, without writing host settings or databases.

After exporting native usage metadata for the authorized project, invoke its read-only adapter:

```bash
cd "${project_root:?set the actual project root}"
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/delivery/native_usage.py \
  --host codex --input "${native_usage_input:?set explicit exported JSON or JSONL}"
```

`--input` is repeatable and reads in input-observation order. Data stays within the local task scope;
do not scan accounts or other sessions. Codex deduplicates responses by `(thread_id, response_id)`;
do not additionally mix turn counts using another accounting basis. Claude uses native terminal-result
fields/identity. AGY result usage is a cumulative snapshot. Preserve `unknown` when the initial baseline
is unknown, returning `last_cumulative` and first-to-last `observed_delta`. A single snapshot has null delta;
do not sum entries or replace unknown with zero. Missing counts remain null; real zero remains 0. Do not
add cache/reasoning subcounts into native total again or calculate cost/token-savings percentages. State
only sampled session, response and completed-turn scope. Main-session samples do not represent sub-Agents;
zero values from unsampled hosts cannot masquerade as a baseline.

### Task identity, same-task continuation and retirement

A schema 2 task's module／role／agent_alias bind ongoing responsibilities; instance_policy is fixed fresh and
context_policy fixed handoff_only. Follow [managed serial reuse](dispatch.md#managed-serial-reuse) before creating instances, without prewarming
all aliases or copying full parent/sibling history. WORKFLOW's agent-instance-lifecycle owns lifecycle
authority. The task-pool index points back to those same original task records.

Record `agent_ref: {host: codex|claude|antigravity, agent_id: <actual-native-ID>}` only after PM verifies
actual authorized dispatch results. First put the task into actual RUNNING (an explicit qa may also use QA),
prepare the current pack, verify creation or the reserved idle instance, then bind the actual
returned ID in a separate update, never combined with first execution-state entry. The accepted complete
pack can omit `agent_ref`; read_only/evidence settlement keeps its original byte SHA without requiring a
resend solely to add the ID. QA handoff still binds its current complete QA pack and actual identity. After first binding,
only same-value idempotent writes are allowed, without overwrite/clear. Only Harness may link sequential tasks through a verified predecessor claim. Never share an active ID. A valid ID shape proves neither actual
liveness, role, approval nor completion.

Final integration QA uses at most one task across the same physical project's explicit records for that request,
including failed/passed/retired history. Only Harness derives additional [batch tasks](#ordinary-full-batches).
Delta review uses the affected task and its original immutable identity.
Missing/cancelled/retired Reviewer state returns to PM for explicit request recovery/acceptance handling;
it does not authorize a duplicate QA task, automatic replacement or identity rebinding.

`agent_retired` is an optional bool, default false. It may move only from absent/false to true, irreversibly.
Retirement prevents misdispatch; it cannot change an executing task's state or release path/semantic locks,
and does not mean native close succeeded. Record missing/failed native-close capability in the existing
task. For cancellation/unknown state, first verify existing results and recovery boundaries.

After observing actual state through exposed tools, PM runs the installed read-only query from the
business-project root:

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/agent_continuation_cli.py \
  --input "${workflow_record:?set current schema 2 graph or Light pack}" --task-id "${task_id:?set existing ID}" \
  --host codex --observed-state running --intent append --capability non_interrupting_message
```

`--intent` accepts
`observe` (default), `progress`, `append` or `independent`. Repeat `--capability` only for names actually
verified on the current exposed authorized native tools: `non_interrupting_message` and `idle_followup`.
Do not copy the example capability merely because a product's documentation mentions messaging. Unknown
or duplicate capability names reject. `observe` + running recommends `wait`; `progress`/`append` + running
recommends `message` only with `non_interrupting_message`, otherwise `wait`. Idle needs `idle_followup`
for `followup`, otherwise it blocks. A recommendation still requires [readmission for a released Codex Writer](#codex-writer-execution).
Independent work recommends `new_task`, never reuses the old ID.
All identity, retirement, cancelled/unknown and active-task checks run before these decisions. The old
`task_graph_cli.py continuation` still supports its original observation-only wait/followup contract.

<a id="reviewer-context-exhaustion"></a>

Both entries accept `--observed-state context_exhausted`. Use it only when the PM confirms context exhaustion from the termination event of the current native call on the bound instance. The query returns `blocked` and stops automatic replay even if same-ID continuation capability has been verified. An idle panel, elapsed time, usage figures, a user's account or error text in logs cannot establish the cause of termination. For a confirmed interruption, preserve an evidence location on the original task and check it on recovery. For an ambiguous termination notice use `unknown` pending verification. Normal operation and successful compaction follow the existing recovery path.

Both Claude entries may also take `--claude-event <single-native-event.json>` to identify a known empty-summary interruption for the supplied current panel observation. The PM verifies provenance, latest call and identity for the native notice and event. The helper reads only the given event, checks the bound ID, event marker and specific cause, and neither scans transcripts nor persists data. For the complete invocation, resolve `platforms/claude/references/pm-integration.md` with the verified Claude plugin's `source_pack.py resource` and read its “Background execution and recovery” section. If the original Reviewer lacks a verified final receipt for this round, keep QA pending and preserve valid builds, tests and reviewed scope. Interruption does not automatically start a replacement review or change the QA identity. The PM handles uncovered items under the existing request recovery contract.

Before append, apply WORKFLOW's `continuous-pm-intake` and the
[current pack delivery](dispatch.md#deliver-current-task-pack). Complete any necessary approval and
verify receipt of a revised pack before accepting new-scope results. The query's
`revision_required`/`acceptance_requires_ack` are reminders, not approval/receipt evidence. Execute a suggested
message only with the verified non-interrupting native tool to the same ID; interrupt/stop is not steer.
Short rework may continue on the same instance; the original same-round QA Reviewer performs delta review.
No automatic continuation for
independent tasks, cross-host work, cancelled／missing／unknown, unbound, completed or retired tasks. The query
does not probe, dispatch, message, unlock or clear context. A blocking recommendation is a normal query result
(exit 0); invalid input exits 2. Keep current scope and necessary evidence available under the rules below.
resume／compact does not prove history erasure.

Keep instances through the current delivery unit's feedback window. Close natively promptly after closure,
acceptance and necessary evidence protection. When capacity is tight, prefer accepted/sufficiently handed-off
instances; do not LRU-evict executing, evidence-unreceived or necessary-review instances. Reserve subsequent
QA/integration capacity using actual host running/open-thread accounting. Without reliable close tools,
retire only, without claiming destruction or capacity release. Protect temporary worktrees/sole logs before
AGY kill; do not delete still-referenced evidence.

For schema/extract of native structured QA output, see
[`xy-qa-review` input contracts](../../xy-qa-review/references/inputs.md#native-structured-handoff).
Task Packs still export mechanically with `task` above. Do not add model calls to convert natural language into JSON.

<a id="完整读取必需长文"></a>
<a id="read-required-long-documents-completely"></a>

<a id="按当前合同读取长文"></a>

## Read long documents under the current contract

After compaction, recover the current stage, versions already read, still-valid decisions and current gaps from the current Task Pack and handoff. For example, checking an approval brief requires only “Concise user approval brief” in task-graph. For rechecking changed resources, start with “Handoff and valid evidence” and the applicable delivery type in verification-scope. Use `--section` for a known heading and check dependencies and exceptions. On first use, source revision, incomplete handoff, material context loss or a required full read, restore the scope actually required. A heading list or summary cannot stand in for a required full read.

To locate material in long Markdown, first use `--outline` for top-level headings, then repeat `--heading` to specify a parent-to-child path. A path with `--outline` lists direct child headings only. A path alone returns the section's direct text and direct child headings. Add `--subtree` only when child text is needed. Read a known heading path directly. Use the parent to distinguish repeated headings on different branches. Try the architecture template at the workflow source root:

```bash
bash lib/python_runtime.sh -B -X utf8 lib/documents/context_read.py templates/docs/ARCHITECTURE.md --outline
bash lib/python_runtime.sh -B -X utf8 lib/documents/context_read.py templates/docs/ARCHITECTURE.md --heading 项目架构 --outline
bash lib/python_runtime.sh -B -X utf8 lib/documents/context_read.py templates/docs/ARCHITECTURE.md --heading 项目架构 --heading 关键调用与数据流
```

Use heading lists only for navigation. In the actual project, use current files and headings, following adjacent constraints and original links as needed. `--limit` applies to headings and body alike. For the next page, retain the mode and heading path and use the previous response's `next_offset` and first response's `sha256` as `--offset` and `--expect-sha256`. A selection's `eof` marks only its own end. In plugin mode, use the helper from the same physical package as shown below.

Use the existing contracts for literal `--find`, complete `--section`, line ranges with `--lines`, full-text paging and Task Pack reads. The tool reads a single file as needed.

- For known code or log lines, use `--lines` to read an inclusive range of original text, counting from 1. Long lines are paged by character budget. On continuation, retain the same line range, full-file SHA and next offset returned by the previous page. See [QA source evidence by symbol and line range](../../xy-qa-review/references/implementation-acceptance.md#inspect-source-by-symbol-and-line-range).

- Each instance independently reads the complete current Task Pack, selected Skill entry and any instructions, standards or references explicitly required in full. Follow `controlled_document_access` for controlled materials. For `full`, read contiguously from start to EOF. For `targeted`, read the selected clauses or sections and include their scope, exceptions, governing rules and necessary context. For `skip`, do not open the body. Another instance's summary, a field declaration or a SHA cannot replace the text this instance needs.
- Reuse only material read in this instance from the same physical source and unchanged version,
  whose required original text remains fully available. The complete pack in an authorized native
  Prompt counts as its body; a file reference alone does not. File-only delivery needs one complete
  read. Subsequent calls use the exact reference and SHA without displaying a second copy.
  When a new task branch needs different clauses, restore those clauses and dependencies from the
  current source. Explicit reread requests still apply. Keep no shared read state or ledger.
- Restore actual missing portions when absence, tool truncation or context compaction removes complete
  availability. For actual content changes, restore affected required content and check the rest remains
  available. A previous read does not allow new rules to be skipped or require reloading the unchanged whole
  tree. Contract changes still require the latest complete self-contained task pack under the original
  lifecycle; deltas/summaries cannot replace it.
- Locate material first by fixed path, rule ID or heading. Optional `--find` returns literal match positions with limited snippets. Its `eof` means only that the search ended. Expand the required body from the same file at the same SHA, starting at the preceding clause heading when necessary. If there is no match, check headings, adjacent sections and references. Report any required evidence still missing. A match, snippet or machine check cannot prove the required clauses were fully read.
- For a unique ATX (hash-prefixed) Markdown heading, `--section '当前进展与恢复入口'` reads the heading, body and subsections up to the next heading of the same or higher level. Omit `--offset` initially, then keep the same heading and pass `next_offset` with the same `--expect-sha256`. Returned `section_start_offset`, `section_end_offset` and paging positions are Unicode-character offsets in the whole file. In this mode `eof` marks only the section end. When a heading is missing or duplicated, or Setext headings, raw HTML or other complex structure make boundaries unclear, use `--find` and surrounding text as above. Follow references to governing constraints, exceptions and other necessary sections.

An ordinary body page returns the actual physical `path`, `text`, `sha256`, `offset`, `end_offset`, `next_offset`, `eof`, `total_chars` and `total_bytes`.
Positions count Unicode characters and represent half-open `[offset, end_offset)` ranges. Default `limit`
is 6000 characters, maximum 24000. It bounds returned text, not an exact token cap or total serialized-JSON
size; escaping, metadata and host tokenizers add overhead. Reserve enough output budget for the complete
response, or lower `--limit`. Read long documents separately, one page per tool response.

For example, locate a rule with `--find '<rule ID>' --max-matches 3 --limit 240`. Take `matches[].offset` from the same-version response or use the known start of the clause, then expand the original text with `--offset`, `--expect-sha256` and an appropriate `--limit`. For additional matches, keep the same query and SHA and use the search response's `next_offset`.

```bash
# For the first page pass only the physical entry selected by the host. This reads the packaged xy-workflow entry.
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/documents/context_read.py \
  "<plugin-root>/skills/xy-workflow/SKILL.md" --limit 1000
# Continue with next_offset from the last complete response and sha256 from the first page.
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/documents/context_read.py \
  "<plugin-root>/skills/xy-workflow/SKILL.md" --offset "${document_offset:?use previous next_offset}" \
  --limit 1000 --expect-sha256 "${document_sha:?use first page sha256}"
```

For a full read, continue without gaps at each previous body page's `next_offset` until `eof: true` and `next_offset: null`. An empty file or an offset exactly at the total character count returns an empty EOF page. A targeted read ends once the required text and dependencies are complete.

If four entries are selected, return their bodies separately. On a complete response with no host truncation, verify the physical path, SHA, starting offset and that the body character count equals the range length before accepting its next position or EOF. If a page of the third file is missing or truncated, retain the full text of the first two and the confirmed prefix of the third. Retrieve again from that page's starting offset with a smaller budget. Complete the third file before reading the fourth. If a file changes version, recheck the required scope in the new version. Never combine old and new pages for a full read.

Read unmodified plugin resources against the source manifest. For a release package's discovery entry, use the absolute `skills/<name>/SKILL.md` path under the selected installation root and verify the actual generated body against the release payload SHA. Continue to use project readers for project adapters, business files and task records. For host Skills outside the package, read the actual entry via its own resource mechanism and follow the same one-page confirmation and recovery rules.

Each call computes SHA over complete original bytes, decodes strict UTF-8 without CRLF normalization and
allows very long single lines across character pages. Concatenating decoded `text` pages in order restores
original UTF-8 bytes. Every `offset > 0` requires a matching `--expect-sha256`. A changed body rejects
continuation. Obtain the current digest and locate the required range again. Retain the safe reader's 4 MiB input limit. Reject
symlinks, hard links, special nodes such as FIFOs, unsafe parents, invalid UTF-8, incomplete/changing reads,
invalid budgets and out-of-bounds positions. Exit 0 returns one page; exit 2 reports input/read errors on
stderr without echoing text. The tool writes no read cache/state.

## Generate or check selected fingerprints

`fingerprints --root <actual-root> [--input <manifest-or-receipt>]` reads JSON from the file or stdin:

- A non-empty array of exact root-relative files generates their SHA-256 map.
- An existing map of relative files to expected SHA-256 values checks it without replacing the
  expectations. `--select <field>` (repeatable) selects existing receipt map fields, avoiding a new
  reformatted receipt. Different roots use separate explicitly rooted calls.
- No recursive discovery, glob expansion, code execution, receipt promotion or state change occurs.
  Symlinks, hard links, traversal and files changing during reading are rejected.
- Expected-map checks return only counts and changed paths. Exit 0 means the selected bytes match,
  exit 1 means evidence is stale, and exit 2 means input/I/O failure. On mismatch assess affected
  evidence; do not overwrite old expectations with fresh hashes to turn it green.

Example using an implementer's existing receipt fields:

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py fingerprints \
  --root "${project_root:?set actual project root}" --input "${evidence_receipt:?use existing receipt}" \
  --select owned_paths_sha256 --select artifacts_sha256
```

Review the relevant original command, exit status, scope, native result and environment as before.
Matching bytes alone never proves that a command ran, tests passed, the program runs, or QA passed.

## Allocate and clean up the task scratch workspace

Use `scratch` to resolve each project/request's unique directory only when temporary files are actually
needed; reuse it in place through closeout. Create no date-, round- or candidate-named copies. Keep new
resources' purpose, owner, reuse entry point and retention/reclamation conditions in original Task Pack
contracts/acceptance evidence, without a separate directory inventory, resource ledger or report.

Request IDs retain the task graph's non-empty string contract, including Unicode and punctuation.
The directory name uses the full ID's SHA-256, keeping case-distinct requests separate even on a
case-insensitive filesystem; the returned `request_id` remains the original logical ID. The new
`agent-workflow-request-scratch` container is separate from legacy `agent-workflow-scratch`; legacy
directories are not adopted or automatically deleted, even when an old ID looks like a new hash name.
Cleanup retains the empty project scratch root to avoid removing an unpinned parent path after closing
its descriptor. Directories that cannot be opened safely, including those without read/search access,
are preserved with an error; do not fall back to changing permissions through an unchecked path.

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py scratch \
  --root "${project_root:?set actual project root}" --request-id "${request_id:?set request id}"
```

The final `finish-closeout` records the native outcome before attempting cleanup. The Writer preparation
producer pins each new pre-bind file's identity and digest privately under its original claim marker.
Once the entire request is accepted and inactive, the helper checks preservation and references under
the PM, inventory and original-record locks. It removes only unchanged, unreferenced pre-bind copies and
their pins. Old files without producer pins stay in place. A Codex parent scan cursor needs its matching
binding anchor and no remaining unsettled PM work. The anchor, claims, grants, task packs issued at binding,
receipts, original logs and unrecognized scratch entries remain available.
A current, verified Claude completion consumes the request’s one-shot observer state under the PM lock.
The cleanup result reports the consumed batches and any file actually removed. Without owned temporary
state it returns `skipped` and zero removals. An unresolved native observation returns `deferred`.
Record writers release their own staging files on success and failure. Download or extract verification
copies in the producer's private temporary directory and release it when the operation ends. Keep native
history, task records, full logs and acceptance evidence outside the disposable directory.

For manual recovery, include `--pm-id <host>:<current-native-PM-id>` in both calls and verify that the
scratch slot has no active users before deleting. The helper revalidates current request acceptance, the original
native instances' recorded observations and the registered originals. The preview automatically retains
authoritative originals and current, explicitly referenced evidence, including native evidence and preservation
manifests. Supply explicit `--keep` values for additional evidence and references held outside the task records.
Keep the registration through cleanup, and continue to preserve native history and accepted work.
The older cleanup route serves unregistered scratch only. The project-wide option requires an empty
registered inventory. Both routes coordinate with project registration and authoritative record
publication while determining references and applying the reviewed deletion.

`cleanup-scratch` requires a read-only preview before execution with the same target and retained items:

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py cleanup-scratch \
  --root "${project_root:?set actual project root}" --request-id "${request_id:?set request id}" --pm-id "${pm_id:?set actual PM identity}" --dry-run
# After checking ownership, use and references, assign the preview's snapshot_sha256 to scratch_snapshot_sha256.
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py cleanup-scratch \
  --root "${project_root:?set actual project root}" --request-id "${request_id:?set request id}" --pm-id "${pm_id:?set actual PM identity}" \
  --expect-sha256 "${scratch_snapshot_sha256:?use the reviewed preview snapshot SHA}"
```

To retain a still-referenced sole file, add identical `--keep <relative-file>` values to both commands;
repeat for multiple files. Only existing canonical relative regular files inside target scratch are
accepted, preserving necessary ancestor directories. Reject missing files, linked ancestors, wildcards
and traversal. Transferring evidence/repairing references first can narrow retention; one referenced file
does not require the whole candidate directory. Do not delete targets without proven ownership and absence
of active use.

Preview creates, chmods and deletes nothing. It returns totals and at most 20 `candidate_sample` items,
with `candidate_sample_truncated` explicitly indicating truncation. `snapshot_kind: metadata` and
`snapshot_sha256` bind metadata for the complete target/retained items, without reading large-file contents
or imposing a file-size limit. This is not a content fingerprint or proof of task completion/reference
transfer. Execution requires a current snapshot matching `--expect-sha256` and item-by-item rechecks, rejecting
changes. The caller still must stop task writers first; no atomic safety against non-cooperative malicious
concurrency before final unlink is promised. `--dry-run` and `--expect-sha256` are mutually exclusive;
old unpinned deletion is no longer accepted.

By default, close out only this `--request-id`. `--all` is only for explicitly authorized administrative
cleanup with known ownership of every target and no active use. It likewise requires preview/snapshot
binding and cannot combine with `--keep`; it is not a default action per task round. POSIX does not follow
links; ordinary hard links only unlink task-owned entries without changing external contents/permissions.
Windows retains its existing safe backend/link-rejection policy and does not label ctime as changeTime.
Permission/partial-deletion failure returns nonzero and truthfully retains successful counts, restoring
permissions temporarily adjusted to preserve necessary directories. `planned_logical_bytes`/
`removed_logical_bytes` count pending/removed entries by logical file length, not physical disk reclamation;
the misleading `reclaimed_bytes` is no longer used.
