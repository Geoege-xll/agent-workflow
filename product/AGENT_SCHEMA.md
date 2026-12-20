# Standardized Subagent Role Schema 2 (xy Team)

This schema adapts the [agency-agents](https://github.com/msitarzewski/agency-agents) model of
"narrow specialization + deliverables + workflow + success criteria" to this pack's
**host-discovered plugin roles and task-pack ownership**.

## 1. Role ID Conventions

| Rule | Description |
|:-----|:------------|
| Prefix | Always `xy-` |
| Naming | Lowercase kebab-case: `xy-web`, `xy-desktop`, `xy-backend`, `xy-apple`, `xy-android`, `xy-uiux`, `xy-qa` |
| Single responsibility | One role equals one delivery surface. `xy-desktop` owns complete Electron/Tauri applications, `xy-backend` covers backend and systems work across languages, and native platform roles remain separate |
| Enablement | The plugin ships all seven canonical roles. Repository modules guide PM selection; the current task pack grants exact write scope |

## 2. `ROLES.yaml` Metadata (Machine-Readable and Required)

Release instruction prose uses English. Communication and new code comments follow user and project language requirements; this project currently requires Chinese for both. Preserve the original format of machine-parsed stable fields, role/Skill IDs, enums, and existing fixed headings; language preferences do not authorize translating these interfaces or changing generation/parsing contracts for the three hosts.

```yaml
xy-example:
  description: One-sentence specialization used in the Claude agent description
  division: engineering | design | quality | architecture | product
  sandbox_key: xy-example          # Role key used to bind automatically discovered module scopes
  toolsets: write | read
  tags: [ios, android, flutter]    # Search and routing tags
  deliverables:                    # Artifact types that count as completion for this role
    - "Compilable mobile changes"
    - "Platform verification logs"
  claude_color: cyan
  claude_max_turns: 40
  claude_skills: []                # Hard-gate preload Skills required before this Claude role starts
  codex_effort: medium
  codex_sandbox: workspace-write
  nicknames: [Example, xy-example]
```

| Field | Purpose |
|:------|:--------|
| `division` | Department or function classification aligned with the agency division categories |
| `tags` | PM routing keywords such as mobile, ios, or api |
| `deliverables` | Acceptance-checklist hints for task packs |
| `toolsets` | Role capability class. Native tool allowlists and the current task pack constrain each Worker |
| `sandbox_key` | Role key used to bind automatically discovered module scopes as a soft preference |
| `claude_skills` | List only hard gates whose absence makes it unsafe for the role to start; optional specialist Skills are matched on demand by the Skill tool |

Each role may receive one or more normalized module roots from strict repository discovery. These
scopes support routing and context selection only; they never broaden exact task-pack `owned_paths`
or replace an explicit exceptional workspace override.

PM metadata is outside the ordinary role schema. The top-level `pm.toolsets: none` value describes
the main-session orchestrator and does not extend the role `toolsets` enum above.

Plugin role and Skill projection rules:

- Claude Worker definitions allow the Skill tool and exclude the Agent tool. The QA definition also excludes Edit and Write.
- All three packages use the same canonical role ID, such as `xy-web`. The host entry points below refer to paths relative to the verified plugin root.
- Implementation roles preload `xy-code-standards` and `xy-build-verify`; production UI reads
  the applicable `xy-ui-design` branch only when `surface_kind: production_ui`.
- `xy-web` prefers project tests. If production browser interaction evidence is still needed, load `xy-playwright` on demand as the first choice. Pure Mini Program logic uses project and WeChat host tooling.
- `xy-uiux` always preloads `xy-ui-design` and must load and execute `xy-prototype-verify` for delivery of concrete HTML prototypes. Select additional design methods using the [shared Skill selection policy](../platforms/shared/skills/xy-workflow/references/skill-selection.md). `standards_only` verifies only the design standards documents.
- `xy-qa` preloads `xy-qa-review`; other local specialist Skills are matched on demand from
  `audit_surfaces` and are not written into the role manifest.
- QA consumes the same specialist methods read-only for actual code or UI review surfaces; pure-document/backend tasks do not preload complete UI text. Static bindings come from `lib/skills/role_skills.py`; metadata and current artifacts across all three hosts must match. Reading creates no new permissions or stages.
- Workers use the host's applicable permission prompts. Static module scopes only assist task routing.

| Host | PM entry point | Role artifacts | Core Skill artifacts |
|:-----|:---------------|:---------------|:---------------------|
| Codex | Trusted SessionStart Hook in `hooks/` or discovered `$xy-workflow:xy-workflow` | Full roles in `roles/`, Worker constraints, and opt-in native definitions prepared from `native-agent-templates/codex/` | `skills/xy-*/SKILL.md` |
| Claude Code | Plugin `settings.json` selects `agents/pm.md` | `agents/xy-*.md` | `skills/xy-*/SKILL.md` |
| Antigravity | Plugin `rules/AGENTS.md` | `agents/xy-*.md` | `skills/xy-*/SKILL.md` |

The built-in Skills have one authoritative source: `platforms/shared/skills/`. Host adapter layers
provide only native bootstrap behavior, Agent formats, tool policies, and invocation aliases. They
must not copy or fork the core workflow text.

## 3. Body Structure for `roles/xy-*.md` (Human-Readable Required Sections)

Align with agency-agents Persona + Operations, remove exaggerated personas, and retain executable
engineering instructions. Roles are defined by their delivery surface and repository-driven
expertise, not by hardcoded language or framework versions. Project-specific technology targets
belong in the applicable engineering leaf under `docs.standards_root` and executable repository configuration.

```markdown
---
name: xy-example
description: ... (include technology-stack keywords)
toolsets: [write]
workspace: inherit
---

# xy-example - Role Name

## 1. Identity and Professional Character
## 2. Core Mission
## 3. Repository-Driven Expertise
## 4. Critical Operating Rules
## 5. Task Intake Contract
## 6. Execution Workflow
## 7. Technical Deliverables
## 8. Verification and Evidence
## 9. Communication Style
## 10. Memory Contract
## 11. Success Criteria
## 12. Routing
```

Professional character must guide engineering judgment without role-play or marketing language.
Role bodies must not duplicate shared workflow, confirmation, QA, or memory authority. They define
only role-specific expertise, operating boundaries, deliverables, evidence, communication, and
routing. Success criteria come from approved project contracts and real verification; roles must not
invent SLOs, coverage targets, architecture migrations, or technology upgrades.

## 4. Relationship to Orchestration (Already Provided by This Pack)

The current workflow accepts only Light/Full and schema_version:2. Both levels use native implementers under [implementation ownership](WORKFLOW.md#implementation-ownership). Light hands off the current self-contained single-task pack and minimum verification, without mandatory DAGs, Full planning, or QA. Assess independent audit and documentation by actual risk. Full retains approved planning, request scheduling, and exactly one independent integration QA. No current pack carries complete PM or sibling conversation history.

Only the original Codex PM can use [limited PM execution](../platforms/shared/skills/xy-workflow/references/dispatch.md#limited-pm-execution).
Require a verified startup release, a persistent role-definition failure blocking normal recovery
and explicit user authorization for the current request, task, revision and exact files.
Only a successful `pm-takeover` with `pm_active` and `authorized=true` permits those edits.
The original records `pm_exception` on a RUNNING Writer without an `agent_ref`. Neither a preview
nor a copied record grants permission. Use `pm-return` before redispatch or revision.
The return digest prevents replay. Added tasks and later revisions inherit no permission.
The native Writer still verifies the work and Full still requires independent QA.

### Scheduling Fields (Machine-Readable Task-Pack Contract)

The PM classifies a precise, low-risk request as Small when the Small delivery rule applies. If it requires managed dispatch, the original single-task pack uses `workflow_level: Light` and the standard role, approval and verification fields.

Optional top-level `request_scope` reflects the delivery explicitly commissioned by the user. Values are `discussion_only`, `prototype_only` and `implementation`. Init decisions and exported single packs each contain one value for this request. A Full graph keys values by `request_id`, for example `"request_scope": {"checkout": "prototype_only"}`. Current records for the same request share this scope. The original commission still limits a record without the optional field. An absent field never broadens a declared scope. Existing approval arrays record gate names. If two independent requests have executable tasks with identically named gates, keep separate authoritative graphs to avoid attributing confirmation to the wrong request. The same graph may record discussion requests without executable tasks. Set the field from the original commission when creating a related task or handoff. It grants no write access, does not replace requirements confirmation and does not choose a prototype. Discussion alone usually has no task record. For a prototype-only commission, after requirements and any necessary solution approval dispatch an `xy-uiux + design_ui` prototype Writer through the task pool. An independent task uses a Light single pack with top-level `request_scope: prototype_only`. An existing Full dependency graph stays in place. Each design instance writes only its agreed prototype subpaths. Finish after delivery and visual confirmation without production QA. Full implementation retains existing Light/Full routing and page gates. See [request delivery scope](WORKFLOW.md#request-delivery-scope).

Task `verification_commands` accept command strings or `{run, expected}` objects. An object may include optional `inputs` (an array of project-relative file paths) when the files relevant to a project-native check can be enumerated exactly. This list supports per-command byte comparisons. Judge native execution results, environment, real resource loading, user- or project-required reruns and independent QA under the original verification contract.

On indexed projects each managed Writer and independent Reviewer uses [bound project reading](../platforms/shared/skills/xy-workflow/references/runtime-records.md#project-standards-reading). The Full QA pack preserves extra section queries and mandatory full reads under `project_reading`. The per-instance `project_read` records the final digest and reasoned exclusions for unselected links. The Harness rechecks current bytes on fresh delivery. It does not use an earlier agent’s exclusions to decide applicability.

For a managed implementation, each Writer completes `self_review.rule_checks` and `self_review.acceptance` before signing. Each Full QA checkpoint projects `acceptance_targets` from its Writers. Independent QA supplies `review_details.acceptance` for every output and platform, tied to sealed verification runs. Writer checks and QA composition infer only uniquely determined routing fields. The formal QA receipt retains complete identifiers and observations.

Production UI verification command objects include a `probe` with platform, tool and separate interaction, visual and accessibility assertions. For eligible single-platform Light copy without a planned probe, the runner freezes `light_copy` from the original Writer. Preserve the resolved baseline and verify actual resource loading or runnable smoke evidence. Follow the [platform and evidence contract](../platforms/shared/skills/xy-workflow/references/runtime-records.md#cross-platform-acceptance).

Every schema 2 task carries the identity/context fields below. Dependency and graph-scheduling fields apply to Full; Light retains current task.state without creating a DAG for dispatch:

```yaml
id: <stable-id>
request_id: <stable-request-id>
workflow_level: Light | Full
module: .  # normalized project-relative module root
agent_alias: <module-role[-responsibility] for a new task>
instance_policy: fresh
context_policy: handoff_only
task_type: writer | evidence | read_only | qa
role: <canonical xy-* role>
surface_kind: production_ui | design_ui | non_ui
design_mode: prototype | standards_only  # Only for an xy-uiux design_ui Writer. Omit for read-only consultation.
depends_on: []       # Semantic prerequisite task IDs, never capacity waits
blocks: []           # Exact reverse edges for depends_on; the validator requires consistency
gates: []            # Supported business/safety gates only
# solution_decisions: [{id: retry-policy, content: 失败后允许手动重试一次}]  # List only material solutions this task depends on.
owned_paths: []      # Normalized project-relative ownership; ordered handoff may reuse a path
semantic_locks: []   # Shared contracts that cannot be changed concurrently
state: DECLARED      # Runtime dispatch state; saved plan keeps concise recoverable progress, not a second scheduler
qa_scope: request    # Current request dependency closure, not the entire project
# Optional, immutable, Full QA only; points to the same request's production UI Foundation writer.
# foundation_task_id: <foundation-writer-id>
# Only PM records this after checking actual native dispatch results; once bound, it cannot be changed/cleared.
# agent_ref: {host: codex, agent_id: <actual-native-id>}
```

For ordinary Full without Foundation or worktree integration, the optional `batch_writer_ids` in a
`freeze_qa_scope` operand selects distinct same-request Writers. Supply `scope_ref` covering their
complete Writer dependency closure. Use `writer-to-qa` with these fields on Codex and Claude Code.
Harness assigns a separate QA task for the batch. Disjoint closures can run concurrently within capacity. Its `qa_batch_parent` identifies the unique
integration QA task. Use the returned `qa.target` including its exact `task_id` throughout
dispatch and settlement. Harness derives `qa_batch` and exports the checkpoint as
`qa_checkpoint: {kind: batch, writer_ids: [...]}`. The graph retains `qa_scope: request`.
An independent addition during a frozen request review preserves that checkpoint's `kind: request`
and original pack. Its settlement stage becomes `batch`. Only native QA settlement can append a
verified PASS to `qa_batch_receipts` via `accept_batch`. The reviewed task returns to `DECLARED` with the same
identity. Recheck the original proofs before reuse. Only final `accept_request` for the complete
current closure grants `QA_PASSED`.

For new-project Foundation work, the same QA node and original native Reviewer perform Foundation
and final request checkpoints. Feature writers depend on Foundation and require its protected PASS
receipt; they must not depend on the QA node. Exported QA packs derive top-level
`qa_checkpoint: {kind: foundation | request, writer_ids: [...]}` and `qa_checkpoint_fingerprint` from
the graph. `qa_scope` stays `request`. Exclusive `accept_foundation` binds current task-pack/handoff
original-byte SHA references, saves protected `foundation_receipt`, and returns QA to `DECLARED`
without retiring its identity or granting `QA_PASSED`. Final `accept_request` validates complete request
scope and saves protected `request_receipt` with `QA_PASSED`. Ordinary `set` cannot create either
receipt or this Foundation request's final PASS. These records prove mechanical evidence binding,
not native completion; PM must still observe that completion before releasing occupancy. No second QA
node, generic phase engine or user confirmation is introduced; existing recovery limits apply.

`agent_ref` accepts only host (codex/claude/antigravity) and agent_id (1..256 characters, without whitespace/control characters). The PM first claims actual RUNNING (or the applicable explicit QA execution state), freezes/exports the complete current pack without an as-yet-unknown native ID, creates the native instance and binds its actual ID. Codex and Claude Code deliver the current pack after binding. For `agent_ref`, the same value is idempotent, but replacement/clearing is forbidden. Different tasks in the same graph, including historical completed tasks, cannot share an ID. Optional bool agent_retired defaults to false and may only become true; it prevents reuse but releases no active lock and does not prove native process termination.

Within one physical project and `request_id`, declare at most one integration `task_type: qa` across
explicit current records and failed/passed/retired history. Only the ordinary Full batch flow above
adds distinct batch tasks. Original-Reviewer delta review reuses the exact affected task
and the same immutable `agent_ref`. If the instance is unavailable or retired, PM handles the existing
request's recovery/acceptance boundary; no duplicate Reviewer or identity replacement is allowed.
This rule does not add mandatory QA to Light.

agent_alias binds a normalized module and canonical role; independent tasks may reuse the responsibility alias, but require new instances/IDs. Short rework on the same task and same-round original-Reviewer delta checks may reuse an available original instance. The complete lifecycle is centralized in WORKFLOW's agent-instance-lifecycle: no complete parent/sibling history, inherited forks, prewarming, or pools; protect results, logs, and worktrees before actual native termination or retirement.
`continuation --input PACK_OR_GRAPH --task-id ID --host HOST --observed-state running|idle|cancelled|missing|unknown` returns advice only, without probing, dispatching, reviving cancellations, clearing history, or creating approval.

A writing task (`task_type: writer`) records an `id` and specific `content` for each necessary `solution_decisions` item. Omit the field for tasks unaffected by material decisions. Prototype and implementation Writers depending on the same decision use the same item and content. The existing initializer fills each Writer's `gates` from these items, with one `solution_approved:<id>@<sha256>` per item. Use `[a-z0-9][a-z0-9._-]*` for the ID. The digest is the lowercase hexadecimal SHA-256 of the UTF-8 bytes of `json.dumps([request_id, id, content], ensure_ascii=False, separators=(',', ':'))`. After the user explicitly selects this request's current content, the PM records the full gate value in `approved_gates` with an exclusive `approve_solutions` patch through the existing `update` entry. See [dispatch rules](../platforms/shared/skills/xy-workflow/references/dispatch.md) for an example. Bare `solution_approved` grants no authority. Use a new digest after changing content. Only prototype or production work depending on that item waits for renewed approval. When the user withdraws an unexecuted solution, revoke that same binding with an exclusive `revoke_solutions` patch. The update is rejected if a running or delivered Writer uses the gate. An explicit authorization can come from the reply to the same brief and must be traceable to the content the user accepted.

For every formal Writer handoff and every new registration of `RUNNING`, `BUILD_VERIFIED`, `QA_SCOPE_READY` or a Writer's `QA`, verify every approval declared by that task. For Full, also verify current delivery of direct and transitive dependencies, required QA receipts and applicable UI Foundation stage receipts. Claimed Writers may export their own packs. Light declares no graph dependencies and verifies its own declared gates. A pending graph can still `validate`, query `ready` and accept revisions. Ordinary Writers without material solutions retain the same admission rules.

The dispatch envelope contains schema_version:2, task, applicable standards_contract, and necessary approval/UI evidence. Full uses `task --input GRAPH --task-id ID` to export only this task; Light uses `task --input PACK` to validate/return the same-shaped envelope without a Full graph. update/continuation reuse the single current record rather than creating a second Agent ledger. Recipients verify the current file and independently read the applicable clauses, exceptions and necessary dependencies of required standards under `controlled_document_access`. Read any material explicitly required in full to its end. See xy-workflow/references/runtime-records.md for exact CLI arguments.

Full planned tasks require role, surface_kind, and qa_scope together; Light retains its canonical role and actual surface_kind without imposing Full closure fields for dispatch. Light UI permits only ordinary low-risk copy under UI-Conformance with actual current resolved authority; production UI still has engineering/design coverage, and design/interaction changes use Full. The runtime
snapshot also carries typed `ui_contract.prototype_paths` and derives the design-standard boundary
from `standards_contract.root/DESIGN_*.md` whenever any task is `production_ui` or `design_ui`; this makes both
the forbidden production boundary and allowed design-writer boundary deterministic CLI checks.
Every Writer in that graph which overlaps either boundary must be `xy-uiux + design_ui`, including
roleless, broadly scoped, direct-dependency, and transitive-dependency tasks.

Specialist solution consultation inside a Full implementation commission requires explicit `solution_consultation: true`, `task_type: read_only` and empty `owned_paths`. Engineering roles use `non_ui`, and design uses `xy-uiux + design_ui`. Omit `design_mode`, `ui_change`, `standards_exceptions` and Writer solution items and gate values for consultation. Results inform the PM recommendation and use existing `RESULT_VERIFIED` settlement. For new `read_only`, `evidence` and `qa` tasks, paths describe review scope without reserving files or granting write access. Existing path leases remain protected until release. Explicit semantic locks still apply. See [read-only consultation dispatch](../platforms/shared/skills/xy-workflow/references/dispatch.md#read-only-design-consultation) for field usage.

For an `xy-uiux + design_ui` Writer, omitted `design_mode` means `prototype`. `standards_only` restricts writes
to exact `DESIGN_*.md` leaves directly under the standards root, excluding prototype artifacts.
It still requires `requirements_approved`, current design reads and UI/accessibility/standards audit
surfaces, but no HTML, `xy-prototype-verify`, or visual gate. A waived production task may depend on
this maintenance; transitive prototype tasks remain forbidden. Required-prototype production must
still depend on a genuine prototype-mode task. The configured prototype path is only a protected
boundary for a standards-only request; no prototype artifact needs to exist.
Use `input_contracts`/`output_contracts` and PM plan state for standard-update assessment, scope,
approval basis, rule delta and adoption order, separately from feature-document projection. Follow
`platforms/shared/skills/xy-workflow/references/design-standards.md`; PM refreshes adopted standards
and affected consumer fingerprints without manufacturing user approval or completed migration.
Preserve original input contracts and recoverable before/diff evidence in the existing task evidence
before refreshing current `controlled_document_access`, including affected completed tasks still in
the graph. A snapshot refresh does not overwrite historical inputs, imply a past read of new rules,
or reopen a completed task. `design_standard` authority fingerprints must match the current same-path
leaf contract; prototype dependency fingerprints retain their separate meaning.

For Full work, the task graph comes from `xy-plan` with `plan_state: draft`. Before binding current scope authority to
`requirements_approved`, the PM reviews that draft and records the post-QA controlled-document
projection. After approval the PM freezes the requirements fingerprint, graph, and proposed
projection; canonical PROJECT/plans accepted-baseline truth is not changed until integrated QA PASS. The PM then
invokes:

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py validate --input <runtime-task-graph.json>
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py ready --input <runtime-task-graph.json>
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py qa-ready --input <runtime-task-graph.json>
```

Every implementation task pack also declares the controlled-document decision:

```yaml
controlled_document_access:
  adapter: project.yaml
  documents:
    - path: <configured docs.* path>
      mode: targeted | full | skip
      reason: <task-specific justification>
      sections_or_queries: []
      content_fingerprint: <64-lowercase-hex-sha256>
      applies_to: []
      rule_ids: []
```

`project.yaml` is the fixed workflow-adapter read for paths, limits, and routing configuration.
Its `docs.*` paths are discoverable authorities, not a static preload list. The PM resolves
`docs.project` only when the task needs to locate or verify current
feature truth, then follows only task-relevant feature or other controlled-document links.
`targeted` is the default and
requires heading or keyword selection before detailed-body reading. `full` requires an explicit
whole-document justification. `skip` means the body must not be opened. Shared architecture details
and recovery plans are read only when relevant.
Every Writer independently reads applicable built-in engineering/UI sources and project-specific standards, following project-index links only when the index exists. non_ui uses engineering, production_ui uses both domains, and xy-uiux + design_ui uses design. Every selected source binds current SHA, applicable IDs, and owned paths; return missing/stale/insufficient coverage to the PM. index_path/root retain configured values; index_fingerprint is null only with no project rule leaves and a physically absent index, while an existing index binds actual SHA. Do not create an empty index or GENERAL. Write only the three canonical plugin-relative built-in paths in new records. Their source does not expand project write boundaries. init/document validation checks actual existence; JSON-only graph validation checks structure alone.

The runtime graph freezes one unified standards authority and any explicit protected upstream boundary:

```yaml
standards_contract:
  index_path: docs/STANDARDS.md
  root: docs/standards
  index_fingerprint: <actual-index-sha256-or-null-when-absent>
  required_engineering_rule_ids: []
  required_design_rule_ids: []
  leaves:
    - path: <exact-built-in-source or project-specific-leaf>
      domain: engineering | design
      content_fingerprint: <64-lowercase-hex-sha256>
      rule_ids: []
  protected_paths:
    - path: <protected-upstream-root>
      rule_id: <stable-hard-rule-id>
      direct_edit: forbidden_without_exception
      allowed_paths: []
```

Protected-path writes outside `allowed_paths` require a matching `standards_exceptions` record
with an `exceptional:<id>` Gate, exact patch surface, reason, rollback plan, and real verification
commands. Missing, skipped, stale, uncovered, or unapproved standards authority makes task-graph
validation fail. Every Writer declares `standards-conformance` in `audit_surfaces`.

Every production UI task pack declares both a scope route and an independent prototype policy.
`UI-Conformance` uses `not_applicable` only with a proven zero design delta. A design-change route
uses `required` or `waived_by_user` only after the PM recommends one branch and the user selects a
branch during requirements confirmation:

```yaml
ui_change:
  route: UI-Conformance | UI-Patch | UI-Page | UI-Flow
  design_delta: none | changed
  prototype_policy: not_applicable | required | waived_by_user
  prototype_decision: null | {
    source: requirements_confirmation_user_choice,
    choice_ref: user:<stable-reference>,
    requirement_fingerprint: <64-lowercase-hex-sha256>,
    affected_surfaces: [],
    recommended_policy: required | waived_by_user,
    recommendation_reason: <task-specific PM reason>,
    selected_policy: required | waived_by_user
  }
  design_authority_refs:
    - kind: controlled_document | prototype_contract | design_standard | production_baseline
      authority_id: <stable-lowercase-id>
      path: <normalized-project-relative-path>
      anchor: <heading-or-contract-anchor>
      content_fingerprint: <64-lowercase-hex-sha256>
      resolution_state: resolved
  affected_surfaces: []
  justification: <objective routing evidence>
```

For `route: UI-Conformance`, require `design_delta: none`, `prototype_policy: not_applicable`,
`prototype_decision: null`, structured resolved and fingerprinted
`design_authority_refs`, no unresolved design choice, no `xy-uiux` Writer dependency, no visual gate, and
no owned-path overlap with adapter-resolved `docs.standards_root/DESIGN_*.md`. The production
writer still carries `requirements_approved`, `xy-build-verify`, and both `ui` and `accessibility`
audit surfaces. A `prototype_contract` path must be inside `ui_contract.prototype_paths`; a
`design_standard` path must be a leaf under `standards_contract.root/DESIGN_*.md`, and paths in either typed
boundary cannot use another authority kind. Missing, stale, contradictory, or incomplete authority requires the PM to
reclassify the request as `UI-Patch`, `UI-Page`, or `UI-Flow` before the affected production write.
Those three routes use `design_delta: changed`. With `prototype_policy: required`, they depend on
the matching `xy-uiux` task and carry a resolved `prototype_contract`; each prototype authority maps
exactly to `visual_approved:<authority_id>@<content_fingerprint>`. The required branch still needs a
valid `prototype_decision`; prototype files or a PM default do not prove user choice.

For every `UI-Patch`, `UI-Page`, or `UI-Flow`, `prototype_decision.source` is exactly
`requirements_confirmation_user_choice`; the record binds a stable user choice reference and
current requirement fingerprint to exactly the same non-empty `affected_surfaces`. Its
`recommended_policy` may differ from `selected_policy`, but `selected_policy` must exactly match
`ui_change.prototype_policy`. The PM must not invent this record. The `waived_by_user` policy has no
prototype-design dependency, no prototype write, no `prototype_contract` authority, and no visual gate. It
retains `requirements_approved`, applicable scoped solution decisions, standards authority, build verification, and full ui and
accessibility QA. Existing prototype bytes remain untouched and are not current authority for the
waived scope.

When goals, business rules, technical solutions or prototypes have long-term maintenance value, the PM updates the current agreement and approved page links in the same requirements topic. Once implementation, testing and acceptance provide evidence, add delivered facts and future maintenance entry points. See [xy-plan requirements Markdown](../platforms/shared/skills/xy-plan/references/requirements-markdown.md). Fields record authorization and execution evidence. Confirmation of intent alone cannot update the accepted baseline.

Full task packs declare the projection decision during planning; Light assesses actual needs at handoff without requiring the Full projection record in advance:

```yaml
controlled_document_projection:
  project_docs_update: required | not_required
  change_type: added | updated | replaced | reimplemented | removed | restored | split | merged | renamed | cancelled | none
  affected_features: []
  project_index_update: required | not_required
  reason: <why current verified project or feature truth changes or remains unchanged>
```

Full Writers carry this decision at initialization, registration and scope revision. Repeat it in
the same `revise.set` or Writer replan. Use configured project-relative topic paths in
`affected_features` and decide PROJECT independently. Both negative decisions require an empty
list and `change_type: none`. Small and Light assess with the existing handoff and need no extra
approval or placeholder. See [document evidence](../platforms/shared/skills/xy-workflow/references/closeout.md)
and [read-only discovery by a new PM](../platforms/shared/skills/xy-workflow/references/runtime-records.md#resume-the-current-pm-session).

Use required only when verified current feature facts or the PROJECT index need changes; Full requires QA PASS, while Light completes acceptance of actually required verification/audit. A
major behavior-preserving rewrite may use `reimplemented`; routine refactors, dependency upgrades,
internal performance work, and pure visual styling use `not_required` with `change_type: none`
only when recorded current facts remain unchanged. A changed documented runtime/dependency baseline,
architecture rationale or scope requires the smallest in-place fact update, not a new document or log.
Every task pack still carries the approved goal, non-goals, constraints, acceptance evidence, and
applicable UI authority regardless of document projection. Required-prototype tasks carry concrete
pages; `UI-Conformance` tasks carry frozen `design_authority_refs`; `waived_by_user` tasks carry the
scope-bound `prototype_decision` and no prototype authority. Required-prototype tasks carry the same
decision record plus concrete page authority.

The PM updates the accepted version and behavior only after integrated QA PASS for Full, or required verification and any selected acceptance review for Light. The `## 主题目录` in `PROJECT.md` and the STANDARDS index link to original business and rule texts respectively. Listing may precede acceptance. A claim of acceptance must identify the actual version, behavior and original approval and acceptance evidence. Older accepted indexes retain the same proof requirement. Pausing or cancellation preserves the last baseline. After acceptance of a complete removal, mark the original topic `removed`, retain the reason, time and replacement relationship, and remove its current index entry. Retain existing HTML as historical material.

For Full, save one recoverable approved Markdown after approval and before first design or implementation dispatch. Update existing topics in place and create a page only for an independent new topic. Pure execution or conformance fixes may reuse an existing durable request handoff. When binding a prototype, the stable original under the configured `docs.plans` must supply the currently valid REQ. Light saves only for pause, recovery, handoff or explicit request. See the [plan lifecycle](../platforms/shared/skills/xy-workflow/references/plan-lifecycle.md). Removing legacy docs.features still requires an explicit one-time migration protecting original materials and references.

Use the registered Harness request for one current handoff. A Task Pack describes expected evidence.
Each bound verification attempt has its own original run, output and any selected artifacts. Refer to
it by the original `evidence.sha256` within project, PM, request, task and revision. Do not embed
the attempt history in packs, project topics or memory. [Request evidence](../platforms/shared/skills/xy-workflow/references/runtime-records.md#request-evidence)
does not replace the original task approvals, Writer delivery or independent QA receipt.
Existing `input_contracts` carry its reference and current applicable scope; changes
replace affected complete task inputs and QA acceptance, not merely append amendments. Preserve
unaffected results and verify saved evidence on resumption. Follow the plan-lifecycle reference.

After the projection, the PM performs a local commit assessment before memory persistence and the
final report. The canonical order is `QA PASS -> controlled-document projection -> PM commit assessment -> memory closeout -> final report`.
This internal record is never presented as raw YAML:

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

The PM commits only request-owned paths verified/accepted under the current level, plus validated controlled-document
projection, using exact pathspecs and complete staged-diff inspection. It must not stage unrelated or unverified changes,
must not use `git add -A` or `git add .`, and must preserve pre-existing user work. Unsafe overlap
yields `action: blocked`, not whole-file staging. Nested repositories are assessed independently
and deepest first. This automatic action does not create a business-confirmation stage or
authorize push, merge, tag, release, or another remote mutation.

For the selected worktree execution branch, `xy-workflow/references/worktree-delivery.md` explicitly
defines PM-local pre-QA transport checkpoints/integration and post-QA confirm/auto local delivery.
Those scoped exceptions do not grant workers commit/merge authority or authorize a remote operation.
Isolated writers carry `execution_workspace` with canonical root/base_revision/head_revision. Runtime
`worktree_integrations` is keyed by request ID and binds integration root/target_branch/target_base/
head_revision/verification. The same DAG validates these fields and keeps ordinary tasks unchanged.

The PM also records the review method used by each assigned `xy-qa` reviewer in that task’s QA
handoff. This is runtime routing evidence, not permission for `xy-qa` to delegate:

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

All shown `review_method` fields are required. The handoff validator restricts `selected` to the
three methods, requires non-empty unique `capability_evidence` references, and permits a non-empty
`external_skill` only for the installed method; native/internal methods use `null`. Native selection
has `fallback_reason: null`; installed/internal selection needs one listed technical reason and
evidence explaining preceding methods' unavailability. Unpinned output is `malformed-output`;
findings or FAIL never justify fallback. PM/QA still verify referenced actual capabilities,
effective permissions/model/effort, fixed scope and execution: schema validity is not runtime proof.

When the frozen `task.qa_scope_ref` includes `writer_outcomes`, preserve that array in
`review_method.scope_ref`. Each entry binds `task_id`, `outcome`, `verification` and `runs`.
The outcome contains `kind` (`no_change` or `operation`), the full `reviewed_paths` and, for
`no_change`, a nonempty `reason`. The verification and run references each contain `path` and
`sha256`. Count reviewed inputs in rule coverage separately from repository `changed_paths`.
Only verified non-file outcomes permit an empty repository list. Mixed reviews retain the full diff.

When the same authorized native QA invocation supports structured output, obtain the current JSON Schema using `qa_handoff_cli.py schema --task-pack PACK`, then unpack successful terminal output with `extract --host H --input native-result.json` and apply existing handoff semantic validation; the original `validate` contract remains available. Successful transport structure is not QA PASS and does not replace real execution, fixed scope, or standards evidence. Codex exec uses `--output-schema` (review has no such flag), Claude uses `-p --json-schema`, and AGY uses `--json-schema`; still check the current version and permissions. Detailed terminal shapes and invocation paths live only in `xy-qa-review/references/inputs.md`. Task Packs are still mechanically exported through task-graph `task`; do not call another model or add a Reviewer to convert JSON.

If an ordinary background Reviewer cannot return structured output, the original Reviewer supplies verified grouped decisions and direct evidence. The PM reconstructs the same schema 2 receipt using the [fixed receipt construction procedure](../platforms/shared/skills/xy-qa-review/references/inputs.md#fixed-receipt-construction).

The implementation-acceptance handoff below does not apply to WORKFLOW's `Standalone read-only
audit` branch. An audit-only conclusion creates no writer/BUILD_VERIFIED or implementation QA PASS;
Full implementation and Light acceptance requiring independent QA still use the writer barrier and validated handoff.
On rework, the same reviewer checks findings and the affected delta, reuses unchanged conclusions,
and refreshes the latest complete scope and affected standards/evidence without restarting the full audit.

There is exactly one `xy-qa` reviewer per QA task. An external Skill is selected only when installed and proven
capable; the allowed Superpowers option uses only `requesting-code-review/code-reviewer.md` as that
same reviewer's prompt. No nested Reviewer is spawned.
Findings and `FAIL` are valid review results, not fallback reasons. An explicit high-risk
multi-review escalation is outside this ordinary method enum and requires PM-owned orchestration.

QA results use `schema_version: 2` and bind the current complete QA pack through `handoff_ref: {request_id, task_id, agent_alias, agent_ref: {host, agent_id}, task_pack_sha256}`. validate/extract must receive `--task-pack`; reject mismatched identity, request, alias, or pack SHA, and never bind old PASS to a new task. QA PASS also carries internal standards_policy_coverage, binding managed built-in sources, actual project leaves, and the index fingerprint when present (null with no leaves and an absent index),
Task Pack rule IDs, independently resolved engineering/design rule IDs, one classification for every
fixed changed path, and rule checks containing source paths/anchors, `hard | advisory` severity,
`pass | fail | not_applicable`, affected paths, and evidence references. If QA discovers an
applicable rule omitted from the Task Pack, it returns FAIL instead of silently repairing the
contract. The PM runs `qa_handoff_cli.py validate --input RESULT --task-pack CURRENT_QA_PACK`; incomplete coverage,
evidence-free applicable rules, scope mismatch, or any hard-rule failure makes PASS invalid. This
machine projection is never shown to the user as raw JSON or YAML.

`READY`, `RUNNING`, `BUILD_VERIFIED`, and `QA` are scheduler runtime facts in the runtime graph
snapshot, not independently maintained task-pack claims or PM completion lists.

The PM task pool locates the authoritative Light pack or Full graph. A pending withdrawal can end
as `WITHDRAWN` immediately. An allocated task enters `STOP_REQUESTED` and retains its occupancy until
the host outcome is established. The task's amendment and acknowledgement identify the revision and
the bound native agent. See the [record operations](../platforms/shared/skills/xy-workflow/references/runtime-records.md).

- `READY`: a derived queue membership: semantic dependencies and applicable gates are satisfied, so
  the task may be dispatched when capacity is available. Unmet, failed, or pending prerequisites
  keep the task out of READY instead of creating another task-state enum value. If no slot is
  available, record `capacity_delay`; never disguise it as a new semantic dependency.
- `RUNNING` records a claim. A native start requires separate evidence. For a Codex Writer awaiting
  handoff, [execution release](../platforms/shared/skills/xy-workflow/references/runtime-records.md#codex-writer-execution)
  keeps `active=true` while `execution_active=false`. Check `file_protection` separately.
  Neither the claim nor its binding grants further writes without readmission.
- `BUILD_VERIFIED` records verified Writer delivery with the evidence required for its outcome.
- `QA`: unified QA is running on the current checkpoint's dependency closure. The QA barrier includes
  only `task_type: writer`; read-only, evidence, and QA tasks cannot make it wait on itself.
- `QA_PASSED`: only an explicit `task_type: qa` node may use it, after its current PASS handoff validates.
  Re-review/failure resets its state; stale PASS cannot override a running or failed review at delivery.
- `RESULT_VERIFIED`: only `read_only`/`evidence`, after the exclusive evidence-bound record `settle`
  operation accepts the current result. It is neither Writer BUILD_VERIFIED nor implementation QA PASS.
  Bind the original native ID, latest accepted complete Task Pack bytes/SHA, real completion source,
  revised-scope result and actual declared verification evidence. An accepted first-dispatch pack may omit
  `agent_ref`; any included ID and both settlement/completion IDs must match the current immutable binding.
  Runtime/closeout `state`, `agent_ref`, `agent_retired`, `handoff_assessment` and `acceptance_evidence` do
  not redefine accepted implementation scope; task/request/role, ownership, contracts, validation,
  standards and approvals remain strict. Unknown/running or stale inputs remain
  active; retirement never completes them. Settlement atomically releases record execution occupancy,
  not unconfirmed native threads. See WORKFLOW's `Result-task settlement` and runtime-records for wire use.

The PM dispatches all currently ready independent tasks within observed host availability and any explicit user limits and re-evaluates
downstream readiness after each completion. `depends_on` and `gates` are semantic dependency fields;
a capacity delay is not a dependency. UI gates block only tasks that declare a dependency on them.
A task failure blocks only its downstream dependents; unrelated branches continue. Unified QA for
`qa_scope: request` runs after every relevant writer in the current request dependency closure has
completed and been verified. It does not wait for all project work, and unrelated branches may
continue while request QA is pending. The complete current-request dependency closure is the QA
boundary; unrelated project work does not enter `qa_scope: request`.

Equivalently: UI gates only block tasks that declare a dependency; failures block only downstream
dependents; unrelated branches continue. The QA boundary is the current request dependency closure,
not all project work.

| agency-agents | This pack |
|:--------------|:----------|
| Agents Orchestrator persona | **Main-session PM** + native host `xy-workflow` entry point |
| One-file oversized persona prompt | **Lean host bootstrap + progressively loaded shared core Skills** |
| 140+ cross-industry roles | **Seven canonical workers selected by automatic repository discovery** |
| Conversion to multiple IDEs | **Official Claude, Codex and Antigravity plugin packages** |

**Do not copy:** the full marketing/sales role set, heavy vibe personas, or default hard write locks.

**Do adopt:** tagged `division`/`tags`, Deliverables, Workflow steps, Success Metrics, and narrow specialization.

All three hosts must preserve the same memory, verification, and closeout order. Implementation tasks
are dynamically scheduled through the task dependency graph. The [Business confirmation policy](WORKFLOW.md#business-confirmation-policy) defines when each decision applies.
Reuse current authorization for requirements scope. Bind solutions by item and content. Separately confirm a selected prototype by page dependency fingerprint.
`baseline_ready`, `ia_ready`, `prototype_verified`, `visual_review_ready`, `contract_ready`,
`plan_ready`, `BUILD_VERIFIED`, QA, document projection, PM commit assessment, and closeout are automatic states or evidence.
Selected worktree delivery separately follows its configured final confirm/auto local-merge policy.
The design Agent self-checks prototype requirements coverage, standards conformance, and delivery consistency using existing prototype_verify static_checks, blocking_findings, and result; do not add a prototype QA role, report, approval, or browser/screenshot requirement. The user finally confirms concrete pages, and unified functional QA for subsequent production implementation remains.
For prototypes, `prototype_verified` means deterministic structure, local-dependency, contract, and
fingerprint validation; it does not claim Computer Use, browser automation, rendered visual review,
or user approval. Before `visual_review_ready`, the PM separately compares the concrete page behavior, developer notes and linked requirements
with the frozen approved requirements and acceptance criteria without invoking a browser.
For design-change UI, `requirements_approved` is not complete until the prototype choice is also
resolved; this choice is part of the existing confirmation rather than an additional gate.
Assess solution items individually for direct development, non-UI work and corrections to an established prototype. Skipping page visual confirmation changes only the prototype branch. Return changes affecting requirements scope to the original requirements. For changes affecting one solution, update only that decision and its dependent tasks.
Platform security prompts remain mandatory for destructive, production, paid, external-mutation, or
privileged operations and are outside this default business-confirmation policy.

An exceptional task pack uses this complete record and omits it otherwise:

```yaml
additional_business_confirmation:
  name: <stable gate name>
  reason: <explicit user request or why the applicable confirmations are insufficient>
  decision_scope: <what the user is deciding>
  options: []
  evidence: []
  resume_condition: <exact answer that resumes dependent work>
```

The exception requires an explicit user request or a distinct decision outside the applicable confirmations. It blocks only
dependent DAG tasks and must not become a permanent default stage.

A formal JSON task places the six fields above in one `task.additional_business_confirmation` object. For `name`, use the stable ID or complete `exceptional:<id>` exactly matching the task's declared gate. Each of `options` and `evidence` must contain at least one specific item. The PM may record an explicitly obtained gate in `init`. Keep the complete question while it is pending. This task pack carries the original record. The QA pack carries the question, basis and corresponding gate for each actual reviewed Writer in `reviewed_business_confirmations`. Existing protected upstream changes may continue using verified `standards_exceptions` covering the exact patch surface. An exception satisfies only its declared technical exception gate.

### UI routing and approval fields

See `product/WORKFLOW.md` for the authoritative UI lifecycle, page-contract behavior, and approval
semantics. `UI-Conformance` uses the `ui_change` record above and has no `visual_approval` record.
`UI-Patch`, `UI-Page`, and `UI-Flow` use the standard design paths only with
`prototype_policy: required`; `waived_by_user` has no `visual_approval` record:

```text
docs/standards/prototype/index.html
docs/standards/prototype/prototype.css
docs/standards/prototype/<stable-page>.html
```

After the user confirms a concrete page, the PM uses the formal operation below to store its source, requirements and page dependency fingerprint together in `task.visual_approval`. Here `status: approved` describes pages recorded in `pages`. Each remaining page required by the task awaits its own gate. Each new page record contains `request_id`, `task_id`, `requirements_fingerprint`, `authority_id`, `path`, `dependency_fingerprint`, `approval_ref`, `changed_scope` and `interactions`. Each dependent Writer needs its own page receipt matching the current request, task, requirements, path and dependency fingerprint. A gate value alone cannot authorize handoff, readiness or a new delivery. Recheck actual prototype page and dependency bytes at each of these boundaries. [Visual approval CAS operation](../platforms/shared/skills/xy-workflow/references/ui-design.md#登记具体页的视觉批准)

`gates` contains strings. A dependent required-prototype UI task uses
`"visual_approved:<page-id>@<dependency-fingerprint>"`; it never uses a YAML mapping.

```text
classification/clarification with on-demand auxiliary retrieval -> task graph READY queue
-> applicable scoped solution decisions / affected prototype and implementation tasks
-> dependent visual_approved gate / implementers as each task becomes ready
-> build verification -> independent QA
-> QA PASS -> controlled-document projection -> PM commit assessment -> memory closeout -> final report
```

- The main-session PM exclusively owns classification, clarification, user approvals, task packs,
  dispatch, rework, commit assessment, and the final report.
- Implementation roles write only task-owned paths, return real build/test evidence, and perform no
  nested delegation.
- `UI-Conformance` does not dispatch an `xy-uiux` Writer; its implementation and QA bind to the frozen
  `design_authority_refs`. `xy-uiux` writes prototypes only for required-prototype work, or exact
  normative leaves in `standards_only` mode. A valid `waived_by_user` task has no prototype-design
  dependency or visual Gate; implementation and QA
  bind to the frozen requirement and exact decision surfaces.
  Real-project baseline analysis, IA, and prototype verification produce automatic evidence; only
  the user may grant `visual_approved` for the exact concrete changed pages and their verified
  dependency fingerprints.
- `xy-qa` independently audits each checkpoint after its Writers reach `BUILD_VERIFIED`.
  Final review covers the current request closure. Unrelated Writers may continue. QA neither dispatches
  implementers nor modifies production business code.
- Codex enforces `max_depth: 1` and a read-only QA sandbox. Claude Code disables the `Agent` tool for
  non-dispatch roles. Antigravity static roles receive no nested-dispatch tool, and QA receives no
  write tool.

## 5. Current Standard Role Catalog

| ID | division | tag summary | Typical sandbox |
|:---|:---------|:------------|:----------------|
| xy-web | engineering | repository-driven independent browser UI, accessibility, localization | Automatically discovered Web module roots |
| xy-desktop | engineering | Electron, Tauri, renderer, privileged core, IPC/capabilities, native integration, packaging/release | Automatically discovered desktop application roots |
| xy-backend | engineering | repository-driven backend, systems, API, service, worker, CLI, data, native | Automatically discovered backend and systems roots |
| xy-apple | engineering | repository-driven native Apple application targets | Automatically discovered Apple application roots |
| xy-android | engineering | repository-driven native Android application modules | Automatically discovered Android application roots |
| xy-uiux | design | ui, ux, wireframe, prototype, design-system | `project.yaml` -> `docs.standards_root/DESIGN_*.md` |
| xy-qa | quality | read-only review, security, desktop boundary, release evidence | Current request closure / read-only review |

## 6. Checklist for Adding a Role

1. Add metadata to `ROLES.yaml`, including `division`, `tags`, and `deliverables`.
2. Add `roles/xy-*.md` using the Section 3 structure.
3. Extend automatic discovery and routing evidence for the new delivery surface.
4. Build the three host packages and run the plugin delivery and role contract tests.
5. Update `/xy-workflow` routing and the role's hard Skill contract if PM auto-routing requires it.
