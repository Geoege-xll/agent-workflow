## Verification evidence and delivery boundaries

Closeout follows `xy-build-verify/references/verification-scope.md`: PM checks successful production
build/compile and runnable evidence, and confirms current delivery matches the verified scope. Do not run
builds, tests or acceptance without information gain merely because a commit is pending, QA PASS exists
or a user reply is imminent. Judge added coverage, invalidated evidence and specific risks under that
policy; ordinary explanatory closeout alone is no reason to rerun. Actual input changes invalidate only
affected conclusions. Mandatory CI/Hooks and worktree-candidate integration checks retain their requirements.
After minimum verification, Light assesses independent audit, documentation and memory by actual risk;
do not create a Full graph, plan or empty closeout record to apply this section. Full still requires its
single valid final integration QA PASS. Both levels default to native implementers; a PM exception needs explicit authority.
Final feedback states only actual verification scope, results and relevant limits, accurately distinguishing
scoped success from full-suite success. Complete commands, logs and reuse provenance remain in existing
evidence references, without a new report/approval step. Read-only audits do not enter this implementation
closeout chain after delivering conclusions. Ordinary explanatory documentation/low-risk copy closeout after
QA checks only changed links, semantics, resources or runtime inputs. Update delivery bindings through
existing mechanisms when needed; do not restart review of unchanged functionality for closeout. Markdown/
copy status does not exempt workflow instructions, permissions, security, APIs or business-contract changes.
New risks, invalidated evidence and explicit user/project rereview requirements still apply to affected scope.

- Every implementation task pack carries its approved goal, non-goals, constraints, acceptance
  evidence, applicable solution decisions and UI authority. Required-prototype design tasks carry concrete pages;
  `UI-Conformance` tasks carry `design_authority_refs`; waived tasks carry the scope-bound
  `prototype_decision` and must not treat an old prototype as current authority. Required-prototype
  tasks carry the same decision plus concrete page authority. Full packs record the projection decision
  in advance; Light assesses actual needs at handoff without mandatory prefilled Full projection records:

  ```yaml
  controlled_document_projection:
    project_docs_update: required | not_required
    change_type: added | updated | replaced | reimplemented | removed | restored | split | merged | renamed | cancelled | none
    affected_features: []
    project_index_update: required | not_required
    reason: <why current verified project or feature truth changes or remains unchanged>
  ```

  Name the original project-relative Markdown paths in `affected_features`. Use an empty list for
  `project_docs_update: not_required`. Decide PROJECT independently. Use `none` only when both
  decisions are `not_required`. No documentation change or placeholder is then needed. Check the
  decision against actual delivery before closing. Correct scope through the original revision flow.

  For Full work this decision belongs to PM review of the `plan_state: draft` proposal. It describes
  a post-QA projection. During implementation and QA, retain the previously accepted behavior and its evidence as the original topic's baseline.

  Use `required` for an added, changed, replaced, restored, renamed, split, merged, cancelled, or
  removed feature truth. Also use `reimplemented` for a major behavior-preserving rewrite that future
  work must recognize; routine refactors, dependency upgrades, internal performance work, and pure
  visual styling use `not_required` with `change_type: none` only when recorded current facts remain
  unchanged. Update an existing runtime/dependency baseline, rationale or scope in place when it
  changes; do not add a document or chronology merely for the task. A durable UI behavior change updates the
  affected topic plan. Approved concrete HTML remains visual and interaction authority for
  current required-prototype work, or when an unchanged concrete page is explicitly frozen as valid
  `UI-Conformance` authority. If a production-only revision makes an existing document's
  prototype link misleading, project the verified production truth and scoped authority boundary;
  do not synchronize the historical prototype during closeout.

  For Full, update the documents after the current integration QA PASS. For Light, update them as needed after required verification and any selected independent review pass. Developers identify the actual implementation, source and test locations and unverified boundaries in the existing handoff. This round's QA checks them within its review scope. The PM updates the original topic with the verified version, delivered behavior and relative links to maintenance entry points. Leave unverified items at their previous status. Link to the authoritative architecture and standards sections. List each stable topic once in the PROJECT topic directory and support each acceptance claim with a verifiable baseline. Preserve the last accepted behavior through iteration, pause or cancellation. Once complete removal is accepted, mark the original topic `removed`, retain the reason, time and replacement relationship, remove its current entry and repair references. Retain the previous baseline if acceptance fails.
  Requirements/plan Markdown-to-HTML generation remains retired; preserve existing HTML as
  historical material without generating, updating or checking its freshness. Follow
  [the retained HTML boundary](../../xy-plan/references/requirements-markdown.md).

