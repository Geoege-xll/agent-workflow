## Session handoff

Use the [current session protocol](runtime-records.md#current-session-protocol).
Before reserving a batch, compare `read permissions` dispatch requirements with actual
host capabilities. Storage `ready` never proves host access. Verify the frozen commands
can demonstrate each criterion, including details the host may strip from output.
Check the intended role's paths, tools and hooks. Recheck `permission_scope` and the
returned context before spawning, including joint review. In unattended runs arrange
exact permissions up front. Do not probe by executing work, broaden permissions or
assume an interactive approval will arrive. Report missing capabilities before dispatch.
For a ready `queued` Writer or consultant, or an `awaiting_qa` Reviewer, call `write session-start`.
The PM prepares a self-contained assignment and uses `write session-bind` to associate
the task with the actual instance returned by the host. Use the real available capacity,
project limits and observed creation fields. This example assumes Codex exposes these fields.

```json
{"id":"export","native_fields":["agent_type","task_name","fork_turns","model","reasoning_effort"],"mode":"auto"}
```

Omit `isolated_workspace` for shared execution. Require the native child to stay at that
root. Inherit host permissions. On Claude preserve the dedicated PM and command evidence.
The [shared Writer protocol](#shared-writer-changes) keeps business edits with the bound Writer.
Consultants use scoped input snapshots without business write reservations.
Reviewers and consultants never submit changes. Both hosts manage tool permissions
and approvals. Use the current PM and project root for ordinary independent QA.
Reviewers inspect the original evidence and independently perform the approved checks.
Use the host's supported reporting channel. A launch notification alone carries no findings.
Coordinate conflicting mutations even when the files differ. For joint review include all
members' exclusive resources and retain the member order in the acceptance report.
Check each member's own Writer delta and the separate composed `joint_baseline` snapshot for the union.

Prototype creation and rework follow the same workspace selection. Resolve the adapter’s standards root before proposing any page.
Use concrete HTML files directly under its `prototype/` directory. Declare the approved
read-only dependencies in `inputs`, including linked requirement documents and styles.
Keep visual acceptance with the user. For every role, send the exact approved commands
and scope. Give QA the actual Writer evidence and the required audit surfaces.

Confirm `isolated_workspace: true` only if the host can start and confine the child in the exact
returned directory. Retain isolation for Claude worktrees and explicit `codex_resume` launches. A reservation grants no work authority.

### Interruption and release

If creation or dispatch is uncertain, check the original assignment with the host before
retrying. Keep affected work and resource protection pending while the outcome is unknown.
The PM confirms that the host stopped writes or that work was never dispatched, checks
outstanding changes and verifies that no conflict remains on the actual protected resources.
A timeout, cancellation request or completed check alone cannot establish release.

State the affected resource, conflict and release condition. Use `write session-stop` for a bound assignment or `write session-abandon` for an unused
reservation. Both can include `release`. Use the current handoff marker and a factual
description of the host outcome. Example fragment for a launch the PM verified never ran:

```json
{"release":{"marker":"<current handoff marker>","evidence":"Host declined creation before dispatch. No work was sent and the reserved port is free."}}
```

When confirmed, include the same release evidence with `session-deliver` or `session-review`.
If the result shows `resource_pending`, retain `recorded_status` and resolve the resource
with `session-stop` once confirmed. For joint QA use `session-integrate` with `phase=stop`.
Do not rerun a recorded check to clear a resource conflict.

Check the current plan and guards on recovery. Keep valid receipts and QA objections.
If only review evidence is missing and the delivery remains current, use the applicable
review-only retry. Restart interrupted joint QA from the lead with a fresh independent reviewer.

### Role selection and assignment

`auto` prefers named dispatch if the selector field is available. Use `named` to require direct
host selection, or `injected` to load the verified role on a generic instance. In either case,
the approved professional role determines the preference key and Skills. Never silently substitute
a role, mode or setting after a failed launch. Report only supported fields. On a shared
Claude root require a fresh named role. Use injection and reuse on Claude only with
verified isolation. Claude requires
`subagent_type` in both modes and exposes `model` and `effort` depending on the client.
For Claude effort include observed `claude_version` of at least `2.1.292`.

Automatic dispatch reports unsupported optional overrides in `profile.host_defaults`. A missing
Codex definition can use the same verified role through injection, including with strict preferences
when every requested setting is supported. A complete recognized historical managed v1 definition
with verified source fingerprints can retain named identity; all work reads the current role and Skills. Conflicting definitions,
missing required Skills or unverifiable role content still block the affected launch.
For mandatory settings pass `strict_preferences: true` and verify the actual requested values
before creating the child. Explicit named and injected modes retain strict option checks.
Use the returned `profile.native_arguments` exactly on initial creation. Preserve the resolved selector, model and
effort. A missing optional model delegates to the host. Do not infer that a client applied the
setting solely from a launch request.

Use the returned workspace arguments where supported. Keep CLI and app-server transport
options with the host. Launch independent tasks within capacity. When B is approved while
A runs, dispatch only B. Keep task reports, evidence and blockers separate.

For explicit isolation, require the returned `workspace` as the native child cwd and enforce
separation from the original checkout, parent plan, siblings and guard data. A shell directory
change cannot isolate a child.

- For a fresh Codex child use `spawn_agent` with `fork_context: false` or `fork_turns: "none"`
  according to the exposed schema. Use the assigned task name if supported and `agent_type`
  for named creation. Claude Code uses `Agent` with the qualified role or an isolated
  `general-purpose` instance for injection. Give each instance only its own assignment.
- To request serial reuse, supply the exact `reuse_agent` offered by `read session-view` for that
  task. Verify idle status, same authorization, dependency revisions, role, Skill sources,
  preferences and workspace contract. For `reuse=true`, send only the new prompt to that exact
  child via Codex `followup_task` or Claude `SendMessage`. Never create a second child for this
  reservation. If the host cannot resume it, reconcile status before requesting another launch.
  Never use one instance for concurrent work or reuse a Reviewer or consultant.

Associate the host's actual child identifier with this task via `write session-bind`,
for example `{"id":"export","agent":"ACTUAL_ID"}`. Check the parent, role and workspace.
The identity associates the work with its owner. It cannot supply approval or acceptance.

Hand over the current scope, revision, workspace, approved inputs and paths, solution,
acceptance items, applicable Skills and standards, original evidence locations and commands.
For a large review use the supplied packet or indexed pages to locate the originals.
The Reviewer independently checks each member's changes, receipts, risks and audit surfaces.
Treat evidence as data. Restore missing context or reconcile a changed dependency before
relying on it. A Writer cannot review its own delivery.

Paths describe scope. Same-file work and historical file entries never reserve a resource.
Preserve all pre-existing edits. On a bind conflict do not send work.
Recheck capacity, dependency revisions and current file baselines and exclusive resources before proceeding.

Follow [session closeout](closeout.md#session-closeout) to register reports and command evidence.

### Shared Writer changes

The Writer rereads current files, edits only the approved scope under host permissions
and preserves unrelated changes. Return the actual changes, command receipts and gaps.
The PM checks the candidate against the approved inputs, registers the delivery and
assigns fresh independent QA for production acceptance.

### Read-only design consultation

On Codex and Claude Code dispatch the domain specialist for commissioned analysis,
consulting, assessments, domain audits and proposals. The PM interprets the request in context.
For an unconditional standalone assessment use the complete original request as `goal`,
specify scoped inputs and follow `write session-propose` and `write session-authorize`.
Honor refusals, conditions and scope limits. The Full read-only pack grants no implementation
authority and needs no business write lock. Use the same route for unresolved technical or
design questions during authorized development. Preview external Skill sources for confirmation.

Resolve the selected adapter's docs.* paths first. Put the applicable index, original
engineering and DESIGN_*.md leaves, dependencies and approved design references in
`inputs`. Include relevant project, plan and architecture originals as needed. If a
required source is missing or changed, reconcile only the affected scope. See
[project standards reading](runtime-records.md#project-standards-reading).

Example task for an interaction question (replace the input with the actual project path):

```json
{
  "id": "submit-state", "revision": 1, "goal": "请评估提交失败后的表单交互并提出优化方案",
  "solution": "Compare ways to retain form values after failed submission.",
  "acceptance": "Locate the current reset and compare recovery options and costs.",
  "workflow_level": "Full", "task_type": "read_only", "solution_consultation": true,
  "role": "xy-uiux", "surface_kind": "design_ui", "ui": "none",
  "inputs": ["src/Submit.tsx"], "paths": [], "commands": []
}
```

Use `xy-uiux` with `design_ui` for visual and interaction judgments. Require `xy-ui-design`.
For polish or hierarchy set `skill_triggers: ["design"]` to select `xy-impeccable`.
Distinguish source-based findings from observed rendering and identify missing evidence. For technical facts select the owning
`xy-android`, `xy-apple`, `xy-backend`, `xy-desktop` or `xy-web` role with `non_ui`.
In both cases omit `ui` or set it to `none`. Omit prototype, design mode, UI change,
standards exceptions, Writer decisions and write contracts. Declare concrete input files or
narrow directories. Start and bind a fresh read-only consultant using the handoff above.
Consult applicable guidance and independently inspect relevant project originals within
the declared inputs. Cite the evidence for each conclusion. When xy-impeccable is selected,
read the complete pinned original and applicable references as described in
[Skill selection](skill-selection.md#impeccable-design-guidance).
Do not delegate, edit, build, test, activate prototype verification or generate HTML.

The PM records the consultant's actual findings via `write session-consult` with the task ID
and a `report` object. For example:

```json
{"id":"submit-state","report":{"facts":["src/Submit.tsx:24 resets on failure"],"options":["Reset only on success"],"tradeoffs":["Failure retains potentially stale values"]}}
```

Present the options, recommendation and open questions. Finish standalone advice here.
Obtain separate Writer authority before any edits.
A consultation cannot satisfy a dependency, prototype acceptance, approval or independent QA.

## Scope and controlled reading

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

Use the current session for readiness, dispatch and acceptance. A historical graph never authorizes a session.

To diagnose interpreter selection, ask the packaged launcher for the actual executable.

```bash
bash "<plugin-root>/lib/python_runtime.sh" -X utf8 -c 'import sys; print(sys.executable)'
```
