---
name: xy-workflow
description: "Route discussions, prototypes, independent reviews, and authorized Small, Light or Full delivery through the applicable verification and native handoffs."
---

For discussion, clarification, or a summary, answer directly when the conversation already provides enough information. Skip project, adapter, and plugin reads. If delegated work needs resources and this instance lacks the host instructions, first read only the linked host resource instructions. Wait for that read to succeed before selecting material for the current stage. Keep the full product workflow, stage references, and project files out of that first read. If access is denied, stop dependent work and respect the denial across tools.
Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-workflow

After a dispatch, keep processing new user instructions and child requests. On reconnect, check the original parent, live children, deliveries and guards before retrying. Never resend work to an active Writer. Close independent tasks separately.

## C+ session dispatch on Codex and Claude Code

Use [the current session protocol](references/runtime-records.md#current-session-protocol) and
[native handoff](references/dispatch.md#session-handoff) for new managed implementation.
Only the PM controls the plan. Default to the physical project root, including prototype work.
Inherit native host permissions. Use [shared Writer changes](references/dispatch.md#shared-writer-changes).
Use explicit isolation for Claude worktrees, legacy Codex resume and checks needing
a writable copy. Block launch if the host cannot prove the required protection.
Use the SessionStart Harness entry and `read session-view`.
Restore current facts, approvals, protected paths and open checks after compaction.
Before selecting ready tasks, follow a recover next_action once per new event via
`write session-recover` with `{}`. Schedule its ready list. Do not poll or stop unrelated work.
Preserve explicit user model or effort requirements with `strict_preferences: true`.
A different session reconciles the project documents and actual changes before seeking or reusing
applicable authority. Never claim another PM's work, transfer a PASS, or clear a guard on timeout.


## Determine what the user asked to receive

Use the user's words, current request and pending question. “可以” or “继续” answers only the clear referent.
Retrieve the original if needed. Reuse valid decisions. Ask only about material unresolved choices.

- **Discussion.** Compare options in conversation. A provisional Small, Light or Full estimate is fine.
  Skip Skills, initialization, saved plans and dispatch. Respect denied reads. Deliver only any
  separately requested fact, artifact or solution. Discussion of B leaves A running on its own authority.
- **Explicit assessment.** The PM uses [xy-task-assessment](../xy-task-assessment/SKILL.md) to clarify, stress-test or assess a proposal. Check facts and present recommendations, consequences and work splits. Implementation requires an explicit commission for this request.
- **Professional assessment.** For domain analysis, consulting, audits and recommendations,
  [dispatch the specialist read-only](references/dispatch.md#read-only-design-consultation).
  PM assessment covers requirements and coordination. Use `xy-uiux` and `xy-ui-design` for
  visual refinement, prioritizing `xy-impeccable`. Derive write scope separately from user authority.
- **Prototype only.** Confirm unclear page scope or acceptance first. Reuse a still-valid confirmation.
  Resolve material behavior choices before design. Apply the UI rules below at design handoff.
  Deliver statically verified pages, handle feedback and check dependency fingerprints.
  Record confirmed pages and scope, then stop. No automatic production, acceptance QA or publication.
- **Authorized development.** Require explicit authorization. In commissioned development, “先做原型” releases
  dependent implementation only after goal, solution and page approvals. A design choice alone
  authorizes no production work.
- **Independent quality review.** Follow the standalone audit branch. Classify any later repair separately.

**Selecting other Skills.** When the next step actually calls for choosing or using a Skill,
apply the [shared selection policy](references/skill-selection.md) first. Ordinary discussion,
checking page scope alone or recovering context does not trigger this read.
Restore missing host instructions before using package resources.

## Standalone read-only audit

Keep authorized audits read-only. Assign an independent native Reviewer with the complete
scope and original evidence. Separate each independent deliverable and any later repair.
Do not create a session Writer to represent a standalone audit.

Honor explicit independent or full re-review and mandatory project checks. Report gaps and conclusions,
then stop. An audit creates no implementation Writer, BUILD_VERIFIED, implementation QA PASS or second
audit of the report. Full implementation and required Light QA retain one independent reviewer per QA task,
the complete current scope, standards and a validated handoff.

## Small, Light and Full

For every commissioned implementation the PM uses [xy-task-assessment](../xy-task-assessment/SKILL.md)
before classification. Identify consumers, independent deliverables, shared writes and real dependencies.
Reuse authorization for the same scope. Reassess affected decisions on change. Never split to bypass gates.

Assess documentation for every delivery, each material amendment and the verified result. Use the existing decision or handoff. Leave accurate documents unchanged. Small and Light need no extra record or approval. For Full, put the [five fields](references/closeout.md) on each Writer before dispatch and repeat them in the same scope revision.

- **Small.** Deliver the precise commission with a proportionate check under
  `product/WORKFLOW.md#small-delivery`. Managed dispatch uses a Light single-task pack.
- **Light.** Proceed under an existing clear scope authorization. Use one self-contained
  `schema_version: 2` pack and minimum sufficient verification.
  Assess independent QA, documentation and memory at handoff. Ordinary UI copy requires verified
  consumers, semantics, resources, `production_ui`, UI-Conformance and frozen design authority.
  Pause and reassess shared impact.
- **Full requirements and planning.** Use for design or interaction changes, shared contracts or data, root configuration,
  multi-role work or independently acceptable implementation deliverables. Pass assessed scope, owners
  and dependencies to `xy-plan` for drafting. Follow [confirmation](references/requirements-confirmation.md)
  for scope, acceptance and material decisions. After approval and before dispatch save recoverable
  Markdown under the [plan lifecycle](references/plan-lifecycle.md). Update existing topics in place.
  Execution-only or conformance work may reuse a durable request handoff. A document grants no approval.

<!-- workflow-contract: references/requirements-confirmation.md -->

**UI.** Resolve prerequisite solution decisions before design. For a UI design change in commissioned
development, recommend an option and obtain the user's explicit prototype or direct-development choice.
Require the scoped waiver or `visual_approved` for the concrete page, scope and fingerprint. Bind prototypes
to stable in-project approval originals and current REQs. Follow [UI rules](references/ui-design.md)
and, for standards or visual-system replacement, [design standards](references/design-standards.md).
Restrict `standards_only` to authorized standards leaves.

<!-- workflow-contract: references/ui-design.md -->

**Dispatch.** Verify package, adapter, permissions, selector, preferences, gates and live capacity.
Use [dispatch](references/dispatch.md) for the applicable operation.
Native roles investigate, implement and self-check. PM owns plans, project documentation, evidence
checks and delivery. Never test, edit business files or take over as PM. Diagnose, retry or report a failed dispatch.
Use `session-start` and the returned `profile.native_arguments` for named or injected creation. Verify the bound project root or explicit isolated copy. After binding,
prefix the assignment with the exact activation and require actual Skill reads. Allow serial Writer reuse only for an explicitly eligible ID.
Require a new readiness acknowledgment and binding before each assignment. Deliver the
bound role and required Skill files. Always start a fresh Reviewer. The Reviewer must be independent of the Writer.

Dispatch independent authorized work as soon as roots, paths, locks, prerequisites and capacity allow.
Reuse results only with matching inputs, scope and provenance. Never transfer approval, Worker or QA.
For changed scope verify stop, then propose and authorize the new revision. Use non-interrupting messages. See `product/WORKFLOW.md#continuous-pm-intake`.

<!-- workflow-contract: references/dispatch.md -->

Use [on-demand Skill selection](references/skill-selection.md) for all seven roles.
Preserve task-specific required Skills and audit surfaces in the approved scope. The Reviewer tries
`host-native-review`, then one `installed-code-review-skill` proven installed and capable,
then `internal-xy-qa-procedure`, moving forward only on technical unavailability.
Findings or `FAIL` never switch review method or reviewer. The only Superpowers fallback
is the installed `requesting-code-review/code-reviewer.md` prompt.

**Acceptance.** Apply `xy-code-standards` to code. Follow [implementation and QA](references/implementation-and-qa.md)
for fixes, evidence, acceptance and rework. Full and required Light QA need one independent read-only
`xy-qa` per QA task, validated handoff and current scope. Only actual QA can pass. Recheck affected changes with fresh independent review. Follow [closeout](references/closeout.md) and applicable [worktree delivery](references/worktree-delivery.md)
for local integration and confirm/auto policy. No remote push authority follows.

<!-- workflow-contract: references/implementation-and-qa.md -->
<!-- workflow-contract: references/closeout.md -->
<!-- workflow-contract: references/worktree-delivery.md -->

## Reading and reporting

For project standards, select rules from the configured index and [read them on each bound implementation and review instance](references/runtime-records.md#project-standards-reading).

Use applicable `product/WORKFLOW.md` sections. Independently read the full current Task Pack, selected
Skill entries and explicitly required full sources. For targeted `controlled_document_access` cover
applicable clauses, exceptions and dependencies. Reuse intact same-instance text from the same source
and version. [Restore missing or changed text](references/runtime-records.md#read-required-long-documents-completely)
and honor required rereads. Hooks and memory confer no authority.
Current controlled documents and explicit user approvals win over recalled memory.

Internal orchestration records are not user-facing output. Never paste raw workflow YAML or DAG JSON into user messages.
Expose packs, fingerprints, gates, scheduling and `commit_decision` only on explicit inspection or export.
Follow [progress and worker reports](references/implementation-and-qa.md#progress-and-worker-reports).
Verify and settle results promptly in the background. Report blockers needing user action, material
commitment changes and requested status. Reconcile pending reports with the current session view.
At closeout cover every deliverable, evidence, limits, risks and user actions. Name the Skill file,
instruction and impact for any pause or extra confirmation it causes.
