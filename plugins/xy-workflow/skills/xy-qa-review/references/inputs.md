## Inputs

For C+ on Codex or Claude use the [session handoff](../../xy-workflow/references/dispatch.md#session-handoff).
Require a fresh isolated read-only copy, the approved revision and complete acceptance criteria,
current standards and prototype references, dependency revisions, actual changes and Writer evidence.
Run the approved checks independently and follow [session closeout](../../xy-workflow/references/closeout.md#session-closeout).

### Ordinary Full batches

Verify the frozen scope and applicable dependencies for this task. Keep independent work
separate. Confirm interactions and integration across affected tasks before final delivery.

### New-project Foundation checkpoint

Check the approved foundation, actual runtime entry, shared dependencies and relevant pages
before dependent functionality. Record missing or unverified evidence as a blocking finding.

### Solution text and approval provenance

Verify the original decision and current revision, applicable acceptance criteria, prototype
references and actual implementation. Only the PM can resolve a missing business decision.

<a id="分批取证"></a>

## Gather evidence in batches

Group each batch around one or more related acceptance criteria. In frozen changed paths, use the [source evidence example](implementation-acceptance.md#inspect-source-by-symbol-and-line-range) to locate symbols, callers and necessary ranges. Assess each item with actual commands, exit codes and log locations. Verify relevant original rules, exceptions and context under the [controlled reading contract](../../xy-workflow/references/runtime-records.md#read-required-long-documents-completely). Record the path-to-rule mapping for the batch and flag applicable omitted rules and their basis to the PM.

In the original task handoff, tell the PM which items are verified, where the evidence is (version, rule, path/lines, command and log), what remains and where to look next. The PM may retain progress there. As context fills, stop opening sources and hand off verifiable progress first. A summary does not free context. Once sufficient capacity is available, the same Reviewer resumes, reusing conclusions matching current scope and fingerprints and restoring lost originals still needed. Apply the existing FAIL contract to hard evidence gaps. Neither batch handoff nor host termination produces a final receipt.

## Current review scope

Inspect the approved session task, actual files, dependencies, git baseline, current state,
acceptance criteria and evidence. Keep scope and original diagnostic records even when
a finding is independent of a single path.

## Verify memory evidence on demand

- when the PM actually ran on-demand start retrieval and the recalled claims affect this request,
  the resulting `memory_context` returned by `xy-project-memory`:

  ```yaml
  memory_context:
    provider: agentmemory | docs-fallback
    fallback_reason: null | provider-unavailable | project-isolation-unavailable
    project_id: <memory.project_id>
    filter_enforced: true | false
    capability_evidence: []
    query_scope: []
    memory_ids: []
    provenance_refs: []
    document_refs: []
    stale_or_conflicting: []
  ```

## Skills and audit surfaces

- the task's specialist policy fields, directly inside `task`:

  ```json
  {
    "required_skills": [],
    "audit_surfaces": []
  }
  ```

  Record only actually applied Skills in `skill_evidence.skills_used`. For PASS, match every identifier explicitly required by the current pack and keep `unavailable_required_skills` empty. Declared `standards-conformance`, `ui` and `accessibility` are mandatory audit surfaces. For PASS, `uncovered_audit_surfaces` must exclude those surfaces. Production UI Writer projections require both `ui` and `accessibility` in the QA pack. Report supplemental coverage gaps on other surfaces and continue the base review when an optional Skill is absent.

## Review method evidence

<a id="核对原生审查目标"></a>

### Verify the native review target

Read the current delivery and compare actual changed paths, inputs, revisions and diff with
the review target. Include uncommitted files and prior user edits when establishing scope.
Verify the native tool is bound to this exact target.

For ordinary Full work with `freeze_qa_scope` complete, the PM or Reviewer may compare the candidate directly with `task.qa_scope_ref` and `task.qa_scope_fingerprint` and reuse the result in the original handoff. In the example, `plugin` is the current plugin root, `project` the project root, `qa_task_pack` the original QA pack and `candidate` a candidate JSON file outside the project. Replace commit-range placeholders with full commit IDs.

```json
{"kind":"commit-range","repository":".","base_revision":"<base>","head_revision":"<head>"}
```

```sh
bash "$plugin/lib/python_runtime.sh" -B -X utf8 "$plugin/plugins/source_pack.py" \
  helper --project "$project" lib/delivery/qa_handoff_cli.py compare-target \
  --task-pack "$qa_task_pack" --input "$candidate"
```

If the entry reads all uncommitted changes in the current repository, the candidate is `{"kind":"uncommitted","repository":"."}`. The comparison checks whether a single Git target covers the entire frozen scope. For checkpoints using another scope contract, check the original contract, actual diff and host input directly.

| Diagnostic result | Reviewer action |
| --- | --- |
| `match` | Revision, paths and patch bytes match. Verify the host actually uses that target. Retain review output and scope evidence before and after the call. |
| `not-representable` | The target omits or includes extra changes. Check for more precise target options on the current entry. |
| `needs-evidence` | Fill the stated gap, for example by reading an independent request patch to distinguish pre-existing changes in the same file. |

When all available targets fail to isolate the request diff, record `fallback_reason: missing` and refer `capability_evidence` to concrete candidates and included or omitted changes. Follow the original method order to the next method that can read the exact diff. Return to the PM for evidence if the request diff itself cannot be reconstructed.

After execution, discard the result and record `malformed-output` if inputs changed or the output cannot be bound to the target. If the tool modified the workspace, return to the PM under `unsafe-mutation`. Record the native method and `fallback_reason: null` only after actual review and verification of both scope and result.

- the single reviewer's selected-method evidence:

  ```yaml
  review_method:
    selected: host-native-review | installed-code-review-skill | internal-xy-qa-procedure
    external_skill: null | <host-exposed installed code-review Skill identifier>
    capability_evidence: [<actual-capability-and-execution-evidence-reference>]
    fallback_reason: null | missing | launch-failed | timeout | malformed-output | unsafe-mutation | recursive-delegation
    scope_ref:
      repositories:
        - path: . | <nested-repository-path>
          base_revision: <fixed-base>
          head_revision: <fixed-head>
          diff_fingerprint: <64-lowercase-hex-sha256>
          changed_paths: []
  ```

- Every `review_method` field shown above is required. `selected` accepts only the three listed
  methods. `external_skill` is a non-empty host-exposed Skill identifier only for
  `installed-code-review-skill`; it is `null` for native/internal methods. `capability_evidence`
  is a non-empty list of unique non-empty evidence references for every selected method.
  Native selection requires `fallback_reason: null`; either later method requires one listed
  technical reason and evidence explaining the preceding methods' unavailability. An unpinned
  response is `malformed-output`, not permission to shrink the request scope. Method findings/FAIL
  never qualify as a fallback reason. The handoff validator checks these shapes and combinations;
  PM/QA still inspect the referenced execution, permissions, model/effort and actual scope. Valid
  strings do not prove that a command ran or that a capability was available.

## Coverage by path and rule

- an internal standards coverage record for PM validation. QA derives applicable rules independently
  from the registered built-in sources, optional existing project index and actual changed paths; `task_pack_rule_ids` records what PM dispatched:

  ```yaml
  standards_policy_coverage:
    index_path: <standards_contract.index_path>
    root: <standards_contract.root>
    index_fingerprint: <standards_contract.index_fingerprint>
    task_pack_rule_ids: []
    required_engineering_rule_ids: []
    required_design_rule_ids: []
    path_checks:
      - path: <fixed changed path>
        applicable_rule_ids: []
        reason: <why these rules apply or why none apply>
    rule_checks:
      - rule_id: <stable-rule-id>
        source_path: <standards leaf path>
        source_fingerprint: <64-lowercase-hex-sha256>
        source_anchor: <heading-or-rule-anchor>
        domain: engineering | design
        severity: hard | advisory
        disposition: pass | fail | not_applicable
        affected_paths: []
        evidence_refs: []
        exception_ref: ""
  ```

Do not substitute the root prototype index, task summary, recalled memory, claimed result, or
potential Skill match for applicable design authority, current source, and real logs.

## Bound Reviewer decisions

Review independently in the exact isolated directory. Compare the approved intent, actual
output and all relevant dependencies. Check applicable rules and acceptance targets against
actual evidence. Keep findings and any uncovered checks visible, with severity and ownership.
Never modify the reviewed copy, fabricate a missing check or accept a different revision.

## Fixed receipt construction

Preserve each actual native command and corresponding result, including order and actor.
Follow [session closeout](../../xy-workflow/references/closeout.md#session-closeout)
for the PM's transcript preservation and current marker. Reusing another actor's evidence
or omitting required checks blocks acceptance.

For a separate schema 2 file handoff only, use the following procedure. Never substitute
a composed file for a C+ native session receipt or treat a template as actual evidence.

When an ordinary background Reviewer lacks native structured output, retain the same review method. The original Reviewer supplies the current pack’s original-byte SHA-256, final judgment and verified evidence in the handoff. Use the original message channel for read-only review. Use a designated handoff location only when the task and host authorize writes there. Shell redirection is subject to the same restrictions. The PM verifies the sender instance and current native invocation and passes the original judgment to the fixed `compose` command. The carrier only transports the result. It must not choose conclusions, classify paths or add evidence for the Reviewer. No one-off Python, shell or other assembly script is needed.

This static file-mode example illustrates a completed review with one frozen rule and an external
log. It does not authorize a verdict or accept bound `verification_runs`. For those runs follow
[bound Reviewer decisions](#bound-reviewer-decisions). Replace all example values with verified facts.

```json
{
  "task_pack_sha256": "<original pack SHA-256 verified by this Reviewer>",
  "audit_result": "PASS",
  "review_method": {"selected": "host-native-review", "capability_evidence": ["<actual read-only review execution record>"]},
  "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [], "uncovered_audit_surfaces": []},
  "review_details": {"findings": [], "verification": [
    {"command":"<actual command>", "exit_code":0, "log_ref":"<complete log reference>"}
  ]},
  "path_groups": [{"paths": ["services/api.py"], "rule_ids": ["eng-source-boundary"], "reason": "External requests enter the service here."}],
  "rule_groups": [{"rule_ids": ["eng-source-boundary"], "severity": "hard", "disposition": "pass", "evidence_refs": ["<pinned services/api.py line range and relevant test location>"]}]
}
```

- Preserve current receipt fields `review_method`, `skill_evidence` and `review_details`. If the pack contains `task.qa_scope_ref`, `review_method.scope_ref` may be omitted. Otherwise the Reviewer supplies the complete actual review scope.
- Every frozen path appears explicitly once in `path_groups` and every rule under review once in `rule_groups`. Group paths only when applicable rules and rationale match. Group rules only when findings and direct evidence match. For a path with no applicable rules, give empty `rule_ids` and explain. For `not_applicable`, supply `not_applicable_reason`. Use the original rule’s `severity` for project rules and `source_anchor` for locations without rule IDs. For an applicable omitted rule, supply actual `source_path`, `source_fingerprint` and applicability evidence and return FAIL to the PM with a blocking finding.
- The PM saves the complete expanded receipt directly to a new internal candidate file. Send the digest, evidence locations, command exit status and result path in the conversation. In the authorized handoff directory, use unused filenames for the commands below. `set -C` prevents overwriting an existing regular file.

```bash
(
  set -C
  bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/delivery/qa_handoff_cli.py compose \
    --task-pack "${qa_task_pack:?set current complete QA task pack}" --input "${qa_decisions:?set original Reviewer final decisions}" > "${qa_candidate:?set unused candidate receipt path}"
)
```

Without `--input`, an authorized carrier can supply the same judgment via stdin. Exit 0 means the receipt can be checked with existing `validate`. Read the actual decision from `audit_result`. Failures, drafts, host errors or text unattributable to the original Reviewer cannot replace a valid receipt. If evidence cannot support PASS, the original Reviewer returns an evidence-backed blocking finding. While judgment is incomplete or the command rejects input, the PM keeps QA pending. If native structured invocation was attempted but failed, was canceled or returned incomplete output, follow original host rules without repackaging it as an ordinary judgment.

## Native structured handoff

For a C+ review, send findings before the final acknowledgment. On success return the
required `SKILL_EVIDENCE` JSON line followed by `PASS MARKER`. On failure return
`FAIL MARKER`. Use the current supplied marker. The PM verifies the binding, immutable
scope and native results. All post-review documentation remains PM-owned.
