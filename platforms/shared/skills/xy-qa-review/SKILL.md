---
name: xy-qa-review
description: Review build-verified implementation against approved scope, using native code review first and project-specific QA checks, or deliver an explicitly requested standalone read-only audit.
---

<!-- agent-workflow-pack:managed-skill -->

# xy-qa-review

Check the approved revision, actual changes, inputs and command originals. Separate
implementation defects, missing evidence and environmental blockers. Return all known
gaps to the PM and recheck affected conclusions after supplementation.

Use host permissions and the verified package selected for the assignment. Resolve
supplemental Skills from that package or the approved external source. When using
`source_pack.py resource` or `lib/documents/context_read.py`, use canonical paths such
as `platforms/shared/skills/xy-qa-review/references/inputs.md`. Apply the selected
guidance and report missing required sources.

Use the latest complete PM-issued scope and acceptance. A saved plan helps recover an actual gap;
it is not approval or completion evidence. Acknowledge scope replacements before returning a result,
reuse unaffected valid evidence, and never apply an old-scope PASS to a revised request.

QA is independent, read-only and request-scoped. It does not edit production code, direct implementers,
create a Markdown QA report, or declare the project complete to the user.
QA must not generate screenshots or dispatch another reviewer. Communicate only with the PM.

Use any supplied review packet or index to locate the approved scope, workspace,
revision, implementation and original receipts. The index cannot establish approval
or replace the evidence.

For long ordinary references, locate the linked headings first, including the native review method in the host guide. Read complete applicable sections, prerequisites and exceptions once per current version. Expand whenever scope changes or coverage is incomplete. Preserve explicit full-read requirements and use full text if uncertain.

