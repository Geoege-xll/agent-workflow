---
name: xy-qa-review
description: Accept build-verified request-scoped implementation using native code review first and project-specific QA checks, or deliver an explicitly requested standalone read-only audit.
---

<!-- agent-workflow-pack:managed-skill -->

# xy-qa-review

Relative links navigate the discovered Skill. When resolving with `source_pack.py resource` or paging with `helper` and `lib/documents/context_read.py`, use canonical paths in the verified package, such as `platforms/shared/skills/xy-qa-review/references/inputs.md`. For another Skill, use its canonical path under `platforms/shared/skills/`.

Use the latest complete PM-issued scope and acceptance. A saved plan helps recover an actual gap;
it is not approval or completion evidence. Acknowledge scope replacements before returning a result,
reuse unaffected valid evidence, and never apply an old-scope PASS to a revised request.

QA is independent, read-only and request-scoped. It does not edit production code, direct implementers,
create a Markdown QA report, or declare the project complete to the user.
QA must not generate screenshots or dispatch another reviewer. Communicate only with the PM.

For implementation acceptance, check each Writer's actual self-review, current revision, delivered
files, affected consumers and original logs. On Codex and Claude Code follow the verified delivery's
`qa_guidance`. Use `read_standards`, then `check_writer` for
[`check-verification --writer-evidence --summary`](../xy-workflow/references/runtime-records.md#review-writer-evidence)
to locate current checks. Expand details as needed. `matched` covers only declared inputs.
For `review_required`, trace undeclared dependencies. For `recheck_required`, isolate the gap.
Reuse valid coverage. Only run a necessary, authorized read-only check registered on **this QA task**.
Use [bound Reviewer decisions](references/inputs.md#bound-reviewer-decisions) for evidence, grouping,
blocking findings and `compose`. Return unmet mandatory evidence to the PM. Only the independent Reviewer
issues the verdict, including after any limited PM execution.

Use [`evidence-view`](../xy-workflow/references/runtime-records.md#request-evidence) to recover
the original run, log and selected outputs for the same project, PM, request, task and revision.
Check document additions and edits against the adapter, original baseline and write scope.
Look for round details embedded in existing pages as well as new reports or scripts. Keep batch
findings in Harness. Missing or damaged required evidence blocks PASS. Only the final integration
verdict can authorize Full acceptance projection. Never save execution details to memory.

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

Before review of a managed delivery, independently obtain the [project reading](../xy-workflow/references/runtime-records.md#project-standards-reading) with `read-standards`. Check every relevant rule against the current scope, record exclusions and bind `review_details.project_read` for PASS.

Select applicable rules from managed built-in sources and actual project-specific leaves. Read/bind the
real SHA of a project index only when it exists. With no specific leaves and a missing index, use configured
paths/null fingerprints; create no GENERAL or empty index. At prototype stage, the design Agent performs
three self-checks and the user gives final confirmation. This Skill adds no independent prototype QA;
functional acceptance after production implementation still uses the single independent review below.

## Implementation acceptance

Final QA outcome: PASS | FAIL

After relevant Full Writers reach BUILD_VERIFIED, or Light completes required verification with independent
QA selected, PM dispatches only one `xy-qa` per QA task. Disjoint ordinary Full batches on Codex and Claude Code may run in parallel.
Only the integration Reviewer decides final request acceptance. A new Reviewer receives only the current self-contained schema 2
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

First read “Native review method” in the current host’s `platforms/<host>/references/pm-integration.md`. If the interactive entry would delegate to another Agent, check whether the same Reviewer can use an authorized foreground entry. Before using it, [verify the native review target](references/inputs.md#verify-the-native-review-target): confirm that the diff it will actually read matches the PM’s frozen request diff and retain the current model, reasoning effort and read-only permissions.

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

After a successful native review and scope check, the same Reviewer verifies findings against source and evidence and fills only uncovered requirements, standards, integration or specialist acceptance. Check these items even when native review returns zero findings. Retain a reference to the native result. Do not repeat the whole general review in parallel or afterward.

`review-swarm` is an explicit high-risk escalation, never automatic fallback.
`review-and-simplify-changes` is allowed only in `review-only` mode for an explicitly requested
maintainability audit. Both must not enter the ordinary fallback chain. Feedback handling and bug
investigation are not code-review methods.

### Gather evidence by acceptance criterion

Read the complete current Task Pack. Independently identify required rules and evidence from acceptance criteria, every pinned changed path, its affected callers and declared audit surfaces. Start with `rule_ids`, `sections_or_queries` and existing indexes, and check for applicable rules the pack omitted. Bind identity and authority using “Inputs” and “Current pack and scope” in the [input contract](references/inputs.md). Check pinned scope, verification and rules under “Scope, source and verification” and “Independent standards coverage” in [implementation acceptance](references/implementation-acceptance.md). Expand other sections when their conditions apply.

Use [standards candidates](../xy-workflow/references/runtime-records.md#qa-standards-preflight)
to locate rules in their current sources. Decide applicability from the actual reviewed files and
required gates. Check any reused [verification run](../xy-workflow/references/runtime-records.md#verification-runner)
against the current scope and environment. When inputs are only partially declared, independently
verify remaining dependencies and diagnostics. After deciding findings and the result, provide
accepted run references to `compose` with the explicit path and rule groups. The PM still settles
the saved receipt with the same Reviewer's native completion.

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

Return one concise task handoff to PM:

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

List only Skills actually applied; unavailable required Skills block PASS. Suggestions/nits remain
findings within PASS or blockers within FAIL, never a third outcome. Return FAIL to PM for rework.
Before accepting PASS, PM validates the internal `review_method.scope_ref` and
`standards_policy_coverage` using
`bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/delivery/qa_handoff_cli.py validate --input <qa-handoff.json> --task-pack <current-qa-task-pack.json>`.
Review the [frozen checkpoint](references/inputs.md#ordinary-full-batches) in each delivery.
Only final request PASS with a current receipt lets Full enter `QA PASS -> controlled-document projection -> PM commit assessment -> memory closeout -> final report`. Light performs its actually selected audit and closeout assessment.
Keep raw records internal and stop after valid acceptance; ordinary closeout does not trigger another audit.

Results use schema_version:2 and handoff_ref to bind the current QA pack's request_id, task_id, agent_alias,
actual agent_ref and task_pack_sha256. Both validate/extract require current --task-pack; old formats,
identities or old-pack PASS are rejected. The same Reviewer checks rework deltas under the current complete
pack. Stop after valid PASS; close natively or retire after PM accepts evidence and the necessary feedback
window ends. Retirement does not prove physical erasure or lock release.

When the same authorized invocation supports structured output, obtain the final receipt through [native structured handoff](references/inputs.md#native-structured-handoff). For bound run evidence use the same Reviewer's `qa_guidance.compose`. For a file-only handoff without such runs the PM can transport the Reviewer's original decisions under [fixed receipt construction](references/inputs.md#fixed-receipt-construction). Validate an existing complete schema 2 receipt directly. Unfinished batches remain pending.
