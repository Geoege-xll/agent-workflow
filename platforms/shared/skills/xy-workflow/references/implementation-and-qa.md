## Implementation and QA loop

Light uses the current single-task pack, defaults to a native implementer and minimum sufficient verification,
and assesses independent QA, documentation and memory at handoff by actual risk, without forcing a Full graph
or QA. Full uses the graph and single independent QA chain below. Light actually requiring QA uses the same
read-only acceptance contract; local verification cannot be relabeled QA PASS. Independent read-only audits
stop after delivering conclusions, without creating implementers, BUILD_VERIFIED or another audit of the report.

### Progress and worker reports

- Workers report completion and blockers to PM through an available, authorized parent-reporting
  channel; long tasks give meaningful milestone updates. Keep updates to completed/current work,
  blockers and the next step. Do not repeat unchanged status on a fixed timer or create a status log.
- PM consumes these reports and host completion notifications; while work runs, continue unrelated
  READY tasks. If waiting is needed, use the host's available notification/wait mechanism and its
  supported event cursor when applicable; do not repeatedly fetch already-delivered results.
- If a long task has no useful feedback, PM asks that worker for a brief progress update at a safe
  work boundary: continue the existing task, do not restart it or repeat operations. Do not keep
  sending the same unanswered inquiry. A progress-only request does not change scope or authority.
- Do not read a worker's conversation history or execution logs to check progress unless the user
  explicitly requests that inspection; then inspect only the requested scope. A timeout or missing
  report is not permission to inspect history, interrupt work, or start a duplicate worker.
- Use only capabilities and messaging authority actually available on that host. If non-interrupting
  messaging is unavailable, wait for the worker's next report/completion; if interim reports are not
  supported, do not invent them. State the visibility limitation when it affects the user. Do not
  substitute history polling, forced interruption or configuration changes for missing capabilities.
- Completion reports include the existing concise handoff and resolvable validation evidence.
  Receiving and reviewing that delivery/evidence is not progress polling. Self-reported completion
  never substitutes for build verification, independent QA or validated acceptance.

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

For successful `read_only`/`evidence` delivery, apply WORKFLOW's `Result-task settlement` using the existing
record `update` exclusive `settle` operation in [runtime records](runtime-records.md#result-task-settlement).
Accept current-scope results and native completion first, then atomically record RESULT_VERIFIED/evidence
and optional retirement. Never leave accepted completed result tasks RUNNING merely because close is absent.
Unknown/running/old-scope results retain occupancy. This adds no build or implementation QA to standalone
audits and does not change the Writer/QA loop below. Native open-thread capacity remains separately observed.

The graph, qa-ready and mandatory QA steps below apply to Full. Light uses only actually applicable
verification, handoff and audit branches. Both levels follow WORKFLOW's `agent-instance-lifecycle` for
instance identity, context and closure boundaries, without a separate pool.

1. Follow WORKFLOW's `continuous-pm-intake` from the first dispatch. Use the PM's [task pool](dispatch.md#continuous-intake-dispatch)
   to register and claim the current authorized original before native creation, then bind the returned ID
   with the claim receipt. Include every independent task, even when it is the only candidate. Keep original Task.state, each request's
   approvals, current plugin/source execution authority and QA. Unbound claims occupy resources but prove
   no native start; bind the actual ID after confirmed creation. Release only definite non-creation and
   retain/verify unknown outcomes before redispatch. Resource delay adds no semantic dependency and does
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
   Production implementation needs successful affected-target build/compile and runnable evidence.
   First select minimum sufficient scope under its `verification-scope.md`, identifying evidence needing
   new execution or available for reuse. Hand off once mandatory checks pass. For new tests, re-execution
   and continued failed rework, state information gain under that policy's three judgments; do not default
   every implementer to whole-repository tests. Return to PM early without progress; original self-repair
   limits do not reset or stack. Reuse configuration, environments, data and caches, and govern ownership/
   closeout of actual new resources under that policy and built-in `eng-common-030`, without new resource rules here.
4. Run `task_graph_cli.py qa-ready` for the request. Only `task_type: writer` tasks participate in
   this barrier; `evidence`, `read_only`, and `qa` tasks do not create a circular wait. When it
   returns true, dispatch exactly one integrated read-only `xy-qa` reviewer for this request.
   New-project Foundation requests first export the graph-derived Foundation-closure checkpoint on this
   same node. After validated PASS and observed native completion, PM uses exclusive `accept_foundation`
   to preserve the Reviewer identity and return the node to `DECLARED`, releasing only feature eligibility.
   QA start/FAIL/ordinary set never substitutes for this protected receipt. After all request writers
   complete, resume this same native Reviewer for the complete `request` checkpoint; exclusive
   `accept_request` records final `QA_PASSED` for every Full request. A Foundation stage PASS
   cannot authorize closeout or worktree delivery. Both checkpoints share the existing recovery limits. That same reviewer tries
   `host-native-review`, then one `installed-code-review-skill` proven installed and capable, then
   `internal-xy-qa-procedure`, moving forward only on technical unavailability. The allowed
   Superpowers option is only its installed `requesting-code-review/code-reviewer.md` prompt;
   Grill Me remains requirements-only. Findings or `FAIL` never switch review method or reviewer.
   PM 与同一 Reviewer 共用[核对原生审查目标](../../xy-qa-review/references/inputs.md#核对原生审查目标)的范围与诊断。收到范围吻合的原生结果后，Reviewer 核实发现并补齐项目验收，PM 复核其回执，无需再派通用代码审查。Do not wait for unrelated project work.
   QA receives the approved contract, applicable concrete page links/fingerprints, diff, current self-contained
   schema 2 QA pack and necessary approval/standards authority, without full sibling tasks or conversations.
   The same project/request may declare only one QA task, including failed, passed and retired history;
   original-Reviewer rework reuses that task and immutable identity. An unavailable Reviewer returns to PM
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
   [`freeze_qa_scope`](runtime-records.md#full-qa-acceptance) before exporting the Reviewer pack.
   The saved final handoff contains that complete scope. Run
   `qa_handoff_cli.py validate --summary --input RESULT --task-pack CURRENT_QA_PACK` to validate the
   full file and return its audit result and original location. Use the command's exit status and
   summary for the PM handoff; open the actual findings, paths, rules and evidence needed to
   substantiate the decision. Exit 0 means valid format and binding, including valid FAIL.
   PM 在原交接保留 Reviewer [每批已核实的证据和待查项](../../xy-qa-review/references/inputs.md#分批取证)。同一授权调用支持结构化结果时使用[原生提取](../../xy-qa-review/references/inputs.md#原生结构化交接)；普通后台 Reviewer 只能用消息交接时，核实原实例和最终判定，按[固定回执构造](../../xy-qa-review/references/inputs.md#固定回执构造)生成候选文件。PM 核实实际运行、证据与最终判定后才可接纳 PASS。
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

Clear, reproducible Light bugs use `native_bug_fix` without Grill Me. A clear Full bug proceeds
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