For implementation acceptance, check each Writer's actual self-review, current revision, delivered
files, affected consumers and original logs. For C+ follow [session closeout](../xy-workflow/references/closeout.md#session-closeout).
Read the actual approved standards and compare each delivered repository against the
approved scope. Execute all approved checks independently on the reviewed candidate.
Use [receipt guidance](references/inputs.md#fixed-receipt-construction) for evidence
and distinguish the separate schema 2 file handoff from current sessions.
Use [bound Reviewer decisions](references/inputs.md#bound-reviewer-decisions) to assess
scope, evidence and blocking findings. Only the independent Reviewer issues the verdict.

Check document additions and edits against the adapter, original baseline and write scope.
During C+ pre-projection review, inspect the authorized existing files and approved
drafts. A null baseline for an approved new draft means PM creation is pending final
acceptance. Use the verified catalog state and audit applicable built-in rules when
there is no project standards index. Recheck prior findings independently.
Look for round details embedded in existing pages as well as new reports or scripts. Keep batch
findings in Harness. Missing or damaged required evidence blocks PASS. Full projection
requires independent integration PASS and PM acceptance. Never save execution details to memory.

## Select the review branch

- PM assesses Light's independent-audit need at handoff by actual risk. Without a real need, do not dispatch
  QA or relabel local verification as PASS. Explicit review requests, mandatory project checks and actual
  risk may still require the single independent review; auditing Light does not force a Full plan or DAG.
- For an audit-only request, follow WORKFLOW's `Standalone read-only audit`: inspect requested
  source/contracts, standards and necessary evidence; return findings, conclusion and limitations,
  then stop. Honor explicit full/independent re-review and mandatory checks. Missing evidence is a
  limitation or blocker. Do not fabricate writers, BUILD_VERIFIED, Task Packs or implementation QA
  PASS, audit the report again, or activate projection/commit/memory closeout. Authorized fixes route
  through PM. For a code-review audit, prefer safe available native review without imposing
  implementation intake or records. Full and Light implementation acceptance that actually requires independent
  QA use the current-task-pack contract below.

Independently check [project standards](../xy-workflow/references/runtime-records.md#project-standards-reading) against the current scope. Record applicable rules and justified exclusions. For a separate schema 2 file handoff retain its `read-standards` and `review_details.project_read` contract.

Select applicable rules from managed built-in sources and actual project-specific leaves. Read/bind the
real SHA of a project index only when it exists. With no specific leaves and a missing index, use configured
paths/null fingerprints; create no GENERAL or empty index. At prototype stage, the design Agent performs
three self-checks and the user gives final confirmation. This Skill adds no independent prototype QA;
functional acceptance after production implementation still uses the single independent review below.

## Implementation acceptance

Final QA outcome: PASS | FAIL

After relevant Full Writers reach BUILD_VERIFIED, or Light completes required verification with independent
QA selected, PM dispatches only one `xy-qa` per QA task. Disjoint ordinary Full batches on Codex and Claude Code may run in parallel.
The integration Reviewer issues the final QA verdict. The PM decides request acceptance.
A new Reviewer receives only the current self-contained schema 2
task pack, without copying full PM/sibling conversations or forking parent history.
That same reviewer uses one code-review method in this order:

```yaml
qa_review_policy:
  owner: xy-qa
  max_active_reviewers: 1
  method_selection_order:
    - host-native-review
    - installed-code-review-skill
    - internal-xy-qa-procedure
  external_skill_selection: installed-and-capable-only
  superpowers_prompt: requesting-code-review/code-reviewer.md
  fallback_on_technical_unavailability_only: true
  findings_or_fail_do_not_trigger_fallback: true
```

Consult “Native review method” from the current host’s `platforms/<host>/references/pm-integration.md`. If the interactive entry delegates, check for an authorized foreground entry for this same Reviewer. [Verify the native review target](references/inputs.md#verify-the-native-review-target) against the PM’s frozen diff and retain the current model, reasoning effort and read-only permissions.

Otherwise select at most one host-exposed installed Skill proven code-review capable, read-only,
request-scoped and non-recursive. Do not scan personal Skill directories. The installed
`requesting-code-review/code-reviewer.md` prompt is allowed for this same reviewer; it does not enable
a named Superpowers reviewer or other Superpowers workflows. Internal fallback uses this pack's
procedure without an external review Skill.

Move forward only for a missing method, read-only launch failure, timeout, malformed output/unpinned
scope, unsafe mutation or recursive-delegation attempt. Record actual capability and earlier-method
unavailability in `review_method`; findings, disagreement and FAIL require PM-owned bounded rework,
not another method or reviewer. Reject mutated/unbound output and return any workspace change to PM;
do not silently restore files or accept stale evidence before continuing.

After a successful native review and scope check, the same Reviewer verifies findings against source and evidence and fills only uncovered requirements, standards, integration or specialist acceptance. Check these items even when native review returns zero findings. Select specialist and cross-stack checks from the actual changed paths, affected consumers and declared audit surfaces; retain every mandatory gate and report uncovered scope. Retain a reference to the native result. Do not repeat the whole general review in parallel or afterward.

`review-swarm` is an explicit high-risk escalation, never automatic fallback.
`review-and-simplify-changes` is allowed only in `review-only` mode for an explicitly requested
maintainability audit. Both must not enter the ordinary fallback chain. Feedback handling and bug
investigation are not code-review methods.

### Gather evidence by acceptance criterion

Read the complete current Task Pack. Check acceptance criteria, pinned paths, callers and declared audit surfaces. Use “Inputs” and “Current review scope” in the [input contract](references/inputs.md) for authority and “Scope, source and verification” and “Independent standards coverage” in [implementation acceptance](references/implementation-acceptance.md) for scope and rules.

Use `rule_ids`, `sections_or_queries` and indexes to locate applicable rules. Check all headings independently for omissions. For ordinary references, reuse inspected sections at the same canonical path and fingerprint across links. Read missing sections, dependencies and exceptions. Expand to full text if unclear. Recheck affected coverage when scope or source changes.

Use [standards candidates](../xy-workflow/references/runtime-records.md#current-session-protocol)
to locate rules in their current sources. Decide applicability from the actual reviewed files and
required gates. Check any reused [verification run](../xy-workflow/references/runtime-records.md#current-session-protocol)
against the current scope and environment. When inputs are only partially declared, independently
verify remaining dependencies and diagnostics. Keep original command results for PM verification.

| Question under review | Evidence source |
| --- | --- |
| Behavior, error handling, build or regression | Actual diff, callers, original Writer commands and complete log references. Locate the original rules through the [engineering standards entry](../xy-code-standards/SKILL.md#read-only-review-and-evidence) |
| Production UI or changed design standards | Each Writer’s actual route, runtime and accessibility evidence under [UI acceptance](references/ui-review.md). Locate applicable clauses through the [design standards entry](../xy-ui-design/SKILL.md#production-implementation-and-read-only-qa) |
| Plan or plan-authoring rules under review | The [reader comprehension check](../xy-plan/references/document-quality.md#check-what-a-reader-can-establish) and reviewed revision. For durable plans used only as feature authority, use the currently approved items, anchors and fingerprints |
| Missing host invocation or receipt evidence | Locate only the selected invocation section in the current host’s `pm-integration.md` or the current host receipt section in the input contract |

For long files or similar implementations, follow the [source evidence example](references/implementation-acceptance.md#inspect-source-by-symbol-and-line-range). Locate symbols first, then read each match, affected caller and necessary range. Expand applicable rules from the same source version, including conditions, exceptions and dependencies. Check neighboring sections and actual entry points for missing matches. Read full-contract sources consecutively to completion. Preserve evidence and outstanding checks for each [evidence batch](references/inputs.md#gather-evidence-in-batches).

When the plan itself is under review, reuse applicable existing checks from the [plan lifecycle](../xy-workflow/references/plan-lifecycle.md). Return scope ambiguity, conflicting status or missing authority to the PM. For acceptance claims, verify original approval, actual behavior and acceptance evidence. Directory inclusion or format validation cannot grant approval or PASS. Retain the same Reviewer and existing business confirmation.

<!-- workflow-contract: references/inputs.md -->
<!-- workflow-contract: references/implementation-acceptance.md -->

For production UI or changed design standards, read [UI review](references/ui-review.md). Review each production Writer projection in the QA pack’s `reviewed_ui_changes` and check UI and accessibility evidence from the actual runtime. Only `prototype_policy: required` triggers static prototype identity verification, design handoff and in-page contract review. For other production branches, check production behavior against this round’s frozen authority without rereading old prototypes.

<!-- workflow-contract: references/ui-review.md -->

For actual production Web browser evidence gaps, read the shared
[Web browser verification policy](../xy-build-verify/references/web-browser-verification.md) through
implementation acceptance. Load `xy-playwright` only for the relevant Web audit surface; no universal
third-party preload, extra reviewer, prototype automation or permission expansion.

## Return to PM

For C+ return the actual verdict, actionable findings and independent command
receipts. Follow [individual acceptance items](../xy-workflow/references/closeout.md#individual-acceptance-items)
for each production criterion. Report missing evidence as `UNCOVERED` with a null
`run_index` and specific `uncovered_reason`. Failed or uncovered criteria prevent PASS.
A fresh independent Reviewer assesses reworked delivery. The PM records the real
[review report](references/inputs.md#native-structured-handoff) and decides acceptance.

Example handoff for a standalone audit only.

```text
[Audit result] PASS | FAIL
[Scope] reviewed request closure and production modules/pages
[Contract checks] complete or specific failures
[Validation] exact commands, exit codes and complete-log references reviewed
[Skill evidence] skills_used / unavailable_required_skills / uncovered_audit_surfaces
[Blocking findings] none or actionable findings with severity, evidence and owner
[Recommended assignment] xy-* when rework is required
[Blocks completion] yes/no
```

```yaml
skill_evidence:
  skills_used: []
  unavailable_required_skills: []
  uncovered_audit_surfaces: []
```

List only Skills actually applied. Unavailable required Skills block PASS. Suggestions/nits remain
findings within PASS or blockers within FAIL, never a third outcome. Return FAIL to PM for rework.
