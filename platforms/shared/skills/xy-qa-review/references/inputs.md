## Inputs

Receive only the current self-contained schema 2 QA pack: `schema_version: 2`, this task's `task`, necessary
applicable standards, approval/UI authority, current review scope and evidence. The task includes
workflow_level, module, role, agent_alias, instance_policy:fresh, context_policy:handoff_only and actual
agent_ref. A new Reviewer must not inherit/copy full PM or sibling history. Full retains request-closure
audit. Light requires no Full graph, but selected independent QA still needs current identity/evidence binding.

### Ordinary Full batches

Check all `qa_checkpoint.writer_ids` in the delivered scope, including prerequisites. For
`kind: batch`, review the exact frozen diff, authority, self-reviews and original evidence.
Keep independent additions outside this signed delivery. Return the formal result to the PM.
When scope grows during a frozen request review even its PASS can settle only as a batch.
Disjoint batches may run in parallel. Each generated batch task has its own read-only Reviewer. Preserve its original ID for rework.
Only the unique request Reviewer performs final review. At that stage verify the complete current
closure, interactions and integration, reusing still-valid evidence and rechecking affected inputs.
Never combine partial verdicts into final acceptance.

### New-project Foundation checkpoint

A new-project Foundation request uses the same QA node and original native Reviewer twice:
first its graph-derived `qa_checkpoint.kind: foundation` closure, then `kind: request` for the full writer
closure. The pack carries `qa_checkpoint.writer_ids` and `qa_checkpoint_fingerprint`; never self-select a
subset or treat a Foundation PASS as final request acceptance. `qa_scope` remains `request`. PM accepts
the first validated current-byte PASS through exclusive `accept_foundation`; QA returns to `DECLARED`
with its identity intact. PM checks actual native completion separately, then resumes this same Reviewer
for final request review through `accept_request`. Old/mixed checkpoint packs, missing UI/standards
scope and changed Foundation evidence fail acceptance. Existing three-round recovery limits apply to
this same request; no second Reviewer or business approval is added.

### Solution text and approval provenance

When a relevant Writer declares a solution, ordinary Full and Foundation QA packs include `reviewed_solution_decisions`. Each item lists `request_id`, decision `id`, original `content`, `writer_ids` and `approval_gate`. Writers in the same request sharing identical text use one entry. Stage packs include only adopters in that stage. The final pack covers the full request closure.

The Reviewer checks the exact gate in the original graph’s `approved_gates` and verifies actual behavior. When `source_ref` exists, use it to check the user response recorded by the PM. Older graphs may retain only an approval gate bound to the request, ID and text. If acceptance requires the user’s exact words and evidence is missing, report that gap to the PM. Only a PM with evidence may record user message provenance.

Independently run `task_graph_cli.py verify-solution-scope --input <QA-pack> --source <Full-graph-or-single-Light-Writer-pack>` to verify content, approval gates and adopters and return both original file digests. For Light independent review, the PM uses `task_graph_cli.py task --input <Light-QA-pack> --source <same-request-Light-Writer-pack>` to export the same entries with associated `approved_gates` and `solution_approval_sources`. Any recorded `source_ref` must match the gate mapping. Legacy packs remain readable. Supply missing required material from the current source.

<a id="分批取证"></a>

## Gather evidence in batches

