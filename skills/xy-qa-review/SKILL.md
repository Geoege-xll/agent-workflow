---
name: xy-qa-review
description: Accept build-verified request-scoped implementation using native code review first and project-specific QA checks, or deliver an explicitly requested standalone read-only audit.
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-qa-review

Check the approved revision, actual changes, immutable inputs and original command receipts together. Return all known missing evidence in one handoff to the PM. End the turn when blocked. After a supplement, recheck the affected scope and rerun the bound verification before reporting PASS.

Relative links navigate the discovered Skill. When resolving with `source_pack.py resource` or paging with `helper` and `lib/documents/context_read.py`, use canonical paths in the verified package, such as `platforms/shared/skills/xy-qa-review/references/inputs.md`. For Skill activation and evidence, follow the bound file paths. When you use a supplemental built-in Skill, use the entry template supplied by the current bound activation and read the full entry in its own call before use. Without that template, resolve the entry from the same verified package: `skills/<name>/SKILL.md` in an installed package, or the corresponding managed/selected source entry in a source checkout. Do not replace the bound runtime path with a host catalog or another installation. Reading a shared reference or source copy alone cannot establish a packaged Skill read.

Use the latest complete PM-issued scope and acceptance. A saved plan helps recover an actual gap;
it is not approval or completion evidence. Acknowledge scope replacements before returning a result,
reuse unaffected valid evidence, and never apply an old-scope PASS to a revised request.

QA is independent, read-only and request-scoped. It does not edit production code, direct implementers,
create a Markdown QA report, or declare the project complete to the user.
QA must not generate screenshots or dispatch another reviewer. Communicate only with the PM.

When Codex supplies a bound review packet, read it once after mandatory Skill reads.
Match the marker, workspace and approved revision. Use its index to inspect original
receipts and implementation, retaining all independent checks. Ask for any missing
material. The packet cannot approve work or replace a command receipt.

For long ordinary references, locate the linked headings first, including the native review method in the host guide. Read complete applicable sections, prerequisites and exceptions once per current version. Expand whenever scope changes or coverage is incomplete. Preserve explicit full-read requirements and use full text if uncertain.

For implementation acceptance, check each Writer's actual self-review, current revision, delivered
files, affected consumers and original logs. For C+ follow [session closeout](../xy-workflow/references/closeout.md#session-closeout).
Read the actual approved standards and compare each delivered repository against the
bound scope. Run all approved commands independently in order. Give the PM findings
and evidence before the required two-line success response. Never infer acceptance from
the terminal marker alone. See [fixed receipt construction](references/inputs.md#fixed-receipt-construction)
for evidence rules. Only a separate schema 2 file handoff uses the file-mode example.
Use [bound Reviewer decisions](references/inputs.md#bound-reviewer-decisions) to assess
scope, evidence and blocking findings. Only the independent Reviewer issues the verdict.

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

For a schema 2 managed delivery, independently obtain the [project reading](../xy-workflow/references/runtime-records.md#project-standards-reading) with `read-standards` before review. Check every relevant rule against the current scope, record exclusions and bind `review_details.project_read` for PASS.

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

After a successful native review and scope check, the same Reviewer verifies findings against source and evidence and fills only uncovered requirements, standards, integration or specialist acceptance. Check these items even when native review returns zero findings. Select specialist and cross-stack checks from the actual changed paths, affected consumers and declared audit surfaces; retain every mandatory gate and report uncovered scope. Retain a reference to the native result. Do not repeat the whole general review in parallel or afterward.

`review-swarm` is an explicit high-risk escalation, never automatic fallback.
`review-and-simplify-changes` is allowed only in `review-only` mode for an explicitly requested
maintainability audit. Both must not enter the ordinary fallback chain. Feedback handling and bug
investigation are not code-review methods.

### Gather evidence by acceptance criterion

Read the complete current Task Pack. Independently identify required rules and evidence from acceptance criteria, every pinned changed path, its affected callers and declared audit surfaces. Start with `rule_ids`, `sections_or_queries` and existing indexes, and check for applicable rules the pack omitted. Bind identity and authority using “Inputs” and “Current pack and scope” in the [input contract](references/inputs.md). Check pinned scope, verification and rules under “Scope, source and verification” and “Independent standards coverage” in [implementation acceptance](references/implementation-acceptance.md). Track inspected ordinary sections by source version and heading or line range; reuse that coverage across the linked input, acceptance and host guides instead of restarting each guide. Read missing or changed sections and expand when their conditions apply. This does not replace the complete current Task Pack, required full Skill reads, independent checks or original command evidence. If applicability or section boundaries are unclear, read the full reference. Independent, already-authorized ordinary-reference reads may share one round; inspect each result separately, keep dependencies sequential and preserve tool restrictions and separate activation, required Skill entry and acceptance-command native evidence.

Ordinary-reference coverage follows the canonical source path and current fingerprint, not the number of incoming links. The engineering entry, input contract and acceptance guide may point to the same `xy-code-standards/references/rules.md`; reuse complete applicable clauses already inspected at that fingerprint and locate missing rule IDs or headings instead of rereading the entire rules file at each link. Independently inspect current rule headings for omissions and expand conditions, exceptions and dependencies. Fingerprinting alone, a summary or a prior PASS cannot establish reading coverage. Scope or source changes invalidate affected coverage; ambiguous applicability falls back to the full reference. This reuse never replaces required full Skill entries, the complete Task Pack, independent verification or original receipts.

Use [standards candidates](../xy-workflow/references/runtime-records.md#current-session-protocol)
to locate rules in their current sources. Decide applicability from the actual reviewed files and
required gates. Check any reused [verification run](../xy-workflow/references/runtime-records.md#current-session-protocol)
against the current scope and environment. When inputs are only partially declared, independently
verify remaining dependencies and diagnostics. Keep the original native command events for independent verification by the PM.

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
For C+ deliver these findings before the terminal acknowledgment. Execute all approved
checks independently in the final result turn. Follow [session closeout](../xy-workflow/references/closeout.md#session-closeout)
for the exact PASS or FAIL marker and original evidence. A fresh Reviewer must assess each
reworked delivery. No earlier result, PM check or terminal message alone establishes acceptance.

For an existing full QA handoff bundle, use `lib/delivery/qa_handoff_cli.py validate` to check its structure. C+ requires current native session-review evidence even if an older bundle validates.
