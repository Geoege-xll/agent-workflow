For a registered Codex or Claude Code task, follow the current `resume-view` row or native receipt
first. Use only the section for the action that needs clarification. Keep source, permission,
approval, capacity and independent QA checks.

## Path resolution and role resources

Use existing paths already established in this context. For an unresolved existing file, follow
the adapter's configured index links or run one scoped `rg --files <relevant-directory>` and reuse
the result. For hidden resources, add `--hidden`; use `--no-ignore` only when the requested resource
is excluded by ignore rules, still within the relevant directory and excluding dependencies/build
outputs. No match proves absence only within that search's filters. Do not infer a filename from
a business label, old example or another project's layout.
When looking for a known receipt in a directory of build outputs, use its known path, or filter by basename
and expected depth (for example, `rg --files --max-depth 2 -g '*receipt*' <release-directory>`).
Widen only if the targeted lookup misses. New paths belong explicitly to the approved plan/`owned_paths`; they are not claimed existing files.
For search, `rg` exit 1 means no match, while exit 2 or a read error needs inspection. Optional
no-match searches may be handled as absence; do not mask missing required files or batch failures.

`xy-uiux` and `xy-qa` are available even before implementation manifests exist; their availability
does not select a UI route, grant writes, or add a confirmation. Implementation roles still follow
current repository facts. After cloning/adding a module, changing the stack, or finding a required
role unavailable, assess the affected host's resources before dispatch; this is not a per-task probe.
Reuse current ProjectProfile facts and prior successful installation evidence while their inputs
and resources remain unchanged. When availability is unclear, check the current host's actual plugin discovery and the selected native role. If the client caches an older installation, use its supported reload after preserving active work. Refresh project facts in the current task pack when a module or its verification commands change.

## Read-only native dispatch preferences

This section applies to the PM before native dispatch for project work. An explicitly invoked maintenance Skill skips it. Inspect the native tool schema actually exposed for this call and the target identity first. Then run the single read-only contract from the physical root of the loaded component:

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" \
  dispatch-preferences --host <codex|claude|antigravity> --agent '<actual-native-name-or-*>' \
  --project "<absolute-project>"
```

Use the actual physical absolute project directory identified by the host. Omit `--project` only if no project is identified. Tests may specify `--home <isolated-absolute-home>`. In production, use the host's actual configuration root. Do not guess a cache version, service `data_dir` or another project. In source development, use the fixed `native_config/preference_contract.py`. The plugin entry verifies provenance before running its byte-identical projection, `plugins/dispatch_preferences.py`. Neither entry imports the service, starts HTTP, prepares components, installs MCP or modifies configuration or permissions.

Success returns exactly eight fields: `schema_version/host/agent/status/configured/preferences/sources/runtime_verified`. The only logical preferences are `model/effort`, and `runtime_verified` is always false. For missing files or unconfigured fields, use native defaults with no additional workflow step. An unknown version, corrupt input or unsafe source produces a redacted error and nonzero exit. The PM reports it and blocks this dispatch. Do not interpret failure as no preference. Inherit each field in order: general user, per-Agent user, general project, per-Agent project. `--agent '*'` reads only the general layers. `*` is not a native Agent name.

Query using the actual invocation identity. If a generic fresh entry has no native role selector, use only `*`. A `task_name`, task role label or unknown global `xy-*` of the same name cannot identify the native Agent. Use a named Agent's actual invocation name only after verifying its definition against the current plugin. Do not import an unknown global role's old instructions or a central pin.

Map preferences according to the actual semantics of the current schema. Do not guess fields or assume a matching field name can be passed directly. With `model: inherit`, follow the host and send no model override. Send no effort when it is unconfigured. If the tool cannot express a configured model or effort, identify the field and capability limit and block this dispatch. Do not silently drop a preference or claim it was adopted. Even if the tool accepts the arguments, retain the actual precedence of the complete native definition and the unverified runtime status. Static parsing, directory discovery or an argument receipt cannot establish which model ran.

- **Codex.** Use the verified user-level selector for a named internal role. For a general non-UI `read_only` or `evidence` task whose original explicitly sets `role: default`, query preferences for `--agent default` and pass the native `agent_type: "default"` with the regular pool claim and creation proof. Pass `model` or `reasoning_effort` when the actual tool exposes them. A complete native Agent definition may take precedence over call arguments.
- **Claude.** Query the actual Agent with the plugin-qualified `subagent_type` discovered by the host. Use only official model aliases at invocation. Editing a full model ID in a native definition follows its existing path. Map effort only when the observed client is >= 2.1.292 and the current Agent schema exposes that capability. Otherwise a configured effort blocks dispatch.
- **Antigravity.** The full session slugs in `agy models` are not subagent model parameters. The currently verified custom subagent tiers are `inherit/flash/pro`, without independent effort. If the actual `invoke_subagent` argument schema is unverified, generate no override parameters. A configured non-inherit model that cannot be mapped blocks this dispatch.

## Workflow helper execution

### Official plugin calls

Use the physical plugin root's interpreter and allowlisted wrapper with the actual project directory:

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" \
  helper --project "<absolute-project>" lib/task_graph_cli.py validate --input "<absolute-task-file>"
```

Pass the previously selected project adapter to helpers that require it. Plugin tasks use the unpinned
schema 2 contract. Use the same wrapper for ready, export, update and QA. Source developers may run the corresponding entry from the verified checkout.

- Reuse the existing [record tools](runtime-records.md) for common snapshot updates, Task Pack
  export and selected fingerprint checks. Prefer existing project verification commands for behavior.
  Do not create a one-off program or extra receipt for each routine PM metadata operation.
- For actual new resources, follow WORKFLOW's Task Packs contract: state purpose, location, owner, reuse
  entry point and retention/reclamation conditions in original `input_contracts`, `output_contracts` and
  `acceptance_evidence`. First reuse the owning project/service's configuration, environment, data and
  system caches; allocate this request's unique scratch only when temporary files are necessary. Without
  new resources, create no empty records or additional Full graph, plan or QA for Light.
