# Requirement Plans, Recovery and Change Handoff

Use when deciding whether to save a plan, revising an approved request, or resuming related unfinished
work. This supports the current Light/Full routes with schema 2 task packs; it adds no role, confirmation gate or
automatic memory call. Explicit task-scoped workflow opt-out and save/no-save instructions prevail;
applicable project constraints and permission boundaries still apply.

## Delivery level and where to save the approved draft

Save a Light draft only for an actual pause, cross-session recovery, handoff or explicit user request. Use a single Markdown draft for formal Full review. It may stay in this request's draft area before approval. Once scope is clear, the PM saves the same recoverable original and distinguishes proposed solutions from confirmed ones. Add newly effective decisions before each dependent design or implementation dispatch. Honor explicit save requests, workflow waivers and existing permissions. Saving does not change the task level.

During drafting, choose the document owner according to which facts will change. Check existing entries, topics and scope before deciding to create a page.

| Change | Where to maintain the original and long-term knowledge |
| --- | --- |
| An existing business capability, durable interface or architecture decision changes | Update the approved requirements in the original topic. Retain the previously accepted baseline and its evidence until this iteration is actually accepted. |
| A new capability or cross-topic decision needs independent discovery and maintenance | Create a stable topic under the adapter's `docs.plans` and link to it from PROJECT's topic directory. A batch, task ID or version alone does not justify a page. |
| The work only executes agreed steps, investigates or fixes behavior that violates existing rules, without changing business facts | The approved Full original may stay in an existing durable request handoff. A later instance must be able to retrieve the entire original, approved scope, original evidence and next step by request and known path. Check that retention covers the actual handoff and recovery period. Before cleanup, preserve originals still needed and repair references. A session summary, temporary directory or disposable scratch location alone is insufficient. No new business topic is needed. |
| Project-specific standards or concrete interactions change | Maintain long-term rules in the corresponding standards leaf and link it from STANDARDS by applicability. Maintain concrete interactions on the prototype pages and states. The approved task original references the rules or pages, following existing ownership, adoption and acceptance order. |

To bind a prototype review, select an existing stable topic under `docs.plans` whose scope matches. Create a new one only for a genuinely independent topic. Retain the bindable in-project Markdown path, current REQ definitions and coverage of concrete pages and states. For tasks requiring a prototype, continue static verification, dependency fingerprinting and final visual confirmation. A temporary handoff link cannot replace the binding source. See [requirements Markdown](../../xy-plan/references/requirements-markdown.md) for prototype navigation and historical HTML.

<a id="定位通用文档资源"></a>

## Locate shared document resources

When drafting, maintaining project documents, checking their format or recording acceptance requires shared rules, locate the rules group through the physical plugin verified by the current host:

```text
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" document-resources locate standards
```

Reuse the complete applicable text if this instance still has it from the same physical source and version. Locate is read-only. If the current stage actually requires rules and the group is unprepared, the PM uses the same package's `document-resources provision standards` to prepare it. A read-only role without a shared copy may read the verified packaged original through the same pager. Preserve the actual error for missing files, damage or conflicting sources in an already published group.

- From `standards.assets`, select the requirements Markdown, document quality, plan lifecycle or closeout rules needed now. If the group is ready, pass the selected rule's `logical_path` and `sha256` to the existing pager and require it to read the shared rule:

  ```text
  bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<project-root>" lib/documents/context_read.py "<logical_path>" --expect-sha256 "<sha256>" --require-shared-rule
  ```

  Use the existing heading, range and continuation parameters to select the applicable text. Complete any required full read. The returned `path` identifies the physical, versioned shared file opened for this page. Resolve relative Markdown links against the packaged `source_path` corresponding to its `logical_path` and the actual section. Follow each linked packaged resource's own reading entry and requirements. If a read-only instance finds no shared group, call the pager with the same logical path and digest and omit `--require-shared-rule`.
- When a new document is authorized and needs a template, separately run `document-resources locate templates`. If missing, the PM prepares the group with `document-resources provision templates`. Take the needed PROJECT.md, PLAN.md, ARCHITECTURE.md or STANDARDS.md `path` from `templates.assets` as the starting point. Write only at a location authorized by the selected project adapter and current task. Fill it with project facts and retain project-relative links. Maintain existing documents at their original paths.

