At project inception (`立项确认`), use the user's chosen route. Offer prototype followed by development after acceptance, direct development, or prototype only when the choice is open. A route choice does not accept any concrete page. Verify the actual prototype and obtain acceptance for the matching pages and version before dependent development. Prototype-only work ends at design delivery. Non-UI work needs no route question.

For a new page or flow, check this request's goal and acceptance first. Take confirmed decisions affecting the prototype from the same requirements topic, including roles, state transitions, permissions, failure messages and recovery. Hand only ready scope to `xy-uiux`. If a material choice remains open, the PM obtains the decision first. Use the prototype to present and test settled behavior. On retry, reuse settled choices and ask only about changed scope. A revised page still needs acceptance for its current version. See [confirming the current request](requirements-confirmation.md).

At design handoff, the PM [claims each ready independent prototype task](dispatch.md#session-handoff) and binds it to the `xy-uiux` instance actually created by the host. If the task needs a new concrete page, the PM runs the pinned template preparation entry from the currently verified physical plugin before dispatch:

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" prototype-templates provision
```

For a PM with a SessionStart locator, insert `--session-data "<record>"` immediately after
`source_pack.py` for this command and other PM resource calls in the original project.
For the dedicated Claude PM use the fixed `/bin/bash -p` launcher and `-ISB -X utf8`
arguments from the Claude PM guide. Provision only the authorized same-version
package templates. This step does not create or edit project pages.
Never forward that locator to a child. The entry publishes only the package's official
HTML/CSS and reuses existing resources once it verifies the same version and bytes.
Forward the complete bound scope and `instructions.prototype_templates` to the designer.
In an isolated host, the PM verifies the active source and registry status. Do not ask
a confined Writer to list plugins, change host preferences or discover another data root.
The designer independently checks that pair under the [concrete prototype contract](../../xy-ui-design/references/prototype-canvas.md).
For a managed Writer, approve the [static command for the bound workspace](../../xy-prototype-verify/SKILL.md)
before dispatch. In shared Claude mode keep the exact `claude_prototype_prefix`
from `read permissions` and only the approved page arguments. File display cannot
replace prototype validation. Keep the same command for same-scope revisions.

Assign only the concrete HTML paths. On the shared project root, the designer
makes [direct edits](dispatch.md#shared-writer-changes) and verifies the result.
Never copy a workspace or unapproved template into the project. For an explicitly isolated
binding keep all edits inside the assigned copy.
The only extra file permitted for a new page is an explicitly authorized missing sibling
`prototype.css` from the same template pair. Include the approved requirements Markdown,
existing styles and other dependencies in `inputs`. The PM prepares
the shared canvas and review in the original project using the
[session visual protocol](closeout.md#prototype-visual-acceptance).

- Ordinary low-risk Light UI copy uses production_ui with existing UI-Conformance, zero design delta,
  real resolved/frozen authority and engineering/design standards. Retain minimum verification and
  handoff risk assessment without forcing Full planning/confirmation/QA. Actual design/interaction
  changes are Full; non_ui labels, empty authority or splitting changes must not bypass standards.
- `project.yaml` → `docs.standards_root/prototype/` is the stable prototype workspace.
  It keeps one in-page developer notes per page and its page dependency
  fingerprint. Required-prototype QA lets the machine read complete bytes; the QA Agent reads only
  that contract and the smallest relevant source slice. A waived route skips old-prototype
  comparison but keeps production UI/accessibility QA.
- Classify `UI-Conformance` only when current approved requirements and controlled evidence fully
  determine the result. Record `route: UI-Conformance`, `design_delta: none`,
  `prototype_policy: not_applicable`, `prototype_decision: null`, structured resolved
  and fingerprinted `design_authority_refs`, affected surfaces, and the objective justification in
  the task pack.
  It does not dispatch `xy-uiux`, does not mutate a prototype, and does not require
  `visual_approved`. Except for the explicit Light copy above, it remains Full, retaining Full planning coverage,
  xy-plan, applicable user decisions, xy-build-verify and integrated QA; Light does not relax other UI changes.
- A `UI-Conformance` task must not edit `docs.standards_root/DESIGN_*.md`. Its production writer
  uses the frozen authority references and declares both UI and accessibility audit surfaces.
  Missing, stale, contradictory, incomplete, or choice-requiring evidence stops the affected write:
  reclassify the request as `UI-Patch`, `UI-Page`, or `UI-Flow`, update the plan, and reopen
  only the requirement, solution or page decision affected by the actual change. A small diff, delivery pressure, or a
  request to skip design is not proof of a zero design delta.
- With `prototype_policy: required`, `UI-Patch`, `UI-Page`, and `UI-Flow` production tasks use
  `design_delta: changed`, depend on the matching `xy-uiux` task, and carry a resolved
  `prototype_contract`. Each prototype authority maps
  exactly to `visual_approved:<authority_id>@<content_fingerprint>`; a stale, generic, or unrelated
  visual Gate does not unlock production. The task also carries the selection record below; a PM
  default or existing prototype files cannot substitute for user choice.
- Both design-change branches carry `prototype_decision` with source
  `requirements_confirmation_user_choice`, a stable `user:` choice reference, the current
  requirement SHA-256, exactly matching affected surfaces, `recommended_policy`, a non-empty
  `recommendation_reason`, and `selected_policy` equal to `ui_change.prototype_policy`. The PM must
  not invent or default this record. When `selected_policy: waived_by_user`, the task has
  no prototype-design dependency, no prototype write, no `prototype_contract`, and no visual gate. It keeps
  `requirements_approved` and any required solution decision, production ownership, build verification, standards conformance, and
  full ui and accessibility QA. QA PASS still permits document projection and PM commit assessment;
  absence of a newly updated prototype is not itself a finding.
- A waived task may depend on authorized `standards_only` maintenance, but not on prototype-mode
  work through any dependency chain. Required-prototype work cannot substitute a standards task
  for the matching prototype task. Standard adoption refreshes only affected task authority.
- For an explicit production-only revision during implementation/acceptance, follow WORKFLOW's
  `Production-only revisions after prototype approval` and the
  [plan lifecycle](plan-lifecycle.md). The user's unambiguous current instruction can
  resolve scope and prototype choice without a duplicate confirmation. Replace affected worker/QA
  inputs; do not reopen the old designer or synchronize prototype files. Keep unaffected authority,
  actual task-level verification, and the separate production-path owner. Merely approving a
  prototype for implementation is not a waiver; neither is a generic defect report.
- Required-prototype work in existing or second-development projects without an approved design baseline first runs
  an `xy-uiux` current-product audit. Record `baseline_ready`; do not ask for another
  business confirmation.
- In the baseline Task Pack, the PM authorizes `docs.standards_root/prototype` as configured in `project.yaml` and the exact `docs.standards_root/DESIGN_*.md` leaves requiring maintenance. Include `xy-ui-design` in `required_skills`.
- In each prototype Task Pack, state the design judgments to make or the approved instructions to execute in the task goal or acceptance. The designer applies [design method selection for xy-uiux](skill-selection.md#design-method-selection-for-xy-uiux) to that scope.
- With `prototype_policy: required`, `UI-Patch`: targeted artifact or fragment, then `prototype_verified` and
  `visual_review_ready`.
- With `prototype_policy: required`, `UI-Page` and `UI-Flow`: automatic `ia_ready`, prototype work, then explicit
  `xy-prototype-verify`, `prototype_verified`, and `visual_review_ready`.
- The `xy-uiux` task owns deterministic static prototype-verification coverage. The design Agent self-checks
  requirements coverage, standards conformance and delivery consistency in the same handoff, using existing
  static_checks/blocking_findings/result. Add no independent prototype QA, report or approval. The user gives
  final confirmation; functional QA after production implementation remains. The PM reviews
  current scope, evidence freshness and consistency, fingerprints, and the approval handoff. Before
  user handoff, independently compare the concrete behavior, developer notes and linked requirements with the frozen approved
  requirements, applicable approved solution decisions and acceptance criteria; return missing, invented, broadened, or conflicting
  behavior to `xy-uiux`. This semantic review does not invoke a browser. The PM does not repeat
  deterministic checks already proven by current evidence.
- Prototype verification MUST NOT invoke Computer Use or browser automation by default. Only an
  explicit user request to automate the prototype, or diagnosis of a concrete prototype failure
  reported by the user, permits the smallest scoped browser operation. Complexity, risk, host
  capability, or PM preference does not make browser evidence mandatory.
- Request only the smallest affected static recheck when evidence is missing, stale,
  contradictory, or fingerprints mismatch. The PM does not supplement missing browser evidence,
  repeat completed static verification, or create a new confirmation gate.
- The active concrete page and its in-page developer notes are the design evidence.
  On Antigravity, use the concrete original that passed static verification. On Codex and Claude Code, the PM's `session-visual` preparation runs `prepare-delivery` and `open` before freezing delivery. Run this for new and revised originals, including legacy entries, within the approved page list. The PM syncs xy-viewer/ on verified landing and checks it again before service startup. Check the concrete file:// canvas, selected page and collapsed directory. Missing host storage or a failed review keeps the handoff pending. Canvas and review read the same physical original. Do not generate a navigation index for a new project. An existing index registration applies only to the historical branch and cannot replace concrete-page evidence.
- For `UI-Patch`, `UI-Page`, or `UI-Flow` with `prototype_policy: required`, at `visual_review_ready`, ask once for
  `visual_approved` bound to the concrete changed pages,
  changed scope, declared operation sequence, and verified page dependency fingerprints. Reopen
  only the affected confirmation after a material change or when equivalence cannot be established.
  A fingerprint mismatch blocks use of stale evidence until the smallest recheck completes; it does
  not by itself require another user confirmation. Carry non-material changes forward only under
  WORKFLOW's scoped old/new-delta review, retained user approval and verified fingerprint rule.
- The PM MUST provide a direct link to each concrete changed page.
- On Antigravity, deliver the concrete page by absolute path or file URI, with the changed scope and steps for the user to confirm. Use the dependency fingerprint from static verification. On Codex and Claude Code, supply the prepared concrete-page file URIs and the verified review link. The file shell uses a non-secret binding only to open an HTTP review of the same page in a noopener tab. It holds no control token. If it expires, the PM repeats preparation for that scope and refreshes the links. Do not guess a port or cold-start the service.
- The visual-confirmation workflow MUST NOT generate, persist, attach, or present screenshots.
- Approval remains in workflow task state. Do not create companion design, mapping, or baseline
  Markdown; a Manifest; a screenshot directory; or a companion approval file.
  Preserve the approval source, scope and fingerprint in the existing plan when plan policy saves
  one. The same plan is a recovery aid, not an independent approval authority.
- Required-prototype production UI work cannot start before its approved concrete pages and
  fingerprints have `visual_approved` state. `UI-Conformance` and `waived_by_user` have no such
  gate. Dispatch depends on the approved scope, applicable solution decisions and the route’s frozen authority or prototype decision.
- For a new project, one platform owner builds and verifies the UI Foundation before
  feature-page writers run in parallel.
- Pending UI gates block production UI paths, not every unrelated workstream. Read-only
  diagnosis may proceed. A non-UI writer may proceed only after clarification, exact
  owned paths, a path and semantic conflict check, and confirmation that it has no
  semantic dependency on the pending UI decision; otherwise it waits.
- The `visual_approved` gate is a selective DAG edge: it blocks only tasks that declare a dependency on
  that gate. When the exact gate resolves, dependent tasks enter the ready queue
  immediately; unrelated branches continue.
- `contract_ready`, `plan_ready`, `BUILD_VERIFIED`, QA, and closeout projection are
  automatic evidence states. Platform security prompts remain mandatory for destructive,
  production, paid, external-mutation, or privileged operations and retain their separate authorization.


<a id="登记具体页的视觉批准"></a>

## Record visual approval for concrete pages

For a current session task use [session-visual](closeout.md#prototype-visual-acceptance)
only. The following example applies to an existing graph with a separate production
task and a graph SHA. Do not create a graph or ask for another decision for a C+ receipt.

Check that the prototype Writer for the same request has delivered, that `prototype_verified` and `visual_review_ready` are complete, and that the user has explicitly answered for the concrete pages, scope and interactions. The PM then submits one separate `approve_visuals` patch using the current graph SHA. Replace the string placeholders below with actual values from this round.

```json
{
  "approve_visuals": [{
    "request_id": "checkout",
    "task_id": "web",
    "requirements_fingerprint": "<64 lowercase hexadecimal digits of the approved requirements SHA-256>",
    "authority_id": "settings",
    "path": "docs/standards/prototype/settings.html",
    "previous_fingerprint": "<current content_fingerprint of this page in the graph>",
    "dependency_fingerprint": "<verified dependency fingerprint for this page>",
    "approval_ref": "user:checkout/settings-review",
    "changed_scope": ["保存设置时的确认范围"],
    "interactions": ["打开确认框，取消后返回设置页"]
  }]
}
```

Record visual acceptance in the C+ session through `write session-confirm` (first `phase: "prepare"`
for the managed delivery canvas and review binding, then visual confirmation referencing the user's
native reply). The Harness checks the request, task, requirements fingerprint, page ID, physical path
and static local dependencies, rejecting stale bindings or changed artifacts before releasing dependent
production Writers.

For first registration, use the page fingerprint currently in the graph as `previous_fingerprint`. For rework, the PM first coordinates with active Writers and uses an ordinary status update to return affected tasks to pending. After changing and re-verifying the actual page or dependencies, check the user's authorization for this version against what changed. Submit the same operation with the original binding and new fingerprint. If a registered page's bytes change after approval, redelivering the prototype alone does not release associated Writers for readiness, formal export or new delivery registration. The page fingerprint and approved scope must match again. Resubmitting an unchanged accepted approval with the current graph and page fingerprints is idempotent.


With Git worktrees, the PM records each Writer's execution tree, baseline and delivery checkpoint and the request's integration tree in the same graph. For visual approval, verify the design Writer's delivered commit and actual page resources. If a registered integration revision contains that design, check the page in that candidate as well. A production Writer's baseline must include the design checkpoint. Verify claims, handoffs and delivery registration against the worktree in which that Writer will actually run. QA checks the composed page at the current integration revision. The main tree may retain an old page. A missing worktree, baseline lacking the required commit, drifting HEAD or page dependencies prevent use of the affected approval. For an existing multi-parent commit, the corresponding ancestry is sufficient. Worktrees need not share a HEAD.
