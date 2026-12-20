---
name: xy-workflow
description: "Route discussions, prototypes, independent reviews, and authorized Small, Light or Full delivery through the applicable verification and native handoffs."
---

<!-- agent-workflow-pack:managed-skill -->

# xy-workflow

## Continue registered work in Codex or Claude Code

Use the verified physical plugin root, project and original SessionStart PM ID.
Run the read-only Harness command supplied by SessionStart once on recovery, from that
project root. Keep its literal executable and identity arguments. Do not reconstruct
shell variables, chain probes, or combine a query with a write. For a physical package
without the launcher, use the original verified helper for recovery:

```bash
bash "$plugin_root/lib/python_runtime.sh" -B -X utf8 "$plugin_root/plugins/source_pack.py" helper --project "$project" lib/task_pool_cli.py resume-view --root "$project" --pm-id "$pm_id"
```

Use `--display concise` to omit duplicate fields and `--request-id` to trace an archived report.
An empty current PM view says nothing about other sessions. Check [read-only project discovery](references/runtime-records.md#resume-the-current-pm-session) before declaring the project idle.
Route 全部释放 and 全部释放并继续 through [project recovery](references/runtime-records.md#project-recovery)
as the current native PM. These cover this host and project including the current session.
For several named requests or tasks, use one `--targets` release preview and one confirmation.
Do not preview each separately or widen the scope to the whole project.
Keep 全部清理, 安全释放并续办 and 强制解绑 scoped to their existing recovery actions.
Use this view as the single current handoff. Keep attempts and batch receipts in Harness.
Use [`evidence-view`](references/runtime-records.md#request-evidence) for original evidence.
Keep execution history out of topics and memory, even on pause or rework.
For [recovery actions](references/runtime-records.md#resume-the-current-pm-session), recheck after
each action. Never replay an earlier list. Match the request and task. Follow `phase`, `missing` and `next_action`.
Keep the same fixed entry, root and PM ID. Use `read` for queries and `write` for
mutations, including recovery, agent preparation, binding and settlement. Remove
resume-only flags when changing actions. Keep worker receipt commands private and unchanged.
Before the first pool write, check `read permissions`. Where host policy permits, use the
approved project directory scope for this session. Never approve an interpreter, grant
the whole store, or weaken read-only QA. On a permission refusal, report the missing
scope once and wait for changed authority before checking the original state. Receipt fields
`target.record` and `task_pack.path` are logical locators. Verify by ID through the Harness only.
Never probe, read or hash temporary copies. Skip manuals, source searches and hand-built internal
JSON on the normal path. For a blocker or maintenance consult only the relevant section.

- **Read-only or evidence result.** Go straight to `settle-result --request-id "$request_id" --task-id "$task_id"`.
  On `waiting`, supply the missing evidence with `--completion EVENT --result FILE` and
  `--check EXIT LOG` per declared check, using absolute paths. Save the raw read-only preview stdout.
  The original PM verifies the bound child and native completion, accepted delivery, current scope,
  revision, findings and logs. Only after acceptance repeat `settle-result` with the same IDs and
  `--accept-preview < "$reviewed_preview"` using that exact stdout as stdin. Never auto-submit.
  Implementation retains `writer-to-qa` and `settle-qa-result`.
- **Launch or delivery.** Cancel only unissued preparations. Keep uncertain launches reserved.
  First delivery needs `host-event creation` exit 0, `status=bound` and the matching native ID.
  For [private task-read](references/dispatch.md#deliver-current-task-pack), Codex runs the returned
  `delivery_command` on that same child. Claude Code uses its fresh `delivery_credential` via private
  stdin. Keep plaintext credentials and manual pack references out of messages.
- **Codex Writer capacity.** After an abnormal turn, use unfiltered `list_agents` then `recover`.
  The original PM's recovery and admission automatically reclaim only [verified completed turns](references/runtime-records.md#codex-writer-execution)
  with accepted delivery. Like `release-execution`, this keeps the claim and locks. Require
  `resume-execution` with current capacity before waking that Writer again.
- **Full recovery.** In [`qa_checkpoints`](references/runtime-records.md#resume-the-current-pm-session)
  prioritize [ready groups](references/runtime-records.md#ordinary-full-batches) on `provide_exact_batch_scope`.
  Dispatch eligible disjoint batches in parallel within capacity before waiting. Use a distinct Reviewer
  per `qa.target`. Continue unrelated work, approved additions and rework. Require final integration review of the complete current request. Verify each native result
  before handoff. PM tests cannot establish independent QA PASS.
  When Codex cannot proceed, include the current `blocker_report` or `blocker_report_en` verbatim
  on its own line in the final answer. Explain the cause and next step separately. Skip an unchanged
  blocker already marked `blocker_reported` unless the user asks about it.

## Determine what the user asked to receive

Use the user's words, current request and pending question. “可以” or “继续” answers only the clear referent.
Retrieve the original if needed. Reuse valid decisions. Ask only about material unresolved choices.

- **Discussion.** Compare options in conversation. A provisional Small, Light or Full estimate is fine.
  Skip Skills, initialization, saved plans and dispatch. Respect denied reads. Deliver only any
  separately requested fact, artifact or solution. Discussion of B leaves A running on its own authority.
- **Explicit assessment.** The PM uses [xy-task-assessment](../xy-task-assessment/SKILL.md) to clarify, stress-test or assess a proposal. Check facts and present recommendations, consequences and work splits. Implementation requires an explicit commission for this request.
- **Prototype only.** Confirm unclear page scope or acceptance first. Reuse a still-valid confirmation.
  Resolve material behavior choices before design. Apply the UI rules below at design handoff.
  Deliver statically verified pages, handle feedback and check dependency fingerprints.
  Record confirmed pages and scope, then stop. No automatic production, acceptance QA or publication.
- **Authorized development.** Require explicit authorization. In commissioned development, “先做原型” releases
  dependent implementation only after goal, solution and page approvals. A design choice alone
  authorizes no production work.
- **Existing work review.** Follow the standalone audit branch. Classify any later repair separately.

**Selecting other Skills.** When the next step actually calls for choosing or using a Skill,
apply the [shared selection policy](references/skill-selection.md) first. Ordinary discussion,
checking page scope alone or recovering context does not trigger this read.
Restore missing host instructions before using package resources.

## Standalone read-only audit

The PM manages scope, dispatch, status and settlement. Even for one stream, register and claim the
original, then dispatch and bind an independent native reviewer before work. Substantive investigation and tests stay with the reviewer.
Keep audit responsibility with that Reviewer under `product/WORKFLOW.md#standalone-read-only-audit`.

When the user adds scope, recover any registered original and map evidence to independent deliverables before further investigation.
Continue the same stream under existing rules and register a separate original for each independent stream.
Retain valid evidence and open checks. Keep blocked originals pending and dispatch when capacity,
permission and capability allow. A progress question uses verified facts for the current task.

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
checks and delivery. Never run comprehensive tests as PM or initiate takeover. Only a verified
plugin or host failure blocking recovery plus explicit user authorization for the current task
can permit [limited PM execution](references/dispatch.md#limited-pm-execution) on Codex.
Use [managed serial reuse](references/dispatch.md#managed-serial-reuse) through `prepare-agent` on Codex and Claude Code. For `reuse=true`, deliver only the new authorization on the returned ID and skip creation. Otherwise register and claim each ready original before creation. Use `instance_policy: fresh` and
`context_policy: handoff_only`. Send the single supplied Codex message or request only `READY` on
Claude. Keep the first turn tool-free. Bind the actual returned ID before substantive work.

Dispatch independent authorized work as soon as roots, paths, locks, prerequisites and capacity allow.
Reuse results only with matching inputs, scope and provenance. Never transfer approval, Worker or QA.
For same-task additions check role and authority, revise affected contracts and confirm receipt by
the original instance. Use non-interrupting messages. See `product/WORKFLOW.md#continuous-pm-intake`.

<!-- workflow-contract: references/dispatch.md -->

**Acceptance.** Apply `xy-code-standards` to code. Follow [implementation and QA](references/implementation-and-qa.md)
for fixes, evidence, acceptance and rework. Full and required Light QA need one independent read-only
`xy-qa` per QA task, validated handoff and current scope. Only actual QA can pass. The same Reviewer checks affected
changes. Follow [closeout](references/closeout.md) and applicable [worktree delivery](references/worktree-delivery.md)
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
commitment changes and requested status. Recover [pending reports](references/runtime-records.md#recover-pm-batch-reports).
At closeout cover every deliverable, evidence, limits, risks and user actions. Name the Skill file,
instruction and impact for any pause or extra confirmation it causes.
