---
name: xy-plan
description: Draft a Full implementation plan from the PM’s established requirements and acceptance evidence before requirements approval.
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-plan

When appending work, record the new scope, acceptance and dependencies separately. Preserve the active revision and its approval. A changed target needs a fresh decision on the changed scope. Keep historical acceptance tied to its original version.

Adapt the mature exactness and self-review ideas of Superpowers writing-plans to this pack's PM-owned
Task Pack and READY-DAG model. For plan drafting or substantive refinement, use the
[managed document-rule entry](../xy-workflow/references/plan-lifecycle.md#locate-shared-document-resources)
to read [document quality](references/document-quality.md) and the applicable Markdown delivery rules.
Apply the section refinement and reader checks within the existing PM/QA route.
Reuse the complete applicable text when it is still available in the same instance from the same physical source and version. Ground the draft in current project facts. When a new long-lived document is authorized and needs a template, the PM locates the template group separately through the entry above and maintains the project document under the existing contract.

```yaml
methodology_reference: superpowers-writing-plans
plan_owner: pm
plan_state: draft
```

## Session planning on Codex and Claude Code

Use the graph to express dependencies within the PM's current session. For a new or revised task, prepare the exact inputs for [session inception](../xy-workflow/references/requirements-confirmation.md#session-inception). The PM owns the proposal and the native authorization step. Keep unaffected work running while discussing a separate deliverable. Reserve no paths during discussion or capacity waits. Plan independent review for each result and integration checks for shared outputs. List the project topic and index decisions separately so the PM can verify actual changes after acceptance.

Use named roles for each implementation stream. Reserve a fresh independent Reviewer.

## Boundaries

- Organize the draft around one inception decision (`立项确认`). Reuse approved requirements and solutions.
  Identify any open UI route for the PM to resolve with the user. Non-UI work needs no prototype decision.
  Never turn plan review or session authorization into another approval of an explicit matching execution instruction.

- Start with the PM's assessment of an authorized Full request once the deliverable, impact and
  acceptance evidence are clear. Use settled decisions directly. Carry any material solution choices
  into the plan for confirmation before dependent work.
  This Skill's availability does not force a plan/DAG on Light; schema 2 drafts/tasks express only the currently authorized Full scope.
- Produce a draft for PM review; the draft is not approval or execution authorization.
- This Skill must not edit files, dispatch Agents, update accepted PROJECT/plans baselines, or request approval.
- Do not create worktrees, commits, implementation branches, nested Agents, or another workflow.
- Identify controlled-document candidates, but leave the post-QA projection decision to the PM.
- The PM records confirmed scope, material solution decisions and applicable pages in stages in the same topic. Save existing decisions before the first design or implementation dispatch. First determine whether an existing business fact, project standard or interaction has changed. Update an existing topic in place. Create a page only for a new capability that needs independent maintenance. Execution-only work and conformance fixes may use an existing durable request handoff. A prototype must bind to a stable in-project approval source and the currently applicable REQs. See the [plan lifecycle](../xy-workflow/references/plan-lifecycle.md).
- Formal Full requirements review uses one Markdown source. PM owns the pre-approval scratch draft
  and post-approval `.md` persistence before dispatch. Requirements/plan Markdown-to-HTML generation is retired;
  existing plan HTML remains historical material; prototype HTML and verification remain active under
  [the Markdown delivery reference](references/requirements-markdown.md). This Skill returns only a draft.
  Reserve concrete prototype page/state coverage with stable REQ IDs; page state is not approval.

## Drafting procedure

1. Map the affected modules, exact owned paths, existing interfaces, repository verification
   commands, and controlled-document reads before drawing task boundaries.
   Take the goal, constraints, independent deliverables, write ownership, required inputs and acceptance evidence from [xy-task-assessment](../xy-task-assessment/SKILL.md). Distinguish existing entry points from proposed shared implementations. Add a dependency only when a deliverable actually consumes an earlier output. Work that can be completed and verified through its own existing entry point may start concurrently.
   Resolve configured docs.standards/docs.standards_root once. Select applicable built-in sources for each Writer,
   then add project-specific leaves, binding current SHA, stable rule IDs and owned paths. Bind the real SHA
   when the project index exists. With no project leaves and a physically missing index, retain configured
   paths and record a null index fingerprint without creating an empty file. Use engineering for non_ui,
   engineering/design for production_ui, and design for xy-uiux + design_ui; do not preload the whole tree.
   Protected upstream roots, allowed extensions and exception grounds must come from actual project standards,
   not general sources or repository shape.
   For standards maintenance, follow WORKFLOW's `Standards document granularity and maintenance`:
   locate the existing topic and actual rule delta before proposing a new leaf; do not attach
   automatic documentation cleanup or a new rule document to every implementation task.
2. For each task that depends on a material choice, list the observable behavior, states, exceptions and technical choices that affect acceptance or delivery. Leave other implementation details to the implementer. Where the request already has a clear decision, identify its original intent and scope. Otherwise state the proposed solution and consequences so the PM can obtain a decision before dispatching dependent design or implementation. A concrete prototype presents only settled behavior.
   For every production UI task, classify `UI-Conformance` only with `design_delta: none`,
   structured resolved and SHA-256-frozen `design_authority_refs`, no design-workspace write, and no
   unresolved design choice; record `prototype_policy: not_applicable`. Otherwise use the explicit
   `UI-Patch`, `UI-Page`, or `UI-Flow` route. For those routes, identify exact affected surfaces,
   recommend `required` or `waived_by_user` with one task-specific reason, and draft the consequences
   of both choices. Do not treat the recommendation as the user's selection and do not make either
   conditional branch dispatchable. After requirements confirmation, the PM materializes only the
   selected branch and adds the scope-bound `prototype_decision`. The `required` branch adds a
   matching `xy-uiux` dependency and page-fingerprint-bound visual Gate. The `waived_by_user` branch
   has no prototype-design dependency, prototype write, prototype authority, or visual gate. Both retain
   full production ui and accessibility QA.
   Independently identify initial, incremental, replacement, or unnecessary design-standard updates;
   a PROJECT/feature no-op does not decide this question. Use the existing `input_contracts` and
   `output_contracts` for scope, approval basis, replaced/retained rules, ownership and adoption order.
   Read `platforms/shared/skills/xy-workflow/references/design-standards.md` when relevant.
   A necessary `xy-uiux + design_ui` standards task uses `design_mode: standards_only`, exact standard
   Markdown leaves, and no visual gate/prototype procedure. Waived production may depend on it;
   required production still needs a genuine prototype task. Schedule shared-rule adoption and PM
   fingerprint refresh before affected consumers, preserving unrelated work and existing approvals.
3. Turn each independent deliverable into a task with its own acceptance criteria. Use the assessment to assign a single writer, exact `owned_paths` and `acceptance_evidence`. If several consumers share one implementation, keep one writing task and verify each consumer separately. Assign supporting configuration, documentation and tests to their respective deliverable.
   Keep the execution graph, validation commands and attempts in Harness. Name any external project
   manual explicitly in the authorized scope. Reserve project topics for requirements, decisions,
   accepted behavior and necessary references. Never plan a report or memory per round.
4. State exact consumes/produces interfaces so isolated workers do not invent neighboring names,
   types, schemas, or protocol behavior.
5. Express each prerequisite output identified by the assessment as reciprocal `depends_on` and `blocks` edges with corresponding inputs and outputs. Put independently verifiable deliverables that rely on established contracts in `parallel_lanes`. Assign shared writes to one owner and use `semantic_locks` for semantic conflicts across paths. Check current host capacity when dispatching ready work. Include each task's required `gates` as usual.
   For multiple independent functional units, propose worktree isolation and the adapter's confirm/auto
   delivery policy using `xy-workflow/references/worktree-delivery.md`. Include the common base,
   prerequisite handoffs, integration owner and cross-feature verification. PM resolves Git facts
   before execution; this draft Skill still creates no worktrees, commits or user confirmations.
6. For each task, provide concrete verification commands and expected output. Identify the affected behavior or build/resource inputs for each check and the source of any requirement to run it on every revision. Use separate repository-supported checks when their inputs differ. Apply
   `xy-build-verify/references/verification-scope.md` from the installed Skill directory; discovered
   commands are candidates and selected checks must cover actual risk and mandatory rules. Reuse
   sufficient existing coverage first. Only when a concrete regression-coverage gap needs a test,
   prefer proving that regression before implementation in an existing suitable test file; otherwise
   name the strongest repository-native evidence. Do not require new tests or test files per task.
7. Include no placeholders such as TBD, generic "add validation", "handle edge cases", or "write
   tests". Name the behavior, boundary, command, and expected evidence.
8. Self-review requirement coverage, task independence, interface consistency, path/semantic
   conflicts, verification completeness, and missing failure cases. Apply the document-quality
   reader check to this draft, fixing gaps inline for the PM; do not launch a reader Agent or gate.

## Output projections

Before returning the Full draft, use the [internal plan and task-graph contract](references/task-graph.md) to check the applicable projections. During recovery, use the current pack and draft first. For a missing field or decision, read the relevant section (planning record, approval brief, graph example, design authority, or single-task handoff).
Return the complete internal record and a concise approval brief, keeping raw JSON/YAML hidden
unless requested. The PM, not this Skill, decides projection, resolves user choices, saves the
approved plan and dispatches.

<!-- workflow-contract: references/task-graph.md -->
<!-- workflow-contract: references/requirements-markdown.md -->
<!-- workflow-contract: references/document-quality.md -->
