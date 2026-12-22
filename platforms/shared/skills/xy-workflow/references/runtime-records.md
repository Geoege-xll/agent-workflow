# Current session protocol

Run the exact verified SessionStart Harness from the same project. Preserve the physical launcher,
`--session-data`, and any `--pm-id`. Change the mode and final action as needed. Use `read source`,
`read permissions` and `read session-view` for inspection. Limit permissions to the required
private session and shared guard location. The PM may also write to the exact
`optional_feedback_directory` returned by the Harness for Native diagnostics when permitted.
Never grant a child access to that directory or grant broad access to the host configuration root.
If `feedback` is `unavailable`, report that the last displayed record may be stale. Continue using
the session and native receipts for decisions. Never authorize a general interpreter. For each
`write session-*` action supply one JSON object on stdin (at most 1 MiB), with no trailing flags.
Codex `read session-parallel` takes the phase (`probe` or `dispatch`) and one or more
distinct current Writer IDs as positional arguments. Its result is a read-only parent
turn request for the same live app-server. It creates no task or persistent queue.
Use the returned state and native events. Never edit the private plan or lock data directly.
For a scheduling refresh after a change, use `--compact session-view` after the identity options.
This omits binding detail. Use full `session-view` on recovery, conflict or missing context.
Do not poll unchanged state or infer completion from a notification alone.
Match the outstanding instance, revision and turn before consuming an event.
Retain a single verified scope and original evidence locations for that revision.
Forward only the current task, applicable constraints, evidence and missing items.
Never replay unrelated history, full logs or an unchanged activation. Recover the
original scope and evidence on a gap, changed input, conflict or context loss.

## Role choice and launch settings

Specify `task.role` when authorizing a specific engineering Writer or when automatic module discovery cannot resolve a single stack. Split independent stacks by ownership. Prototype work uses `xy-uiux`. Each review uses a new `xy-qa`. The selected role determines the required Skills. Model and effort come from the applicable native preferences. Do not add model or effort overrides to the task.

