## Implementation and QA loop

Light uses the current single-task pack, defaults to a native implementer and minimum sufficient verification,
and assesses independent QA, documentation and memory at handoff by actual risk, without forcing a Full graph
or QA. Full uses the graph and independent QA process below. Light actually requiring QA uses the same
read-only acceptance contract; local verification cannot be relabeled QA PASS. Independent read-only audits
stop after delivering conclusions, without creating implementers, BUILD_VERIFIED or another audit of the report.

<a id="修正任务拆分与依赖"></a>

### Correct task splits and dependencies

If a Writer finds that another target can deliver independently through its existing build command, a planned prerequisite has no consumer, or a prerequisite input really is missing, identify the producer, consumer and runnable verification entry in the existing handoff to the PM. The PM updates affected tasks against the approved deliverables. If scope, a material solution or a page changes, handle the affected confirmation first.

- Record each independent deliverable separately. For a changed scope or ordering,
  reconcile affected work, confirm stop and submit the next approved revision.
  Reassess Light work when its impact expands. Preserve unaffected results and approvals.
- During review, keep the frozen inputs intact. Independent additions can proceed.
  Recheck affected dependencies after integration.
- Address each reported QA failure before requesting a fresh independent review.
  For rework within the same authorization use the eligible idle Writer only if
  [the handoff checks](dispatch.md#session-handoff) succeed. Otherwise use a new instance.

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
- Check current session status and original evidence before reporting after compaction.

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

Before native review [verify the native review target](../../xy-qa-review/references/inputs.md#verify-the-native-review-target).
Keep actor, command and output together using [fixed receipt construction](../../xy-qa-review/references/inputs.md#fixed-receipt-construction).
A file-mode schema 2 example cannot authorize a C+ session.

Follow [session handoff](dispatch.md#session-handoff). Confirm each authorized scope,
dependency, write boundary and actual host capacity before launch. Keep other branches
moving while one waits for a decision. Recheck dependencies after any relevant change.
Apply the verified professional role and its Skills in both named and injected modes. Only eligible idle
Writers can be resumed. Require a fresh independent Reviewer.

Implementers return the actual checks and known limitations. The Reviewer verifies the
approved behavior, exact scope, standards, and negative cases against current evidence.
A blocked or failed check leaves the affected request open. Rework and verify changed
dependencies before claiming integrated success. A read-only investigation does not
establish implementation acceptance. Complete [session closeout](closeout.md#session-closeout)
with the PM document decision and actual verification results.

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
