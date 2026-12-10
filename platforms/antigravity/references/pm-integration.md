## Antigravity native PM delta

Business dispatch follows the shared [read-only preference contract](../../shared/skills/xy-workflow/references/dispatch.md#read-only-native-dispatch-preferences). Query with the verified plugin's actual native invocation name, or `*` for a generic entry. Do not pass an `agy models` session slug as a subagent tier. Only inherit/flash/pro are currently verified, with no separate effort. Do not guess parameters without observing the actual `invoke_subagent` schema. A configured preference that cannot be mapped explicitly blocks this dispatch. Omit the model override for inherit. Do not start a service or prepare a component here.

This entire managed section applies only in Antigravity; ignore other hosts' integration sections.

Standalone read-only audits follow WORKFLOW's matching branch and stop at the scoped conclusion,
without the implementation/QA closeout loop; actual implementation acceptance keeps its QA contract.

Use the installed plugin’s workflow Skill for Light and Full implementation. Resolve roles from its declared `agents/` directory and use the actual host selector. Verify the native role and model in the target session.

Only the PM may use `invoke_subagent`; role Agents never delegate and
`max_depth` is `1`. Light/Full defaults to the corresponding subagent; see `product/WORKFLOW.md#implementation-ownership` for the PM implementation exception and recovery boundaries, preserving the original level's gates.
For Full READY tasks: `inherit` stays `inherit`, `worktree` becomes `branch`
only when the actual runtime proves a distinct registered worktree root and the required base;
`share` is forbidden. A branch name alone is not filesystem isolation. For multi-feature selection,
integration and confirm/auto local main delivery, read `/xy-workflow`'s `references/worktree-delivery.md`.
If isolated tool binding is unavailable, report it and retain safe ownership-based scheduling;
never emulate isolation by concurrently switching branches in one directory or overwriting host settings.

When the user commissions development, design delivery or independent QA in natural language, the main session enters xy-workflow directly. Reuse explicit approval for the current scope and resolve missing material decisions through existing business gates. Run known packaged helpers in the host sandbox by default. Correct specific inputs on argument errors, stale digests or failed validation rather than rerunning with `BypassSandbox`. Follow the host permission process when extra access is actually necessary. User-designated PM implementation retains the existing exception for its explicit scope. A real Reviewer performs independent QA.

For an ordinary design commission, the native design role creates directly openable concrete HTML in the registered execution root. Use the packaged helper under the [static verification contract](../../shared/skills/xy-prototype-verify/SKILL.md). Pass the absolute physical project root to outer `--project`, use `.` and `--standalone` for the validator, and pass the original task's adapter and concrete page. Deliver each page's absolute HTML path or `file://` URI, changed scope, interaction steps and internal dependency fingerprint. Relate the design to currently approved requirements. If the page declares a requirements path in `data-prototype-plan-source`, the PM compares it with this request's actual approved requirements Markdown path before asking the user to confirm the concrete page. AGY delivers original pages directly, skipping `prepare-delivery` and local HTTP review. Use the existing PM write exception only when the user explicitly designates the PM to implement specific pages.

The PM that registered the original graph handles local main-branch delivery. Place the delivery JSON in this request's handoff slot and use the accepted QA pack and original receipt. After obtaining confirm or auto authorization for the current candidate under the shared worktree-delivery contract, run `shasum -a 256 <delivery.json>` and use its digest and the actual PM session ID for both calls:

```text
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py helper --project <main-checkout> lib/delivery/worktree_cli.py merge-ready --repo <main-checkout> --config <selected-project.yaml> --input <delivery.json> --pm-id antigravity:<current-PM-UUID> --expect-sha256 <delivery-json-SHA256>
bash <plugin-root>/lib/python_runtime.sh -B -X utf8 <plugin-root>/plugins/source_pack.py helper --project <main-checkout> lib/delivery/worktree_cli.py merge --repo <main-checkout> --config <selected-project.yaml> --input <delivery.json> --pm-id antigravity:<current-PM-UUID> --expect-sha256 <delivery-json-SHA256>
```

Use the same verified delivery file in both calls. If the file or original graph changes, recheck the affected scope, QA and authorization under the existing delivery contract before pinning current inputs.

Light first assesses the current goal, risk, scope, and implementer, dispatching the corresponding native role subagent by default with mandatory minimum sufficient verification; assess independent QA, documentation, and memory at handoff without mandatory Full planning, DAG, saved plans, or duplicate confirmation.

<a id="writer-completion"></a>

After reopening or compacting the Antigravity parent session, start with the shared [PM resume view](../../shared/skills/xy-workflow/references/runtime-records.md#resume-the-current-pm-session) for the same physical project and original native PM identity. Follow its locators through the original Inbox, claim or batch report entry as applicable.

When first continuing from 3.1.3, the actual parent session runs `pool recover` while the old handoff file is still available. After dedicated temporary file cleanup, the App or CLI can recover this invocation's unbound receipt through `pool claim-receipt` with `record`, request ID and task ID and continue the existing handoff. Keep the same project, parent session and original record locator. Still check the real App or CLI dispatch marker and creation receipt.

### Record Writer verification results

For a current managed implementation Writer, use [the shared Writer-to-QA handoff](../../shared/skills/xy-workflow/references/runtime-records.md#writer-to-qa-readiness) with `--agy-inbox native-inbox:<child-uuid>/<parent-step-index>`. Preserve the literal verification marker in the actual Inbox delivery. The existing native creation-to-result interval supplies its proof. For a pre-existing Writer without the shared receipt or for an applicable prototype, follow the existing `complete-writer` handoff below.

For an implementation Reviewer, use [shared QA result settlement](../../shared/skills/xy-workflow/references/runtime-records.md#qa-result-settlement) with the current bound Reviewer's actual Inbox delivery as `--agy-inbox native-inbox:<child-uuid>/<parent-step-index>`. The Inbox text carries the Review verdict and formal handoff SHA in its first two lines, plus the current revision when applicable. Wait for the native creation-to-result interval before accepting the receipt.

After settlement use [the shared `batch-report` entry](../../shared/skills/xy-workflow/references/runtime-records.md#recover-pm-batch-reports) in the same Antigravity PM slot with the intended member selection. The parent PM composes and sends using the returned report facts. Recover the exact `report_id` after interruption or reopen. Inbox and child completion evidence support their own handoffs. When the host lacks a trusted observation of the exact visible parent message for this report version, preserve unresolved delivery and continue independently eligible work.

When the App or CLI receives delivery from a registered `task_type: writer`, the PM that registered the original verifies the native result. Inspect the current task under [task pool observation and receipts](../../shared/skills/xy-workflow/references/runtime-records.md#task-pool-observation), querying with actual `--pm-id antigravity:<parent-uuid>` and request ID. Check task identity, SHA and binding from the complete current receipt or original. Confirm that the native Inbox message or result comes from that `agent_ref`. Verify actual commands, exit codes and complete logs for build, run or other applicable checks. Results must cover the record's current scope and version. A single-pack `prototype_only` `xy-uiux` is also a Writer. Verify successful static validation and page dependency fingerprints.

For a Writer launched with the bound-start prompt, retain `native-inbox:<child-uuid>/<parent-step-index>` from the child's `## Build-verify` receipt and write an accepted verification JSON to the current request's handoff directory. It contains `schema_version: 1`, `request_id`, `task_id`, `agent_ref`, the original claim's `claim_basis_sha256`, `task_revision` (or `null`), a short `summary`, and `verification`. In the verification array preserve the original order and one entry per actual command. Each entry contains `command`, the observed `exit_code`, and `evidence` with the absolute retained log `path` and its byte `sha256`. An original structured command also requires its exact `expected` value. An empty command plan uses `[]`. Keep logs within the same request handoff directory. PM checks that the logs contain the actual verification before accepting them. Pass the absolute verification-file path prefixed by `@` as `--evidence`. Earlier in-flight Writers retain their original native locator and one-line accepted verification attestation.

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<project-root>" lib/task_pool_cli.py complete-writer --root "<project-root>" --pm-id "antigravity:<parent-uuid>" --record "<record>" --request-id "<request-id>" --task-id "<task-id>" --expect-sha256 "<record-sha256>" --agent-id "<bound-child-uuid>" --verification-exit-code 0 --source "<native-result-reference>" --evidence "<accepted-build-verification-with-log-reference>"
```

For `task_revision`, also pass `--revision <current-number>`. The original must already contain the same instance's acknowledgment of the current revision. Only the PM passes exit code 0 after checking actual evidence. The command checks the registered record, task, native binding, revision, approvals and SHA. For bound-start Writers it also verifies the actual native result step, current command list and log digests before writing and rereading through the existing status update protocol. Inbox provenance, completion wording and status hints cannot replace PM evidence checks.

Keep the exact received child and result step. Writer completion checks the original startup claim against its unique native creation and the ordered records through that result. Gaps before the proven creation can be ignored. An unproven creation, a gap inside the required interval or mismatched result leaves the task active. Record the one scoped blocker, then retry when the source supplies the required interval or the same native instance delivers verifiable current evidence.

Verify `state: BUILD_VERIFIED` and `active: false` in the receipt before proceeding to existing independent QA or prototype-only delivery. For a prototype, deliver the concrete HTML and obtain and retain user confirmation of the current pages. If the SHA changes, reread the current record and recheck the result first. On missing evidence, failed verification or failed readback, retain the task and evidence and use the current original record as authority. Previously prepared update patches may still use the formal `task_graph_cli.py update` entry.

Full: classify → record planning coverage from established facts → `xy-plan` draft → projection decision →
`requirements_approved`. For applicable solution and page decisions follow `product/WORKFLOW.md#business-confirmation-policy` and the shared PM confirmation reference. Confirm the material solution before dispatching dependent design or implementation. Retain the user’s applicable prototype choice and the last accepted baseline until QA PASS.
Ordinary discussion stays in the conversation. For an explicit request to clarify requirements, stress-test or assess a proposal, use the discovered plugin-qualified `/xy-task-assessment`. This discussion does not authorize implementation.
For every delegated implementation, use the discovered plugin-qualified `/xy-task-assessment` before classification.
Reuse valid decisions for the same request, classify clear work directly, and carry the assessed outcomes and dependencies into Full planning. Ask only about an unresolved material user choice.
Full work records planning coverage and `plan_state: draft`; the pre-approval projection
decision remains a draft, while post-QA controlled-document projection happens only after QA PASS.
Before first design or implementation dispatch the PM saves one recoverable approved Full original in a stable topic or existing durable request handoff under the plan lifecycle. Bind prototypes to the stable original and current REQ under the configured `docs.plans`.
Light saves only for actual pause/recovery/handoff or user request.
For revisions/recovery follow `/xy-workflow`'s `references/plan-lifecycle.md`: one requirement, one
current plan; replace affected complete worker/QA inputs and reuse unaffected verified work.
Feature details include current architectural rationale, with no separate ADR category.
`UI-Conformance` uses `prototype_policy: not_applicable`, resolved/fingerprinted
`design_authority_refs`, `surface_kind: production_ui`, `qa_scope: request`, no `xy-uiux`, and no
visual gate. Changed routes require a scope-bound `prototype_decision` from
`requirements_confirmation_user_choice`: `required` adds `xy-uiux` and a dependency fingerprint
page Gate `visual_approved`; `waived_by_user` adds no prototype-design dependency, prototype write, or visual
gate. The PM must not default either choice; full UI/accessibility QA remains. Platform security
prompts remain separate.

For initial/revised standards or full visual replacement, read `/xy-workflow`'s
`references/design-standards.md`. PM assesses/adopts scope separately from feature documentation;
UI Agent writes authorized leaves. `design_mode: standards_only` may precede waived production,
without prototype files, verification or visual gates. PM refreshes affected authority before use.

Prototype verification MUST NOT invoke Computer Use or `/browser` by default. Use `/browser` only
when the user explicitly requests prototype automation or reports a concrete failure needing the
smallest diagnostic operation. Production QA may still use risk-based browser testing. No rendered
frame may be persisted or used as approval evidence.

Current controlled documents and explicit user approvals win over recalled memory. Without strict
isolation or provenance, call neither recall nor save. For Full or Light assessed as requiring independent QA, at BUILD_VERIFIED dispatch exactly one
integrated, read-only `xy-qa`. Waived work skips old-prototype comparison.

<a id="full-qa-closeout"></a>

### Dispatch and close out Full QA

1. After the Writer update and readback, run `qa-ready` to verify the Writer and planned checkpoint. Before claiming QA for an ordinary Full task, freeze the actual diff with an exclusive `freeze_qa_scope` through `update` under the [shared acceptance contract](../../shared/skills/xy-workflow/references/runtime-records.md#full-qa-acceptance). For uncommitted work in a single repository with a clean initial baseline, separately run `git diff --binary --full-index --no-renames --no-ext-diff --no-textconv <verified-base> -- <owned-paths> > <scratch-dir>/writer.diff` and `shasum -a 256 <scratch-dir>/writer.diff` in the project terminal. Verify full project-relative paths and actual base/head. If files had pre-existing changes, first obtain sufficient evidence from the original Writer to identify this task's changes. Isolated and Foundation tasks retain their own original checkpoints.
2. When a plan needs projection, preserve the original Markdown bytes containing the currently approved draft before freezing. You may use `cat <absolute-original-topic-path> > <scratch-dir>/reviewed-plan.md` and a separate `shasum`. Preserve nonempty “需求与验收”. On an ordinary single tree, freeze untracked originals or originals whose bytes differ from Git via `projection_paths` together with the Writer scope. Use the PM's latest original graph SHA for successive update, claim and export.
3. On first dispatch use `invoke_subagent` to create the sole `xy-qa`. Generate the initial complete pack and marker with `pool handoff` below. The Reviewer accepts against the subsequent formal pack containing its `agent_ref`. On creation receipt immediately `pool bind`, then export that formal pack from the same graph using `task --root <project-root> --input <original-graph> --task-id <QA-task-ID> --output <scratch-dir>/qa-bound.json --expect-sha256 missing` and deliver it via native message to the bound instance. A bound original Reviewer resuming review directly uses the current formal pack. Accept only the formal pack and that instance's result in this round.
4. Retain the actual handoff from the original Reviewer's native result. Run `qa_handoff_cli.py validate --task-pack <formal-pack> --input <handoff>`. Record a valid PASS via exclusive `accept_request`, referencing the absolute paths and byte SHA-256 of both formal pack and handoff. Directly setting `QA_PASSED` does not generate a receipt. Read the state back using `pool view --root <project-root> --pm-id antigravity:<current-PM-UUID> --query <request-ID>`.
5. When plan projection applies, obtain a valid `request_receipt`, then write the actual accepted version, behavior and evidence into the original topic, preserving “需求与验收” and the original approval. Use the existing `update` entry with exclusive `record_qa_projection` to register the adapter, original topic-relative path, preserved original reference and updated byte SHA-256. Use the exact adapter selected by the original task. Acceptance evidence references the SHA-256 of this round's accepted handoff. An uncommitted workspace version may be identified by the actual reviewed patch digest. Report full closeout only after rereading QA success, current receipt validity and plan projection. If completing only pool closeout, state outstanding projection separately. See [record accepted facts after QA](../../shared/skills/xy-workflow/references/closeout.md#qa-后登记已验收事实) for the format.

### Native review method

The reviewer tries `host-native-review`, then one `installed-code-review-skill` proven installed and
capable, then `internal-xy-qa-procedure`, moving forward only on technical unavailability. The sole
Superpowers option is `requesting-code-review/code-reviewer.md`. Findings or `FAIL` never switch
review method or reviewer. Human diff/Artifact review must not impersonate native AI review or independent AI QA; do not automatically enable native, boost, or teamwork modes, or adjust existing Artifact policy, permissions, or model/effort to enable invocation.

Inspect the current Reviewer's actual tools first. If only human Artifact/diff review is available, record the absence of a callable native AI review entry and fall back in the established order. When the host offers a read-only AI review tool callable by the same Reviewer, check the actual scope it accepts and result it returns using [native review target verification](../../shared/skills/xy-qa-review/references/inputs.md#verify-the-native-review-target). Do not borrow other hosts' slash commands or CLI arguments.

Final QA outcome: PASS | FAIL. Require `qa_handoff_cli.py validate --task-pack <current-qa-pack.json>`. Completion: QA PASS → projection
→ PM commit assessment → memory closeout via `/xy-project-memory` → final user report. The installed plugin rule supplies the entry point. Verify actual host discovery and task dispatch in the current session.

## Native Tool Short Path

After actual `read_only`/`evidence` completion, accept its current-scope result/revision receipt and use
shared `runtime-records.md#result-task-settlement` exclusive `update`/`settle`, binding the original AGY ID,
accepted full pack bytes and actual native result/verification evidence. RESULT_VERIFIED ends record
execution occupancy; idle, retirement or kill alone is not accepted result evidence. Preserve necessary
worktree results and logs before kill; native closure/capacity and Writer/QA gates remain separate.

### App Proceed handoff

On a current App `Proceed` for `implementation_plan.md`, the internal notice supplies the native step, artifact path and SHA-256 after checking the latest complete reviewable artifact write and the exact bytes. Use the notice's full first line beginning `XY Workflow native Proceed:` as an `input_contracts` entry on each Writer from that approved plan. Use the approval once, read the reviewed artifact and prepare the approved original under the packaged PM workflow. Keep the original material scope, applicable gates and acceptance. Use the packaged helpers, request handoff files and native claim/create/bind procedure below. During this native approval turn the hook permits the PM's task-record preparation and observation, and rejects direct business edits and shell commands.

An ordinary typed approval, a changed artifact, or a stale native event does not prove this native plan handoff. If the current artifact cannot be verified, preserve it and report the specific blocker before dispatching that plan. A distinct explicit user turn still follows the shared approval and PM-implementation rules.

Apply WORKFLOW's `continuous-pm-intake` and shared dispatch checks for cross-request relationships,
authority, ownership, pin and QA; this adapter supplies native differences. The
[official lifecycle](https://antigravity.google/docs/subagents?app=cli#subagent-lifecycle-and-states) says
Running → Parent control permits the parent to interrupt by sending a message or terminating the child.
Therefore do not infer `non_interrupting_message` from AGY message support: for a running instance with
no independently verified non-interrupting tool, `agent_continuation_cli.py` with intent `progress`/`append`
recommends waiting for its report/completion. Do not send an interrupting progress request or stop/restart A
to coordinate B. The documented idle re-awakening preserves prior context; when the actual native message
tool is available, declare `idle_followup` for the same task/ID. Killed agents cannot be re-awoken.
Target-session delivery, wait wakeup, A's continuity, idle followup and parent-final/cancellation lifecycle
remain separate runtime checks; documentation/configuration/version probes cannot make them verified.

Use [current pack delivery](../../shared/skills/xy-workflow/references/dispatch.md#deliver-current-task-pack) for native dispatch and follow-up. Use `invoke_subagent` with the exact initial Prompt from the registered claim below. Its short reference supplies the complete `schema_version: 2` pack with `instance_policy: fresh` and `context_policy: handoff_only`. Record the native ID returned for that task. If the host cannot establish independent initial context or read the pack in its workspace, report that blocker.

Continuous same-task implementation, recent short rework, and same-round Reviewer delta checks may follow up to the original ID. After the feedback window, PM acceptance, and necessary verification/QA, first protect temporary-worktree results, unique logs, and necessary evidence, then use the currently exposed authorized native termination capability. Official kill removes temporary worktrees and prevents recovery while retaining historical transcripts; never kill before retrieving the only delivery, or claim permanent history deletion. Without native capabilities such as manage_subagents kill, or if invocation fails, only record agent_retired and prohibit continuation, with native termination unconfirmed; do not claim destruction, context clearing, or thread-capacity release. Retirement releases no still-running task locks. Observe running/open-thread counts separately under actual host definitions; under pressure reclaim accepted instances with sufficient handoff first, retain executing instances, undelivered evidence, and necessary reviewers, and reserve later necessary QA/integration capacity. resume/compact is not prepareForReuse; create no Agent pool, runner, daemon, or second state machine.

Use doctor, usage, and continuation paths in `xy-workflow/references/runtime-records.md` as needed. doctor starts no process by default; `--probe-version` invokes only `--version`, never `/skills`. Its documented/source_observed/runtime_unverified distinguishes documentation, explicit project provenance, and unverified runtime. Source observation and host-native command discovery are independent of the workflow plugin.

<a id="native-dispatch"></a>

<a id="连续派出就绪任务"></a>

### Dispatch successive ready tasks

For an ordinary non-UI Light fix, use the [complete single-pack example](../../shared/skills/xy-workflow/references/dispatch.md#light-non-ui-pack) to populate the original. For that same request record invoke `agy-dispatch` through the packaged `pool` entry in the shared dispatch guide. Pass `--register` on first registration. Use the actual `antigravity:<parent-session-UUID>` for `--pm-id`. For every claim supply both project limits and the number of native threads actually available **before this creation**. All three arguments are integers. Paths in a Full graph are scoped to the task module. If work spans project-relative paths assigned to two locations, populate the graph according to actual module ownership.

```bash
pool agy-dispatch --register --record "$record" --request-id "$request_id" --task-id "$first" \
  --expect-sha256 "$record_sha" --configured-subagents "$thread_limit" \
  --configured-writers "$writer_limit" --host-available-subagents "$available"
```

In a successful result, `claim` is the original claim receipt, persistently stored in the pool. With the packaged Antigravity handoff Hook enabled, set one `invoke_subagent.Prompt` to `handoff.native_prompt` (`XY-WORKFLOW-NATIVE-HANDOFF`) and set `TypeName` to `handoff.role` for named dispatch. The Hook resolves the unique current unbound claim in this PM's project, checks its role and workspace, and supplies the exact `handoff.prompt` to the native tool. For a verified `research` selector the Hook also supplies the full packaged role body. Keep only one unbound claim pending, bind its returned native child before claiming the next, and keep host capacity and tool approvals current.

The effective Prompt supplies the absolute `Path` and exact `SHA-256` of the immutable `schema_version: 2` Task Pack under the registered execution checkout. The child's native `PreToolUse` checks its initial message, exact claim and durable binding. If the child startup message is delayed, the Hook also checks the same child's native creation receipt from a registered parent in that checkout. This can block the child's tools while the startup message is unavailable. First binding still requires the actual startup message as well as the parent receipt. When both sources are unavailable, the PM keeps the original claim and checks the same native invocation before retrying or releasing it. Once bound, the child verifies the digest and reads the entire file before starting. Keep the native hooks enabled for fresh dispatch. Dedicated Light QA requiring evidence exported from the same request's Writer retains the formal QA pack handoff with `--source`.

Call only one creation tool per native response. Bind the actual `conversationId` immediately. If the child stopped while waiting for binding, send it one internal start message after the durable binding is confirmed and the child is idle. If the same graph has another approved independent ready task, refresh host capacity and use the next command. Here `first_sha` is the preceding `handoff.sha256`. The combined command verifies the first actual creation record and persists its binding, then repeats pool-wide admission using the new SHA after binding and returns the second task's own `claim` and `handoff`. Dispatch the second Prompt when a slot is available.

```bash
pool agy-dispatch --record "$record" --request-id "$request_id" --bind-task-id "$first" \
  --agent-id "$first_conversation_id" --task-id "$second" --expect-sha256 "$first_sha" \
  --configured-subagents "$thread_limit" --configured-writers "$writer_limit" \
  --host-available-subagents "$available_after_first_creation"
pool agy-dispatch --record "$record" --request-id "$request_id" --bind-task-id "$second" \
  --agent-id "$second_conversation_id"
```

If the sandbox denies access to the durable pool or parent session log, use the host permission process for access needed by this packaged command. Correct input according to diagnostics for argument, digest or binding validation errors. JSON on exit code 2 may contain a successful `bound` or `claim`. If `bound` exists, check the next original and latest SHA first. If `claim` exists or the response was lost, verify the original with `pool view` and retrieve the still-unbound claim using `pool claim-receipt`. Before generating a Prompt from that claim, verify the host has not created the instance yet. If creation occurred, complete binding. If the result is unknown retain occupancy. The original stepwise entries remain available:

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<project-root>" lib/task_pool_cli.py handoff --root "<project-root>" --pm-id "antigravity:<parent-uuid>" --receipt "<claim-receipt>"
```

The stepwise `pool bind --host antigravity --agent-id <conversationId> --receipt <original-claim-receipt>` uses the same binding checks. New claims record `prompt_format: task-pack-ref-v2` and pin the pack's byte digest and execution workspace when claiming. Repeating `pool handoff` for the same still-current claim returns the same reference and can recover an interrupted file publication. If the file differs, the task contract has changed, or the workspace is unavailable, retain the claim and inspect the original. First binding checks the exact effective Prompt, file digest, role, workspace and native creation receipt. The Hook route checks the host's adjacent overwrite notice and the original parent's complete startup message at step zero of that child's native transcript. If startup evidence is still being written, retry binding the same native ID. If a revised task was withdrawn before binding, the original verified reference can identify the child for stopping. Earlier `task-pack-v1` claims continue checking their inline pack. Older marker-only claims continue checking the original marker and native role. The Writer implements within the original record's `owned_paths`.

Authorized historical registrations retain their recorded occupancy alongside usable current tasks. Dispatch and child tool access still require a current validated task and its own claim or binding. Native close uses the exact current task and child. If a linked checkout cannot be located by the bounded Git lookup, recheck the registered workspace and the original native creation before starting or retrying the child.

The [shared host event contract](../../shared/skills/xy-workflow/references/runtime-records.md#recover-a-native-host-event)
uses the same original claim, binding and Writer/QA authorities. Continue to use the Antigravity
creation and Inbox entries on this host. Preserve the current child and claim while the paired
startup evidence is incomplete. The shared event replay cases remain eligible for the App and CLI
when native validation runs on Antigravity.

On POSIX, App and CLI native logs live respectively in `~/.gemini/antigravity/brain` and `~/.gemini/antigravity-cli/brain` under the system account directory. Initial binding requires the parent session log to appear in exactly one of them and checks the native creation receipt in the most recent 32 MiB of that session's log. If the log is unreadable, the receipt is missing or the tool format changes, retain occupancy and verify the creation result before continuing. Binding the same already-bound ID may be retried idempotently.

CLI 1.5.13 native records pair a single `invoke_subagent` with its immediately following creation receipt. The App can call `update_steps`, can pair it with `update_focus` in either order, and in App 2.36.0 the complete log also shows `update_focus` alone before exactly one `invoke_subagent` in the same batch. Binding checks each complete `OK` in native order and the adjacent creation receipt. [Official subagent documentation](https://antigravity.google/docs/subagents?app=cli)

PM queries `continuation --host antigravity --observed-state <current-observation>`. Only currently exposed authorized native follow-up/wait tools may execute its advice. For an eligible same-instance continuation, apply the shared handoff rule above. Cancelled, unknown, invalid, or cross-host states block automatic continuation. Retirement prohibits continuation; absent capabilities do not justify a custom runner, daemon, MCP, or replacement Reviewer. AGY native cumulative usage retains an unknown initial baseline, last_cumulative, and observed_delta rather than summing each record.

See `xy-qa-review/references/inputs.md` for structured QA output: when supported, use `--json-schema <schema-json>` in the same authorized invocation, then `qa_handoff_cli.py extract --host antigravity --input <native-result.json> --task-pack <current-qa-pack.json>`. Missing optional usage is not a QA gate.

<a id="app-与-cli-的工具授权和任务分工"></a>

### Tool authorization and task responsibilities in the App and CLI

Antigravity manages native tool authorization, sandboxing and approvals. The original plugin task record governs internal workflow dispatch and acceptance. The PM uses native tools to prepare and dispatch tasks. Writers implement within confirmed `owned_paths` and the execution directory. QA observes the host's native read-only role configuration. When the user explicitly designates the PM as implementer, apply the shared implementer exception and applicable verification and independent QA.

- The PM allocates the request directory with the fixed packaged command `bash <absolute-plugin-path>/lib/python_runtime.sh -B -X utf8 <absolute-plugin-path>/plugins/source_pack.py helper --project <absolute-project-path> lib/task_graph_cli.py scratch --root <absolute-project-path> --request-id <request-ID>`. Use `scratch_dir` from the result. Prepare task packs, solution inputs and acceptance materials there using native `write_file`. Use the same packaged entry for `pool agy-dispatch` above. When using the older stepwise entry, save the actual claim receipt in that directory. Substitute actual values for example placeholders and variables. See the procedure above and packaged `skills/xy-workflow/references/dispatch.md` for dispatching roles with the exact marker.
- AGY's `scratch_dir` is under this project's `.awf/agy-requests/request-<request-digest>/`. PM and Workers hand off within the host's default workspace. The directory has local Git ignore rules. Use the actual returned path. After the last verifiable terminal outcome is recorded, closeout preserves the request directory and its handoff and acceptance materials. For manual cleanup check registration and the preservation inventory and use the existing preview and confirmation procedure. Add retained files with `--keep`.
- For a new project use `plugins/project_context.py inspect` from the same package first. If an adapter must be created, invoke `apply --adapter .awf/project.yaml`. The PM may write PROJECT selected by the single adapter, ARCHITECTURE in the same directory, and Markdown under the plans directory. The PM may also prepare task, implementation plan and handoff Artifacts for the current session. Standards text and other implementer resources retain existing ownership and stage requirements.

For accepted instances follow [shared closeout](../../shared/skills/xy-workflow/references/closeout.md#回收已验收的原生实例) to check current request, evidence preservation and exact native ID. First persist and reread the actual acceptance state, then use the host's targeted close tool. The hook checks the exact durable binding and occupancy even if the child startup log is unavailable. A trusted historical task that is still active retains this protection. For an unbound historical claim with a delayed child log, the current parent's native creation receipt must match the target child, recorded workspace and role before the hook blocks closure. A formal `STOP_REQUESTED` applies to the exact stopped claim. When an unbound historical child's startup log is available, the hook checks the original reference and the parent's creation receipt before clearing protection for that child. Other active targets in the same call still block closure. A targeted AGY kill may delete a temporary worktree. Preserve actual deliverables, unique logs and acceptance evidence outside it. If the tool would remove a fixed execution root the pool still needs to verify, preserve that root first. When only retirement is safe, use the retirement procedure and retain the temporary files.

After a current native kill result, check actual host availability separately using the currently exposed native tools. Query admission with the observed available count. Keep an approved addition pending at zero capacity and dispatch it as soon as a fresh observation admits it. Keep routine receipts, closeout and continuation internal. Surface a real capacity or permissions blocker when it needs user action.
