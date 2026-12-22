## Session closeout

Use the [current session protocol](runtime-records.md#current-session-protocol). Apply the
existing verification scope and project standards. Writer and independent Reviewer each run all
approved commands in order in the final result turn, from their own isolated `workspace`.
If the host cannot start a child in that exact isolated directory, block dispatch with no checkout
fallback. After verified Writer completion the Harness lands only the approved changes into the
guarded original. On interruption retain the copy and intent for retry. Reviewers must leave their
separate copy unchanged. The PM preserves actual native command and successful result
events for each run as a two-line JSONL at an authorized project-relative evidence path outside
the reviewed files. Preserve native IDs and exact event contents. Never manufacture or reuse
another actor's transcript. Stop and report a gap when original evidence cannot be obtained.

- Writer ends with exactly `DELIVERED MARKER`. Send `write session-deliver` with `id` and
  `runs`. Each ordered run supplies `command`, `agent_id`, numeric `exit_code` 0, `path` and
  `sha256` of the two-line evidence. Dispatch a fresh independent Reviewer through session-start
  and session-bind once the item is `awaiting_qa`.
- For a bound audit, a successful Reviewer returns two lines. The first is
  `SKILL_EVIDENCE {"skills_used":["xy-qa-review"],"unavailable_required_skills":[],"covered_audit_surfaces":["standards-conformance"],"uncovered_audit_surfaces":[]}`
  with the actual used Skills and complete approved coverage. Include every default, required
  and command-bound QA Skill. Verify their use independently, including the underlying references
  and applicable standards. The second line is `PASS MARKER`. A failed review ends with `FAIL MARKER`. Use `write session-review` with `id`,
  `verdict` and the Reviewer's own `runs` for PASS. Retain failures and rework only the affected
  scope. The terminal line alone cannot prove acceptance.
- After acceptance, the PM compares the five-field `controlled_document_projection` with actual
  changes. For necessary synchronization, first call `write session-documents` with `id` and
  this decision. Wait for `documenting` before updating the reviewed topic and/or directory.
  Preserve reviewed requirements, prior delivered facts and evidence. Cite the current review
  digest in the accepted topic. For a new topic declare `change_type: added` and include
  `drafts` in the original specification, mapping the absent topic path to its full approved
  Markdown draft with no accepted version. Cite the returned approval digest on first acceptance. Validate links, anchors and the selected project adapter.
  Send `write session-close` with the same ID and decision. For a genuine no-op use
  `change_type: none`, both decisions `not_required`, an empty `affected_features` and a concrete
  reason, then close directly. A planned required update cannot be dropped.
- On interruption re-read `session-view` and reconcile partial changes before closing. Report
  pending synchronization separately from QA. Recheck changed inputs and affected dependents.
  Only report full closure after required synchronization and integration checks. Git and release
  permissions remain separate.

## Prototype visual acceptance

For `prototype_only` and `prototype_first` delivery, expect `awaiting_visual` instead of
production QA. Run `write session-visual` with `id` and `phase` set to `preview`. Present the
actual pages and the returned reply. After the matching adjacent user turn call the same
action with phase `confirm`. Preserve the visual receipt and complete applicable document
updates. Never turn design acceptance into production PASS. Continue production only within
an approved implementation commission and verify the accepted prototype dependencies.

## Joint acceptance

Include the returned `repositories` with the bound scope in each review handoff. Check every
repository, range, changed path and shared dependency against the actual delivery. The
isolated copy intentionally omits Git metadata. For a single Writer the independent review
covers all included repositories. For multiple Writers within one request, finish the batch
reviews first. Use `session-view` to read `integration.lead` and the full member list.

Call `write session-integrate` with the lead `id` and `phase` for each step. Use `start` with
normal isolated launch fields, then `bind` with a fresh xy-qa agent and thread. Send the
activation, merged scope and member receipts. Check cross-repository behavior and run the
merged command list in order. Include `integration` alongside every other audit surface.
Use `review` with the verdict and independent runs. Use `abandon` with the marker for an
unbound reservation or `stop` after a bound reviewer actually stops. Rework the affected
member after failure. Repeat joint acceptance on changed membership or stale evidence.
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
single valid final integration QA PASS. Both levels default to native implementers; a PM exception needs explicit authority.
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
Apply the sequence QA PASS -> controlled-document projection -> PM commit assessment -> memory closeout -> final report.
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