For `session-start` pass `isolated_workspace: true` only after confirming host confinement. Include the observed `native_fields` of the creation tool, including the required `fork_turns` on Codex, `agent_type` on Codex when exposed and the required `subagent_type` on Claude. Report `model` and `reasoning_effort` on Codex or `model` and `effort` on Claude only when actually exposed. Claude effort also requires an observed `claude_version` of at least `2.1.292`. An unsupported setting blocks launch. Choose `mode` from `auto`, `named` and `injected`. Injected mode requires the full bound activation on a verified generic child. Always preserve the same professional role and settings. See [session handoff](dispatch.md#session-handoff).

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
needs the corresponding confirmation before dependent work. Never import a prior approval.
For explicit material choices or external bindings, show the entire proposed decision and
use the returned `inception_reply` as an example. A route alone such as `直接开发` or an
intake-only `确认添加任务` cannot confirm that solution. Combine the route and proposed solution
in the same response, for example `按刚才这个方案直接开发`. Ordinary work without these
choices keeps the existing direct-commission path.

The Writer and Reviewer have separate lists. Default Skills always apply. Trigger names are
`swiftui`, `web`, `mobile_ui`, `prototype`, `browser` and `design`. The PM lists an essential
dependency in the corresponding required list. An unavailable recommendation alone does not
block work. A command binding requires a selected Skill and an exact approved verification
command, executed in the final native result turn. Reading an entry is not command execution.
C+ adds standards-conformance to all reviews and UI and accessibility for UI work.
Use `design_mode: standards_only` for exact DESIGN_*.md leaves without prototype work.
Concrete prototype delivery automatically selects the static validator and checks page dependencies.

For a host-exposed external Skill use a `skill_sources` object keyed by the Skill name. Each value
has exactly `path` (absolute physical path ending in /name/SKILL.md) and `sha256` of that file.
Use the key `external-xy-mobile-ui` for an external source named xy-mobile-ui, for example.
Present the actual source and digest in the proposal before confirming. Do not scan for other
files. An individually bound source may remain unselected until the child needs it. A new
external source or a changed dependency requires a revised proposal. An extra built-in may
be selected without a new proposal within existing permissions. Use the real qualified source.
Read selected adapters and upstream references separately. Do not claim vendor execution from
an adapter read. Follow the activation for the exact primary file list. Where single reads would
truncate, read contiguous complete lines from 1, using `sed -n '1,80p' /absolute/path/SKILL.md`
on Codex or Read with file_path, offset and limit on Claude. Continue without gaps through EOF.
Claude Skill calls use the bound plugin-qualified name without extra arguments and do not replace
a verified file read. No Skill may add tool privileges or widen the approved scope.

If the host explicitly reports a failed required file read, pause dependent work. Confirm the
binding, source, permissions and scope still match. Retry with a fresh call ID from line 1
through EOF before using other tools. A truncated or altered success cannot be repaired by
selecting a later result. Stop and rebind if prerequisites changed. For missing QA evidence,
send only the gaps to the same pending Reviewer. Never replay activation. Read missing
Skills before rerunning all approved
checks in the new final turn. Never reuse earlier command receipts.

## Inception and dispatch

1. Only prepare a proposal for a concrete request. Discussion, quotations and rejection authorize
   no launch. `write session-propose` takes `{"task": SPEC}`. Use a unique ASCII task ID,
   revision 1 initially, a specific goal, solution, acceptance, concrete project-relative Writer
   paths, approved verification commands and the PM's five-field document decision. An example
   SPEC for an already scoped change follows. Substitute the real commands and inputs.

   ```json
   {
     "id": "export", "revision": 1, "goal": "订单导出",
     "solution": "Reuse the existing order serializer and preserve current filters.",
     "acceptance": "Export exactly the selected rows with the approved headers.",
     "paths": ["src/export.py", "tests/test_export.py"],
     "commands": ["python3 -B -m unittest tests.test_export"],
     "inputs": ["src/orders.py"], "dependencies": [], "locks": ["orders:export"],
     "adapter": "project.yaml", "document_paths": ["docs/plans/orders.md"],
     "controlled_document_projection": {
       "project_docs_update": "required", "change_type": "updated",
       "affected_features": ["docs/plans/orders.md"],
       "project_index_update": "not_required", "reason": "Existing topic gains export behavior."
     }
   }
   ```

   List every verification dependency in `inputs` that is outside the Writer paths.
   The copy includes the adapter, declared documents and applicable prototype. Keep inputs
   read-only. Only use commands that leave no unapproved files or cache in the copy.
   The PM stays at the original project. Each child must start in its own returned `workspace`.
   If the host cannot supply and isolate that cwd, block that task. No in-place fallback.

2. Use `append: true` for additions. Resolve UI choices before admission. `ui` can be `none`,
   `direct`, `prototype_only`, `prototype_first` or `accepted_prototype`. Both prototype stages
   permit HTML paths only. For production using a reviewed page, present its actual contents,
   set `prototype` to the existing HTML path outside Writer scope and obtain page acceptance.
3. For `authorization=direct`, reuse the matching current instruction. For `needs_inception`,
   present one proposal (`立项确认`) covering deliverables, exclusions, solution, UI choice,
   dependencies and acceptance. Resolve only material gaps. On the applicable native approval,
   use `write session-authorize` with `{"id":"export"}`. One user turn cannot authorize multiple
   competing proposals. The result `queued` reserves no files or slots.
4. At each user or child event re-evaluate ready work and use [session handoff](dispatch.md#session-handoff).
   Discuss B while A runs. On a confirmed addition, dispatch independent work within current
   capacity, serializing shared integrations. Retain blocked work locally and make room for QA.
   Do not promise background scheduling after session exit.
5. To pause, cancel or resume a named item, verify the actual instruction and use
   `session-pause`, `session-cancel` or `session-resume` with its ID. If stopping, obtain
   the bound child's terminal `STOPPED MARKER` and use `session-stop` with the ID. Keep protection
   until confirmed. Use `session-retry` for a failed or invalidated result under unchanged approval.
   A changed scope needs a new proposal and the next revision after the prior execution stops.
   Do not replay a stale result. Follow [session closeout](closeout.md#session-closeout).

## Confirmation and reverification

For an explicitly requested extra decision or an independent unresolved issue, submit
`additional_business_confirmation` with `name`, `reason`, `decision_scope`, `options`,
`evidence` and `resume_condition`. The last field is the actual answer that permits work.
Show the full decision and ask for the returned reply. Preserve the original user turn.
Do not add routine signatures. Reuse identical verified solution decisions within a request
without reusing the previous commission. A changed decision needs reconciliation.

After a session change inspect the project plan, actual edits, review evidence and guards.
Read `inherited_protected_paths` from session-view. Reconcile current engineering rules.
Check both parent and nested project boundaries, even for a directory grant.
Shared restrictions never approve a patch. Do not clear locks or import a different PM plan.
For independent read-only checks propose a separate task such as

```json
{"id":"verify-export","revision":1,"goal":"复验导出","solution":"核对当前输出","acceptance":"检查通过","reverify":true,"paths":[],"inputs":["src","tests"],"commands":["python3 -B -m unittest tests.test_export"]}
```

Choose real inputs and checks that leave the copy unchanged. Obtain the adjacent
`确认只读复验` reply, authorize and use normal start, bind and review with a fresh xy-qa.
A successful `reverified` result applies only to the current snapshot. It cannot close
implementation, approve documents or release a guard. Use retry for stale evidence.
If only a Reviewer's log disappeared in the original session, retry can retain a valid
delivery and return to `awaiting_qa`.

## Requests spanning deliveries

Give every Writer for one Full request the same `request_id`. When omitted it defaults to the
task ID. An addition to task A can use `request_id: "A"`. Preserve independent approvals and
dependencies. Assign each controlled document to one PM projection in the request, including
`document_paths`. Declare actual repository files in paths and inputs. To include committed
work, supply `review_base_revisions` mapping project-relative repository roots (use `.` for
the project root) to full base commit IDs. All committed changes must fit the Writer scope.
Without a base, the current HEAD is the baseline. Never count pre-existing edits as new work.
Follow [joint acceptance](closeout.md#joint-acceptance) before PM projection or closure.

For unresolved Full choices follow [read-only consultation](dispatch.md#read-only-design-consultation).
A new Writer needs its own authorization and decision evidence after consultation.

## Project standards reading

Read the verified role instructions, bound Skills, approved decisions, applicable project
standards and referenced design authority before acting. Use the exact revisions in the
handoff. Missing or changed authority requires reconciliation by the PM. Bind relevant
standards, prototypes and public interfaces in the review inputs.

When project standards exist, submit the schema 2 `standards_contract` and
`controlled_document_access` in the proposal. Declare protected boundaries from the project's
engineering hard rules in `protected_paths`. Check the current project again in a new session.
Use a permitted extension first. For an unavoidable direct patch, present each
`standards_exceptions` entry in full before asking for the exact returned reply. Include
`rule_id`, a unique `gate` such as `exceptional:upstream-fix`, `reason` explaining why the
extension fails and the impact on upstream synchronization, the exact protected intersection in `patch_surface`,
`rollback_plan` and `verification_commands` drawn from the approved commands. Require a human
decision on the stated impact. For a parent path covering a protected subtree, a single file
cannot authorize the entire intersection. Show each existing directory and require the returned
directory confirmation. A file approval cannot expand to a directory. Only a matching native reply approving every exception counts.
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
response, or lower `--limit`. Read long documents separately, one page per tool response.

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

If four entries are selected, return their bodies separately. On a complete response with no host truncation, verify the physical path, SHA, starting offset and that the body character count equals the range length before accepting its next position or EOF. If a page of the third file is missing or truncated, retain the full text of the first two and the confirmed prefix of the third. Retrieve again from that page's starting offset with a smaller budget. Complete the third file before reading the fourth. If a file changes version, recheck the required scope in the new version. Never combine old and new pages for a full read.

Read unmodified plugin resources against the source manifest. For a release package's discovery entry, use the absolute `skills/<name>/SKILL.md` path under the selected installation root and verify the actual generated body against the release payload SHA. Continue to use project readers for project adapters, business files and task records. For host Skills outside the package, read the actual entry via its own resource mechanism and follow the same one-page confirmation and recovery rules.

Each call computes SHA over complete original bytes, decodes strict UTF-8 without CRLF normalization and
allows very long single lines across character pages. Concatenating decoded `text` pages in order restores
original UTF-8 bytes. Every `offset > 0` requires a matching `--expect-sha256`. A changed body rejects
continuation. Obtain the current digest and locate the required range again. Retain the safe reader's 4 MiB input limit. Reject
symlinks, hard links, special nodes such as FIFOs, unsafe parents, invalid UTF-8, incomplete/changing reads,
invalid budgets and out-of-bounds positions. Exit 0 returns one page; exit 2 reports input/read errors on
stderr without echoing text. The tool writes no read cache/state.

## Generate or check selected fingerprints

`fingerprints --root <actual-root> [--input <manifest-or-receipt>]` reads JSON from the file or stdin:

- A non-empty array of exact root-relative files generates their SHA-256 map.
- An existing map of relative files to expected SHA-256 values checks it without replacing the
  expectations. `--select <field>` (repeatable) selects existing receipt map fields, avoiding a new
  reformatted receipt. Different roots use separate explicitly rooted calls.
- No recursive discovery, glob expansion, code execution, receipt promotion or state change occurs.
  Symlinks, hard links, traversal and files changing during reading are rejected.
- Expected-map checks return only counts and changed paths. Exit 0 means the selected bytes match,
  exit 1 means evidence is stale, and exit 2 means input/I/O failure. On mismatch assess affected
  evidence; do not overwrite old expectations with fresh hashes to turn it green.

Example using an implementer's existing receipt fields:

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py fingerprints \
  --root "${project_root:?set actual project root}" --input "${evidence_receipt:?use existing receipt}" \
  --select owned_paths_sha256 --select artifacts_sha256
```

Review the relevant original command, exit status, scope, native result and environment as before.
Matching bytes alone never proves that a command ran, tests passed, the program runs, or QA passed.
