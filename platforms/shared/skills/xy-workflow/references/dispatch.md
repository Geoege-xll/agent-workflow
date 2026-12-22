## Session handoff

Use the [current session protocol](runtime-records.md#current-session-protocol).
For a ready `queued` Writer or consultant, or an `awaiting_qa` Reviewer, call `write session-start`.
For both `session-start` and `session-bind`, use `--compact` immediately before the action,
after the verified session and PM options. This omits resource hashes and duplicate role text
from the PM reply only. Use the returned activation or activation file, never reconstruct it.
Report current free capacity, any configured limits and the native creation tool fields actually
observed. Example for Codex with named roles and enforced workspace isolation:

```json
{"id":"export","capacity":{"host_available_subagents":2},"native_fields":["agent_type","task_name","fork_turns","model","reasoning_effort"],"isolated_workspace":true,"mode":"auto"}
```

For prototype work, resolve the adapter's standards root before proposing any page.
Use concrete HTML files directly under its `prototype/` directory. Declare the approved
read-only dependencies in `inputs`, including linked requirement documents and styles.
Keep visual acceptance with the user. For every role, send the exact approved commands
and scope. Give QA the actual Writer evidence and the required audit surfaces.

Confirm `isolated_workspace: true` only if the host can start and confine the child in the exact
returned directory. A reservation grants no work authority. If isolation fails, withhold all work
and use `write session-abandon` with the exact `id` and `marker`. A late READY cannot bind it.

`auto` selects named dispatch if the selector field is available. Use `named` to require direct
host selection, or `injected` to load the verified role on a generic instance. In either case,
the approved professional role determines the preference key and Skills. Never silently substitute
a role, mode or setting after a failed launch. Report only supported fields. Claude requires
`subagent_type` in both modes and exposes `model` and `effort` depending on the client.
For Claude effort include observed `claude_version` of at least `2.1.292`.

Use the returned `profile.native_arguments` exactly on initial creation. Preserve the resolved selector, model and
effort. A missing optional model delegates to the host. Do not infer that a client applied the
setting solely from a launch request.

Pass returned `workspace_arguments` unchanged when present. Keep `cli_arguments` on the host CLI, outside child tool arguments. On Codex report `task_name` when available
and use the exact returned name. It binds the initial marker, prompt, resolved profile and
workspace to the observed native launch. This is an additional public launch contract when
the host stores an opaque message. Never claim to have verified the hidden text.
With a persistent Codex app-server, apply each returned `app_server_turn` only to
the original parent. Use the Codex PM guide's `read session-parallel probe A B`
then `read session-parallel dispatch A B` for fresh bound Writers. The parent sends
all follow-ups before waiting. Consume matching native completion notices once. Wait only
for outstanding targets. Verify each original receipt and handle blockers separately. For live intake, probe and dispatch A alone first.
When B is approved during A's work, launch, bind, probe and dispatch only B.
A connected Codex client consuming native completion events may handle the wait
as described in the Codex PM guide. Preserve all readiness and evidence checks.
For disconnected Codex instances use the original isolated root and sandbox for
each individual stop or reuse turn. Never inherit the PM checkout or another task's root.
Single-target dispatch returns without waiting. Track both native completions. Keep the connection alive and the copies distinct.
Claude sessions explicitly started with the managed worktree settings from the Claude PM guide
may request `managed_worktree: true` with the native `isolation` field. Complete one worktree
creation before starting another. Already bound jobs may continue in parallel.

Require the returned `workspace` as the native child cwd. The child must have no write access to
the PM checkout, parent plan, sibling copies or guard data. If the host cannot enforce this, block
the affected launch. A shell directory change or tool cwd override does not establish isolation.

- For `reuse=false`, create a direct child. Codex uses `spawn_agent` with `fork_turns: "none"`,
  the returned `task_name` when present (otherwise a unique name) and the returned `prompt` as message. Pass `agent_type` only for named
  creation. Without that field, Codex auto mode uses injected dispatch. Claude Code uses
  `Agent`, the marker as description, the exact prompt and either a qualified named selector
  or `general-purpose` for injection. Generic children must have the same enforced isolation
  and scope controls as named children. Record the actual mode.
- To request serial reuse, supply the exact `reuse_agent` offered by `read session-view` for that
  task. Verify idle status, same authorization, dependency revisions, role, Skill sources,
  preferences and isolated workspace. For `reuse=true`, send only the new prompt to that exact
  child via Codex `followup_task` or Claude `SendMessage`. Never create a second child for this
  reservation. If the host cannot resume it, reconcile status before requesting another launch.
  Never use one instance for concurrent work or reuse a Reviewer or consultant.

Require exactly `READY MARKER` on this readiness turn with no tools. Use the returned ID
for `write session-bind` with `{"id":"export","agent":"ACTUAL_ID"}`. On Codex also supply
`thread` as the child thread UUID. Verify the native parent, workspace and instance.
After successful binding, choose the activation method returned for this child.
For Codex CLI inherited cwd with native task names, opt into `codex_resume: true` at
start and follow the Codex PM guide. When bind returns `instructions.activation_file`,
require a separate complete native `cat --` on Codex or Claude Read with the exact
`instructions.first_read` object before any other tool. Pass the file path once.
Never transcribe, page or replay this file. Keep each subsequent Skill read independent.
For an inline binding, begin the first work message to that same child with the decoded
`activation` string, exactly once, byte for byte. No greeting, wrapper, Markdown fence or
summary may precede it. Append the bound scope, solution, acceptance criteria, standards and
marker. Give each new Reviewer the actual delivery, affected paths, immutable inputs, approved
checks, risks and audit surfaces. They check it read-only and independently identify omissions.
On a recoverable read failure, continue the pending binding without repeating activation.
A changed source, permission or scope requires renewed checks.

Both modes require fresh evidence on every generation, including reuse. Before any other tool,
read each Skill in the activation with a separate Codex `exec_command` using the exact
`cat --` command or a Claude `Read` with only the absolute `file_path`. Allow enough output tokens for the full file.
For long files use [verified contiguous pages](runtime-records.md#task-skill-scope) instead.
Require successful outputs matching the entire Skill text. A pasted Skill, prior turn or worker assertion cannot stand in for a native read.
Block successful delivery if any work turn lacks evidence for explicit settings or conflicts with them.
Only report a host-selected named identity when verified. A Writer cannot review its own delivery.

A guard covers only cooperating writers. Before dispatch reconcile old writers on both hosts.
If the host cannot enforce the scope of edits, shell commands, generators or integration, use
verified isolation and recheck the protected destination before applying changes. Block the affected
write if safety is uncertain. Preserve all pre-existing edits. On a bind conflict do not send work.
Recheck capacity, dependency revisions and actual guarded files before proceeding.

Follow [session closeout](closeout.md#session-closeout) for the exact terminal messages and evidence.

### Read-only design consultation

For an authorized Full implementation, ask a specialist to verify facts that affect an
unresolved solution choice. Keep discussion-only requests in the conversation. A prototype-only
commission does not authorize implementation consultation. Use `write session-propose` and
the normal admission steps. Require a current user instruction commissioning the implementation
and asking for consultation first, or present the exact scope and obtain the adjacent
`确认立项，先只读咨询` reply returned by the proposal. This authorizes only the consultation.
For example, `请实现星河看板，先只读咨询` matches the goal below. An external Skill always
requires preview of its source and an adjacent confirmation. Do not ask for solution approval
at this stage. For appended work use the returned `确认追加，先只读咨询` prompt.

Example task for an interaction question (replace the input with the actual project path):

```json
{
  "id": "submit-state", "revision": 1, "goal": "星河看板",
  "solution": "Compare ways to retain form values after failed submission.",
  "acceptance": "Locate the current reset and compare recovery options and costs.",
  "workflow_level": "Full", "task_type": "read_only", "solution_consultation": true,
  "role": "xy-uiux", "surface_kind": "design_ui", "ui": "none",
  "inputs": ["src/Submit.tsx"], "paths": [], "commands": []
}
```

Use `xy-uiux` with `design_ui` for interaction facts. For technical facts select the owning
`xy-android`, `xy-apple`, `xy-backend`, `xy-desktop` or `xy-web` role with `non_ui`.
In both cases omit `ui` or set it to `none`. Omit prototype, design mode, UI change,
standards exceptions, Writer decisions and write contracts. Declare concrete input files or
narrow directories. Start and bind a fresh isolated consultant using the handoff above.
After mandatory Skill reads, inspect at least one nonempty text file from the declared inputs.
For example use Codex `cat -- src/Submit.tsx` or `sed -n '1,80p' src/Submit.tsx`, or Claude
`Read` with the absolute isolated file path and optional line range. Preserve actual outputs.
Do not delegate, edit, build, test, activate prototype verification or generate HTML.

Return exactly two lines. Replace the example facts with observed locations and findings,
include unresolved questions where relevant and use the actual marker.

```text
CONSULTATION {"facts":["src/Submit.tsx:24 resets on failure"],"options":["Reset only on success"],"tradeoffs":["Failure retains potentially stale values"]}
CONSULTED MARKER
```

Call `write session-consult` with the task ID after the native result. Check `consulted`,
`runtime.consultation` and `runtime.consultation_reads`. The PM presents the choices and a
recommendation to the user. Wait for the user's decision and separate Writer admission.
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

For existing schema 2 graph handoffs, use `lib/task_graph_cli.py validate`,
`lib/task_graph_cli.py ready` and `lib/task_graph_cli.py qa-ready` on the same graph before
the corresponding decisions. For C+ use session-propose and session-view for live readiness,
then session-start and session-bind. A historical graph never authorizes a session.

For that existing graph only, set `workflow_graph` to its absolute path. Chain the successful
snapshot producer to this check with `&&`. Replace `ready` with `qa-ready` at the QA stage.
Stop on missing or invalid input. Never fall back to a previous snapshot.

```bash
bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py validate --input "${workflow_graph:?set the resolved task graph path}" &&
  bash "<plugin-root>/lib/python_runtime.sh" -B -X utf8 "<plugin-root>/plugins/source_pack.py" helper --project "<absolute-project>" lib/task_graph_cli.py ready --input "${workflow_graph}"
```

To diagnose interpreter selection, ask the packaged launcher for the actual executable.

```bash
bash "<plugin-root>/lib/python_runtime.sh" -X utf8 -c 'import sys; print(sys.executable)'
```
