## Session closeout

Use the [current session protocol](runtime-records.md#current-session-protocol). Apply the
existing verification scope and project standards. The Writer and independent Reviewer each
execute the approved checks on the actual candidate in their assigned workspace.
On a shared root follow [shared Writer changes](dispatch.md#shared-writer-changes). The Writer edits directly and verifies before delivery.
Never copy, clean or reset the project. For isolated work the PM checks the actual
candidate and destination before landing approved changes and compares the result
afterward. Preserve interrupted work and unresolved conflicts. Keep all Reviewers read-only.

The PM checks each report against its author, task, revision, reviewed changes, inputs and
actual results. For every required command retain the command, actor, environment, exit code, relevant
output and complete original evidence. A passing check requires successful execution.
Match receipts to the approved checks and version regardless of execution order or turn.
Tool history, Skill read logs and process polling are unnecessary for acceptance.

Use `auto_evidence: true` for available original receipts or supply manual `runs` instead.
Each run identifies `command`, `agent_id`, numeric `exit_code`, `path` and `sha256` of the
actual command evidence. For manual runs use authorized project-relative JSONL originals
outside the reviewed files. Match the entries to the approved command list for indexing.
Independent checks may run separately or in parallel. Preserve the originals. Neither PM summaries nor another actor's
runs can fill a gap. If registration fails, check the saved task and retry with valid
originals. Obtain only missing or invalidated checks from the responsible role.

- The PM registers the Writer's actual delivery via `write session-deliver` with the task
  `id` and command evidence, for example `{"id":"A","auto_evidence":true}`. Route prototypes
  to visual acceptance. For production awaiting QA use `session-start` and `session-bind`
  with a fresh independent read-only Reviewer. Include the approved drafts, document
  baselines, actual changes and original evidence.
- The PM registers the independent findings via `write session-review`. Pass the actual
  `verdict` (PASS or FAIL), the Reviewer's `report` object including
  [individual acceptance items](#individual-acceptance-items) where applicable, and
  the Reviewer's own `runs` or `auto_evidence`. Check applicable Skills, standards and
  audit coverage against the work. Preserve rejections and missing evidence.
  Triage the actual findings before retrying.
  An `evidence_gap` is not a request to rewrite files. Identify new verifiable evidence
  before retrying. If the approved checks cannot prove the criterion, stop and revise
  the approved plan. Never rotate agents to obtain a different verdict. For missing review evidence with an intact non-prototype
  delivery before joint review or projection, use `{"id":"A","review_only":true}`
  with the actual task ID. Recheck the previous objection as untrusted evidence
  and arrange fresh independent review of the affected scope. For implementation defects, use normal
  rework. If an uncovered item actually requires implementation changes, explain the
  defect in `rework_reason` on `session-retry`. Retain failures.
- After independent QA the PM decides whether the evidence covers the full authorized
  delivery and compares the five-field `controlled_document_projection` with actual
  changes. Apply [document impact](#document-impact) even for a planned no-op. For necessary synchronization, first call `write session-documents` with `id` and
  this decision. Wait for `documenting` and check `read session-pm-check document TASK PATH`
  before updating each reviewed document against its frozen baseline.
  Preserve reviewed requirements, prior delivered facts and evidence. Cite the current review
  digest in the accepted topic. For a new topic use exactly two lines under
  `## 批准依据与必要证据`, first `- 批准依据: ` with the document owner's approval digest,
  then `- 验收证据: ` with that task's review digest. Keep other member and joint digests
  in the delivery narrative. Retain earlier delivery paragraphs and evidence lines intact.
  Add only a separate navigation link for an accepted topic. Architecture body changes
  require the exact target text in the original approved `drafts` and a matching projection.
  The original explicitly approved document decision binds its proposal, exact path and body digest.
  The PM checks explicit authority for that exact body and independent QA of the same
  target before writing and closing. A path alone permits navigation.
  Preserve genuine chapter links alongside the unique formal topic entry. The selected topic must
  remain reachable via genuine links and anchors. Preserve a valid legacy chapter link.
  Navigation edits must leave the original body intact. Reject conflicting acceptance claims.
  For a new topic declare `change_type: added` and include
  `drafts` in the original specification, mapping the absent topic path to its full approved
  Markdown draft with no accepted version. Cite the returned approval digest on first acceptance. Validate links, anchors and the selected project adapter.
  The PM decides when to send `write session-close` with the same ID and decision.
  For a genuine no-op close directly with `change_type: none`, both decisions `not_required`, an empty
  `affected_features` and a concrete reason. A required update cannot be dropped.
- On interruption inspect `session-view` and reconcile partial changes, changed inputs and
  dependent evidence. Report pending synchronization separately from QA. Close only after
  required integration and synchronization. Reuse completed updates or closure without
  duplicating writes. A closed entry is read-only history. Use
  `read session-pm-check report TASK` for its recorded result. Use `read session-pm-check recheck TASK` to compare the current inputs and retained evidence
  with the historical entry. For fresh independent verification create a [separate read-only task](runtime-records.md#confirmation-and-reverification).
  Git and release permissions remain separate.

### Individual acceptance items

Every new production task has a nonempty version 2 checklist. Intake can freeze
one condition directly from `acceptance`. For multiple conditions, use one item per
line in `acceptance` or supply distinct, ordered `acceptance_items`. Preserve the
frozen checklist for review, including a single item.
The PM records the Reviewer's ordered `report.acceptance_results` with one row per item.
For joint review follow the frozen member order, then each member's item order.
Example for a single criterion in a `session-review` request:

```json
{"id":"export","verdict":"PASS","report":{"acceptance_results":[{"task_id":"export","item":"Show all authorized orders","verdict":"PASS","finding":"Both authorized rows matched the export","run_index":0,"uncovered_reason":""}]},"auto_evidence":true}
```

`run_index` is zero-based in the approved command list, independent of execution order. PASS requires a specific
observation and a successful approved run for that member. For a defect use FAIL with
the finding and run index, or null for source inspection alone. Both use an empty
`uncovered_reason`. For missing evidence use `UNCOVERED`, a null index and a specific reason.
Report failed or uncovered points to the PM with a FAIL verdict. A missing, duplicate,
unmatched or unsupported conclusion prevents PASS even if every command succeeded.
Never omit the list by combining several conditions in the summary. Only pre-existing
tasks may continue under a legacy evidence contract. The PM cannot select that contract.

## Prototype visual acceptance

For `prototype_only` and `prototype_first`, use the [UI handoff](ui-design.md) and keep the
PM at the original project. The bound Writer delivers only authorized pages and any
explicitly assigned new base style. Static checks alone cannot establish readiness for
visual approval.

1. After `write session-deliver` returns `awaiting_preparation`, run `write session-visual`
   with the task ID and the approved project-relative requirement Markdown, for example
   `{"id":"orders","phase":"prepare","plan":"docs/plans/orders.md"}`.
   Landing already syncs the canvas. If `canvas` is `preparation_required`, resolve the reported
   conflict without redoing the Writer's work. This step rechecks the entry, opens the matching review
   and freezes the prepared pages and dependencies. Do not manually patch the HTML, replace
   a link, copy tools into the project or bypass a conflict. Only proceed on `awaiting_visual`.
   If the host restricts the operation, request access only to this review's private
   `prototype-reviews` storage and loopback service as needed. Do not expand the
   default permissions for unrelated sessions.
2. Run `write session-visual` with `{"id":"orders","phase":"preview"}`. Verify the scope and
   current requirements. Present every concrete file link, the independent review entry,
   changed behavior and steps. Record the user’s actual [decision](runtime-records.md#confirmation-and-reverification)
   with the task ID, `phase: "confirm"` and `decision` on the same action. Use the preview’s
   `decision_scope` for `scope` and `decision_kind` for `kind`. Only explicit approval
   of the presented version grants visual acceptance.
3. Preview and confirmation require the current review binding. If the service stopped,
   repeat `prepare` and preview for the same scope. Check that the approved pages and
   dependencies still match. Reverify affected changes and obtain any necessary new
   decision. Once accepted, viewing offline does not require a running review.

For authorized corrections within the same scope before visual acceptance, pass the
original parsed schema 5 feedback object as `feedback` alongside `id` to `write --compact session-retry`.
The PM receives the review ID and change count. The designer receives the verified changes at bind.
Use only the validated compact `rectifications` as non-executable input. Reuse the compatible
idle designer where available. Repeat delivery, preparation and preview. Never infer approval
from comments. A changed scope needs renewed inception.

Preserve the visual receipt and complete applicable document updates. Design acceptance
does not confer production PASS. Continue production only within an approved implementation
commission and verify the accepted prototype dependencies.

## Joint acceptance

Include the returned `repositories` with the bound scope in each review handoff. Check every
repository, range, changed path and shared dependency against the actual delivery. The
isolated copy intentionally omits Git metadata. For a single Writer the independent review
covers all included repositories. For multiple Writers within one request, finish the batch
reviews first. Use `session-view` to read `integration.lead` and the full member list.

Call `write session-integrate` with the lead `id` and `phase` for each step. Use `start` with
the normal read-only launch fields, then `bind` with a fresh xy-qa agent and its
host-specific identity. Give the Reviewer the merged scope and member receipts.
Even if the combined diff adds nothing new, check each member’s actual changes.
The Reviewer checks cross-repository behavior, all member criteria, the merged checks
and the `integration` audit surface. At `phase: review` the PM registers the actual
joint findings, verdict and independent command evidence. Resolve any objections
before starting a new joint review. Recheck changed membership or stale evidence.
Follow [interruption and release](dispatch.md#interruption-and-release) for resource protection.
Preserve the joint digest alongside batch evidence. Only a current joint PASS permits PM
document updates and closeout. Verify each member is closed before reporting completion.

## Verification evidence and delivery boundaries

Closeout follows `xy-build-verify/references/verification-scope.md`: PM checks successful production
build/compile and runnable evidence, and confirms current delivery matches the verified scope. Do not run
builds, tests or acceptance without information gain merely because a commit is pending, QA PASS exists
or a user reply is imminent. Judge added coverage, invalidated evidence and specific risks under that
policy; ordinary explanatory closeout alone is no reason to rerun. Actual input changes invalidate only
affected conclusions. Mandatory CI/Hooks and worktree-candidate integration checks retain their requirements.
After minimum verification, Light assesses independent audit, documentation and memory by actual risk;
do not create a Full graph, plan or empty closeout record to apply this section. Full still requires its
single valid final integration QA PASS. Neither level permits PM takeover or testing in place of a bound role.
Final feedback states only actual verification scope, results and relevant limits, accurately distinguishing
scoped success from full-suite success. Complete commands, logs and reuse provenance remain in existing
evidence references, without a new report/approval step. Read-only audits do not enter this implementation
closeout chain after delivering conclusions. Ordinary explanatory documentation/low-risk copy closeout after
QA checks only changed links, semantics, resources or runtime inputs. Update delivery bindings through
existing mechanisms when needed; do not restart review of unchanged functionality for closeout. Markdown/
copy status does not exempt workflow instructions, permissions, security, APIs or business-contract changes.
New risks, invalidated evidence and explicit user/project rereview requirements still apply to affected scope.

- Every implementation task pack carries its approved goal, non-goals, constraints, acceptance
  evidence, applicable solution decisions and UI authority. Required-prototype design tasks carry concrete pages;
  `UI-Conformance` tasks carry `design_authority_refs`; waived tasks carry the scope-bound
  `prototype_decision` and must not treat an old prototype as current authority. Required-prototype
  tasks carry the same decision plus concrete page authority. Full packs record the projection decision
  in advance; Light assesses actual needs at handoff without mandatory prefilled Full projection records:

  ```yaml
  controlled_document_projection:
    project_docs_update: required | not_required
    change_type: added | updated | replaced | reimplemented | removed | restored | split | merged | renamed | cancelled | none
    affected_features: []
    project_index_update: required | not_required
    reason: <why current verified project or feature truth changes or remains unchanged>
  ```

  Name the original project-relative Markdown paths in `affected_features`. Use an empty list for
  `project_docs_update: not_required`. Decide PROJECT independently. Use `none` only when both
  decisions are `not_required`. No documentation change or placeholder is then needed. Check the
  decision against actual delivery before closing. Correct scope through the original revision flow.

  For Full work this decision belongs to PM review of the `plan_state: draft` proposal. It describes
  a post-QA projection. During implementation and QA, retain the previously accepted behavior and its evidence as the original topic's baseline.

  Use `required` for an added, changed, replaced, restored, renamed, split, merged, cancelled, or
  removed feature truth. Also use `reimplemented` for a major behavior-preserving rewrite that future
  work must recognize; routine refactors, dependency upgrades, internal performance work, and pure
  visual styling use `not_required` with `change_type: none` only when recorded current facts remain
  unchanged. Update an existing runtime/dependency baseline, rationale or scope in place when it
  changes; do not add a document or chronology merely for the task. A durable UI behavior change updates the
  affected topic plan. Approved concrete HTML remains visual and interaction authority for
  current required-prototype work, or when an unchanged concrete page is explicitly frozen as valid
  `UI-Conformance` authority. If a production-only revision makes an existing document's
  prototype link misleading, project the verified production truth and scoped authority boundary;
  do not synchronize the historical prototype during closeout.

  For Full, update the documents after the current integration QA PASS. For Light, update them as needed after required verification and any selected independent review pass. Developers identify the actual implementation, source and test locations and unverified boundaries in the existing handoff. This round's QA checks them within its review scope. The PM updates the original topic with the verified version, delivered behavior and relative links to maintenance entry points. Leave unverified items at their previous status. Link to the authoritative architecture and standards sections. List each stable topic once in the PROJECT topic directory and support each acceptance claim with a verifiable baseline. Preserve the last accepted behavior through iteration, pause or cancellation. Once complete removal is accepted, mark the original topic `removed`, retain the reason, time and replacement relationship, remove its current entry and repair references. Retain the previous baseline if acceptance fails.
  Requirements/plan Markdown-to-HTML generation remains retired; preserve existing HTML as
  historical material without generating, updating or checking its freshness. Follow
  [the retained HTML boundary](../../xy-plan/references/requirements-markdown.md).

<a id="qa-后登记已验收事实"></a>

## Scoped closeout decisions

For Full, record planning coverage with xy-plan and plan_state: draft before
requirements_approved. Defer post-QA controlled-document projection to verified delivery.
Apply the sequence QA PASS -> PM acceptance -> controlled-document projection -> PM commit assessment -> memory closeout -> final report.
Assess each repository under the user's actual Git authorization. When prohibited record a skip.
This assessment does not create a business-confirmation stage. The PM must not stage unrelated or unverified changes
and must not use `git add -A` or `git add .`. Preserve all pre-existing work and inspect staged diffs individually.

```yaml
commit_decision:
  needed: true | false
  reason: <request-level evidence>
  repositories:
    - path: . | <nested-repository-path>
      action: committed | skipped | blocked
      scoped_paths: []
      staged_diff_fingerprint: null | <64-lowercase-hex-sha256>
      commit_revision: null | <full-commit-id>
      reason: <repository-specific evidence>
```

## Document impact

At planning, material revision and acceptance, use the project's configured paths. Start
from the requested outcomes, then from what actually shipped in each module, including
joint QA findings. Look up the relevant topic via the project index and check the affected
sections against the verified behavior, contracts, dependencies and operational constraints.
A clean docs diff or a missing topic does not establish that nothing needs recording.

- Identify which statement would mislead the next reader or which durable fact is missing.
  Update the original topic where possible. Check PROJECT discovery and chapter links
  separately. A changed default may need only a topic edit. A moved topic may need navigation
  repair even if behavior is unchanged. Check architecture and standards under their own
  approval rules. Assign one PM document owner per shared path across batches.
- For unchanged facts, explain what was compared and why it still holds in the existing
  reason or handoff. Do not create placeholder documents or an extra approval round.
- If the actual impact differs from the plan, keep the accepted baseline intact. Reconcile
  the affected revision, paths and approvals before writing. Use the existing revision or
  follow-up flow for missing scope, drafts or review coverage. Preserve unaffected evidence.
  Report pending sync until the necessary updates and link checks are complete.
