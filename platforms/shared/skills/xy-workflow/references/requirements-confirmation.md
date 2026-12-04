# Confirm requirements, solution choices and prototypes for the current request

Use `product/WORKFLOW.md#business-confirmation-policy` to determine which decision the current work depends on. Light and Full are delivery levels. An explicit decision for the same request can come from the current commission or an earlier answer. Check its subject, content, scope and conditions. Reuse valid decisions and ask only about an actual open choice.

1. **Confirm what to deliver.** Explain the goal, intended users, scope, exclusions, key constraints and observable acceptance. For Full, first use the established scope, impact and acceptance basis to cover planning and draft the plan with xy-plan. Present the main work, order, risks, acceptance and which documents will be updated after acceptance. Then confirm the current requirements (`requirements_approved`). Record an already clear prototype or direct-development choice with the requirements. If undecided, give a reasoned recommendation and confirm the exact affected surface. This choice settles only whether to produce a prototype.
2. **Confirm how it will work when needed.** Describe material alternatives that affect delivery in verifiable terms, such as who can act, normal states and recovery, whether input survives, authentication interfaces and compatibility, or data migration and rollback. Explain the options, consequences and recommendation. A single answer may explicitly settle both requirements and solution. Reuse each decision. If key behavior or exceptions remain unsettled, confirm the solution before dispatching dependent prototype or production tasks. This also applies to high-risk changes without UI. Direct development or a prototype waiver removes only visual confirmation. Implementers decide reversible internal details such as equivalent regex syntax. Reuse applicable authority directly when restoring existing spacing, style or copy against a frozen baseline.
3. **Confirm concrete pages when needed.** If a prototype is selected, the designer delivers concrete HTML and states implementing the confirmed behavior. The PM checks static evidence and presents the actual pages. Record `visual_approved` for the matching scope and dependency fingerprints only after the user explicitly approves the pages shown. Choosing a prototype or approving a solution cannot supply visual approval. If feedback changes behavior or scope, reopen the affected decision and update the same topic before revising the pages.

Ordinary discussion ends with a conversational conclusion. A prototype-only request resolves behavior and acceptance within the design scope and ends after delivery of the approved prototype. Development authorization, host security prompts, independent QA and the confirm/auto policy for a final local merge each follow their existing rules.

## Who proposes the solution

The PM owns the proposal presented to the user. For a straightforward choice, present options, a recommendation and reasons directly. When technical or interaction facts are missing, consult the engineering or design role responsible for that module as needed. Within existing permissions, it may inspect interfaces, states and constraints read-only and return feasible options, costs and evidence. It must not write production code or a formal prototype at this stage. The PM synthesizes the findings into one clear recommendation, records the user's decision in the same topic and only then dispatches dependent formal design or implementation. Consult only for necessary facts. No dedicated solution Worker is needed. Independent QA reviews approved goals, decisions and actual evidence. It does not author the solution. Discussion-only and prototype-only commissions retain their scope.

## PM handoff

Explain everything the user needs to decide in ordinary language before asking. Accept an affirmative reply that clearly answers the question without requiring an internal token. If “可以” could refer to several candidates or requests, clarify only its referent. “按你推荐的” settles a choice only when the user explicitly adopts one clear recommendation. In the same requirements topic, distinguish the goal, proposal, confirmed behavior, concrete pages and verified delivery. Cite the actual source of approval. Saving a file, interviewing the user, producing a design or obtaining QA results grants no user authorization.

A task dependent on a material decision carries `solution_decisions` and its matching `solution_approved:<id>@<sha256>`. Bind approval to the same request ID, decision ID and full decision text. Once the requirements have explicit authorization, an open solution choice blocks only its dependent tasks. Schedule other ready work as usual. On a scope change, revisit the affected requirements. For a change to behavior such as retries or permissions, reopen the affected solution decision. Handle purely visual revisions under the existing page rules. See the [dispatch rules](dispatch.md) for how to record and update decisions.

- An exceptional confirmation must be represented in the task pack and omitted otherwise:

  ```yaml
  additional_business_confirmation:
    name: <stable gate name>
    reason: <why the applicable decisions do not cover this exception>
    decision_scope: <what the user is deciding>
    options: []
    evidence: []
    resume_condition: <exact answer that resumes dependent work>
  ```

  It blocks only dependent DAG tasks and must never become a permanent default stage.