<a id="qa-后登记已验收事实"></a>

### Record accepted facts after QA

The final Full single-tree scope freeze automatically includes required paths from the request's
Writers. Any explicit `projection_paths` must cover them all. A partial QA batch cannot authorize
publication. For `documents_pending`, keep the accepted QA receipt and register the missing changes.
An index or ARCHITECTURE navigation update may append one exact link to a verified topic. For
index-only maintenance, include the existing accepted topic as a non-skipped controlled read with
its byte fingerprint before QA. Preserve the topic unchanged. For example, append a blank line
and `- [orders](plans/orders.md)` to `docs/PROJECT.md`. Substantive changes require review in scope.
Use the existing preflight for a single frozen path and register all interdependent changes together.

Retain the original Full QA Task Pack, handoff, `request_receipt` and exact reviewed document bytes at their original evidence locations. In the original topic, the PM updates the verified accepted version, opening progress paragraph, delivered behavior and acceptance evidence. Preserve previous delivered content, evidence summaries and recoverable links. Cite the SHA-256 of this round's accepted handoff on the acceptance-evidence line. On first delivery, replace the no-baseline placeholder. When adding an evidence section for the first time, cite the solution approval source already in the graph or use `requirements_approved@<requirements_fingerprint>` for the approved requirements. A topic may omit the recovery section.

For one existing topic frozen with `projection_paths` in a registered Full single-tree request, the PM can check the complete after-image before editing. Invoke `preflight-qa-projection` through the same package's `lib/task_pool_cli.py` helper.

```bash
preflight-qa-projection --root <project-root> --pm-id <current-pm> \
  --record <registered-original-graph> --request-id <request> --task-id <qa-task> \
  --expect-sha256 <original-graph-sha> --document docs/plans/example.md \
  --reviewed <absolute-reviewed-copy> --expect-document-sha256 <frozen-original-sha> \
  --after-image <absolute-proposed-markdown> --after-image-sha256 <approved-after-image-sha>
```

Preflight reads the PM's registered original, current QA receipt, frozen original bytes, proposed file and evidence. The PM identifier selects the registered owner scope. The host controls actual write access. A `validated` response identifies the target and byte digests and returns `patch` in the existing registration format. Recheck the current target and after-image against those digests immediately before using the host's existing write tool. On a mismatch, inspect the changed inputs and preserve other edits. Preflight releases its locks before the host write, and graph registration is a separate operation. If the write result is unknown, check the target and graph before retrying. When the target already matches the proposed bytes and the original graph is current, use the existing registration operation. The PM can also use the existing direct edit and registration procedure.

Register the update as a separate operation with `task_graph_cli.py update --input <graph> --patch <patch> --expect-sha256 <original-graph-sha> --root <project-root>`. Use actual paths and hashes in the following example.

```json
{"tasks":{"qa":{"record_qa_projection":{"adapter":"project.yaml","documents":[{"path":"docs/plans/example.md","reviewed":{"path":"/absolute/evidence/reviewed-example.md","sha256":"<original-bytes-sha256>"},"projected_sha256":"<current-document-sha256>"}]}}}}
```

For a single tree, recompute the reviewed digest from the original frozen scope. If a topic also serves as a controlled reading source or design authority, the previously checked requirements, implementation and review contracts share the same verified preimage. The final Foundation pack retains all Writer scopes. Where a local Git commit exists, `qa_document_base` in the pack can locate an existing PM-owned document. For a PM-exclusive document outside the reviewed scope, the tool checks its original object against a frozen commit of the same repository.

In the existing freeze step (after the Foundation stage passes and before final handoff), use `"freeze_qa_scope":{"scope_ref":{"repositories":[…]},"projection_paths":["docs/plans/example.md"]}` to select the exact original topics to update, including existing untracked topics. Keep the originals for replay after acceptance. Independent QA may pass first. If closeout or pool archival returns `required_plan_projection_pending`, register the selected topics' updates before continuing. Full requests that omit `projection_paths` use existing closeout conditions. If an original or reviewed commit is unrecoverable, obtain verifiable original evidence first.