<a id="稳定主题的写法"></a>

## Write a stable topic

PLAN.md in `templates.assets` retains five ordinary Markdown metadata fields: `主题 ID`, `阶段`, `模块`, `任务等级` and `已验收版本`. Give each one current value. The phase is draft, active, paused, completed, cancelled or removed. The task level is Full or Light. Use `none` for the version when there is no accepted baseline.

Describe the currently observable behavior and its boundaries first. A Full original must include substantive content under `## 需求与验收`. Use other sections as needed. Where accepted behavior exists, retain `## 验收结果与当前已交付行为` and `## 批准依据与必要证据`. In the latter, use `批准依据` and `验收证据` to locate their respective originals. For recovery, record the next safe action under `## 当前进展与恢复入口`. Separate solution or other sections are useful only for an actual tradeoff, scope or interaction needing explanation. Continue reading and editing legacy six-section drafts in their existing order. Keep the same path for the same topic.

Maintain one authoritative passage per enduring fact. In project Markdown, use clickable links relative to the referring file for specific project documents. For a specific section, link to a real heading anchor or explicit ID. A same-page reference may use just the fragment. Give the link text a meaningful relationship to its target and follow the actual directory layout. The following examples illustrate the writing style. Use existing targets in a project.

```markdown
退款资格遵循[订单权限规则](../standards/ORDERS.md#退款资格)。
提交后的交互见[退款确认页的待审核状态](../standards/prototype/refund.html#pending)。
保留原订单号的决定依据见[订单标识规则的批准记录](order-identity.md#批准依据与必要证据)。
```

The index supports discovery. Tasks, standards and prototypes each retain their own text. Save only actual content. Installation does not create placeholder requirements or empty directories.

For drafting, substantive refinement, save/handoff self-check or the existing QA's plan review, read
[document quality](../../xy-plan/references/document-quality.md). It supplies section refinement and reader
checks without adding a reader Agent, report or approval gate. Apply the request’s scope, material-solution and page decisions as needed; format or wording fixes do not create a new business confirmation.

Discussion alone requires neither a saved document nor a plan. When persistence is needed, keep
necessary questions and conclusions in the relevant existing plan or authorized requirement/proposal
location, distinguishing pending proposals from effective approved scope. Do not create a discussion,
change-note or v2/final copy for each revision.

## Minimal recoverable content

Keep the approved goal, scope/non-goals, chosen solution and essential acceptance; meaningful task
boundaries/interfaces/dependencies; verified progress with evidence references; implemented but
unverified work; remaining work/blockers and next safe action. Reference applicable feature/standards
instead of copying them. Persist only information needed to restore the approved work, not full logs,
conversation transcripts, every command or another serialized DAG.

Update recovery state in the current plan and existing start/handoff briefs in place. Retain current
approved scope, necessary completed baselines, unverified content, remaining work, blockers and next steps,
replacing state superseded by new facts. Do not append completion details for every batch and turn a start
brief into cumulative history. Briefly describe necessary completed baselines with links to existing plans,
feature truth and complete evidence, so readers find the next action without traversing old batches. Add
no brief copies/archive tree or hard line/token threshold. PM remains the sole plan writer; a brief is not
a second task-state source or feature standard.

Before consolidation, confirm complete logs, original approvals and sole history are recoverable from existing
evidence locations or actual version history, and repair affected references. Summaries cannot replace complete
evidence. Git does not protect uncommitted/untracked content or original non-Git material. When safe transfer/
recoverability cannot be established, preserve originals and explicitly mark their historical boundary and
current recovery entry. Do not delete user documents/sole history or add QA reports, ledgers or confirmation
stages for organization.

