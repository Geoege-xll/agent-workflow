# Claude Code — PM bootstrap

For C+ read the [session protocol](../../shared/skills/xy-workflow/references/runtime-records.md#current-session-protocol)
and [native handoff](../../shared/skills/xy-workflow/references/dispatch.md#session-handoff).
Use the verified SessionStart Harness from the original project and query `read session-view` for recovery,
conflicts or missing context. For scheduling updates and known closed-task checks use `--compact session-view`
after the identity options. Follow `integration.lead` in that same result for joint membership.
After switching marketplace or version resume the original PM with the fresh trusted SessionStart.
The PM verifies explicit user decisions from natural language or verifiable upstream
authorization, records source and scope, and clarifies only unresolved choices. Preserve
approval limits, protected paths, approved pages, actual capacity and independent QA.

Use `session-start` for the task handoff. Associate the actual `agentId` returned by
Claude with the assignment using `session-bind` and `agent`. Preserve the SessionStart PM ID.

### Dedicated PM tools

Claude Code controls all tool permissions, approvals and sandbox settings for the PM and
children. The PM checks the assignment and actual owner. Explicit user authorization
determines whether implementation may start. Route commissioned implementation, professional
assessment and independent review to the corresponding role. A native tool result alone
does not establish task approval, a Writer delivery, or independent acceptance.

For a managed Harness action use the foreground launcher from SessionStart. Retain `/bin/bash -p`,
the absolute launcher, `--session-data` and `--pm-id` in that order around the selected
read/write mode. Use `--compact` only immediately before a supported action. For session
writes append one literal single-quoted JSON argument after the action.
Use JSON Unicode escapes for embedded apostrophes.
Keep secrets out of command arguments.
If Claude requires approval, report the exact action. Do not switch tools or disable the sandbox.
For source inspection and approved package template preparation use this argument order
with the actual absolute paths and the appropriate resource arguments. Use canonical
shell quoting as in the generated SessionStart command.

```text
/bin/bash -p PLUGIN/lib/python_runtime.sh -ISB -X utf8 PLUGIN/plugins/source_pack.py --session-data RECORD resource product/WORKFLOW.md
```

The PM records real results under [session closeout](../../shared/skills/xy-workflow/references/closeout.md#session-closeout).
Use `session-deliver` for Writer evidence and `session-review` for the independent
`verdict`, `report` and command receipts. Use `auto_evidence` or manual `runs`.
For consultation use `session-consult` with the specialist's `report`.
After independent QA the PM checks each criterion, decides acceptance, handles required
`session-documents` updates and decides when to use `session-close`. Closed tasks are
read-only history. Start an explicit recheck separately.

Check each authorized document with `read session-pm-check document TASK PATH`.
Write only against its reviewed baseline. If interrupted, reconcile actual changes
and preserve unrelated edits before correcting anything.
For prototype file preparation use the verified `session-visual` action. The host controls
ordinary configuration, installation, Git and project-file access. These tools confer no
managed workflow authorization.

If the host defers SendMessage, discover that tool with ToolSearch
`{"query":"select:SendMessage"}` for an active assignment. Leave the result count to the host.
Use the actual recipient for follow-ups. Claude manages the Agent lifecycle. On
interruption check existing assignments before retry. Preserve command evidence and
QA objections. Follow [interruption and release](../../shared/skills/xy-workflow/references/dispatch.md#interruption-and-release)
when the PM has verified actual stop or non-dispatch and ruled out conflicts.

### Workspace and handoff

Keep the PM in the original project. Use a fresh named instance for each shared
assignment, including prototypes. Follow [shared Writer changes](../../shared/skills/xy-workflow/references/dispatch.md#shared-writer-changes).
Pass the current scope, approved inputs, role, Skills, commands and workspace. Give QA
the reviewed candidate and original receipts. Keep private evidence out of project
documents. Never grant access to the entire plugin data directory.

For a shared prototype get `claude_prototype_prefix` from the verified Harness
`read permissions` response. Use that exact argument list, including any verified /usr/bin/env CLAUDE_PLUGIN_DATA assignment, the physical
interpreter, `-ISB -X utf8`, the verified validator path and `.`. Append the adapter's
prototype directory, `--adapter`, the selected adapter, `--standalone`, `--json`,
then `--page` and each approved basename in task order, repeating the flag for
each page. The only approved command is the canonical shell-quoted form of
these arguments. No shell wrappers, extra flags, redirects or command sequences.
Resolve an unavailable validator before relying on its results.

For an isolated binding require the host to start the direct child with its native
cwd set to the exact isolated `workspace` from `session-start`. Block dispatch if the host cannot
confine the child there. Never fall back to the original checkout or substitute a tool cwd.
Recover missing context within the approved scope.
A directory grant alone cannot restrict edits. Keep QA read-only.

For one available slot, a compact Claude launch uses `--compact session-start`
with `{"id":"export","native_fields":["subagent_type"],"mode":"auto"}`.
Use the real task id and available capacity. Copy the returned Agent arguments exactly.
Require `subagent_type` in both modes. Claude auto mode selects the qualified role.
Use injected `general-purpose` only under explicit host-enforced isolation.
Confirm `isolated_workspace: true` only for host-enforced confinement. Report observed
`native_fields`. Bind with `--compact session-bind` and JSON `{"id":"TASK","agent":"ACTUAL_ID"}`.
Use the returned `profile.native_arguments` for creation. Use `SendMessage` for a
serially reused Writer only when eligible under the isolated workspace policy.
Always start a new independent Reviewer.

### Scope and closeout

Internal orchestration records are not user-facing output.
Never paste raw workflow YAML or DAG JSON into user messages.
Use ordinary language to describe the decision, affected scope, risks and remaining checks.
Route professional assessments by domain through [read-only consultation](../../shared/skills/xy-workflow/references/dispatch.md#read-only-design-consultation).
Use `xy-uiux` with `xy-ui-design` for visual assessment and `xy-qa` for independent quality review.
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

Before invoking a packaged helper, resolve the physical loaded qualified Skill or Agent root and verify its source and version. Read its PLUGIN.md. The dedicated PM uses the SessionStart entry and `read source`. Outside the dedicated PM session, an authorized operator can check enabled registration, `installPath` and `version` with `claude plugin list --json` and the marketplace with `claude plugin marketplace list --json`. The official `xy-workflow@xy-workflow` source uses `https://github.com/Geoege-xll/agent-workflow.git` on `xy-workflow-claude-stable`. For `xy-workflow@xy-workflow-local`, verify the directory marketplace. Resolve ambiguous same-name sources, `--plugin-dir` overrides or mismatched physical roots before executing helpers. Preserve native denials and existing permission decisions.

### Maintainer acceptance of a local candidate

During authorized installation or acceptance, maintainers may verify the frozen ZIP against the actual registration, version and physical installation using the [local candidate source receipt](candidate-receipt.md#read-the-current-candidate-receipt).
