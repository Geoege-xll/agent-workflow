## Implementation and QA loop

Light uses the current single-task pack, defaults to a native implementer and minimum sufficient verification,
and assesses independent QA, documentation and memory at handoff by actual risk, without forcing a Full graph
or QA. Full uses the graph and independent QA process below. Light actually requiring QA uses the same
read-only acceptance contract; local verification cannot be relabeled QA PASS. Independent read-only audits
stop after delivering conclusions, without creating implementers, BUILD_VERIFIED or another audit of the report.

<a id="修正任务拆分与依赖"></a>

### Correct task splits and dependencies

If a Writer finds that another target can deliver independently through its existing build command, a planned prerequisite has no consumer, or a prerequisite input really is missing, identify the producer, consumer and runnable verification entry in the existing handoff to the PM. The PM updates affected tasks against the approved deliverables. If scope, a material solution or a page changes, handle the affected confirmation first.

- **Correct an omitted split or incorrect order in Full.** Save an exclusive `replan` operation as a JSON file and run the [read-only preflight](runtime-records.md#preflight-a-replan-patch) against the current original. Supply `request_id` and a resolvable `source`. Use `change_writers` to correct dependencies or ownership on the original Writer. Without a registered PM, only a pending unbound Writer can change and ownership can only narrow. For each member of `add_writers`, supply the distinct ID and role, responsibility alias, deliverable, actual scope, dependencies and other business fields. You can supply `controlled_document_access` or use `selected_standards` to reference applicable leaves already frozen in the graph. Preflight fills omitted fields only where existing rules determine them. Review its diagnostics and normalized patch before submitting through the original `update` command. The update to the original graph generates reverse edges. For example, if both targets have their own build entry points, remove the incorrect dependency:

  ```json
  {"replan":{"request_id":"api-switch","source":"package.json#scripts.build:staff → scripts/staff.cjs","change_writers":{"staff":{"depends_on":[]}}}}
  ```

- **Resume dispatch.** When adding members, use the graph SHA returned by the update to run `pool register` again in the same PM slot. Run `ready` and `qa-ready` against the same original and continue under the [claim rules](dispatch.md#continuous-intake-dispatch). Existing claims retain their reservations. If replanning would alter the original pack for an AGY task already claimed but awaiting instance binding, bind the native creation receipt first, then retry using the latest graph SHA. Independent member corrections can still proceed. For a contract change within the same instance, use `revise`, a complete new pack and `ack_revision`. Dispatch new independent responsibilities to fresh instances. If Light work materially expands, reassess its impact and move to the applicable level. Valid results and evidence from the original pack may still be cited.
- **Add work during review.** Apply the same confirmation policy to changed scope, solution or pages. Dispatch authorized independent additions immediately under the usual gates. Preserve the frozen review. Follow [ordinary Full batches](runtime-records.md#ordinary-full-batches) when a pending request review becomes a partial result.
- **Address a QA defect.** Identify the original Writer from the blocking items in the formal FAIL. Address every blocker within the same frozen scope before changing the task scope covered by that evidence. Submit `rework_from_qa` under the [original Writer rework rules](runtime-records.md#writer-qa-rework). The original record reopens only deliverables supported by the corresponding evidence. After the Writer re-verifies, the original Reviewer examines the new scope and reuses valid evidence for unaffected deliverables.

### Progress and worker reports

- Workers stay quiet by default. Send the PM a real blocker or a permission or scope decision needed
  to proceed. Also report a material discovery while the PM can still act, for example before an
  irreversible action, a change to the authorized scope or avoidable rework on a parallel task.
  State the evidence, impact and action needed. Answer a direct, authorized progress inquiry at a
  safe work boundary and continue the existing task. Omit routine milestones, repeated status and logs.
- Return the verified final outcome through the authorized parent channel, with the existing concise
  handoff, resolvable verification evidence and any incomplete work or verification limits. Preserve
  the task's applicable build verification, independent QA and validated acceptance requirements.
- The PM checks the source and native identity against the bound task, current request, scope,
  revision and authority as each result or blocker arrives. Keep receipt, acceptance and settlement
  distinct. Verify and accept or settle each eligible result promptly through its existing rules,
  then reassess capacity and advance newly eligible work. This proceeds as each item is ready,
  without waiting for a sibling result or a user message. A malformed, unbound, mismatched or
  stale receipt cannot establish completion or release the reservation; verify or recover it within
  existing authority and keep unaffected work moving.
- The PM may explain routing briefly in the current intake discussion. Provide timely user updates
  during execution when a decision, permission or help is needed, authorized work cannot proceed, or
  verified new evidence materially changes a current commitment. State the affected scope, what is
  known and the decision or next action. Keep routine claims, bindings, waits, ordinary results and
  internally resolved issues in the background. Answer user progress questions using verified facts
  about the corresponding work. A status inquiry changes no scope or authority.
- Use the actual user conversation for a needed interim update. If the host cannot show it during
  execution, give the known outcome and relevant visibility limit in the next supported response.
  Preserve live work. Use authorized native completion, notification or wait capabilities; if no
  non-interrupting messaging is available, use the supported completion handoff. Use an available
  event cursor to avoid fetching already-delivered results. A PM status inquiry is appropriate when
  information is needed for a current decision or a user's question. Do not repeatedly inquire,
  poll worker history or execution logs, interrupt the worker, or start a duplicate merely for status.
  Inspect history only if expressly requested by the user and only for the requested scope.
- In the final user report, account for every scoped subtask or deliverable, including completed,
  blocked or incomplete work. Give the verified outcomes and their evidence or limits, and state
  any remaining risk or user action. Include ordinary results handled in the background.
- Use [the existing PM task pool](runtime-records.md#recover-pm-batch-reports) to freeze the results
  selected for a user-facing batch. Recover pending report state there after compaction,
  independently of task settlement and host capacity.

At prototype stage, the design Agent performs three self-checks and the user gives final confirmation;
there is no independent prototype QA. Unified QA below still reviews production functionality, applicable
built-in rules, project-specific standards and real evidence. With a physically missing project index and
no specific leaves, bind configured paths/null fingerprints; create no GENERAL/empty index or duplicated
general rules for QA. Requirements review uses one Markdown source; implementers consume the complete
current source/task pack. Requirements/plan Markdown-to-HTML generation is retired under
[the retained reference](../../xy-plan/references/requirements-markdown.md). QA checks the source's actual scoped
prototype references and applicable Markdown/navigation contracts, reusing valid evidence without rescanning
the prototype tree, adding approval or independent prototype QA. Existing HTML remains historical material.

### Execution and acceptance

For `read_only` or `evidence`, the original PM verifies native completion and current results
with [settle-result](runtime-records.md#result-task-settlement). Record accepted results promptly.
Unknown or stale results retain occupancy. RESULT_VERIFIED releases workflow locks independently
of native closure. Recheck actual capacity for pending audits. Keep this separate from implementation.

1. Follow WORKFLOW's `continuous-pm-intake` from the first dispatch. Use the PM's [task pool](dispatch.md#continuous-intake-dispatch)
   to register and claim the current authorized original before native creation, then bind the returned ID
   with the claim receipt. Include every independent task, even when it is the only candidate. Keep original Task.state, each request's
   approvals, current plugin/source execution authority and QA. Unbound claims occupy resources but prove
   no native start. On Codex and Claude Code the first turn is acknowledgment-only with zero tools.
   Verify binding and first issuance for the actual ID, then resume that instance through
   [the Codex Harness command or Claude Code private task-read](dispatch.md#deliver-current-task-pack).
   Confirm `read` in the pool before relying on a Codex handoff. After acceptance, use the same
   [bound IDs](runtime-records.md#verification-runner) for verification, rechecks and formal QA
   composition. Codex uses no stdin. Claude Code still requires the current credential on private stdin.
   Release an unbound claim only for definite non-creation. Verify unknown outcomes before
   redispatch. Resource delay adds no semantic dependency and does
   not resume paused work. Establish successful snapshot validation, then run `task_graph_cli.py ready`. Reuse a successful
   `update` result for the same bytes; otherwise run `validate` first. Dispatch every returned task
   within the effective host/thread/writer capacity. Do not wait for unrelated tasks or a global
   design phase. The validator rejects cycles, unknown edges, inconsistent `depends_on`/`blocks`,
   invalid gates, unordered path overlap, and unordered semantic-lock overlap.
2. When any task state, approved gate, active path, active semantic lock, or capacity value changes,
   update the same runtime snapshot and run `task_graph_cli.py ready` again. A failed task blocks
   only its downstream dependents; independent branches continue.
   Use [record tools](runtime-records.md) for supported metadata updates and reuse their successful
   validation. Query `qa-ready` separately at the request QA scheduling point; it cannot replace
   required READY recomputation. A QA-ready request may still unlock other runnable tasks. Reuse a
   query result only while its relevant inputs remain unchanged, not merely because QA is starting.
   Record actual completed work; the update tool does not create success, approval or QA evidence.
3. Activate `xy-build-verify` for every implementer (Codex: `$xy-build-verify`; Claude
   Code and Antigravity CLI: `/xy-build-verify`) and return its evidence: exact command,
   exit code, concise relevant output, and a complete-log reference.
   Each Writer checks its own acceptance criteria, changed paths and applicable rules. Assign
   cross-module execution to the integration owner. The PM reviews evidence on demand, preserves
   the original logs and routes gaps to the responsible role. Never run comprehensive tests as PM.
   After [limited PM execution](dispatch.md#limited-pm-execution), require the native Writer
   to examine the entire affected result and deliver its own verification before QA.
   Production implementation needs successful affected-target build/compile and runnable evidence.
   First select minimum sufficient scope under its `verification-scope.md`, identifying evidence needing
   new execution or available for reuse. Hand off once mandatory checks pass. For new tests, re-execution
   and continued failed rework, state information gain under that policy's three judgments; do not default
   every implementer to whole-repository tests. Return to PM early without progress; original self-repair
   limits do not reset or stack. Reuse configuration, environments, data and caches, and govern ownership/
   closeout of actual new resources under that policy and built-in `eng-common-030`, without new resource rules here.
4. Verify the bound Writer's original native result, current revision, delivered files or explicit
   [non-file outcome](runtime-records.md#verification-runner) and engineering evidence before
   [Writer-to-QA handoff](runtime-records.md#writer-to-qa-readiness). Include every verified outcome
   alongside any code diff in the same request review. Record each eligible
   result promptly. PM checks cannot replace Writer evidence or independent QA. `qa-ready` is the Full
   Writer-barrier query. Only `task_type: writer` tasks participate in that barrier; `evidence`, `read_only`,
   and `qa` tasks do not create a circular wait. Use the reported next action to claim or continue the
   assigned read-only `xy-qa` Reviewer under the existing rules. On `provide_exact_batch_scope`,
   [dispatch all eligible disjoint groups](runtime-records.md#ordinary-full-batches) in parallel
   within capacity before waiting. Keep the complete
   request checkpoint mandatory for final integration.
   The Reviewer can [locate reusable runs](runtime-records.md#review-writer-evidence) by Writer
   and check, then independently inspect the current source, original logs and any missing inputs.
   New-project Foundation requests first export the graph-derived Foundation-closure checkpoint on this
   same node. On managed native completion use [shared QA result settlement](runtime-records.md#qa-result-settlement)
   with the current formal receipt. Its `accept_foundation` operation preserves the Reviewer identity
   and returns the node to `DECLARED`, releasing feature eligibility.
   QA start/FAIL/ordinary set never substitutes for this protected receipt. After all request writers
   complete, resume this same native Reviewer for the complete `request` checkpoint; exclusive
   `accept_request` records final `QA_PASSED` for every Full request. A Foundation stage PASS
   cannot authorize closeout or worktree delivery. Both checkpoints share the existing recovery limits. That same reviewer tries
   `host-native-review`, then one `installed-code-review-skill` proven installed and capable, then
   `internal-xy-qa-procedure`, moving forward only on technical unavailability. The allowed
   Superpowers option is only its installed `requesting-code-review/code-reviewer.md` prompt.
   Findings or `FAIL` never switch review method or reviewer.
   The PM and the same Reviewer use the shared scope and diagnostics for [checking the native review target](../../xy-qa-review/references/inputs.md#verify-the-native-review-target). On receiving a native result matching that scope, the Reviewer verifies findings and completes project acceptance. The PM checks its receipt. Do not dispatch another general code review or wait for unrelated project work.
   Before reserving a new Reviewer slot, [check known applicable standards](runtime-records.md#qa-standards-preflight)
   in the prospective pack. Use the actual reviewed surface and project index, including applicable Web clauses
   for reviewed Web behavior. Reviewers still independently identify applicable rules and report omissions.
   QA receives the approved contract, applicable concrete page links/fingerprints, frozen scope, current self-contained
   schema 2 QA pack and necessary approval/standards authority, without full sibling tasks or conversations.
   The same project/request may declare only one integration QA task, including failed, passed and retired history;
   Harness derives separate tasks for ordinary Full batches. Rework reuses the affected task and its immutable identity. An unavailable Reviewer returns to PM
   for explicit request recovery/acceptance handling, without automatically creating a replacement task.
   A new Reviewer must not inherit parent history. Bind the current QA pack's request/task/alias/agent_ref
   and byte SHA through schema_version:2 and handoff_ref. QA also receives evidence references,
   any task-relevant start-mode `memory_context` that actually exists, and the
   Skill policy. The absence of `memory_context` when no retrieval ran is not a QA finding. QA
   applies `xy-qa-review` as its
   base procedure and matches optional specialist Skills to `audit_surfaces` on demand.
   QA independently checks source, standards and evidence validity, reusing still-valid test results;
   new execution fills only actual gaps. Request-wide unified QA defines review scope, not a demand to
   run every test in the project.
   An unavailable required Skill blocks PASS; missing optional coverage remains explicit.
   Freeze each root or nested repository as an explicit base/head range, changed-path list, and
   SHA-256 diff fingerprint. For non-isolated ordinary Full, PM records that scope with
   [`freeze_qa_scope`](runtime-records.md#full-qa-acceptance) before delivering the Reviewer pack.
   Validate the complete scope and formal handoff. For explicit-file verification use
   `qa_handoff_cli.py validate --summary --input RESULT --task-pack CURRENT_QA_PACK`.
   Exit 0 covers binding and format, including valid FAIL. The PM checks actual evidence and findings.
   For managed settlement, use the prescribed verdict and byte-SHA lines in the same Reviewer's
   actual native final response and keep its exact formal handoff available to the PM.
   In the existing handoff, the PM retains the Reviewer's [verified evidence and open items for each batch](../../xy-qa-review/references/inputs.md#gather-evidence-in-batches). Where the same authorized invocation supports structured results, use [native extraction](../../xy-qa-review/references/inputs.md#native-structured-handoff). If an ordinary background Reviewer can hand off only by message, verify the original instance and final verdict, then [construct the fixed receipt](../../xy-qa-review/references/inputs.md#fixed-receipt-construction) to produce a candidate file. The PM can accept PASS only after verifying actual execution, evidence and the final verdict.
   Isolated work also requires the pinned integration verification described in
   [worktree delivery](worktree-delivery.md); QA reviews the composed result, not separate branch PASSes.
   For a required prototype, deterministic validation may read the complete dependency bytes and
   recompute its fingerprint, but the QA Agent must not preload or manually read the complete
   prototype dependency tree. It consumes the frozen designer evidence and exact in-page contract,
   opens only the smallest relevant source slice, and audits the production implementation. It does
   not open or automate the prototype. Missing or stale design evidence returns
   FAIL to the PM for `xy-uiux` rework. A waived route skips prototype authority checks and still
   performs full production ui and accessibility QA. Risk-based browser testing of the real
   production implementation remains available.
5. For Full, use the exclusive [`accept_request` operation](runtime-records.md#full-qa-acceptance)
   with the original task-pack and result bytes after validation succeeds. Changes to the reviewed
   Writer scope or evidence reopen the affected acceptance and require the same Reviewer's current
   pack. QA FAIL or an invalid PASS returns
   only to the PM. PM dispatches bounded rework to its original author under existing recovery boundaries. The same independent
   reviewer rechecks the findings, repair delta and actually affected contracts; it does not restart
   the unchanged full audit. Bind the latest complete request scope, refresh affected rule checks
   and evidence, reuse unaffected conclusions, and run the existing handoff validation again.
   Expand only for a concrete new risk, invalidated evidence or explicit user/project requirement;
   after three failed rework rounds, escalate to the user rather than looping.
   Continued rework needs a new diagnosis, testable hypothesis or effective repair progress and expected
   evidence. Without progress, first stop the current repeated failing path and return it to PM; this is
   not success, and new progress does not reset or stack the three-round limit above.
6. After QA PASS, activate `xy-project-memory` in closeout mode and apply the frozen
   controlled-document projection when required. Verify current links and removal naming; perform the PM commit assessment above,
   then finish truthful memory persistence against the resulting
   revision. Preserve complete logs/results and close natively under the instance lifecycle; without tools,
   irreversibly retire only, without claiming erasure/released capacity or unlocking active tasks.
   Finally report to the user.

The closeout order is `QA PASS -> controlled-document projection -> PM commit assessment -> memory closeout -> final report`.
For a selected worktree route, apply [worktree delivery](worktree-delivery.md) within closeout:
pin the final reviewed candidate and complete confirm/auto local merge before memory/final completion.
Never create a separate QA
Markdown report merely to carry the concise QA result.

Keep raw exploration, command output, and full logs in subagent threads or ignored
local artifacts. Return distilled evidence and resolvable references to the PM.

## Native bug-fix route

Clear, reproducible Light bugs use `native_bug_fix` directly. A clear Full bug proceeds
to `xy-plan` using the known symptom, expected result, environment, reproduction, impact and
acceptance evidence.

```yaml
native_bug_fix:
  - reproduce_exact_symptom
  - minimize_reproduction
  - identify_root_cause
  - add_regression_evidence
  - implement_minimal_fix
  - run_selected_repository_verification
  - assess_task_level_closeout
```

After minimum verification, Light defects assess handoff by risk; Full uses `request_unified_qa`. Explicit
review requests, mandatory project rules or actual risk still select necessary independent review. The defect
label itself does not force Full. The bug label alone does not
upgrade the task or require Full planning, another approval, a saved plan, or documentation churn.

Review-feedback handling is not bug diagnosis. Treat external findings as advisory evidence: verify
them against current source, requirements, and tests before accepting or rejecting them.