Update the same topic in place as stages actually occur. Once scope is clear, record the goal, constraints and observable acceptance. For a user tradeoff, state the proposed behavior, normal state, exceptions and consequences. After the user decides, update that passage with the user's intent, applicable scope and recoverable source. If a prototype was selected, link the real HTML page, state anchors, covered REQs, approval for that version and dependency fingerprint. After acceptance, update the delivered behavior, verified current implementation and discoverable source and test entry points. Identify what remains unverified. For an ordinary spacing fix with unchanged long-term facts, reuse existing authority and the task handoff. No new topic, empty section or separate approval log is needed.
Do not expose raw DAG JSON, YAML, hashes or full Task Packs in normal user feedback.

PM is the sole plan writer. Workers and QA return scoped results/evidence; they do not race on the
plan. Update on meaningful decisions, completed deliverables, blockers, rework or pause/handoff, not
every tool call. Preserve an accurate checkpoint during long work; do not rely solely on a final save
that may never run. File persistence does not imply permission to commit, publish, or execute it.
The design Agent returns coverage from REQ IDs to concrete prototype pages/actual state anchors in the original
handoff. PM writes it into this Markdown source, without generating HTML, a separate mapping file or
prototype QA. Progress, link or presentation-only changes do not automatically reopen requirements approval.
Distinguish a semantic change from a document update. Before preparing a prototype, preserve the formally approved original Markdown bytes, approval scope and source in the existing request evidence or recoverable version history. If the current topic gains page links, progress or code and test locations, old approvals and prototype reviews still refer to their contemporaneous originals. Read historical reviews using their registered immutable snapshots. To verify the current source, compare the actual canonical path and complete bytes. A backup cannot stand in for the current source. If the current draft changed, check the diff under existing fingerprint and equivalence rules. Capture the current source and pages again when a new review is required. Never relabel an old digest as approval for a new file or reopen unrelated business decisions solely because documents were updated.

<a id="定位现有主题"></a>

## Locate an existing topic

