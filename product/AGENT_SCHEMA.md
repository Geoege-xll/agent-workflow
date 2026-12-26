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

The PM maps one inception decision (`立项确认`) to the existing request scope, goal, contracts, acceptance evidence and applicable solution and prototype fields. A matching explicit commission can authorize registration directly. A task field alone cannot prove the current native instruction. Keep prototype route selection separate from page acceptance and independent QA.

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

In C+ a Full Writer's `request_id` defaults to its task ID. Keep the same request ID for every batch of a single delivery. The Harness derives one integration review from the current batch receipts. A scoped `solution_consultation` uses a Full read-only specialist with declared inputs and no writes or checks. It cannot act as a Writer, Reviewer or approval. Preserve schema 2 standards access and require explicit approval of protected upstream exceptions. See the [session fields](../platforms/shared/skills/xy-workflow/references/runtime-records.md#requests-spanning-deliveries).

### Scheduling Fields

Use the [current task specification](../platforms/shared/skills/xy-workflow/references/runtime-records.md) and [native launch protocol](../platforms/shared/skills/xy-workflow/references/dispatch.md). Resolve the named Writer from the actual workspace or explicit `task.role`. Use `xy-uiux` for prototypes and a fresh `xy-qa` for independent review. Each revision preserves its concrete evidence, reviewed scope and independent authorization. Project documents remain PM-owned.

The [Business confirmation policy](WORKFLOW.md#business-confirmation-policy) governs material
decisions. Preserve each applicable requirement, solution and visual approval separately.
A Skill can neither grant a decision nor create an extra approval step.

### Execution defaults and current authority

A fresh handoff uses `schema_version: 2`, `workflow_level: Light | Full`, module, role and
agent_alias. Use `instance_policy: fresh` and `context_policy: handoff_only` by default.
Keep agent_retired history for provenance only. Serial Writer reuse requires the current
session's matching approved revision, sources, workspace and a new marker.
Keep task-specific required_skills and audit_surfaces distinct from the role's default Skills.
The PM maps owned_paths to session paths, semantic_locks to locks and depends_on to dependencies.
Never submit a legacy task graph or a packed execution identity as a session proposal.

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

The PM decides whether `docs.project` (`PROJECT.md`) is needed. Read design standards only for UI work
and shared architecture details or plans only for a relevant missing fact.
Each production-code Writer's baseline is built-in xy-code-standards/references/rules.md.
xy-uiux + design_ui selects only applicable design sources. Bind the real SHA when the project index exists.
With no project leaves and a missing index, create no empty index. Every Writer includes
`standards-conformance`. A decision of `skip` means do not open the body.
In C+ pass selected read-only files through inputs and retain the access decision in the approved handoff.

Full task packs declare the projection decision during planning; Light assesses actual needs at handoff without requiring the Full projection record in advance:

```yaml
controlled_document_projection:
  project_docs_update: required | not_required
  change_type: added | updated | replaced | reimplemented | removed | restored | split | merged | renamed | cancelled | none
  affected_features: []
  project_index_update: required | not_required
  reason: <why current verified project or feature truth changes or remains unchanged>
```

Decide topic and PROJECT.md updates independently. Record verified feature changes in place,
including removals. For routine refactors, dependency upgrades, internal changes and pure visual styling,
use `change_type: none` only when all recorded project and feature facts remain unchanged. Do not record inferred acceptance before QA PASS.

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

### Independent review selection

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
- Codex enforces `max_depth: 1`. Both hosts control permissions. QA must leave reviewed files unchanged.
  Claude Code disables the `Agent` tool for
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