- When a required Skill/instruction cannot fit completely in one reliable response, optionally use the
  [single-file pager](runtime-records.md#read-required-long-documents-completely). Read one page per response, following each
  `next_offset` continuously with the same SHA until `eof`. Reserve host output budget for complete JSON;
  a character budget is not an exact token cap, so reduce page size when necessary. Each Agent still
  completes required reading independently; a fingerprint is not evidence of reading.
- Use `bash "<plugin-root>/lib/python_runtime.sh"` for all workflow-owned Python, including
  temporary/inline helpers that generate DAG snapshots, Task Packs or fingerprints, not just bundled
  CLIs. For these workflow calls, pass `-X utf8` before the script path (or `-` for stdin), including
  bundled CLI output that may contain Chinese. Helpers specify `encoding="utf-8"` for text-file
  reads/writes. This does not replace a business project's own
  interpreter, virtual environment or build/test commands.
- Generate/update the current snapshot successfully before validation; a stale file left by a
  failed producer is not current evidence. Establish successful validation before the applicable
  query; a successful `task_graph_cli.py update` already supplies it for unchanged bytes, so do not
  add another `validate`. Within one shell call, connect dependent commands
  with `&&` or explicitly checked branches; across calls, inspect the producer's exit status first.
  On failure, repair that upstream cause before retrying its dependents. Do not fabricate an empty
  graph, suppress a required failure, or let a later success conceal an earlier failure. Independent
  graph branches remain eligible under the existing scheduler.
- Reuse successful runtime-selection evidence while its inputs are unchanged. Only if the selected
  interpreter is still unknown and needed for diagnosis, ask the same entry once:

  ```bash
  bash "<plugin-root>/lib/python_runtime.sh" -X utf8 -c 'import sys; print(sys.executable)'
  ```

  Respect an explicit `AGENT_WORKFLOW_PYTHON`; do not guess Homebrew paths or versioned executables,
  use unmatched shell globs such as `/opt/homebrew/bin/python3*`, or reread the runtime script merely
  to rediscover a working interpreter. Diagnose the script only when evidence points to it. Missing
  support is a reported environment limitation, not permission to install Python or alter global PATH.

The unpublished npm/npx Windows installation channel has been removed. The Windows filesystem
backend rejects managed Skill symlink publication before project resources or central state are created;
Windows project installation has no accepted installed-project helper path. Do not copy a runtime or
Skills into the project to bypass that boundary. Retained cross-platform launchers and simulated checks
do not prove Windows installation support.

These are command-execution boundaries within existing steps, not additional workflow gates.

## Route

<a id="continuous-intake-dispatch"></a>

### Continuous intake and recovery

When the user grants requirements approval through the host's planning tool, verify the actual decision against the current PM session, this request's scope and the exact bytes the user accepted. Use those facts when initializing the authoritative graph or single-task pack with the current requirements fingerprint and applicable gate. Material solution decisions retain their own exact approval references. If a still-pending original already has a matching approval, proceed through normal admission.

For progress, amendments or recovery use [resume-view](runtime-records.md#resume-the-current-pm-session)
in the original PM's physical project, including after scratch cleanup. Resolve identity from the
native session and trusted handoff, never directory timestamps. Use `pool recover` only to refresh
occupancy. On `absent`, check ownership before registration. Restore a missing durable index before
proceeding. Never import a temporary index.

```bash
pool() {
  bash "$plugin_root/lib/python_runtime.sh" -B -X utf8 "$plugin_root/plugins/source_pack.py" \
    helper --project "$project_root" lib/task_pool_cli.py "$1" \
    --root "$project_root" --pm-id "$pm_id" "${@:2}"
}
```

- Use the pool entry below for the first dispatch of any native task, including an independent prototype. Fill in the [complete single-pack example](#light-non-ui-pack) for an ordinary non-UI Light fix. The prototype-only original is a schema 2 Light single pack with top-level `request_scope: prototype_only`, task `xy-uiux / design_ui / writer`, `requirements_approved`, any settled solution and exact prototype paths under the adapter. Keep separate packs for independent prototypes. An existing Full graph that must track real dependencies remains authoritative.
- Discuss B directly when discussion is all the user requests. Use read-only `view` for existing work. Only after the user commissions delivery and an original Light pack or Full graph exists, register that original with `pool register --record "$record" --title '导出报表'`. Register existing active requests individually using the originals at hand. Keep the original paths through archival. Neither first registration nor a query grants implementation approval.
- On first standalone audit intake, use the [standalone audit original](#standalone-read-only-audit-original) even for one bounded stream. The PM registers and claims it, creates the reviewer and binds the actual returned native ID before substantive investigation or test execution. Keep audit responsibility with that Reviewer.
- When the user adds audit scope in flight, recover registered originals with `pool view` under the same PM identity. Map the sources, evidence and deliverables needed to judge each stream's independence before investigating the added scope. Keep existing originals and bindings. Use the existing continuation rules for the same stream. Give each new independent stream its own read-only original and reuse valid earlier evidence and open checks when relevant.
- Register independent originals in the same pool. Consult admission using actual native capacity and claim each eligible task with the sequence below, follow managed serial reuse and bind the verified ID immediately. If capacity delays a task, keep its original registered and pending. Recompute after valid result settlement or an observed capacity change and dispatch if the pool admits it and the host has a slot. Use dependencies only for necessary predecessor results. For a missing or invalid original, permission denial or unavailable native capability, follow the [reporting rules](implementation-and-qa.md#progress-and-worker-reports). A later implementation commission follows its own scope, approval and verification rules.
- On Codex, when a pending handoff blocks capacity, check `execution_recovery`. For a Writer whose current pack is `read` and latest turn is complete, [release verified resources](runtime-records.md#codex-writer-execution). Recheck admission with fresh host availability and current lease conflicts.
- When a native result or blocker arrives, verify its attribution and current scope. For `read_only` and `evidence` use [pool settle-result](runtime-records.md#result-task-settlement) with request and task IDs. The pool resolves the actual accepted delivery. Handle ordinary receipt checks, acceptance, settlement and safe recovery internally. Keep the reservation and completion unverified for malformed or unbound receipts. Follow the [interim communication criteria](implementation-and-qa.md#progress-and-worker-reports) if user involvement is needed or a current commitment materially changes.
- On main-session recovery, narrow `--query` using the user's description and current context. [Locate the current task state](runtime-records.md#task-pool-observation) and check the full receipt or original before using its title, task, current SHA or other facts. If multiple candidates imply different actions, have the user identify the work by description. Verify a missing, damaged or changed target first. Do not substitute an earlier state or another task with the same name.
- After adding members to a registered original graph, run `register` again with its latest SHA so the new members participate in recovery and admission. Read ordinary progress and contract updates directly from the original. If returned `errors` identify an invalid original or binding, restore it before computing pool-wide resource availability.
- For every new managed Agent in Codex or Claude Code, use [one-call preparation](#prepare-a-codex-or-claude-agent). For existing stepwise flows, use `pool claim` below with actual native host capacity observed for this round and any explicit user limits. Use `pool view` with the same capacity only to choose a candidate or explain a wait relevant to the current conversation. All registered pool work participates in admission. `--query` filters display only. While the user asks about or modifies A, independently authorized B may start under its own conditions.

<a id="prepare-the-first-codex-or-claude-writer"></a>

#### Prepare a Codex or Claude Agent

Use `prepare-agent` for Writer, read-only, evidence and QA tasks. `prepare-writer` remains a
compatible alias. Use the exact target including `qa.target` for a generated batch. Rework
and recovery keep any existing binding. Use the current authorized Full graph or Light original, the actual PM identity,
the loaded package's `sources.json` byte SHA-256, and current native capacity. Check the exposed
host tool, its access and schema, and the effective role selector in this session. Use
`--native-access available` for an observed usable route. A known denial or unavailable route can be
recorded with the corresponding value. The host decides actual tool permission and attests which
native role and settings ran.

In Codex, use the observed canonical selector with `--role-definition <absolute-user-toml>`.
For a Codex task explicitly assigned `default`, use that selector without a named definition.
See the [user-level role preflight](../../../../codex/references/pm-integration.md#role-selection-before-native-creation) for project role conflicts.
In Claude Code, use the observed plugin-qualified `--selector xy-workflow:<role>`. Pass
`--native-field model` and the host's `--native-field reasoning_effort` (Codex) or
`--native-field effort` (Claude) only for fields exposed by the current tool. For configured Claude
effort, include the actual `--claude-version` (numeric version, at least `2.1.292`). The helper
reads the current preferences through the existing read-only contract and blocks unsupported
configured fields.

Pass observed `--host-available-subagents` for this call. Add `--configured-subagents` and/or
`--configured-writers` only for project limits explicitly set by the user. Keep reservations
and exclusive write ownership intact. For routine `register`, `prepare-agent` and `claim`, the
pool resolves the current original SHA and checks it at write time. Keep an explicit
`--expect-sha256` when acting on a specific reviewed version. A mismatch requires a fresh review.
Recovery, `--resume-unissued` and issuing an existing `--preparation-id` require the original SHA.

```bash
capacity=(--host-available-subagents "$available")
pool prepare-agent --record "$record" --request-id "$request_id" --task-id "$task_id" \
  --role "$role" --selector "$selector" \
  --sources-sha256 "$sources_sha" --native-access available "${capacity[@]}" "${observed_native_flags[@]}"
```

For first registration add `--register` and optionally `--title`. Only
`next_action=invoke_native_once` permits using `native_arguments` for creation. Follow the [host sequence](#stepwise-claim-and-marker)
with `claim_sha256` (original `previous_sha256`), `record_sha256` and `dispatch_marker`.
Claude preparation also arms launch observation.

If interrupted after claiming, retain the reservation. Missing or mismatched pinned preparation proof
blocks reconciliation. Use `--recover` with the original pre-claim SHA and current role and source
observations. Verify the original call, continue the bound ID or honor the confirmed release.
Never relaunch on uncertainty or use a pre-bind pack for work.

<a id="stepwise-claim-export-and-marker"></a>

#### Stepwise claim and marker

Apply the same [host capacity and optional user limits](#prepare-a-codex-or-claude-agent).

```bash
capacity=(--host-available-subagents "$available")
pool claim --register --title "$title" --record "$record" --request-id "$request_id" --task-id "$task_id" \
  "${capacity[@]}" > "$claim_receipt"
```

Keep the full claim receipt. Omit `--register` for an existing registration. If capacity is
unavailable leave the original pending. For Antigravity use `pool agy-dispatch` or `pool handoff`
and its verbatim Prompt. Bind each actual ID before claiming another member of the same graph.

Codex and Claude Code support optional `claim --prepare-only`. A response with `status=prepared`,
`active=false` and `preparation_id` issues no marker and reserves no slot. The original PM can repeat
the claim with `--preparation-id ID`, current capacity, authority and CAS, or run
`pool cancel-preparation --record RECORD --request-id REQUEST --task-id TASK --expect-sha256 SHA --preparation-id ID`
before issue. After issue or on uncertainty keep occupancy. Time cannot release a claim.

For stepwise launch obtain native fields with `pool host-event creation` and the original claim SHA.
Use [Codex](../../../../codex/references/pm-integration.md#native-launch-names-and-desktop-titles)
`native_arguments.message` once in `spawn_agent`. Use `fallback_task_name` only on a verified collision.
For [Claude](../../../../claude/references/pm-integration.md#background-execution-and-recovery)
arm observation and use the marker as exact `description`. Both first turns are acknowledgment-only.

After `prepare-agent`, submit `host-event creation` with the same target, `--claim-sha256` from
`claim_sha256` and the actual returned `--agent-id`. Both hosts can resolve the original parent
log and invocation when unique. Keep the claim on ambiguity. For explicit evidence supply
`--native-parent-log` and `--native-call-id` for that invocation. Stepwise claims use
`previous_sha256` as the claim SHA. Apply the [first delivery checks](#deliver-current-task-pack)
before contacting the child. Use `--definitely-not-created` only for verified refusal with current
capacity flags. A manual assertion or child ID cannot bind or release an unmarked claim.

Use the [original-record operations](runtime-records.md#modify-withdraw-or-stop-a-task) for changes and withdrawals. Tell the user which changes have taken effect and which await host receipts. Delivery of a subsequent main-session message or a running Worker's supplement, stop confirmation and wake-up all depend on capabilities actually exposed in that host session. The task pool reads or records state only when a command runs. An undelivered host message cannot establish a revision or stop.

#### Standalone read-only audit original

Save one schema 2 single pack per independent stream in the existing request scratch. If scratch is missing, use the packaged `lib/task_graph_cli.py scratch --root "$project_root" --request-id "$request_id"` helper. This example assumes `project.yaml` and no project standards index. Take the rules SHA-256 from the current package's `source_pack.py resource` result for the declared path. Substitute the actual user commission, evidence scope, project adapter and applicable current standards. Include project standards when present. For a handoff from the PM, include verified evidence references and remaining checks in `input_contracts`. Add required read-only checks to `verification_commands` when applicable.

```json
{
  "schema_version": 2,
  "approved_gates": [],
  "task": {
    "id": "settings-audit", "request_id": "settings-audit", "role": "xy-qa",
    "workflow_level": "Light", "module": ".", "agent_alias": "root-qa-settings",
    "instance_policy": "fresh", "context_policy": "handoff_only", "state": "DECLARED",
    "task_type": "read_only", "surface_kind": "non_ui", "owned_paths": [], "gates": [],
    "audit_surfaces": ["standards-conformance"],
    "goal": "Audit existing settings diagnostics",
    "input_contracts": ["<original audit commission and actual sources>"],
    "output_contracts": ["Scoped findings with evidence and limitations"],
    "acceptance_evidence": ["Findings checked against the commissioned sources"],
    "verification_commands": [],
    "controlled_document_access": {
      "adapter": "project.yaml",
      "documents": [{
        "path": "platforms/shared/skills/xy-code-standards/references/rules.md",
        "mode": "targeted", "reason": "Check evidence against repository-native verification rules",
        "sections_or_queries": ["eng-verification-001"], "rule_ids": ["eng-verification-001"],
        "content_fingerprint": "<rules-sha256>", "applies_to": []
      }]
    }
  },
  "standards_contract": {
    "index_path": "docs/STANDARDS.md", "root": "docs/standards", "index_fingerprint": null,
    "required_engineering_rule_ids": ["eng-verification-001"], "required_design_rule_ids": [],
    "protected_paths": [], "leaves": [{
      "path": "platforms/shared/skills/xy-code-standards/references/rules.md", "domain": "engineering",
      "rule_ids": ["eng-verification-001"], "content_fingerprint": "<rules-sha256>"
    }]
  }
}
```

Run the packaged `lib/task_graph_cli.py validate --input "$record"` helper and register the original with `pool register --record "$record" --title "$title"`. Consult `pool view` with the current capacity flags before applying the claim, native creation and binding sequence above. Keep the original registered and pending if capacity, access or a native capability blocks dispatch. The PM applies the reporting rules to the actual blocker while the review waits for a bound reviewer. Use the task's read-only scope and the original audit commission for authority. Results follow [result-task settlement](runtime-records.md#result-task-settlement).

<a id="deliver-current-task-pack"></a>

### Deliver the current Task Pack

### Managed serial reuse

For Codex and Claude Code, use `prepare-agent` for every new task. Verify the host exposes the actual follow-up tool and check current capacity. The original PM pool checks an accepted delivery, same role, task type, physical workspace, package, effective launch options and latest native completion. Different requests require prior acceptance. A completed batch may serve another batch separately from final QA. Same-task revisions and rework retain the original binding. Keep idle eligible instances available during ongoing work. Never prewarm, transfer authority or assume context was cleared.

* `status=bound`, `reuse=true`: check the target, agent_ref and current delivery. Skip spawn and startup acknowledgment. Send only the new Codex `delivery_command` via `followup_task` on the returned path or `send_input` on the UUID. On Claude arm the new observation first and use `SendMessage` to the same ID with its new private credential. Require the current verified pack and a separate settlement. Never reuse credentials or apply old results to new tasks.
* `status=prepared`: use the normal one-time creation instructions below. Parallel work still requires separate active instances.
* On a lost response use `prepare-agent --recover` with the original claim SHA. Recheck delivery before any follow-up. Missing capability, unknown execution, withdrawal or retirement blocks continuation. Do not issue another launch for a reserved task.

Use `fresh` and `handoff_only` for independent work. Keep Antigravity's complete verbatim native
Prompt. In Codex and Claude Code, use the following steps only for the original bound instance.

For a `host-event creation` **binding submission**, check the process exit before using stdout.
Preparation, read-only queries, verified noncreation and terminal settlement keep their own results.

| Exit | PM action |
| --- | --- |
| 0 | Require `status=bound`, `next_action=read_bound_task` and the Codex `delivery_command` or fresh Claude Code `delivery_credential`. Match the original claim, `target` and `agent_ref` to that exact native call and result. |
| 3 | Wait. Follow `retryable` and `next_action` on stderr. Recheck only the original invocation when evidence or availability changes. |
| 2 | Stop delivery. Inspect stderr. Even `bound` with `delivery_status=already_issued` only refers to the original grant. |

An object on either stream alone proves nothing. On uncertainty retain occupancy and check the
original delivery. Never resend the startup message, relaunch or infer a credential from a query.

**Codex.** Resume the exact `agent_ref.agent_id` with the returned `delivery_command` unchanged.
Both named roles and native default run this complete command without redirects or credentials.
The Harness verifies the pinned selector and entry, selects Python, checks the current reader and original source proof,
and verifies the private grant and actual child thread under the original pool lock. Keep the
same private state location and host-provided thread identity. Never set `CODEX_THREAD_ID`.
Check `pool resume-view --request-id REQUEST` after a failure. For `delivery_status=issued`, fix
the specific prerequisite and retry on the same instance. The original PM can retrieve a current command for the same
unread grant through `task-refresh`. A committed `read` survives lost stdout. Recover that same accepted version as described below. For abandoned, terminal first deliveries use only the original PM's
[undelivered review](../../../../codex/references/pm-integration.md#resolve-an-undelivered-bound-child).

**Claude Code.** Send the physical project and original PM, request, task and actual child IDs over
private same-ID continuation. Route `delivery_credential` directly into private stdin, one line only.
Keep plaintext out of prompts, arguments, history, reports and logs. Never ask a model to copy
the value. If no protected channel is available, keep the binding and report the gap.
Run the verified package helper with the actual IDs as separate arguments:

```text
bash "$plugin_root/lib/python_runtime.sh" -B -X utf8 "$plugin_root/plugins/source_pack.py" helper --project "$project_root" lib/task_pool_cli.py task-read --root "$project_root" --pm-id "$pm_id" --agent-id "$agent_id" --request-id "$request_id" --task-id "$task_id"
```

Only Claude Code may omit request and task IDs together for an unambiguous match. Both hosts
require `status=verified`, the original source, matching native identity, role and revision.
The original `source_root`, `source_sha256` and `plugin_version` identify the claim.
Execute helpers and read resources from `reader_source_root` verified for the present delivery.
Recheck the full instructions if `reader_source_sha256` changes, even at the same version.
Read the entire returned schema 2 `task_pack` before work. Check approvals, applicable standards,
UI authority and evidence under the [controlled reading contract](runtime-records.md#read-required-long-documents-completely).

On a blocked read, check stderr for `reason`, `stage`, `retained_state`, `next_action` and
`recovery`. Keep credentials private. `unchanged` describes this attempt only. For an unverified
instance or credential, check the original binding and private delivery channel with the PM.
For current Codex and Claude packages the PM reserves a private single-use file in the request's
system scratch directory at issuance. All roles (including QA, design and read-only investigations)
write only the signed acceptance proof there under the pool lock. This grants no project writes.
The PM archives the verified proof at the existing handoff, settlement, execution release or design
closeout. Until then, preserve the original slot. Observation and recovery remain read-only.
If the slot is missing, replaced or damaged, stop and preserve the binding. Never recreate it or
request broad pool access. Older bound packages retain their original private receipt protocol.
Verification logs, QA outputs and other writes still require their own authorized locations. Only
`status=verified` permits work. On `acceptance_unknown` or lost output, the original PM checks `resume-view`. Preserve
`already_read`. Retry first acceptance only for a confirmed `issued` delivery on that instance,
including after `acceptance_not_committed`. For confirmed `read` with lost output, recover only
the original accepted revision on its bound Agent. This is a read-only retrieval.

- **Codex.** The original PM calls `pool task-refresh --recover-read --agent-id ID --request-id REQUEST --task-id TASK`
  and checks `delivery_status=read`, `next_action=recover_accepted_task`, `agent_ref` and `target`.
  Send the returned `delivery_command` unchanged to that ID. Keep the original source and thread.
- **Claude Code.** The bound Agent runs `task-read --recover-read` with all identity arguments above,
  explicit request and task IDs, and the original credential through private stdin.

Require `status=verified`, `recovered=true` and the complete same-version pack. For
`revision_changed`, verify the current agreement before refresh. On `execution_not_resumed`,
wait for the original PM to [readmit the Codex Writer](runtime-records.md#codex-writer-execution).

For a changed revision the original PM runs
`pool task-refresh --agent-id ID --request-id REQUEST --task-id TASK`. Codex returns the current
command. Claude Code requires the previous credential on private stdin and can also refresh an
incomplete read. For a current-package, unchanged revision, `issued` confirms that the original private
input remains valid. No credential is returned. Only the current grant remains valid. Deliver to the same child and verify
[revision acknowledgement](runtime-records.md#modify-withdraw-or-stop-a-task) through `task-ack`.
Report any unresolved grant or identity mismatch. Never send a pack path, copy a digest or
rebuild a pack from the current graph.

Put a short [quiet reporting instruction](implementation-and-qa.md#progress-and-worker-reports) in
each Worker and QA pack's existing `output_contracts` so it travels in every host's normal handoff,
including fixed native Prompts. Use an authorized parent channel for verified final results, real
blockers, needed decisions, material findings requiring timely action, and answers to direct progress
inquiries. Keep evidence accessible and omit routine updates.

When the same bound instance continues an unchanged task contract, send only new facts, next step, actual blockers and readable locations of current evidence. Reuse complete applicable text from the same physical source and version when it is still available in that instance. Restore the required scope if content is missing, truncated, unavailable after compaction, or the source or version changed. Honor explicit full-read and reread requirements. After a material contract revision, such as a change to scope, approval, standards or acceptance, reference or deliver the complete current pack and [confirm which revision the original instance received](runtime-records.md#modify-withdraw-or-stop-a-task). Deliver each distinct initial or subsequently bound QA pack in full. Existing valid evidence may be checked at its source.

Before reserving a slot for native creation, verify the selected role and its current package source against the actual host selector and effective preferences. Keep one diagnostic for a definitive blocker on the same target, source and settings. Resume the affected action when the missing authority, native evidence, capacity or effective configuration changes. Reuse the same verified pack or receipt by reference while its inputs and recipient remain current. Inspect any material change before continuing.

### Limited PM execution

Never initiate takeover. First try normal recovery and report the verified blocker. The exception in
`product/WORKFLOW.md#implementation-ownership` needs both an actual plugin or host failure preventing
normal recovery and explicit user authorization for this task, revision and exact files. It is distinct
from [transferring an unstarted request](runtime-records.md#project-resource-maintenance).

Only the original Codex PM can proceed. Require a named Writer with a verified startup release,
no active binding or reservation, and a continuing `codex_role_definition_mismatch` on that role.
An undelivered bound task, missing capacity, slow progress, ordinary implementation failure or
unsupported host cannot qualify. Keep all original gates, scope, dependencies, locks and permissions.

1. Use the [verified helper](#workflow-helper-execution) for `lib/task_graph_cli.py`. Save a JSON
   object in request scratch with `paths` (distinct exact files from this Writer's `owned_paths`)
   and `capacity` (current `host_available_subagents` and any explicit user limits).
   Preview with the current original and SHA.

   ```text
   pm-takeover --root ROOT --input ORIGINAL --pm-id codex:THREAD --request-id REQUEST
     --task-id TASK --expect-sha256 SHA --patch FILE
   ```

2. `approval_required` grants no authority. The latest user message after the verified recovery
   must match the returned `user_message` exactly in the original PM rollout. Never substitute
   a summary, another session or an earlier approval. Repeat the preview arguments with
   `--source ORIGINAL_PM_ROLLOUT`. Require `status=pm_active`, `authorized=true` and matching
   scope before editing only the returned `paths` under `execution_root`.
3. Stop on recovery, withdrawal, scope change or completion of the authorized portion. Call
   `pm-return` with the same project, original, PM, request and task, the **current** SHA and
   neither `--patch` nor `--source`. Require `returned` before ordinary redispatch or revision.
   On refusal preserve the original and report the blocker. Never carry authorization forward.
4. Hand off all changes and open checks to the native Writer. Require actual Writer self-review,
   build and runnable verification and, for Full, the single final independent read-only integration QA verdict.
   PM execution supplies no native binding, verification or acceptance.

### Existing entry for an explicit list of original records

New Antigravity dispatches use the pool above. On first claim use `--pm-id antigravity:<current-native-parent-session-UUID>` and place the receipt's verbatim `dispatch_marker` on its own line in the complete current task's `invoke_subagent.Prompt`. Make only one creation tool call in a tool response. Multiple tasks may be created separately and then run concurrently. Use the returned child `conversationId` and the original claim receipt saved by the pool with `pool agy-dispatch --bind-task-id`, or explicitly pass the original receipt to `pool bind`. This entry checks the local parent session's native invocation, task role and immediately following creation receipt. Named dispatch uses the task's matching `TypeName`. A generic `research` initial Prompt must also contain the complete corresponding role text from the same package. If non-creation is confirmed, clear the claim using the original PM's `pool release`. Keep the reservation and report when version, access or task ownership cannot be verified. Actual host permissions still apply.

On Codex and Claude Code the current packaged entry reserves fresh claims, first native binding and confirmed release for the original PM task pool. The original `update` still records applicable progress, revisions and withdrawal. On all hosts, an isolated `RUNNING` state, `agent_ref` or retrospective registration leaves the original admission unverified. An independent prototype-only pack also requires pool-wide arbitration and its frozen original SHA. If the pool is missing, recover its original index and trusted handoff. If recovery is uncertain, keep the reservation and verify the actual instance.

Apply `product/WORKFLOW.md#continuous-pm-intake` for relationship decisions and authority.
Use the verified plugin source-pack entry under `workflow-helper-execution` above. The logical calls
below are source-pack examples; plugin execution uses its verified physical root and helper allowlist.
The current helper rejects old runtime_binding, central project markers and bridge environments before any older-core
loading; it calls only the current physical same-package record helper.

For existing callers that already supply an explicit inventory for inspection or shared decisions, PM supplies one transient manifest with `schema_version: 1`: `project_root` is the canonical absolute physical project
directory; `records` contains only explicitly selected current graph/Light-pack entries
`{path: <absolute file>, sha256: <current SHA>, execution_roots: {<task-id>: <absolute execution root>}}`;
`capacity` requires current `host_available_subagents` (integer >= 0). Supply `configured_subagents`
and `configured_writers` independently only for explicit user limits (integers >= 1). Include actual roots needed to compare physical ownership across
worktrees and claims without bound IDs. Keep each record's gates and execution authority independent. Do not scan other sessions.

```bash
bash lib/python_runtime.sh -B -X utf8 lib/dispatch_admission_cli.py view --input '<explicit-manifest.json>'
# When originals declare the same decision for one request, register them before the first separate approval, revocation, revision or handoff.
bash lib/python_runtime.sh -B -X utf8 lib/dispatch_admission_cli.py bind-solutions --input '<explicit-manifest.json>'
```

`view` returns candidates, concrete waiting reasons and occupied threads and writers without writing. Use the current PM task pool above for managed claims and confirmed releases. Refresh the transient input when actual records change. For read-only or evidence settlement, keep the accepted pack's original bytes and SHA. For QA handoff, use the current complete QA pack with the actual bound identity.

If several original Light packs or authoritative Full graphs declare the same solution ID for one request in the same project, put the actual file and current SHA of every declaring record in the list above, then run `bind-solutions`. This also applies to existing records. The first joint claim for a shared decision registers it automatically. Read-only `view` does not register it. Before initial registration a single-file entry knows only its own record, so the PM must explicitly list independent original files that have not been registered. Multiple tasks within one record may still use the original commands directly.

Registration atomically saves one `.xy-solution-members-<digest>.json` in the original records' nearest common directory, containing only the request, decision and member paths. The directory must be owned and writable by the current user and not writable by other users. Each original retains its own text, approvals and execution state. Keep the file and original member paths throughout the request. To add members, supply a new list containing every original member. Each request has its own membership file. Once all members of a request have stopped and been archived under existing recovery and evidence-retention rules, archive or clean the file with its dedicated record directory. In a reused directory, retain each registration with remaining users. The tool accesses only the fixed filename for a known decision and registered members. It does not search other sessions.

After registration, the existing `task_graph_cli.py update` rechecks current member state under the same directory lock. `revoke_solutions` changes only the selected original, but one revocation immediately makes every dependent wait. If member texts differ, a current approval is missing or a registered copy is unreadable, do not release dependent `ready --input`, `task`, execution-state updates or joint `claim`. Other tasks continue under their own conditions. Every original in an explicit list must still be readable and match the listed SHA because its occupancy participates in scheduling. For a revision, update pending members individually, verify the new text and approval, then register them individually. Resume when all declarations agree. A running or delivered dependent prevents revocation and revision. Never silently reconcile member records. Re-registering the same membership set is idempotent. A failed registration does not partially register that decision. Check the retained current SHA before proceeding.

Within the same physical project and request, the complete explicit record inventory may declare only
one integration QA task, including failed, passed and retired history. Harness derives separate tasks
for [ordinary Full batches](runtime-records.md#ordinary-full-batches). Dispatch disjoint ready batches
in parallel within capacity before waiting. Rework retains each task and its original Reviewer.
A missing/cancelled/retired QA instance returns to PM for request recovery/acceptance handling; ordinary
non-QA replacement rules cannot create a duplicate Reviewer or replace its immutable identity.

Same-request `ready` and request-scoped `qa-ready` still apply at their existing points; the cross-record
admission helper adds single-PM explicit-record resource arbitration, never shared approval, cross-request QA
or capacity dependencies. One PM must provide the complete current active-record inventory and fresh native
capacity; this helper cannot discover omissions or guarantee independent-PM global scheduling.
See [record tools](runtime-records.md#task-identity-same-task-continuation-and-retirement) for the explicit
intent/capability continuation query; use only actual authorized native tools to execute advice.

Before dispatch, judge current risk and actual consumers under WORKFLOW's Light／Full definitions. Both
levels use the corresponding native implementer. Follow [limited PM execution](#limited-pm-execution)
only on verified failure. A document suffix cannot expand ownership. Both levels use original Validation,
input/output contracts and acceptance_evidence to explain real test gaps, re-execution grounds and failed-
rework progress under the three judgments in `xy-build-verify/references/verification-scope.md`, without
new fields, fixed tables or approvals. Concisely hand off verified, still-applicable project commands,
necessary prerequisites/environment limits and provenance to avoid repeated trial and error. Lessons do
not replace current evidence or justify passing full history.

### Light: self-contained single-task dispatch

Use this same pack and claim/bind sequence when Small delivery needs managed dispatch. The user's precise instruction provides the current scope where existing rules allow it.

Once the current goal, exact owned paths, acceptance, standards and minimum verification are clear, use
a `schema_version: 2` single pack whose `task` retains current `state`, with `workflow_level: Light`,
normalized `module` (root is `.`), `role`, stable `agent_alias` following the [new-task naming rule](#responsibility-alias), `instance_policy: fresh` and
`context_policy: handoff_only`. Current goal/scope, code/workspace basis, applicable standards, trusted
authorization sources, acceptance/necessary evidence and unresolved items must be complete. Packs cannot
carry full PM/sibling conversations; new instances do not inherit parent history. Use the
[current pack delivery](#deliver-current-task-pack) and the current host's actual native arguments.
Declaring handoff_only does not prove runtime isolation was tested.

<a id="responsibility-alias"></a>

Use `module-role[-specialization]` for new responsibility aliases under `product/WORKFLOW.md#agent-instance-lifecycle`, for example `orders-backend`, `orders-backend-refunds` or `root-qa`. Full `init` can generate a missing base alias from the module and role. Write an alias of the same form directly in a Light pack. For continuation and re-review, retain the original task or Reviewer's alias and native ID.

Ordinary Light UI copy still uses production_ui＋existing UI-Conformance, design_delta:none,
prototype_policy:not_applicable, current resolved/frozen design_authority_refs and engineering/design
coverage. Fill missing authority with real grounds first; actual design/interaction changes become Full.
Do not use non_ui or empty authority to evade standards.

Light does not force Full planning coverage, xy-plan, graph, plan persistence, independent QA or repeated
confirmation below. Explicit user scope authority permits direct dispatch; material unresolved contracts
and platform permissions follow their original boundaries. Run minimum sufficient verification and assess
independent QA, documentation and memory at handoff. Complete selected mandatory items; create no empty
records without a need. Full cannot use this to downgrade. See [record tools](runtime-records.md) for pack
export, state and identity binding.

<a id="light-non-ui-pack"></a>

#### Complete Light pack for an ordinary non-UI fix

This example fixes the sum of an empty list. Save the JSON below as `$record` in the request scratch and replace the request, role, authorization source, exact files and verification command with those for the current task. Obtain the current plugin's actual built-in engineering rules `sha256` and substitute it for both occurrences of `<rules-sha256>`:

```bash
bash "$plugin_root/lib/python_runtime.sh" -B -X utf8 "$plugin_root/plugins/source_pack.py" \
  resource platforms/shared/skills/xy-code-standards/references/rules.md
```

```json
{
  "schema_version": 2, "request_scope": "implementation",
  "approved_gates": [],
  "task": {
    "id": "fix-total", "request_id": "empty-total", "task_type": "writer", "role": "xy-backend",
    "workflow_level": "Light", "surface_kind": "non_ui", "qa_scope": "request", "state": "DECLARED",
    "module": ".", "agent_alias": "root-backend", "instance_policy": "fresh", "context_policy": "handoff_only",
    "gates": ["requirements_approved"], "owned_paths": ["src/totals.py", "tests/test_totals.py"],
    "goal": "Make total([]) return 0 and preserve the sum for nonempty inputs.",
    "input_contracts": ["<the user's actual commission or a retrievable reference>"],
    "output_contracts": ["Fix total and cover the empty-list regression"],
    "acceptance_evidence": ["Report observed results for the empty list and existing nonempty cases"],
    "verification_commands": ["python -m unittest discover -s tests -p test_totals.py"],
    "audit_surfaces": ["standards-conformance"],
    "controlled_document_access": {
      "adapter": "project.yaml",
      "documents": [{
        "path": "platforms/shared/skills/xy-code-standards/references/rules.md",
        "mode": "targeted", "reason": "Check engineering rules applicable to this fix and its verification",
        "rule_ids": ["eng-verification-003"], "sections_or_queries": ["eng-verification-003"],
        "content_fingerprint": "<rules-sha256>", "applies_to": ["src/totals.py", "tests/test_totals.py"]
      }]
    }
  },
  "standards_contract": {
    "index_path": "docs/STANDARDS.md", "root": "docs/standards", "index_fingerprint": null,
    "required_engineering_rule_ids": ["eng-verification-003"], "required_design_rule_ids": [],
    "protected_paths": [], "leaves": [{
      "path": "platforms/shared/skills/xy-code-standards/references/rules.md", "domain": "engineering",
      "rule_ids": ["eng-verification-003"], "content_fingerprint": "<rules-sha256>"
    }]
  }
}
```

The example assumes `project.yaml` and no standards index. If `.awf/project.yaml` was selected, use that path for `adapter`. Use the configured index and standards root. When the index exists, set its byte SHA and register it in `documents` with `rule_ids: []`. Keep the reading contract and `standards_contract` in sync with actual hard rules, engineering leaves, byte hashes, covered paths and protected boundaries.

When the current user has explicitly commissioned the fix and scope and acceptance are clear, put the actual basis in `input_contracts`, set `approved_gates` to `["requirements_approved"]` and proceed. Clarify an outstanding material decision first. Answer discussion-only requests in the conversation. Validate with the packaged `lib/task_graph_cli.py validate --input "$record"`, take the final file SHA, run `pool claim --register` under the [claim rules](#continuous-intake-dispatch), then export, dispatch natively and bind according to the host instructions.

### Read-only design consultation

For authorized Full implementation, the PM may dispatch a relevant engineering or design role for read-only consultation when technical or interaction facts affect a solution choice. The design example below shows the relevant fields of a complete schema 2 task. Fill the remaining identity, request, reading scope and evidence contracts as specified in this section. In a new graph, record `implementation` under the request ID in top-level `request_scope`. An omitted optional field cannot extend the original commission.

```yaml
workflow_level: Full
role: xy-uiux
surface_kind: design_ui
task_type: read_only
solution_consultation: true
owned_paths: []
goal: Verify whether the current page retains input after submission fails and compare the impact of two recovery options
```

In `input_contracts`, point to known pages, standards or source. In `output_contracts`, request evidence locations, feasible choices, costs and open questions. Use `xy-uiux` with `design_ui` for design consultation. For engineering consultation, use the module's engineering role with `non_ui`, for example to verify a retry API's existing idempotency guarantee. Both must explicitly set `solution_consultation: true`, use `read_only` and empty write paths, and omit `design_mode`, `ui_change`, `standards_exceptions` and Writer-only solution items and gates. Select the reading scope for actual evidence. No prototype Skill, HTML or build is required. For new `read_only`, `evidence` and QA tasks, paths describe the review scope. Only Writers reserve exclusive paths. Preserve earlier leases, explicit semantic locks and dependencies. Neither locks nor consultation results grant production write access.

Use the existing init, ready, task export and native dispatch admission steps. When settlement is needed, verify the consultation result with `pool settle-result` and use `RESULT_VERIFIED`. The PM synthesizes the findings and recommends a choice to the user. Release dependent prototype or production Writers only after the user explicitly decides. A consultation result cannot stand in for a formal prototype, user approval or independent QA. Respect the existing scope of discussion-only and prototype-only commissions. Do not use them to dispatch implementation consultation.

### Full: planning, approval and graph dispatch

The complete planning, graph and QA route below applies to Full. Shared standards selection and minimum
sufficient verification also apply to Light. Implementation ownership, aliases/instances and lifecycle
closure follow `product/WORKFLOW.md`'s `implementation-ownership` and `agent-instance-lifecycle`;
this reference creates no separate instance-state source.

1. `project.yaml` is the fixed workflow-adapter read for paths, limits, and routing configuration.
   Its `docs.*` values are discoverable indexes, not a static preload list.
   PM, Writer and QA select built-in sources by actual domain and follow project-index links when present
   to add applicable specific leaves. Project indexes/leaves are not mandatory installation copies;
   built-in sources remain the required rule baseline.
   Project documents (`PROJECT.md` and topic lifecycle plans) and agentmemory are
   auxiliary information sources. Read or query only the smallest task-relevant scope when the PM
   needs to supplement or verify an existing feature, durable decision, engineering or design
   constraint, cross-session background, or historical experience. When available task information
   is sufficient, do not force document retrieval or agentmemory start retrieval. Before opening a
   controlled-document body, create this task-scoped plan:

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

   Use `targeted` by default: when `project.yaml` -> `docs.project` (`PROJECT.md`) is needed to locate
   current feature truth, follow only task-relevant links, inspect headings or search task terms,
   then read only matching feature and decision sections. Use `full` only when the whole detailed document is materially required and
   state why. `skip` means do not open the body. Read design standards only for UI work and shared
   architecture details or plans only for a relevant missing fact.
   At dispatch, use existing `sections_or_queries` for parent-to-child heading paths, rule IDs or keywords. Retain original paths, necessary dependencies and current fingerprints. For a long document with an unknown location, list top-level headings, inspect direct child headings along the matching branch and read the target section's direct text. Expand a subtree only when needed. Go directly to a known section. Each instance follows the [controlled reading contract](runtime-records.md#read-long-documents-under-the-current-contract) for applicable original text.
   Each production-code Writer's baseline is built-in xy-code-standards/references/rules.md. Production UI
   also selects applicable design rules from xy-ui-design/references/foundations-rules.md and
   components-rules.md; xy-uiux + design_ui selects only applicable design sources. Bind all three sources
   through canonical paths relative to the verified plugin, then add applicable project-specific
   leaves. Bind the real SHA when the project index exists. With no project leaves and a missing index,
   create no empty index: retain configured index_path/root and null index_fingerprint. Each source covers
   owned_paths and applicable IDs through existing fields in the complete current worker/QA pack. Missing,
   stale or insufficient coverage still blocks; do not preload the whole standards directory.
2. For every explicitly delegated implementation, the PM first uses [xy-task-assessment](../../xy-task-assessment/SKILL.md)
   to verify actual consumers, independently verifiable deliverables, shared writes and prerequisite inputs.
   Reuse valid conclusions from the same request, including an explicit proposal assessment. If scope, impact and
   acceptance are clear, choose Small, Light or Full directly. Otherwise check the relevant authorized source and
   ask only for a material decision that still belongs to the user. Discussion and preliminary work splits do not
   authorize dispatch for implementation. Reassess only affected judgments when scope changes.
   - Small: one precise, bounded, low-risk change; use the single-pack branch above when managed dispatch applies.
   - Light: one clear, bounded-risk delivery surface, including ordinary low-risk copy; use the single-pack branch above.
   - Full: independently deliverable implementation surfaces, multiple roles, shared contracts/database/root configuration, or production UI beyond low-risk copy.
   Light saves a brief plan only for actual pause/recovery/handoff or explicit request. Full saves after
   approval and before first dispatch. Read [plan lifecycle](plan-lifecycle.md) when saving, revising or
   recovering; saving Light does not activate Full Skills.
3. Activate `xy-project-memory` in start mode only when bounded cross-session recall or historical
   context is materially needed (Codex: `$xy-project-memory`; Claude Code and Antigravity CLI:
   `/xy-project-memory`). Do not invoke it merely because a new request started. When start retrieval
   runs, put its real `memory_context` only into task packs and the QA handoff that use those recalled
   claims. When no start retrieval ran, omit `memory_context`; do not manufacture an empty or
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
4. For UI, first decide whether the change is `UI-Conformance` with `design_delta: none` or a
   design change classified as `UI-Patch`, `UI-Page`, or `UI-Flow`. `UI-Conformance` requires
   `prototype_policy: not_applicable`,
   structured resolved and SHA-256-frozen `design_authority_refs`, no unresolved visual or
   interaction choice, and no write to `docs.standards_root/DESIGN_*.md`.
   Every authority entry contains exactly `kind`, stable `authority_id`, normalized project-relative
   `path`, non-empty `anchor`, 64-lowercase-hex `content_fingerprint`, and
   `resolution_state: resolved`. Allowed kinds are `controlled_document`, `prototype_contract`,
   `design_standard`, and `production_baseline`.
   Do not select a prototype policy for a design-change route yet. Record the exact affected
   surfaces and prepare both consequences so the PM can recommend one branch and the user can choose
   `required` or `waived_by_user` during requirements confirmation.
5. Hand planning the assessed goal, independently acceptable deliverables, write ownership and prerequisite outputs. Reuse answers already given. Claims use the corresponding tasks, paths, locks, dependencies and gates in the approved graph and current capacity. Count proposed concurrent work as dispatched only after its individual claims and actual native bindings.
6. After Full coverage is complete, activate `xy-plan` (Codex: `$xy-plan`; Claude Code and
   Antigravity CLI: `/xy-plan`). It returns a self-contained proposal with `plan_state: draft`,
   exact paths, interfaces, task packs, verification commands and expected results, semantic locks,
   and a machine-readable `task_graph`. The graph is internal scheduler input, not user-visible
   output. `xy-plan` does not edit files or dispatch Agents. PM presents the single Markdown draft
   for formal Full review and may keep it in this request's scratch, without writing formal plans
   before approval. Requirements/plan Markdown-to-HTML generation is retired under
   [the retained reference](../../xy-plan/references/requirements-markdown.md).
7. The PM reviews the draft and decides the post-QA controlled-document projection:

   ```yaml
   controlled_document_projection:
     project_docs_update: required | not_required
     change_type: added | updated | replaced | reimplemented | removed | restored | split | merged | renamed | cancelled | none
     affected_features: []
     project_index_update: required | not_required
     reason: <why current verified project or feature truth changes or remains unchanged>
   ```

   Include this object on each Full Writer for `init`, registration and replan. Use configured project-relative Markdown paths for `affected_features`. A material amendment needs the current decision in the same `revise.set` as its changed goal or contract, even when the decision remains unchanged. Preserve the exact native message reference, record intake once and obtain the current revision acknowledgement. Update the approved scope in the original draft or durable handoff. Recheck only affected approvals and keep the accepted baseline through QA failure and rework. See [closeout](closeout.md).

   When changes may affect module responsibilities, entry points, dependencies or data flow, ask developers in the existing handoff for the actual changes and source evidence for this round's QA to verify independently. The PM maintains [architecture and topic entries](plan-lifecycle.md#closeout-and-document-boundaries) only after those facts are verified.

   The PM [confirms the current request](requirements-confirmation.md) by first explaining the goal, scope and acceptance. Reuse an explicit same-request answer or obtain `requirements_approved`. For a UI design change, record the user's choice of prototype or direct development and bind `prototype_decision` to the exact surface and frozen requirements fingerprint. Give one reasoned recommendation only while the choice is open. Then confirm any behavior, exception or technical tradeoff affecting delivery. Tasks without material tradeoffs reuse existing authority.

   Record each material decision's stable ID and complete text in the dependent task's `solution_decisions`. If both prototype and implementation depend on it, both declare it. `init` generates the matching scoped gate. After the user explicitly approves that text, the PM records it using the existing `task_graph_cli.py update --input <record> --expect-sha256 <current-record-sha256> --patch <patch>`. Example patch: `{"approve_solutions":[{"request_id":"order-flow","task_id":"checkout","id":"retry-policy","content":"失败后允许手动重试一次","source_ref":"user:order-flow/retry-confirmation"}]}`. The optional `source_ref` identifies a retrievable original user answer. For an existing record lacking the field, retain the existing approval gate and disclose the source limitation. Approval applies only to the same request, ID and text. On a file version conflict, reread the current decision and check the user's original intent. Use `ready` and existing dispatch admission to decide which tasks can start. Independent work continues. Receiving an answer or saving a file does not itself execute a task.

   If the user explicitly revokes a solution before execution begins, submit `revoke_solutions` as a separate patch through the current record's same CAS entry (`--expect-sha256`), even if the text is unchanged. Use the same four fields for request, task, decision and content. Affected tasks await explicit approval again. Other decisions remain valid. The entry rejects revocation if a running or delivered Writer has used the gate. First verify an actual stop and handle execution state through the existing procedure. Preserve original facts and evidence for delivered work and define remaining work separately.

   Before formal export of a Writer with solution decisions from a Full graph, verify that all direct and transitive prerequisites have reached their existing usable delivery states. Wait while a prerequisite prototype is under rework, even if its old page approval remains. Tasks outside that dependency chain continue under their own conditions.

   The PM retains the approved requirements fingerprint, applicable solution and prototype choice. Update the affected Task Pack and approval when a decision changes. Record the accepted baseline after QA PASS.
   Before the first design or implementation dispatch, the PM [saves the approved Markdown](plan-lifecycle.md) at its applicable location, retaining open questions. Revise an existing topic in place. Execution-only work and conformance fixes may use an existing durable request handoff. Prototypes depend on a stable original under configured `docs.plans` and current REQs. Incorporate effective changes in the same original, update the complete packs for affected Writers and QA, and preserve other verified results.
8. Build schema_version: 2 implementation task packs from that frozen plan with exact owned paths, dependencies,
   validation commands, expected concise evidence, and this routing contract:

   Before selecting verification, read
   `xy-build-verify/references/verification-scope.md` in the installed Skill directory. Select by
   changed behavior, dependencies and mandatory rules; discovered commands are candidates, not an
   automatic full-suite requirement. QA independently audits source and valid evidence without
   automatically rerunning all implementer checks.

   Select `surface_kind` from `production_ui`, `design_ui`, or `non_ui` for the current task.
   The following `non_ui` example shows the direct members of `task`:

   ```json
   {
     "surface_kind": "non_ui",
     "qa_scope": "request",
     "required_skills": [],
     "audit_surfaces": []
   }
   ```

   `required_skills` contains only hard gates. `audit_surfaces` describes the work to
   inspect; do not copy or manually enumerate the user's installed specialist Skills. Every
   Writer adds `standards-conformance` as a mandatory base audit surface.

   Each task carries workflow_level, module, role, agent_alias, instance_policy: fresh and
   context_policy: handoff_only. Follow [current pack delivery](#deliver-current-task-pack) for
   native launch, same-instance follow-up and required reading.
9. Check any user-specified `orchestration` limits in `project.yaml` and observe capacity using the current host's actual
   running/open-thread accounting. Create on demand, without prewarming all aliases or launching instances
   merely to fill capacity. Reserve capacity for necessary QA/integration. One path has one writer. Run
   conflict detection before two or more writers. Do not allow nested delegation.
10. Materialize the approved graph into a transient JSON snapshot. Freeze the configured STANDARDS
    index/root, current index fingerprint, domain-specific applicable hard-rule IDs, and any explicitly
    documented protected-path boundary in `standards_contract`. Protected-path writes outside an
    allowed extension path require the matching `standards_exceptions` record and declared
    `exceptional:<id>` Gate with exact patch surface, rollback, and verification. For any `production_ui` or
    `design_ui` task, include typed `ui_contract.prototype_paths`; derive the design-standard
    boundary from `standards_contract.root/DESIGN_*.md`. Do not let a task self-declare its forbidden
    production boundary or allowed design-writer boundary. Reject every Writer in the graph that
    overlaps either boundary unless it is the `xy-uiux + design_ui` Writer, including
    roleless, broad-parent, direct-dependency, and transitive-dependency disguises. Invoke the deterministic
    scheduler before dispatch and after runtime changes. Set `workflow_graph` to the resolved
    snapshot path. After successful `task_graph_cli.py update`, reuse its validation and query `ready`
    directly when readiness changed. Use this guarded example only for a newly generated or otherwise
    edited snapshot that has no successful validation for its current bytes:

    ```bash
    # Skip this block if snapshot generation failed. The && below stops dependent queries on validation failure.
    bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py validate --input "${workflow_graph:?set the resolved task graph path}" &&
      bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py ready --input "${workflow_graph}"
    ```

    Query `qa-ready` separately at the existing request QA scheduling point. It does not replace
    necessary READY recomputation after state/gate/capacity/lock changes: a request may be QA-ready
    while evidence, read-only or another request's tasks have just become READY. Both queries may
    therefore be necessary; avoid only repeated identical queries without relevant changes. Apply the
    [execution boundary](#workflow-helper-execution) to any preceding snapshot helper as well.

    Never attach, paste, or summarize the raw snapshot field by field in a user message. Report a
    structural scheduler error only when it blocks progress and reduce it to the affected workstream
    and required resolution.

    The graph is the scheduling source of truth; it replaces global implementation waves.
    `depends_on`/`blocks`, named `gates`, `owned_paths`, and `semantic_locks` are validated
    deterministically. Capacity is the minimum remaining project writer/subagent quota and host
    availability; a `capacity_delay` is not a dependency. Dispatch all returned READY independent
    tasks, update the single task `state`, and re-run readiness after each completion.

    In invariant language: Build a DAG before dispatch. Dispatch all currently ready independent tasks.
    Re-evaluate downstream readiness after each completion. A
    capacity delay never becomes a semantic dependency. Failures block only downstream dependents;
    independent branches continue. QA is bounded to the current request dependency closure.
