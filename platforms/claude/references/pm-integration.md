# Claude Code — PM bootstrap

For C+ read the [session protocol](../../shared/skills/xy-workflow/references/runtime-records.md#current-session-protocol)
and [native handoff](../../shared/skills/xy-workflow/references/dispatch.md#session-handoff).
Use the verified SessionStart Harness from the original project and query `read session-view`.
Check current native user intent before commissioning or appending scope. Discussion never
starts a Writer. Reuse an unambiguous matching commission as project inception confirmation (`立项确认`). Preserve user choices,
approved pages, source checks, actual host capacity and independent read-only review.

Preserve the SessionStart PM ID. For new instances set the Agent description to the marker. Match the native Agent call carrying the marker to the
successful returned `agentId` and bind that ID as `agent`. Continue that same child only after
binding. Keep the original foreground Bash call and successful result for each check.

The PM remains in the original project. Require the host to start the direct child with its native
cwd set to the exact isolated `workspace` from `session-start`. Block dispatch if the host cannot
confine the child there. Never fall back to the original checkout or substitute a tool cwd.

For a dedicated Claude CLI PM session whose Agent tool exposes `isolation`, use the verified
plugin entry and the same host-provided `CLAUDE_PLUGIN_DATA` to generate session-only settings
before launch. Do not guess the data directory. Keep any existing permission
policy. Do not replace another worktree provider or enable these hooks globally.

```bash
settings=$(bash "$PLUGIN_ROOT/lib/python_runtime.sh" -I -B -X utf8 "$PLUGIN_ROOT/hooks/session_start.py" worktree-settings) || exit 1
claude --settings "$settings" --agent xy-workflow:pm
```

Only in that session, report `isolation` and set `managed_worktree: true` on session-start.
Pass the returned workspace arguments unchanged alongside description, prompt and the
resolved native arguments. Start one worktree at a time within a prompt. PreToolUse checks
the prepared launch. WorktreeCreate consumes that reservation once and returns the verified
copy. The PM retains the copy through review and landing. An unbound Agent cannot use tools.
Pass the returned `cli_arguments` (`--add-dir` and only this private copy) to the
dedicated CLI session. Keep managed hooks active through follow-up. For a recoverable read failure,
confirm unchanged identity, scope, permissions and source. Send only the missing work
to that pending Agent. Never resend activation. Recheck evidence before acceptance. Permit only
approved output files and commands. Keep QA read-only. A directory grant alone does
not restrict edits. Never grant the plugin data tree or the parent of the copy.
The hook routes the child cwd. Host permissions must also enforce write confinement.
If either condition fails, abandon the reservation. Never use this session for unrelated worktrees.

Require `subagent_type` in both modes. Claude auto mode selects the qualified role. Injected
mode uses `general-purpose` with the same tool restrictions and workspace isolation.
Confirm `isolated_workspace: true` only for host-enforced confinement. Report observed
`native_fields`. Bind with `--compact session-bind` and JSON `{"id":"TASK","agent":"ACTUAL_ID"}`.
For a managed file binding, pass the exact `instructions.activation_file` path to that Agent.
Its first tool must be Read with exactly the returned `instructions.first_read` object.
Authorize that file alone. Append the approved scope and marker. Never transcribe the file.
For an inline binding prefix the first work message with the exact `activation` returned by Harness. Require new Skill reads and runtime
evidence for explicit settings even on Writer reuse.

Pass the returned `profile.native_arguments` for creation. Only when `reuse=true` send
the new readiness prompt to the same eligible Writer using `SendMessage`. Keep the verified
role and Skills. Never reuse a Reviewer. Coordinate unrelated work while waiting. Require the exact
`READY MARKER` before `session-bind`. Follow [session closeout](../../shared/skills/xy-workflow/references/closeout.md#session-closeout)
for actual evidence, PM-only document synchronization and completion. Never treat Stop,
a stale process ID or an old receipt as authority to release protected files.

### Scope and closeout

Internal orchestration records are not user-facing output.
Never paste raw workflow YAML or DAG JSON into user messages.
Use ordinary language to describe the decision, affected scope, risks and remaining checks.
Ordinary discussion stays in the conversation. An explicit request to clarify requirements, stress-test or assess a proposal uses `/xy-workflow:xy-task-assessment` and does not authorize implementation.
For every delegated implementation, use `/xy-workflow:xy-task-assessment` before classification. Standalone read-only audits end with their scoped conclusions. Reuse explicit approval for unchanged
scope and obtain only unresolved material decisions, including solution choices and applicable
page approvals.

For Full, follow the [plan lifecycle](../../shared/skills/xy-workflow/references/plan-lifecycle.md)
to establish planning coverage from known facts and resume from verified project records. Use `xy-plan` with `plan_state: draft`
and record the post-QA controlled-document projection decision before dispatch.
Bind `requirements_approved` to the actual user commission. Reopen affected decisions when
scope changes. Preserve accepted project facts until integrated QA PASS. Light work uses
minimum sufficient verification and assesses independent QA, documentation and memory at handoff.

For Full and Light requiring independent QA, assign exactly one independent read-only
`xy-qa` Reviewer per review. Check the frozen scope, actual role and Skill sources,
required command results and business acceptance. A Skill read alone cannot establish execution.
Full requires a final integrated QA PASS. After acceptance the PM reconciles the reviewed topic
and project index with actual changes under the selected adapter. Follow
[session closeout](../../shared/skills/xy-workflow/references/closeout.md#session-closeout)
for protected synchronization, link checks and recovery. Report pending updates separately.
The PM commit assessment checks accepted scope, unrelated changes and current Git authorization.
Leave the index and history untouched when authorization is absent or the user prohibits commits.
Push and release require separate authority.

For a `schema_version: 2` handoff retain `instance_policy: fresh` and
`context_policy: handoff_only` as the creation defaults. Treat `agent_retired` as terminal
for that instance. Preserve the evidence and require fresh observation on replacement.
Use the plugin-qualified `subagent_type` such as `xy-workflow:xy-backend` for named
dispatch. Role Agents never delegate. For an authorized stop use `TaskStop` only on the
confirmed target. Verify termination and reconcile interrupted writes before releasing guards.

### Native review method

The assigned Reviewer tries
`host-native-review`, then one `installed-code-review-skill` proven installed and capable,
then `internal-xy-qa-procedure`, moving forward only on technical unavailability.
The only Superpowers fallback is the installed `requesting-code-review/code-reviewer.md` prompt.
Findings or `FAIL` never switch review method or reviewer. Record any unavailable capability
and return defects to the Writer before a fresh independent review of corrected work.

**Select the entry.** Confirm that built-in `/code-review` is callable in the current session. A same-named Skill may shadow it. Supported versions also provide the built-in alias `/review`. The default interactive terminal entry dispatches a background subagent. The same Reviewer should then check whether noninteractive `claude -p` can complete local review in the foreground and return a result. Honor actual session permissions and preserve project `CLAUDE.md`, model and reasoning effort, including the effort remembered from the last review. Verify workspace trust and effective tool permissions excluding writes, external communication and further Agent dispatch, since `-p` skips the trust dialog. Obtain only a report. Avoid `--fix`, `--comment`, `--post` and `ultra`, and preserve existing background and permission settings. [Claude Code local review](https://code.claude.com/docs/en/code-review-local)

**Select the target.** Compare the actual diff using [native review target verification](../../shared/skills/xy-qa-review/references/inputs.md#verify-the-native-review-target).

- In a clean worktree, if this entire diff has been committed and exactly matches the pinned range, you may run `claude -p "/review $base..$head"` in the foreground with both variables set to verified full commit IDs. Use options supported by the current host to preserve the model, effort and read-only restrictions. Verify the actual result and the scope before and after review. After success, verify findings and complete business acceptance.
- If a file contains both current and pre-existing changes, a path target mixes them. A commit range may omit uncommitted work. The default targetless review may also include commits ahead of upstream. Even when `-p` works, if no entry accepts the exact frozen diff, record the scope gap and fall back in the established order. Preserve the original worktree and index.

**Verify the response.** Read the actual report and errors. Exit code 0, `subtype: success` and `num_turns: 0` can occur with successful or failed invocations. If the body contains only HTTP 429 and no actual review report, preserve the service error and record an incomplete call. If a verifiable report arrives, assess its target, actual model record (if provided) and source code cited by the findings. Record “零条发现” only when the report explicitly completes with no findings.

### Verify the installed executable source

Before invoking a packaged helper, resolve the physical loaded qualified Skill or Agent root and verify its source and version. Read its PLUGIN.md. Check enabled registration, `installPath` and `version` with `claude plugin list --json`; check the marketplace with `claude plugin marketplace list --json`. The official `xy-workflow@xy-workflow` source uses `https://github.com/Geoege-xll/agent-workflow.git` on `xy-workflow-claude-stable`. For `xy-workflow@xy-workflow-local`, verify the directory marketplace. Resolve ambiguous same-name sources, `--plugin-dir` overrides or mismatched physical roots before executing helpers. Preserve native denials and existing permission decisions.

### Maintainer acceptance of a local candidate

During authorized installation or acceptance, maintainers may verify the frozen ZIP against the actual registration, version and physical installation using the [local candidate source receipt](candidate-receipt.md#read-the-current-candidate-receipt).