Use in-project paths relative to the current Markdown when registering links. Recheck every link on this round's acceptance-evidence line, including retained links and links in Markdown evidence it references directly. Elsewhere, check added or changed references. When a new version of a file is published under the same path, you may move the entire old acceptance-evidence line unchanged into the delivered-behavior history and declare the new digest on the current acceptance line. To declare a file's byte digest, put `SHA256=<64 hexadecimal digits>` after the file link on the same line, separated by a space, for example `[本轮 SQL](../evidence/release.sql) SHA256=<实际摘要>`. Continue recording the QA handoff digest as before. Registration, later readiness and delivery checks verify the original receipt and the rest of the reviewed work. For a delivered record whose integration worktree has been removed, replay against the original Git objects. If requirements, approvals, interfaces or standards change, return to the affected acceptance scope.

For an isolated request, retain the original `worktree_integrations` and their build and QA commits. The PM commits accepted facts to that integration worktree and adds `head_revision` to the operation above, pointing to the final documentation commit. The tool checks the complete diff between the two commits. List PM paths explicitly in delivery `projection_paths`. Merge authorization binds the final commit and entire diff. PROJECT and the adjacent `ARCHITECTURE.md` may include actual directory or module-responsibility updates in the reviewed candidate. To add an entry after QA, use one ordinary Markdown list link to the topic registered in this round. Use the plan filename without its extension as the label and a path relative to the index. Check other structural descriptions in the reviewed candidate.

- Full performs PM commit assessment after QA PASS, and Light after acceptance of minimum verification and
  actually mandatory audit, including verified document projection.
  Keep the result internal:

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

  Commit only request-owned changes verified/accepted for the current level, plus verified PM projection;
  Full requires valid QA PASS. Use exact
  pathspecs and inspect the complete staged diff; the PM must not stage unrelated or unverified changes
  and must not use `git add -A` or `git add .`. Preserve pre-existing user edits. Unsafe overlap is
  `blocked`, not permission to stage a whole file. Assess nested repositories independently and
  deepest first. Verify the committed patch against the inspected staged snapshot. This automatic
  action does not create a business-confirmation stage or authorize push, merge, tag, release,
  or another remote mutation.
  The selected [worktree delivery](worktree-delivery.md) branch separately grants bounded PM-local
  checkpoint/integration authority before final QA and confirm/auto delivery after all work completes.
  It never grants workers commit/merge authority or implies a remote operation.