Read the relevant original directly when its path or section is known. Locate a business capability in PROJECT's topic directory or an applicable rule in the STANDARDS index. For a long document, inspect top-level headings first. List child headings only along the relevant branch and read the target section's direct text. Expand subsections only as needed. See [heading paths and paging](runtime-records.md#read-long-documents-under-the-current-contract) for commands. If the index or task reference does not identify the original, query the selected adapter's `docs.plans` by stable topic ID. Update a matching topic in place.
Run the following commands from the workflow source root.

```bash
bash lib/python_runtime.sh -B -X utf8 lib/validate_project_docs.py \
  --root PROJECT_ROOT --adapter SELECTED_ADAPTER --topic TOPIC_ID [--plan KNOWN_CANDIDATE ...]
```

For an installed plugin, use the helper described below. The query reads only header metadata before the first visible H2 of Git-tracked Markdown under the actual plans path. Sample headings in fences and HTML comments do not end the header scan early. Use `--plan` to explicitly include a known untracked draft. If the project root is outside a Git worktree, explicitly name known candidates. No match applies only to this search scope. If several files match or a candidate header cannot be safely interpreted, verify the original before saving. The query reads only candidate headers. It does not need PROJECT, link targets or candidate bodies.

Run the read-only relationship query to determine which known materials reference a file or which sources a selected topic references.

```bash
bash lib/python_runtime.sh -B -X utf8 lib/validate_project_docs.py \
  --root PROJECT_ROOT --adapter SELECTED_ADAPTER --relations TARGET [--source SOURCE] ... [--limit LIMIT]
```

The target must be a non-hidden regular file within the project. By default the query inspects outgoing links from a target Markdown file and one-hop incoming links from topics and standards listed directly in PROJECT and STANDARDS. Legacy directories also work. Supply `--source` to restrict candidates to at most 64 known Markdown files. For non-Markdown targets such as HTML, check incoming links only. Results distinguish index navigation from body references and identify the source, line, section and link fragment. Check `sources_read`, `scope_truncated` and `results_truncated` for actual coverage and truncation of candidates or displayed results. `--limit` defaults to 32 and accepts 1–100. To assess impact, follow matches to their original text and real consumers. Absence of a match applies only to the query scope.

## Validate the selected saved plan

After initial persistence and after substantive updates or a handoff checkpoint, PM validates the current
selected plan(s), not every tool write or every historical plan. From the workflow source root, use:

```bash
bash lib/python_runtime.sh -B -X utf8 lib/validate_project_docs.py --root PROJECT_ROOT --plan PLAN_PATH [--plan PLAN_PATH ...]
```

In plugin mode, locate the current root from the physical path of the loaded component and follow its `PLUGIN.md`. Run through that plugin's existing helper. Do not infer the plugin location from the business project or assume that project contains a copy of the core:

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" \
  helper --project "<absolute-project>" lib/validate_project_docs.py \
  --root "<absolute-project>" --plan "<plan-path>" [--plan "<plan-path>" ...]
```

Use the physical absolute project directory for `--project` and the same root for `--root`. Each `--plan` selects a plan under that root. The helper verifies the current physical plugin's source and payload digests and uses the project as its cwd. It does not create a project bridge or `.agent-workflow/lib`. No config or PROJECT file is required for this independent plan
format check. It checks only selected files and link/path safety, without reading link-target bodies,
scanning unselected plans or using the network. Explicit selection must not silently skip a new plan missing
metadata as historical material. The original two-positional-argument mode and its historical recognition
remain available for their existing callers. Deduplicate repeated selection of the same physical file in one call. Validation fails if two distinct files have topic IDs that match after case folding.

When a topic or its PROJECT directory entry changes, add `--adapter SELECTED_ADAPTER` and one or more `--plan PLAN_PATH` arguments to the same command. Check the selected nodes and their corresponding index links, anchors and explicit acceptance claims. If the approved draft resides only in a durable request handoff, check its content, read permissions and recovery reference at that location. Do not register it as a business topic. Retain the original two-positional-argument command for explicit project-level validation.

Ordinary Markdown link checks can run separately. At the source root, use the command below when `python3` is 3.11 or newer, or replace `python3 -B` with the repository's `bash lib/python_runtime.sh -B -X utf8` to select an existing interpreter. Each `--document` selects one changed project Markdown file or reference source needing verification, relative to the project root. For an installed package, use the same helper above with `--document` in place of `--plan`.

```bash
python3 -B -m lib.documents.validate_project_docs --root PROJECT_ROOT --document PATH [--document OTHER_PATH ...]
```

Before moving, renaming or removing a file or heading, [locate incoming references](#locate-an-existing-topic) and search known affected project material for the old path, filename and fragment. Specify additional sources outside the index explicitly. Repair actual references, then check changed pages and relevant sources with `--document`. A one-hop query has scope and count limits. It cannot establish that the entire project has no other incoming links.

Return format failures to PM for in-place correction under the same scope, with actual command/exit/log
evidence; do not dispatch from a malformed selected Full plan. A successful check proves only its format/path
scope, not reader comprehension, approval, QA PASS or accepted delivery. Light retains its allowed simplified
recovery shape. Apply the reader check within existing PM self-check and the single QA when selected,
without a second gate or additional reviewer.

## Visual iteration and task replacement

1. Assess the actual impact of a proposed change before replacing approved requirements. Undecided
   alternatives remain explicitly pending; they must not silently override the approved baseline.
2. During prototype design/review, visual-only refinements within approved behavior update the
   prototype and only material plan implications. Keep concrete styling in the prototype/standards,
   not duplicated in the plan. Use the existing final visual confirmation; do not reopen requirements
   merely for a visual refinement. An explicit production-only revision during implementation or
   acceptance instead follows the cutover below; the old prototype choice is not perpetual authority.
3. A change to functionality, permissions, data/API contracts, acceptance or approved scope returns
   the affected scope or solution decision to the PM before its dependent design or implementation resumes. Preserve unrelated decisions and work.
4. Before affected dispatch, PM merges effective changes into the same current plan and refreshes
   affected Task Packs, interfaces, acceptance and prototype/standards references. Reconcile superseded
   discussion/proposal material as below before affected work resumes. Each affected Agent receives
   the latest complete self-contained task, not an obsolete task plus unexplained amendments.
   Use existing input_contracts to reference the plan and current applicable scope; no new scheduler
   field or second runtime plan is required.
5. If an affected worker is already running, send the updated contract and pause/interrupt that
   affected work when necessary. Establish that the worker is using the replacement before continuing
   dependent work; an unacknowledged old task cannot satisfy the new contract. Preserve existing edits,
   inspect their applicability, and dispatch only necessary rework. Never reset unrelated work.
6. Refresh the same internal DAG snapshot, invalidate only affected stale evidence/gates, and run the
   existing graph checks before further dispatch. Do not declare the whole plan unapproved for a local
   refinement or reuse an old page fingerprint after a material change. Unrelated ready work continues.
7. QA receives the same current scope, acceptance and complete applicable changes. Update an in-flight
   affected review before accepting its result. An old-scope PASS cannot close a revised task.

### Superseded discussion and plan documents

For an effective approved revision, reconcile only related material within authorized paths, not all
project documents. A newer date or filename is not approval. Keep one clear current execution basis
for the requirement; retain independent requirements and unaffected approvals separately.

- Update the existing current requirement/proposal and plan in place where applicable. Replace
  obsolete goals, acceptance and queued work, preserving valid progress and necessary reasons;
  do not make readers reconstruct the current scope from appended conflicting amendments.
- Consolidate redundant discussion/proposal content into its current authoritative location. Transfer
  unique still-valid information and repair affected current links and task references before
  removing a duplicate. Do not copy whole requirements into every plan or companion document.
- Retain useful superseded material as historical, not a competing execution input. State the
  replacement and scope briefly in an authorized location; no new archive tree, register or report
  is needed. Completed/cancelled plans and their old tasks are not defaults to replay on recovery.

Before rewriting, merging or deleting, preserve required original approved inputs and evidence in
recoverable existing task/input evidence or actual version history. Do not presume Git can restore
uncommitted or untracked content. Delete obsolete duplicate files only with explicit authorization
covering those paths, after unique relevant content and current references are handled, without losing
required evidence, user material or a live consumer's input. Plan ownership grants no wider file rights.

If safe deletion is not authorized or recoverability is unclear, preserve the original and delimit
its non-current scope in the authorized current basis. Physical cleanup is not a dispatch prerequisite
when the replacement basis is clear; add no cleanup approval gate. If the current execution basis or
necessary authority is still unresolved, return only that affected work to existing clarification.
Pending discussion never silently withdraws an approved baseline. Planned goals remain intended work;
accepted baselines/PROJECT still change only through the existing post-QA projection below.

### Production-only cutover

When the user explicitly selects real-product edits without prototype synchronization, preserve the
current prototype files unchanged. A generic start/defect report, or approval to implement the
prototype, does not establish that choice. Do not reinterpret every post-approval correction as a
waiver. Where scope and choice are already explicit, the instruction itself supplies the existing
confirmation; ask only for missing material decisions, not another approval of the same request.

- Update this revision's requirements, scope, acceptance and `prototype_decision` in the current
  task state and same plan if one is saved; bind the user instruction to the current requirement
  fingerprint and exact affected surfaces with `selected_policy: waived_by_user`. Do not turn an
  actual interaction/design change into `UI-Conformance`, low-risk Light copy, or a non-material hash refresh.
- Replace affected active task/QA inputs and dependency closure using existing graph fields. Detach
  superseded prototype-mode tasks and visual gates from this revision, retaining earlier authorized
  work as history, not unfinished work to replay or fake-complete. If an affected designer is running,
  stop its superseded assignment and establish acknowledgment before accepting further results;
  preserve its existing edits. Unrelated work and approvals remain unchanged.
- Dispatch only the authorized production correction (plus separately justified standards-only
  maintenance). Do not edit prototype HTML, CSS/JS, index or contract as an intermediate or closeout
  synchronization step. Prototype work resumes only with an explicit, scoped user request.
- Give QA the current user instruction, replacement scope, applicable engineering/design standards
  and real production evidence. Delimit this revision's diff from earlier authorized prototype work
  without concealing new unauthorized writes; do not fail the correction solely because the old
  prototype differs. Unaffected required-prototype tasks retain their original checks. Refresh an
  affected in-flight audit before using its result.

No new plan, approval artifact, gate, scheduler field or automatic document/memory update is added.
This choice does not authorize PM to replace the production owner or skip the task's required checks.

## Resume without repeating completed work

For isolated functional units, also follow [worktree delivery](worktree-delivery.md): keep only useful
root/base/head and pending-merge recovery facts in this same plan. Reopen existing worktrees by verified
identity, not by recreating completed tasks; a waiting merge is not a completed main-branch delivery.

On recovery, reuse material in the same instance that still matches version and scope. If only the next step is missing, locate the current topic's `当前进展与恢复入口` and phase field first. For a question about approved scope, delivered behavior or evidence, open the corresponding original passage and necessary references. If the topic path is unknown, [locate the existing topic](#locate-an-existing-topic) and verify against current files, the original conversation and task state.

Treat recorded completion and approval as evidence to verify, not as self-executing authorization.
Reuse completed work whose scope/artifacts/evidence remain valid; recheck or rework only affected or
uncertain parts. Do not replay the old plan from its first step, restart live workers, reconstruct stale
locks as active, or mark prior work failed just because its Agent session is no longer active.
Check implementer, classification and exception authority against
`product/WORKFLOW.md#implementation-ownership`. Only continuous implementation or short rework
of the same task may reuse the available original instance and valid evidence; independent tasks need new
instances/IDs. Compacted summaries do not authorize PM implementation or change the original level. Do not
copy full PM/sibling conversations. Native closure/retirement and cancellation/invalidation follow WORKFLOW's
instance lifecycle and current-host details, preserving existing results and necessary complete logs.
Restore the current remaining graph from verified facts; the transient CLI snapshot is not the only
carrier of outstanding decisions or work. Report the smallest missing approval or fact when needed.

## Closeout and document boundaries

- List each current topic once under PROJECT's `## 主题目录`. An ordinary link means the topic is available to read. In the new directory, only a line starting with “已验收：”, such as `- 已验收：[主题](相对路径)`, makes an acceptance claim. The legacy `## 当前已验收基线` and existing topic links outside the topic directory retain their previous baseline checks. Keep completed or cancelled historical drafts without an accepted baseline, and removed topics, at their original locations and remove their current directory links. Every claim must trace to the same topic's real version, delivered behavior and original approval and acceptance evidence. Fenced examples and HTML comments are not index entries.
- Change only clauses affected by this iteration. Update accepted behavior and necessary directory claims after current integration QA PASS for Full, or after required verification and any selected acceptance review for Light. Retain the last accepted baseline during work, pause or cancellation. `completed` alone does not prove delivery. If no enduring fact changes, complete only the request handoff.
- Approved plans, actual progress and blockers may be recorded in the original topic before acceptance. Retain the last accepted version, date and evidence. For single-tree Full requests, the PM selects original topics to update in the existing QA scope freeze, then registers those same topics after current independent QA PASS. Closeout requires valid registration. See [recording accepted facts after QA](closeout.md#record-accepted-facts-after-qa).
- When code structure actually changes, the developer identifies changed entry points, modules or dependencies and their source locations in the existing handoff. This round's QA independently verifies them. Based on acceptance, the PM updates the existing section of `docs/ARCHITECTURE.md` and creates the document only when it is first needed. PROJECT links to it once in the project introduction before the topic directory. Business topics needing structural evidence link to the specific architecture section. Initialization and tasks without structural changes need no architecture file or empty link.
- Mark accepted deletion as removed in the same source, retaining necessary dates, reason, replacement and
  history. Remove its current index entry; do not rename it or create a feature/ADR document.
- Unindexed old execution drafts retain historical boundaries. Do not auto-index by completed, bulk-edit
  history or replay old tasks by default. Existing same-name HTML is retained historical material after
  generation retirement; it is not a second standard or approval source.
- Old `docs.features` and FEATURE templates are outside the current runtime contract, and version 2.1
  provides no old-document conversion CLI. Preserve complete text, approvals/evidence and index references
  under README's document-protection boundary before removing rejected old keys; stop for conflicts or
  unclear topic relationships. Standards and memory still follow actual changes.