Group each batch around one or more related acceptance criteria. In frozen changed paths, use the [source evidence example](implementation-acceptance.md#inspect-source-by-symbol-and-line-range) to locate symbols, callers and necessary ranges. Assess each item with actual commands, exit codes and log locations. Verify relevant original rules, exceptions and context under the [controlled reading contract](../../xy-workflow/references/runtime-records.md#read-required-long-documents-completely). Record the path-to-rule mapping for the batch and flag applicable omitted rules and their basis to the PM.

In the original task handoff, tell the PM which items are verified, where the evidence is (version, rule, path/lines, command and log), what remains and where to look next. The PM may retain progress there. As context fills, stop opening sources and hand off verifiable progress first. A summary does not free context. Once sufficient capacity is available, the same Reviewer resumes, reusing conclusions matching current scope and fingerprints and restoring lost originals still needed. Apply the existing FAIL contract to hard evidence gaps. Neither batch handoff nor host termination produces a final receipt.

## Current pack and scope

- approved task contract, request dependency closure, and exact owned paths;
- For affected tasks declaring a material solution, verify current request, decision ID, text, actual approval authority and implementation behavior. A prototype waiver or visual approval affects only page authority. Return undecided or changed solutions to the PM.
- exact diff for delivered files and any verified non-file outcomes, with actual sources and inputs;
- implementer evidence summaries and resolvable complete-log references;
- applicable built-in sources bound to current fingerprints, the project-specific standards index when
  present, and non-skip controlled_document_access sources/leaves selected by the task pack. With no specific
  leaves and a physically absent index, use configured paths + null fingerprint; do not omit built-in rules
  or generate an empty index for QA. Non-UI implementation contributes engineering leaves,
  production UI contributes engineering and design leaves, and prototype design contributes design
  leaves. Missing, `skip`, stale, or incomplete authority is FAIL; QA must not preload every
  `project.yaml` -> `docs.*` document to repair a broken task pack;
- for `UI-Conformance`, the frozen `ui_change` record and every resolvable
  `design_authority_refs` entry; for a design-change route with `prototype_policy: required`, the
  scope-bound `prototype_decision`, designer's complete verification handoff, every approved
  concrete page path and verified fingerprint, and the exact in-page contract
  (`Page design and interaction contract`); for `waived_by_user`, the same scope-bound
  `prototype_decision`, frozen approved requirements, and any applicable non-prototype authority;

For `task.qa_scope_ref.writer_outcomes`, check every bound Writer's current verification and original
runs against the approved goal. For `no_change`, verify the reason and the behavior demonstrated.
For `operation`, verify authority, distinct observed `before` and `after` states and the actual
`result`. Check that owned files still match the issuance baseline. Never repeat a mutation for QA.
In a mixed request review all repository changes and these outcomes together. Include each
`reviewed_paths` entry in path coverage, separate from `changed_paths`. For an operation with no
reviewed paths, [identify the exact outcome](#pathless-findings). Keep [verified runs](../../xy-workflow/references/runtime-records.md#verification-runner)
in the same handoff.

### Pathless findings

When a Full Writer's frozen `outcome.reviewed_paths` is empty, give each blocking issue its own
finding with that Writer's `owner_role`. In `evidence_refs`, identify exactly one
`task.qa_scope_ref.writer_outcomes` row by its `verification` or one of its `runs`.
For example, use `verification-run:<run.path>@<run.sha256>` with the exact frozen values.
A log alone or a rule ID cannot locate the Writer. In a mixed review, cite the affected file
in a separate finding. Never combine a file and a pathless outcome or two outcomes in one finding.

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

Read the frozen scope in the current QA pack. For file changes, identify which parts of the actual diff belong to this request. A Git comparison alone cannot cover non-file outcomes. Use host guidance to confirm the available entry point, permissions and exact input it will read.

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

## Schema 2 result binding

The QA result must declare top-level `schema_version: 2` and include:

```yaml
handoff_ref:
  request_id: <current-QA-pack-task-request_id>
  task_id: <current-QA-pack-task-id>
  agent_alias: <current-QA-pack-task-agent_alias>
  agent_ref: {host: <actual-host>, agent_id: <actual-native-id>}
  task_pack_sha256: <SHA-256-of-the-complete-current-QA-pack-bytes>
```

Both `validate` and `extract` require `--task-pack`. CLI checks request, task, alias, native identity, SHA
and existing scope/standards semantics against the current pack. It rejects old formats, identity mismatches
and old-pack PASS. A valid pack SHA/structure does not prove actual review execution, model reading or read-only
tools; PM/QA still verify real evidence. Retain no fallback for old handoffs. An executing QA pack must bind
an actual RUNNING／QA, non-retired xy-qa task. After PASS, preserve that original pack and byte SHA as
acceptance grounds. A graph entering QA_PASSED needs no re-export, and old results must not be rebound to
a re-exported pack. Only scope/standards changes require an updated complete pack, delta review by the
original Reviewer and a new result bound to that pack, retaining still-valid conclusions.

## Bound Reviewer decisions

For Codex and Claude Code implementation QA, use the current verified `qa_guidance` on the original
instance. Follow `transport` on every command. Keep the original source, project and all four IDs.
Use these steps without reading Harness implementation files to infer command options.

1. Run `read_standards`. Follow [reading and exclusions](../../xy-workflow/references/runtime-records.md#project-standards-reading).
   Omit `project_read` for `no_project_index`. Check the applicable built-in clauses separately.
2. Run `check_writer`. Omit `--summary` for command and log references. Inspect the actual diff,
   inputs, environment, callers, original output and exit. Reuse `matched` checks after confirming
   coverage. For `review_required`, trace undeclared dependencies first. For `recheck_required`,
   isolate the affected check and report missing or stale evidence. Preserve unaffected coverage.
3. Follow `supplement` only for a concrete gap or mandatory check. A QA task without its own
   `verification_commands` cannot run a check. Never copy a Writer plan or use `--changed-path`,
   `--outcome` or `--reason`. Return required execution outside the plan or read-only scope to PM.
4. Supply your own JSON decisions to `compose` via `--input`. The suggested `decision_file` grants
   no write permission. Use an unused authorized handoff location, changing the input path if
   needed. Without write access, send your exact decisions through the original channel for PM
   staging and use that file on this same instance. Never substitute a manual `--task-pack`.

The following describes the input shape. Replace every placeholder with independent observations.
The helper resolves the **formal** pack digest. If supplied, `task_pack_sha256` must equal
`settlement_pack_sha256`, which can differ from the complete Light evidence pack digest.

```json
{
  "audit_result": "<PASS or FAIL>",
  "review_method": {"selected":"<actual method>", "capability_evidence":["<execution reference>"]},
  "skill_evidence": {"skills_used":["<actual skill>"], "unavailable_required_skills":[], "uncovered_audit_surfaces":[]},
  "verification_runs": [{"path":"<check.evidence.path>", "sha256":"<check.evidence.sha256>"}],
  "review_details": {
    "project_read":{"sha256":"<own final reading SHA>", "excluded":[]},
    "findings":[], "verification":[],
    "acceptance":[{"writer_id":"<Writer>", "platform":"<platform>", "requirement":"<exact requirement>",
                   "state":"<scenario>", "observed":"<actual result>", "run_sha256":"<evidence.sha256>"}]
  },
  "path_groups":[{"paths":["<project-relative path>"], "rule_ids":["<rule>"], "reason":"<applicability>"}],
  "rule_groups":[{"rule_ids":["<rule>"], "disposition":"<pass, fail or not_applicable>", "evidence_refs":["<direct evidence>"]}]
}
```

- Use the first available method. `host-native-review` requires null or omitted `fallback_reason`.
  For `installed-code-review-skill` or `internal-xy-qa-procedure` include evidence for earlier
  unavailable methods and one actual `fallback_reason` from `missing`, `launch-failed`, `timeout`,
  `malformed-output`, `unsafe-mutation` or `recursive-delegation`. Only the installed method takes
  a nonempty `external_skill`. Supply complete `scope_ref` if the task lacks frozen `qa_scope_ref`.
- Classify each reviewed path once, including repository prefixes. Group only identical rules
  and reasons. Include each reviewed rule once with matching evidence. For project rules give
  `severity` (`hard` or `advisory`). For `not_applicable`, give `not_applicable_reason` and map no
  paths to that rule. For omitted applicable rules add `source_path`, `source_fingerprint` and
  return FAIL. Record unavailable required Skills and uncovered surfaces explicitly.
- For `verification_runs` use distinct, verified `writers[].checks[].evidence` or own run `evidence`.
  Leave `verification` empty for those runs. The helper checks originals and adds log entries.
  Omit `verification_runs` if none can be cited. PASS requires all [acceptance targets](../../xy-workflow/references/runtime-records.md#cross-platform-acceptance)
  with actual observations, including applicable UI evidence.
- For FAIL include at least one actionable blocker in `review_details.findings`. Use P0–P3,
  `pm` or the responsible Writer role, direct evidence and the required correction. For example,
  when the required runtime log is actually unavailable, identify the affected target and evidence
  request. Omit unsupported acceptance rows. Do not invent a successful run.

```json
{"severity":"P1","blocking":true,"detail":"<target and missing mandatory evidence>",
 "evidence_refs":["<original failed check or diagnostic>"],"owner_role":"pm",
 "next_step":"<specific evidence to recover or verification to dispatch>"}
```

On exit 0 preserve the complete stdout bytes as the formal receipt at an authorized handoff
location. Return its SHA-256 and actual `audit_result`. An accepted FAIL still blocks completion.
On rejection retain stderr, keep QA pending and resolve the input or authority gap with the PM.

<a id="固定回执构造"></a>

## Fixed receipt construction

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

<a id="原生结构化交接"></a>

## Native structured handoff

When the current host's available, authorized QA invocation supports a schema, first obtain this pack's
current QA handoff JSON Schema with `qa_handoff_cli.py schema --task-pack PACK` and pass it to that
same native QA call. The pack selects the strict shape including `writer_outcomes` when present.
Do not add a model call merely to convert existing prose into JSON or start another Reviewer.
In the authorized internal handoff directory, the PM chooses two unused paths. Output the schema before the native invocation and extract the result after successful termination. Write the complete object directly to its corresponding file.

```bash
(
  set -C
  bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/delivery/qa_handoff_cli.py schema \
    --task-pack "${qa_task_pack:?set current complete QA task pack}" > "${qa_schema:?set unused schema path}"
)
# Run after successful host termination with a structured result. This example uses Codex.
(
  set -C
  bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/delivery/qa_handoff_cli.py extract \
    --host codex --input "${native_qa_result:?set actual terminal native-result.json}" \
    --task-pack "${qa_task_pack:?set current complete QA task pack}" > "${qa_candidate:?set unused candidate receipt path}"
)
```

`extract` reads Codex's saved final QA object, or extracts a structured object from a successful Claude/AGY
terminal envelope, then directly reuses existing `validate` checks for scope, review_method, rule coverage
and evidence semantics. Success proves only those mechanical contracts. PM/QA still check actual review
execution, read-only boundaries, pinned scope, model/effort and evidence before accepting QA PASS. Failure,
cancellation, partial streams, non-objects or absent structured results must not masquerade as valid handoffs.

If the current native Reviewer terminates due to context exhaustion, the PM retains the termination evidence location and latest batch progress in the existing task record. Without a validated final receipt bound to the current pack and original instance, independent QA stays pending. Reuse still-valid Writer build and test evidence. Host errors and progress summaries cannot grant PASS or FAIL. Follow the original request recovery contract. Do not automatically replay into the exhausted instance, create another QA node, replace its bound identity or bypass pending scope by changing methods.

Record findings and verification in `review_details` in the same native result, using actual evidence from the existing method.

```yaml
review_details:
  findings:
    - severity: P1
      blocking: true
      detail: <specific location, triggering condition and observable impact>
      evidence_refs: [<reviewed file, diff, log or unique frozen outcome reference>]
      owner_role: xy-backend
      next_step: <concrete rework or missing evidence the owner can supply>
  verification:
    - command: <complete command actually executed or verified>
      exit_code: 1
      log_ref: <readable complete log reference>
```

Use `P0` through `P3` for finding priority and mark blocking status explicitly with `blocking`. Every finding requires at least one evidence reference. FAIL requires at least one blocking finding with the original Writer role or `pm` and a concrete next step. PASS may include nonblocking suggestions. Set `owner_role` and `next_step` to `null` when no assignment is needed. Use an empty findings array for a clean review. Implementation PASS requires [verified execution and acceptance rows](../../xy-workflow/references/runtime-records.md#cross-platform-acceptance). Interpret exit codes against command purpose. An expected negative control may exit nonzero. After field validation, the PM still verifies that references identify the current run and complete logs.

For [pathless findings](#pathless-findings), include the unique frozen reference even when logs
are available. The strict generation schema always emits `review_details`. Every schema 2 FAIL must include a blocking finding in `review_details.findings`, including failures caused by a hard rule, an omitted applicable rule or a mandatory Skill or audit-surface gap. `extract` preserves the inner object and its extension metadata.

- Codex uses the current version's supported `exec --output-schema <schema-file>`. `codex review` lacks
  that flag; do not append it to review or bypass existing review_method order for structured output.
  Save final QA JSON with `--output-last-message <native-result.json>` before extract. Do not treat the
  exec event stream as a final message; also verify successful completion of the native call.
- Claude uses supported, authorized `-p --json-schema <schema-json>`. A successful terminal result
  envelope must still meet type／subtype／is_error and structured_output contracts.
- AGY uses supported, authorized `--json-schema <schema-json>`. Terminal results require
  `conversation_id`, `status: SUCCESS` and `structured_output`. `response`/`usage` may be absent;
  validate structure/consistency when present. Usage visibility is not a new QA gate.

Ordinary JSON handoffs use `validate --input <handoff.json> --task-pack <current-qa-task-pack.json>`.
Without `--input`, read stdin. Both entry points reject duplicate keys, non-finite numbers, invalid UTF-8 and unpaired surrogates. Receipts and native terminal inputs are limited to 4 MiB. File paths must resolve through link-free parents to stable single-link regular files. Read stdin as UTF-8 bytes.
Task Packs still export through `task_graph_cli.py task`, without the QA schema. Check native commands
against current help and actual session capabilities; static documentation/successful extraction do not
prove successful model execution. AGY diff/Artifact human approval is human review, not `host-native-review`
or independent AI QA. Existing approval, read/write boundaries and method order remain unchanged.

For acceptance claims, check original sources and evidence under [implementation acceptance](implementation-acceptance.md).
