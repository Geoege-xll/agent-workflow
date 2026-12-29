# Current session protocol

Run the exact verified SessionStart Harness from the same project. Preserve the physical launcher,
the current `--session-data`, and any `--pm-id`. After a marketplace or version change, use the
fresh trusted SessionStart command for the original PM and physical project. The current locator
generation is required for writes; the old compatible marketplace entry can still inspect the one
original history. If a history is missing, duplicated, damaged, or incompatible, preserve the originals
and inspect maintenance evidence before proceeding. Loss of an adopted legacy plan does
not authorize a replacement. The independent maintenance entry can inspect the original
PM, project and history without SessionStart. Use `read source`,
`read permissions` and `read session-view` for inspection. Limit permissions to the required
private session and shared guard location. The PM may also write to the exact
`optional_feedback_directory` returned by the Harness for Native diagnostics when permitted.
Never grant a child access to that directory or grant broad access to the host configuration root.
If `feedback` is `unavailable`, report that the last displayed record may be stale. Continue using
actual session records and evidence. Use the private locator only for PM coordination.
Native workers use development helpers under host permissions. For each
`write session-*` action supply one JSON object (parser limit 1 MiB, host argument limits can be smaller), on stdin for Codex or as the last single-quoted argument for Claude.
Use host capabilities for scheduling. Never edit private plans or locks directly.
For a scheduling refresh or a known closed-task status check, use `--compact session-view` after the identity options.
In that response follow `integration.lead` to the row with the complete member list and Reviewer identity.
Keep each member's own status and receipt. This view omits binding detail. Use full `session-view` on recovery, conflict or missing context.
Check the current task, actual host identity, scope and revision when a result arrives.
Forward only relevant facts and references. Restore missing originals after context loss.
Use [session closeout](closeout.md#session-closeout) for PM document checks.
For production, `paths` are the exact Writer scope, `inputs` are read-only dependencies and
`output_contracts` describe business deliverables. For non-prototype work, agree explicitly
on any narrower persistent `acceptance_paths` within `paths`. Omission keeps the whole write
scope. Verify the entire delivery through closing. Retention decisions grant no cleanup rights.

A closed record describes acceptance at that time. Read it with `session-view` or
`read session-pm-check report TASK`. Distinguish closed, consulted and reverified results.
Inspect historical archives separately for authorized maintenance. Never refresh a recorded
PASS from current files or silently reopen work. An explicit request to verify today's
implementation starts a [new read-only task](#confirmation-and-reverification).
For an explicit archive equivalence check use `read --archive-equivalence-from-receipt TASK RECEIPT session-pm-check report TASK`
with the original identity options and an existing cleanup or equivalence receipt. Alternatively
supply `--archive-equivalence EXPANDED_TREE FROZEN_ZIP` for the exact approved pair.
Report missing or changed originals separately from the historical verdict.

## Role choice and launch settings

Specify `task.role` when authorizing a specific engineering Writer or when automatic module discovery cannot resolve a single stack. Split independent stacks by ownership. Prototype work uses `xy-uiux`. Each review uses a new `xy-qa`. The selected role determines the required Skills. Model and effort come from the applicable native preferences. Do not add model or effort overrides to the task.

For `session-start` pass `isolated_workspace: true` only after confirming host confinement. Include the observed `native_fields` of the creation tool, using `fork_context: false` or `fork_turns: "none"` on Codex, `agent_type` on Codex when exposed and the required `subagent_type` on Claude. Report `model` and `reasoning_effort` on Codex or `model` and `effort` on Claude only when actually exposed. Claude effort also requires an observed `claude_version` of at least `2.1.292`. In auto mode use the reported host defaults for unsupported optional preferences.
Use `strict_preferences: true` for mandatory preferences. Never infer a requested setting ran. Choose `mode` from `auto`, `named` and `injected`. Injected mode requires the same task and role instructions on a generic child. Always preserve the same professional role and settings. See [session handoff](dispatch.md#session-handoff).

## Task Skill scope

Apply the [shared selection policy](skill-selection.md) in both modes. Merge the following optional
fields into the session proposal as needed. Choose triggers from observed gaps, never from a role
name alone. This example assumes the actual project already supplies the named check in `commands`.

```json
{
  "required_skills": ["xy-mobile-ui"],
  "skill_triggers": ["swiftui"],
  "supplemental_skills": [],
  "skill_commands": {"xy-mobile-ui": "make check-layout"},
  "qa_required_skills": ["xy-mobile-ui"],
  "qa_skill_triggers": ["mobile_ui"],
  "qa_supplemental_skills": [],
  "qa_skill_commands": {},
  "audit_surfaces": ["accessibility", "concurrency"]
}
```

Material choices use `solution_decisions`, an array of objects with unique lowercase `id` and
the exact `content` presented in the proposal. Omit routine choices. A material decision
needs explicit approval for the affected scope. Record the source, limits and applicable
decision, including external dependencies. A route alone cannot decide the solution.

The Writer and Reviewer have separate lists. Default Skills always apply. Trigger names are
`swiftui`, `web`, `mobile_ui`, `prototype`, `browser` and `design`. The PM lists an essential
dependency in the corresponding required list. An unavailable recommendation alone does not
block work. A command binding requires a selected Skill and an exact approved verification
command with a real receipt for the current candidate. Reading an entry cannot prove execution.
C+ adds standards-conformance to all reviews and UI and accessibility for UI work.
Use `design_mode: standards_only` for exact DESIGN_*.md leaves without prototype work.
For each concrete HTML delivery and correction, include the exact workspace-specific
[static validator command](../../xy-prototype-verify/SKILL.md) for every assigned page
in the approved list. Require the designer's actual successful command receipt and
recheck page dependencies at delivery.

Apply the selected role and required Skills to each assignment. Engineering assignments require
`xy-code-standards` again for QA. Reviewer surfaces `code` and `engineering-conformance`
require that entry, while `ui`, `accessibility` and `design-standards` require
`xy-ui-design`. Declare any other essential specialist entries in `qa_required_skills`,
including on standalone reverification. Report omissions even if a prior review passed.

For a host-exposed external Skill use a `skill_sources` object keyed by the Skill name. Each value
has exactly `path` (absolute physical path ending in /name/SKILL.md) and `sha256` of that file.
Use the key `external-xy-mobile-ui` for an external source named xy-mobile-ui, for example.
Present the actual source and digest in the proposal before confirming. Do not scan for other
files. An individually bound source may remain unselected until the child needs it. A new
external source or a changed dependency requires a revised proposal. An extra built-in may
be selected without a new proposal within existing permissions. Use the real qualified source.
Read selected adapters and upstream references separately. Do not claim vendor execution from
an adapter read. No Skill grants privileges or widens scope. Restore missing required text
from the verified source. Report unavailable prerequisites to the PM.

The PM records actual reports and receipts under [session closeout](closeout.md#session-closeout).
When changes could affect the verified candidate, check the current files and repeat affected
checks as needed. Preserve valid originals, failed findings and necessary resource protection
independently. The host owns execution and termination.

## Inception and dispatch

1. Only prepare a proposal for a concrete request. Discussion, quotations and rejection authorize
   no launch. Omit revision to select the next revision, and omit adapter only with a single project layout.
   For shared prototype work omit commands to bind the packaged static check to the selected pages.
   Check [document impact](closeout.md#document-impact) against configured originals before choosing
   the five document fields on first intake. Do not inherit an example's no-op. For standard Writer tasks without
   protected-path exceptions, omit `standards_contract` and `controlled_document_access` to let
   `session-propose` auto-derive and freeze them from the configured project adapter, `STANDARDS.md`,
   applicable rule leaves and built-in baselines; pass explicit contracts and `standards_exceptions`
   whenever declaring `protected_paths` or overriding document access. An unchanged revision scope can reuse
   its verified standards contract, access and projection. Exceptions still require current approval.
   Use `session-visual` preparation to refresh xy-viewer/ for an existing page. Do not list viewer scripts as Writer outputs.
   `write session-propose` takes `{"task": SPEC}`. Use a unique ASCII task ID,
   revision 1 initially, a specific goal, solution, acceptance, concrete project-relative Writer
   paths, approved verification commands and the PM's five-field document decision.
   For a session Writer omit `task_type`, `workflow_level`, `surface_kind` and
   `solution_consultation`. They are not Writer proposal fields. Include existing required
   design standards and indices in `inputs` when the designer must read them. For a new
   project, explicitly state which standards are absent and which built-in guidance applies.
   Send a single JSON object. Put the ID and all fields inside `task`. For example,
   for a requested new standalone HTML file at the project root, substitute the exact
   filename as goal and sole path. Use an existing check and declare its inputs.
   For Claude PM Bash use one line with the entire JSON object in single quotes after session-propose.

   ```json
   {"task":{"id":"ride","revision":1,"goal":"ride.html","role":"xy-web","ui":"direct","solution":"Draw the commissioned animation offline.","acceptance":"The saved animation can be paused during playback.","paths":["ride.html"],"commands":["node verify.cjs"],"inputs":["verify.cjs"],"controlled_document_projection":{"project_docs_update":"not_required","change_type":"none","affected_features":[],"project_index_update":"not_required","reason":"The standalone file changes no documented behavior or project navigation."}}}
   ```

   Use this direct route only for a concrete save request. Preserve prototype decisions.
   On a malformed request correct the object. After a transport failure inspect `session-view`
   first. Reuse the proposal, authorization or binding already present. Never repeat a launch
   with unknown outcome. A host denial still applies. Have the specialist create and verify
   the file. Keep independent review. Report any unresolved blocker and the actual file state.

   For an already scoped change with a document update, use the following request.

   ```json
   {"task": {
     "id": "export", "revision": 1, "goal": "订单导出", "role": "xy-backend",
     "solution": "Reuse the existing order serializer and preserve current filters.",
     "acceptance": "Export exactly the selected rows with the approved headers.",
     "paths": ["src/export.py", "tests/test_export.py"],
     "commands": ["python3 -B -m unittest tests.test_export"],
     "inputs": ["src/orders.py"], "dependencies": [], "locks": [],
     "adapter": "project.yaml", "document_paths": ["docs/plans/orders.md"],
     "controlled_document_projection": {
       "project_docs_update": "required", "change_type": "updated",
       "affected_features": ["docs/plans/orders.md"],
       "project_index_update": "not_required", "reason": "Existing topic gains export behavior."
     }
   }}
   ```

   List every verification dependency in `inputs` that is outside the Writer paths; never list
   writable `paths` inside read-only `inputs`. Preserve the adapter, declared documents and
   applicable prototype. Check the project cwd and host permissions. The Writer and
   independent Reviewer each execute the approved checks and return their own evidence.
   For production UI both Writer and QA independently read xy-ui-design. For an accepted
   prototype each reads the bound page and referenced styles before verification.
   Keep the actual native model and effort separate from saved and requested preferences.
   Use [shared Writer changes](dispatch.md#shared-writer-changes) for shared work,
   including prototypes. Use explicit isolation for Claude worktrees, legacy Codex
   resume and checks needing a writable private copy. Keep each child in the assigned
   workspace. Never change a running task's workspace mode.

   Intake freezes a nonempty version 2 checklist for each new production task. Prefer supplying
   `acceptance` with one condition per line and omitting `acceptance_items` so intake derives the
   ordered list from explicit line boundaries, or supplying `acceptance_items` alone (intake joins them with newlines
   into `acceptance`). If both are supplied, the PM owns consistency and completeness. The structured list is frozen verbatim.
   Harness does not split prose on punctuation, conjunctions, paths or technical terms. Keep the approved command list. For example, an export task might use `["仅导出选中行","保留原列顺序"]`.
   Leave the acceptance version to the intake handler. Preserve the list through handoff, independent
   review and joint acceptance. Require the Reviewer's own findings and matching
   command evidence for every item as described in [closeout](closeout.md#individual-acceptance-items).
   On a failed review, complete ordered member rows may distinguish `UNCOVERED` evidence gaps from `FAIL`
   implementation defects with concrete findings. An unclassified rejection needs PM triage. Keep the current
   delivery when only review evidence is missing; route actual implementation defects back to the Writer.

   For an architecture text change, include the adapter's exact `ARCHITECTURE.md`
   path in `affected_features` and its full proposed text in `drafts` under that path.
   Obtain the user's explicit approval of that body and scope. The PM records its source,
   preserves the exact path and digest through independent QA, and checks current authority
   before projection and close. Approval of the general task or path cannot authorize the body.
   Check scope, drafts and predictable index conflicts against the actual baseline. Include the index
   when creating a new architecture document. Keep ordinary navigation changes to
   exact links for verified subjects. Preserve prior delivery blocks and evidence lines.

2. Use `append: true` for additions. Resolve UI choices before admission. `ui` can be `none`,
   `direct`, `prototype_only`, `prototype_first` or `accepted_prototype`. Both prototype stages
   take 1–16 concrete HTML pages for one requirement in `paths`. For new pages the PM can
   additionally authorize creation of a missing sibling `prototype.css` from the same
   official template pair. Existing styles stay read-only. Include the selected
   requirements Markdown, styles and other existing dependencies in `inputs`. Provision
   [official templates](ui-design.md) before dispatch for new pages. The PM owns
   [managed preparation and visual acceptance](closeout.md#prototype-visual-acceptance)
   in the original project. For production using a reviewed page, present its actual contents,
   set `prototype` to the existing HTML path outside Writer scope and obtain page acceptance.
3. For one project inception decision (`立项确认`), compare the proposed deliverables,
   exclusions, solution, UI route, dependencies and acceptance with the user's explicit
   commission. Resolve only real gaps. Register the decision with `write session-authorize`
   for the approved task. A proposal or queue entry grants no additional permissions.
   Check `session-view` after a lost response. Reuse unchanged valid decisions.

   For several independent ordinary non-UI commissions on one turn, use a single
   `{"tasks":[SPEC_A,SPEC_B]}` proposal with distinct IDs and goals. Keep all items
   in the same mode (new or appended). Authorize only the explicitly covered list using
   the corresponding `ids`. Propose tasks containing `drafts` separately, including a new
   topic. Link related members with the same `request_id`.
   Do not combine a consultation, special
   decision, protected exception, prototype or reverification with that list.
4. At each user or child event re-evaluate ready work and use [session handoff](dispatch.md#session-handoff).
   Discuss B while A runs. On a confirmed addition, dispatch independent work within current
   capacity and explicit dependencies. Retain blocked work locally and make room for QA.
   Do not promise background scheduling after session exit.
5. To pause, cancel or resume a named item, verify the actual instruction and use
   `session-pause`, `session-cancel` or `session-resume` with its ID. Check actual writes
   and conflicts before [release](dispatch.md#interruption-and-release). Use `session-retry`
   for affected work under unchanged approval. A scope change needs a new approved
   revision after conflicting work has stopped.

## Confirmation and reverification

The PM determines what the user explicitly authorized from natural language or verifiable
upstream authorization traceable to that decision. Record the source, approved actions,
scope, constraints and unresolved choices. A response need not follow a particular native
question or use prescribed words. If the referent is unclear, ask only what remains open.
Discussion, tool success, an unsupported assertion and silence cannot grant authority.
Honor conditions, refusals and withdrawals. High-impact actions, resuming a cancelled
scope, protected patches and concrete page acceptance each need explicit applicable approval.

The ID-only form of `write session-authorize` (`{"id":"export"}` or batch `ids`) records the
latest user input as approval. Use it only when that input itself clearly commissions the
ordinary scope of every listed item. A status query after approval is not its source.
Reuse a valid existing record. If registering earlier authority or a contextual reply,
cite the original decision and its referent via the explicit form below. Check intervening
limits first. Without authority, leave implementation pending. Never manufacture a decision.
Use the explicit form for high-risk operations, architecture text, protected changes and
any scope requiring a new decision. Never reuse a refused or withdrawn source.

```json
{"id":"export","decision":{"source":"<unique source of the user's decision>","scope":"<proposal digest>","kind":"<proposal decision_kind>","outcome":"approve","quote":"<user's actual words>"}}
```

Use the proposal's `digest` and `decision_kind` as `scope` and `kind`. Use a verifiable
`reference` in place of `quote` when citing the original authorization. Record the
actual outcome as `approve`, `refuse` or `withdraw`. Only approval authorizes work.
For architecture text also pass the proposal's complete `architecture_decision`
alongside `id` and `decision`. Never ask the user to supply internal fields.

For an explicitly requested extra decision or an independent unresolved issue, submit
`additional_business_confirmation` with `name`, `reason`, `decision_scope`, `options`,
`evidence` and `resume_condition`. Describe what must be resolved for work to resume.
For a pending decision, show the full decision and request the specific choice. Preserve the
original user turn establishing the decision.
Do not add routine signatures. Reuse identical verified solution decisions within a request
without reusing the previous commission. A changed decision needs reconciliation.

After a session change inspect the project plan, actual edits, review evidence and guards.
Read current project engineering rules and authorized exceptions from the original sources.
Check both parent and nested project boundaries, even for a directory grant.
Shared restrictions never approve a patch. Do not clear locks or import a different PM plan.
For independent read-only checks send a separate `session-propose` request with the same outer `task` key.

```json
{"task":{"id":"verify-export","revision":1,"goal":"复验导出","solution":"核对当前输出","acceptance":"检查通过","reverify":true,"audit_surfaces":["code"],"paths":[],"inputs":["src","tests"],"commands":["python3 -B -m unittest tests.test_export"]}}
```

Keep each verification objective in `acceptance` (for example,
`"acceptance":"逐项核对导出内容；逐项核对导出格式"`). Do not copy implementation
fields `acceptance_items`, `dependencies`, `document_paths` or
`controlled_document_projection` into this read-only proposal. They are rejected
with `omit non-read-only reverification fields:` followed by the sorted offending
field names; remove those fields and retain the objectives in `acceptance`.

Choose real inputs and checks that leave the workspace unchanged. Reuse a matching
direct read-only commission. Otherwise present the inputs and checks and obtain a
clear answer such as `按上述范围只读复验`. Authorize and use normal start, bind and review with a fresh xy-qa.
A successful `reverified` result applies only to the current snapshot. It cannot close
implementation, approve documents or release a guard. Use retry for stale evidence.

Reverification defaults to engineering. Declare design-only surfaces for a design review
and both `code` and `ui` for a mixed review. Before reruns, independently read the bound
index and every applicable project standard and linked dependency in full. Missing
sources or changes invalidate affected evidence. Keep using built-ins when no applicable
project rules or index exist.
For an open delivery missing only review evidence, retain the verified work and use
the applicable review-only retry.

## Project concurrency

Use host permissions for authorized project development, including nested repositories,
builds, dependencies and configured local development/test databases, Redis and APIs.
Request no extra workflow access approval. Check service identity and port occupancy before
starting a server and reuse a matching instance. Production and destructive operations
require their own authority. Keep ordinary resource locks empty. Reserve a common key
such as `ddl:shop:orders` or `exclusive:port:8080` only for a separate conflicting change.
List exact output files in `paths` when known. Declare a directory only for a subtree change.
Reads in `inputs` do not block writers. Revalidate changed snapshots before using evidence.
Defer shared document writes to the final PM projection.

Use `dependencies` for prerequisites to start work. Within one plan, put existing task IDs
in `qa_dependencies` when only independent QA needs the handoff. Split dependent integration
code into a later task if necessary. For another PM, verify the actual handoff before that step.
After a restart use the fresh SessionStart command. For interrupted work inspect the
original assignment, host status, actual changes and guards. Use `write session-recover`
with `{}` for recovery as needed. The PM evaluates the returned facts before retrying
or releasing protection. Never take over another PM's plan. Continue independent work.

## Requests spanning deliveries

Give every Writer for one Full request the same `request_id`. When omitted it defaults to the
task ID. An addition to task A can use `request_id: "A"`. Preserve independent approvals and
dependencies. Assign each controlled document to one PM projection in the request, including
`document_paths`. Declare actual repository files in paths and inputs. To include committed
work, supply `review_base_revisions` mapping project-relative repository roots (use `.` for
the project root) to full base commit IDs. All committed changes must fit the Writer scope.
Without a base, the current HEAD is the baseline. Never count pre-existing edits as new work.
Follow [joint acceptance](closeout.md#joint-acceptance) before PM projection or closure.

For professional assessments and unresolved Full choices follow [read-only consultation](dispatch.md#read-only-design-consultation).
A new Writer needs its own authorization and decision evidence after consultation.

## Project standards reading

Read the verified role instructions, bound Skills, approved decisions, applicable project
standards and referenced design authority before acting. Use the exact revisions in the
handoff. Missing or changed authority requires reconciliation by the PM. Bind relevant
standards, prototypes and public interfaces in the review inputs.

Resolve `docs.standards` and `docs.standards_root` from the selected adapter. Follow
applicable engineering and DESIGN_*.md leaves to their original hard rules, dependencies,
exceptions and protected paths. Apply them alongside built-in rules. Check adopted design
parameters and approved pages, plus relevant `docs.project`, `docs.plans` and architecture
sources. Where no index or applicable project rules exist, keep existing notes and use
built-ins without creating placeholders. Reconcile missing or changed sources only for
dependent work.

When project standards exist, submit the schema 2 `standards_contract` and
`controlled_document_access` in the proposal. Declare protected boundaries from the project's
engineering hard rules in `protected_paths`. Check the current project again in a new session.
Use a permitted extension first. For an unavoidable direct patch, present each
`standards_exceptions` entry in full for explicit approval. Include
`rule_id`, a unique `gate` such as `exceptional:upstream-fix`, `reason` explaining why the
extension fails and the impact on upstream synchronization, the exact protected intersection in `patch_surface`,
`rollback_plan` and `verification_commands` drawn from the approved commands. Require a human
decision on the stated impact. For a parent path covering a protected subtree, a single file
cannot authorize the entire intersection. Show each affected directory and require explicit
approval of the full protected scope. File approval cannot expand to a directory.
Never infer approval from a general instruction, consultation, pasted receipt or PM flag.

## Cross-platform acceptance

Verify each affected platform, applicable state and shared journey on the actual delivery.
Record the platform, observed behavior, relevant command and evidence for each acceptance
target. Preserve real UI, interaction, accessibility and error-state probes where applicable.
Do not infer one platform's result from another, or count unavailable checks as passed.

## Read required long documents completely

Use the current source and version throughout a required read. Restore any truncated portion.
Do not infer missing passages from the outline or another instance's summary.

## Read long documents under the current contract

After compaction, recover the current stage, versions already read, still-valid decisions and current gaps from the current Task Pack and handoff. For example, checking an approval brief requires only “Concise user approval brief” in task-graph. For rechecking changed resources, start with “Handoff and valid evidence” and the applicable delivery type in verification-scope. Use `--section` for a known heading and check dependencies and exceptions. On first use, source revision, incomplete handoff, material context loss or a required full read, restore the scope actually required. A heading list or summary cannot stand in for a required full read.

To locate material in long Markdown, first use `--outline` for top-level headings, then repeat `--heading` to specify a parent-to-child path. A path with `--outline` lists direct child headings only. A path alone returns the section's direct text and direct child headings. Add `--subtree` only when child text is needed. Read a known heading path directly. Use the parent to distinguish repeated headings on different branches. Try the architecture template at the workflow source root:

```bash
bash lib/python_runtime.sh -B -X utf8 lib/documents/context_read.py templates/docs/ARCHITECTURE.md --outline
bash lib/python_runtime.sh -B -X utf8 lib/documents/context_read.py templates/docs/ARCHITECTURE.md --heading 项目架构 --outline
bash lib/python_runtime.sh -B -X utf8 lib/documents/context_read.py templates/docs/ARCHITECTURE.md --heading 项目架构 --heading 关键调用与数据流
```

Use heading lists only for navigation. In the actual project, use current files and headings, following adjacent constraints and original links as needed. `--limit` applies to headings and body alike. For the next page, retain the mode and heading path and use the previous response's `next_offset` and first response's `sha256` as `--offset` and `--expect-sha256`. A selection's `eof` marks only its own end. In plugin mode, use the helper from the same physical package as shown below.

Use the existing contracts for literal `--find`, complete `--section`, line ranges with `--lines`, full-text paging and Task Pack reads. The tool reads a single file as needed.

- For known code or log lines, use `--lines` to read an inclusive range of original text, counting from 1. Long lines are paged by character budget. On continuation, retain the same line range, full-file SHA and next offset returned by the previous page. See [QA source evidence by symbol and line range](../../xy-qa-review/references/implementation-acceptance.md#inspect-source-by-symbol-and-line-range).

- Each instance independently reads the complete current Task Pack, selected Skill entry and any instructions, standards or references explicitly required in full. Follow `controlled_document_access` for controlled materials. For `full`, read contiguously from start to EOF. For `targeted`, read the selected clauses or sections and include their scope, exceptions, governing rules and necessary context. For `skip`, do not open the body. Another instance's summary, a field declaration or a SHA cannot replace the text this instance needs.
- Reuse only material read in this instance from the same physical source and unchanged version,
  whose required original text remains fully available. The complete pack in an authorized native
  Prompt counts as its body; a file reference alone does not. File-only delivery needs one complete
  read. Subsequent calls use the exact reference and SHA without displaying a second copy.
  When a new task branch needs different clauses, restore those clauses and dependencies from the
  current source. Explicit reread requests still apply. Keep no shared read state or ledger.
- Restore actual missing portions when absence, tool truncation or context compaction removes complete
  availability. For actual content changes, restore affected required content and check the rest remains
  available. A previous read does not allow new rules to be skipped or require reloading the unchanged whole
  tree. Contract changes still require the latest complete self-contained task pack under the original
  lifecycle; deltas/summaries cannot replace it.
- Locate material first by fixed path, rule ID or heading. Optional `--find` returns literal match positions with limited snippets. Its `eof` means only that the search ended. Expand the required body from the same file at the same SHA, starting at the preceding clause heading when necessary. If there is no match, check headings, adjacent sections and references. Report any required evidence still missing. A match, snippet or machine check cannot prove the required clauses were fully read.
- For a unique ATX (hash-prefixed) Markdown heading, `--section '当前进展与恢复入口'` reads the heading, body and subsections up to the next heading of the same or higher level. Omit `--offset` initially, then keep the same heading and pass `next_offset` with the same `--expect-sha256`. Returned `section_start_offset`, `section_end_offset` and paging positions are Unicode-character offsets in the whole file. In this mode `eof` marks only the section end. When a heading is missing or duplicated, or Setext headings, raw HTML or other complex structure make boundaries unclear, use `--find` and surrounding text as above. Follow references to governing constraints, exceptions and other necessary sections.

An ordinary body page returns the actual physical `path`, `text`, `sha256`, `offset`, `end_offset`, `next_offset`, `eof`, `total_chars` and `total_bytes`.
Positions count Unicode characters and represent half-open `[offset, end_offset)` ranges. Default `limit`
is 6000 characters, maximum 24000. It bounds returned text, not an exact token cap or total serialized-JSON
size; escaping, metadata and host tokenizers add overhead. Reserve enough output budget for the complete
response, or lower `--limit`.

For example, locate a rule with `--find '<rule ID>' --max-matches 3 --limit 240`. Take `matches[].offset` from the same-version response or use the known start of the clause, then expand the original text with `--offset`, `--expect-sha256` and an appropriate `--limit`. For additional matches, keep the same query and SHA and use the search response's `next_offset`.

```bash
# For the first page pass only the physical entry selected by the host. This reads the packaged xy-workflow entry.
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/documents/context_read.py \
  "<plugin-root>/skills/xy-workflow/SKILL.md" --limit 1000
# Continue with next_offset from the last complete response and sha256 from the first page.
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/documents/context_read.py \
  "<plugin-root>/skills/xy-workflow/SKILL.md" --offset "${document_offset:?use previous next_offset}" \
  --limit 1000 --expect-sha256 "${document_sha:?use first page sha256}"
```

For a full read, continue without gaps at each previous body page's `next_offset` until `eof: true` and `next_offset: null`. An empty file or an offset exactly at the total character count returns an empty EOF page. A targeted read ends once the required text and dependencies are complete.

When a page is missing or truncated, retrieve the missing text with a smaller budget.
Reuse complete portions from the same source and version. Never combine versions.

Read unmodified plugin resources against the source manifest. For a release package's discovery entry, use the absolute `skills/<name>/SKILL.md` path under the selected installation root and verify the actual generated body against the release payload SHA. Continue to use project readers for project adapters, business files and task records. For host Skills outside the package, read the actual entry via its own resource mechanism and restore any missing content from that source.

Each call computes SHA over complete original bytes, decodes strict UTF-8 without CRLF normalization and
allows very long single lines across character pages. Concatenating decoded `text` pages in order restores
original UTF-8 bytes. Every `offset > 0` requires a matching `--expect-sha256`. A changed body rejects
continuation. Obtain the current digest and locate the required range again. Retain the safe reader's 4 MiB input limit. Reject
symlinks, hard links, special nodes such as FIFOs, unsafe parents, invalid UTF-8, incomplete/changing reads,
invalid budgets and out-of-bounds positions. Exit 0 returns one page; exit 2 reports input/read errors on
stderr without echoing text. The tool writes no read cache/state.

## Selected file baselines and fingerprints

Check file baselines and SHA-256 digests for declared paths, inputs, standards, prototypes
and controlled documents against the actual delivery before acceptance and closing:

- Only exact normalized root-relative regular files are fingerprinted; symlinks, hard links,
  traversal and files changing during reading are rejected.
- No recursive discovery, glob expansion, code execution, receipt promotion or state change occurs.
- On mismatch assess affected evidence; do not overwrite old expectations with fresh hashes to turn it green.

Review the relevant original command, exit status, scope, native result and environment as before.
Matching bytes alone never proves that a command ran, tests passed, the program runs, or QA passed.