- Before the final report, close out actual task-temporary resources only under the original contract.
  First stop relevant writers and verify task ownership, active use and current plan/handoff/recovery
  references. Continue reusing shared configuration, project environments, databases, system caches and user
  material for their intended roles. Transfer authorized retained valid data/results to the corresponding
  project/service baseline. First place mandatory complete logs and approval/recovery evidence at a readable
  durable location and repair current references; a summary cannot replace the sole complete evidence.
  If transfer is impossible, retain only necessary files/ancestors, not an entire candidate for one reference.
  Receipt and record writers remove their own temporary files when they finish. Stage verification downloads
  and extracted copies in the producing operation’s private temporary directory and release it on exit, after
  closing its users. Put acceptance evidence outside that directory. The final native observation preserves
  request scratch and consumes any verified one-shot observation for this request. For manual recovery, follow
  the [record-tool preview and cleanup contract](runtime-records.md#allocate-and-clean-up-the-task-scratch-workspace)
  and reuse the same request, current PM identity and necessary `--keep` values. Likewise reclaim only
  task-owned isolated databases, containers and rolling snapshots with proven ownership, no active use and no
  necessary references. If cleanup occurs, briefly record results/remaining limits in the original task.
  `removed_logical_bytes` counts removed files' logical bytes only; do not claim physical disk space released.

## Instance and evidence closure

Follow WORKFLOW's `agent-instance-lifecycle`: after PM accepts results, necessary verification/QA ends and
evidence is safely preserved, use actually exposed native close capabilities. Without a reliable tool,
record agent_retired:true only in the existing task to prevent misdispatch, and state closure is unconfirmed.
Do not claim physical erasure/destruction or released unconfirmed capacity; retirement does not unlock active
tasks. Keep necessary short-rework/original-Reviewer delta-review windows for the current delivery unit.
Under pressure, prefer accepted, sufficiently handed-off instances; do not simply LRU-evict executing,
evidence-unreceived or necessary-review instances. Protect temporary worktrees/sole logs before AGY kill.
Preserve existing recovery boundaries for cancellation/exceptions. Native closure/scratch cleanup must not
delete still-referenced sole evidence.

Before archiving task registrations, preserve any pending user-facing batch using
[the PM task pool](runtime-records.md#recover-pm-batch-reports). The report remains recoverable
with its original locators. Its delivery state records the host's evidence of reporting.


<a id="回收已验收的原生实例"></a>

## Release accepted native instances

After the feedback window ends without rework, the PM checks the Writer's build and run, applicable independent QA and actual delivery against this request's original registration. Full production delivery requires a valid request-level PASS from the current integration Reviewer. Close independent read-only, evidence or prototype requests under their existing acceptance rules. Preserve deliverables and necessary evidence first. In particular, ensure AGY temporary-worktree artifacts survive outside the worktree before a native kill.

Use the same package's helper to run `lib/task_pool_cli.py closeout --root <project> --pm-id <current-pm> --request-id <request> --preservation <evidence-refs.json>` for a read-only list of eligible instances. The preservation list contains absolute file paths and byte SHA-256 values for the actual results, verification and necessary evidence. Each entry has the form `{"path":"<actual-file>","sha256":"<current-byte-sha256>"}`. Preserve temporary-worktree originals outside that worktree first. Keep the current originals and reservations while a task is unaccepted, a Reviewer awaits rework, work is pending or evidence is missing.

Use the close, stop or terminate tool actually available on the current host for the **same native ID** listed in the plan. Keep its actual receipt. Register a stop-only receipt as `stopped`; use `closed` only when closure can be verified. Claude's ordinary successful return and subsequent absence of background occupancy may qualify as `completed`. Verify both native observations under the current Claude PM adapter's normal-completion evidence instructions. If closure is unconfirmed and there is no verifiable normal-completion evidence, use `retired` and retain the basis. Keep historical transcripts. Existing acceptance state determines logical pool occupancy. Retirement governs only future reuse. See each host's PM adapter for its actual tools and capabilities.

Write a terminal observation JSON with `schema_version: 1`, the complete planned `agent_ref`, observed `outcome`, absolute path and SHA of `native_evidence`, and the `preservation` reference returned in the plan. Register it in the original record's runtime metadata using `lib/task_pool_cli.py finish-closeout --root <project> --pm-id <current-pm> --request-id <request> --record <original> --task-id <task> --expect-sha256 <original-record-sha-from-plan> --evidence <terminal-observation.json>`. Retain the original acceptance evidence and QA fingerprints for reviewed tasks.

The current PM verifies the actual native terminal state from host receipts. If the original changes, reread the plan. If a response is lost, check the written result first. A reliable stop or close receipt can be replayed with the same observation to continue cleanup. Normal Claude completion uses a one-time background inventory. Keep a consumed or changed inventory as historical evidence and check current occupancy through the existing snapshot entry.

If precise stop, close or normal Claude completion evidence for the same retired instance becomes available later, reread the plan using the original request and preservation list. For the exact `recorded_outcome: retired` target, submit the stronger observation with the current original-record digest. For `recorded_outcome: completed`, a later actual stop or close receipt may be appended through the same entry. Preserve earlier observations and evidence.

All three hosts' receipt and original-record writing tools clean up their own temporary write files at the end of each operation. For acceptance downloads and extraction, use an operation-exclusive temporary directory. Its creator cleans it up on success or exceptional exit. Keep acceptance records and unique evidence outside that directory.

The top-level `finish-closeout` status reports native instance registration. The separate `cleanup` result counts only actual removals, including private producer pins. After the last verified instance, the helper [rechecks ownership and preservation](runtime-records.md#allocate-and-clean-up-the-task-scratch-workspace) before reclaiming unreferenced pre-bind files, eligible Codex cursors and confirmed one-time Claude batches. Keep files required by other consumers in the preservation list.

For Codex retirement after normal completion, retain the exact latest child `task_complete` line including its newline as `native_evidence`. Cleanup requires a matching accepted delivery, original child rollout, PM, execution root, final answer and event digest. This leaves the outcome `retired` and makes no claim of thread closure or capacity release. Bare retirement remains insufficient. On `deferred`, inspect the reason, retain the original evidence and replay the same observation once the blocker is resolved. Replay leaves the recorded outcome unchanged. With nothing eligible, cleanup returns `skipped` and zero removals.
To handle other retained items manually or a request with no native instances, [inspect the existing snapshot](runtime-records.md#allocate-and-clean-up-the-task-scratch-workspace) item by item before acting.
