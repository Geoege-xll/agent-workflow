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
For both `session-start` and `session-bind`, use `--compact` immediately before the action,
after the verified session and PM options. This omits resource hashes and duplicate role text
from the PM reply only. Use the returned activation or activation file, never reconstruct it.
Compact output also supports integration start/bind.
On a CLI-only Codex connection use `--compact --launch-transport cli` for these
handoffs. This retains exact CLI parameters and omits the duplicate app-server payload.
For app-server dispatch without native events use `--compact --launch-transport app-server`.
Keep the default transport on a resident connection with native events.
Let the host allocate slots. Report any explicit project limits and the native creation tool fields actually
observed. Example for an ordinary Codex launch on the physical project root:

```json
{"id":"export","native_fields":["agent_type","task_name","fork_turns","model","reasoning_effort"],"mode":"auto"}
```

Omit `isolated_workspace` for shared execution. Require the native child to stay at that
root. Inherit host permissions. On Claude preserve the dedicated PM and native tool receipts.
The [shared Writer protocol](#shared-writer-changes) keeps business edits with the bound Writer.
Consultants use scoped input snapshots without business write reservations.
Reviewers and consultants never submit changes. Both hosts manage tool permissions
and approvals. Use the current PM and project root for ordinary independent QA.
Read the original receipts and perform the exact approved foreground checks.
If Claude supplies SubagentHandback as the required report channel, send the exact
terminal response once in its message field. Wait for successful delivery. Do not
duplicate the response in ordinary text or treat a launch notification as a report.
Do not authorize a QA edit or a redirected command. Coordinate explicit exclusive
mutations even when the files differ. For a joint review
include every member's exclusive resources. Use the bound `recipient` and original task order.
Check each member's own Writer delta and the separate composed `joint_baseline` snapshot for the union.

Prototype creation and rework follow the same workspace selection. Resolve the adapter’s standards root before proposing any page.
Use concrete HTML files directly under its `prototype/` directory. Declare the approved
read-only dependencies in `inputs`, including linked requirement documents and styles.
Keep visual acceptance with the user. For every role, send the exact approved commands
and scope. Give QA the actual Writer evidence and the required audit surfaces.

Confirm `isolated_workspace: true` only if the host can start and confine the child in the exact
returned directory. Retain isolation for Claude worktrees and explicit `codex_resume` launches. A reservation grants no work authority.
If launch fails, distinguish no creation from a live unbound child. Withhold all work, reconcile
the native outcome and use `write session-abandon` only for an unbound reservation with the exact
`id` and `marker`. For an unused launch without exclusive resources the marker suffices. For exclusive resources omit the agent only if native evidence rules out creation.
To verify an existing child get a tool-free `STOPPED MARKER` in a new turn and include its `agent`
and, on Codex, its `thread`. This can close a verified unused instance that did not
finish readiness. An aborted turn alone proves neither stop nor delivery.
A late READY cannot bind it. Stop a bound instance through its original binding.
Only a complete native control receipt with the original marker participates in state. A blocked work
report beginning with READY or discussing a STOPPED marker is ordinary text. Obtain a separate
completed tool-free STOPPED response from the original child and settle all native work before release.

After an interrupted review use `write session-recover` with `{}` in the original PM.
Check `retained` and `next_actions` against the native outcome. The host adapter owns turn format,
wait/poll and native process settlement. Harness uses the verified result to decide state and resource ownership. Each suggestion names an
existing session action and its data. Recheck current host fields and capacity for a new start.
Abandon only the verified unused reservation. A stopped independent review can suggest
`retry` with `review_only: true` if the delivery remains current. Triage actual findings
before retrying. Restart joint QA from the lead with a fresh independent reviewer.

`auto` prefers named dispatch if the selector field is available. Use `named` to require direct
host selection, or `injected` to load the verified role on a generic instance. In either case,
the approved professional role determines the preference key and Skills. Never silently substitute
a role, mode or setting after a failed launch. Report only supported fields. On a shared
Claude root require a fresh named role. Use injection and reuse on Claude only with
verified isolation. Claude requires
`subagent_type` in both modes and exposes `model` and `effort` depending on the client.
For Claude effort include observed `claude_version` of at least `2.1.292`.

Automatic dispatch reports unsupported optional overrides in `profile.host_defaults`. A missing
Codex definition can use the same verified role through injection. Conflicting definitions,
missing required Skills or unverifiable role content still block the affected launch.
For mandatory settings pass `strict_preferences: true` and verify the actual requested values
before creating the child. Explicit named and injected modes retain strict option checks.
Use the returned `profile.native_arguments` exactly on initial creation. Preserve the resolved selector, model and
effort. A missing optional model delegates to the host. Do not infer that a client applied the
setting solely from a launch request.

Pass returned `workspace_arguments` unchanged when present. Keep `cli_arguments` on the host CLI, outside child tool arguments. On Codex report `task_name` when available
and use the exact returned name. It binds the initial marker, prompt, resolved profile and
workspace to the observed native launch. This is an additional public launch contract when
the host stores an opaque message. Never claim to have verified the hidden text.
On a shared Codex launch with `task_name`, use each returned `app_server_turn` only on
the original parent, or use the same PM’s serial `cli_arguments` and `cli_prompt`.
Keep the role, host permissions and scope fixed. Do not combine those
alternatives. Neither grants write permission. For multiple ready shared Codex Writers,
bind all first and use `read session-parallel dispatch A B` once instead of forwarding
their individual bind prompts. Each child gets only its own activation and scope.
Send all follow-ups before waiting. Do not probe shared Writers. For isolated resume,
dispatch fresh bound Writers after verified READY. If an optional legacy probe was sent,
verify its BOUND receipt first. Consume matching native completion notices once. Wait only
for outstanding targets. Verify each original receipt and handle blockers separately.
When B is approved during A's work, launch, bind and dispatch only B.
A connected Codex client consuming native completion events may handle the wait
as described in the Codex PM guide. Preserve all readiness and evidence checks.
For disconnected Codex resume instances use the original isolated root and inherited host permissions for
each individual stop or reuse turn. Never inherit the PM checkout or another task's root.
Single-target dispatch returns without waiting. Track both native completions. Keep the connection alive and the copies distinct.

Require the returned `workspace` as the native child cwd. The child must have no write access to
the PM checkout, parent plan, sibling copies or guard data. If the host cannot enforce this, block
the affected launch. A shell directory change or tool cwd override does not establish isolation.

- For `reuse=false`, create a direct child. Codex uses `spawn_agent` with `fork_turns: "none"`,
  the returned `task_name` when present (otherwise a unique name) and the returned `prompt` as message. Pass `agent_type` only for named
  creation. Without that field, Codex auto mode uses injected dispatch. Claude Code uses
  `Agent`, the marker as description, the exact prompt and either a qualified named selector
  or `general-purpose` for injection. Generic children must have the same enforced permissions
  and scope controls as named children. Record the actual mode.
- To request serial reuse, supply the exact `reuse_agent` offered by `read session-view` for that
  task. Verify idle status, same authorization, dependency revisions, role, Skill sources,
  preferences and workspace contract. For `reuse=true`, send only the new prompt to that exact
  child via Codex `followup_task` or Claude `SendMessage`. Never create a second child for this
  reservation. If the host cannot resume it, reconcile status before requesting another launch.
  Never use one instance for concurrent work or reuse a Reviewer or consultant.

Request a tool-free `READY MARKER`. A fresh Codex task with a matching native name,
literal launch and verified parent and child may acknowledge just `READY`.
Opaque launches and resumed generations still require the marker. Use the returned ID
for `write session-bind` with `{"id":"export","agent":"ACTUAL_ID"}`. For managed Codex task names, pass only `{"id":"export"}`.
The parent launch supplies the child identity. Otherwise supply the native agent path.
Any explicit `thread` must match the child UUID. Verify the native parent, workspace and instance.
After successful binding, choose the activation method returned for this child.
For Codex CLI inherited cwd with native task names, opt into `codex_resume: true` at
start and follow the Codex PM guide. For a file activation, send the host-specific first read
from the verified binding for that exact child:

- **Codex:** use the exact absolute path returned in `instructions.activation_file` as the
  argument to a separate, complete native `exec_command` with `cat -- ABSOLUTE_PATH`.
  The returned shared native message retains that field in its JSON `instructions` and
  includes the literal shell-quoted command derived from the same value as the child's
  first tool call, then the Skills. This also applies to parallel dispatch.
- **Claude Code:** use the native `Read` tool with the exact `instructions.first_read` object
  returned for that child, before any other tool. Then read the Skills with native `Read`.

Send the bound work message once and perform the complete activation read once using
the appropriate host's native method. Never transcribe, page or replay the activation
file. Keep each subsequent Skill read independent.
For an inline binding, begin the first work message to that same child with the decoded
`activation` string, exactly once, byte for byte. No greeting, wrapper, Markdown fence or
summary may precede it. Append the bound scope, solution, acceptance criteria, standards and
marker. Give each new Reviewer the actual delivery, affected paths, immutable inputs, approved
checks, risks and audit surfaces. They check it read-only and independently identify omissions.
For both file activation and inline handoff, proactively supply the bound physical workspace's
absolute path, exact root-relative locations of approved inputs and original evidence sources,
read-only Skill and required package-instruction boundaries, key snapshots, per-item goals and
original commands. Use the bound root's absolute path to check paths. Pass the original command
verbatim as Bash `command`; never replace relative `cd` paths with absolute paths or add prefixes.
Stop if the native cwd does not match the bound root.
Independent reverify requires the Reviewer to obtain original run evidence;
never require the PM to run checks first. Keep binding before activation and grant no extra permissions.
Continue the same instance without replaying activation only before any terminal result,
for recoverable missing context within the original scope and authorization. A changed source, permission or scope requires renewed checks.

Both modes require fresh evidence on every generation, including reuse. Before any other tool,
read each Skill in the activation with a separate Codex `exec_command` using the exact
`cat --` command or a Claude `Read` with only the absolute `file_path`. Allow enough output tokens for the full file.
For long files use [verified contiguous pages](runtime-records.md#task-skill-scope) instead.
Require successful outputs matching the entire Skill text. A pasted Skill, prior turn or worker assertion cannot stand in for a native read.
Block successful delivery if any work turn lacks evidence for explicit settings or conflicts with them.
Only report a host-selected named identity when verified. A Writer cannot review its own delivery.

Paths describe scope. Same-file work and historical file entries never reserve a resource.
Preserve all pre-existing edits. On a bind conflict do not send work.
Recheck capacity, dependency revisions and current file baselines and exclusive resources before proceeding.

Follow [session closeout](closeout.md#session-closeout) for the exact terminal messages and evidence.

### Shared Writer changes

After binding and required Skill reads, use native development tools under host
permissions. Edit directly in the approved project scope after reading the latest contents.
Preserve user changes. Run the approved checks separately in order and return
`DELIVERED MARKER`. The PM verifies native evidence and frozen inputs, then
assigns a fresh independent Reviewer for production work. Keep existing patch
receipts only for compatibility with earlier handoffs.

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
After mandatory Skill reads, check applicable Markdown originals under the selected
built-in Skills' bound `references/` directories. Independently inspect at least one
nonempty text file from the declared project inputs. Package references cannot satisfy
that requirement. When xy-impeccable is selected, the consultant must independently
read the complete pinned original and applicable references as described in
[Skill selection](skill-selection.md#impeccable-design-guidance).
For example use Codex `cat -- src/Submit.tsx` or `sed -n '1,80p' src/Submit.tsx`, or Claude
`Read` with the absolute path of the bound input and any supported line range. Preserve actual outputs.
Do not delegate, edit, build, test, activate prototype verification or generate HTML.

Return one JSON object, optionally multiline, then the exact marker on its own final line. Replace the example facts with observed locations and findings,
include unresolved questions where relevant and use the actual marker.

```text
CONSULTATION {"facts":["src/Submit.tsx:24 resets on failure"],"options":["Reset only on success"],"tradeoffs":["Failure retains potentially stale values"]}
CONSULTED MARKER
```

Call `write session-consult` with the task ID after the native result. Check `consulted`,
`runtime.consultation` and `runtime.consultation_reads`. The PM presents the choices and a
recommendation to the user. Finish standalone advice here. Obtain separate Writer authority before any edits.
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

For C+ dispatch and QA readiness, use `session-propose` and `session-view` for live readiness,
then `session-start`, `session-bind`, and `session-review` / `session-integrate`. A historical graph never authorizes a session.

To diagnose interpreter selection, ask the packaged launcher for the actual executable.

```bash
bash "<plugin-root>/lib/python_runtime.sh" -X utf8 -c 'import sys; print(sys.executable)'
```
