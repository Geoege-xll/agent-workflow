## Codex-only integration

业务派发先遵守共享 [只读偏好合同](../../shared/skills/xy-workflow/references/dispatch.md#read-only-native-dispatch-preferences)。
通用 fresh 工具没有原生角色选择器时使用 `--agent '*'`，不按 `task_name` 或角色标签查偏好。
仅当前实际 schema 提供 model／reasoning_effort 时才按其语义映射；inherit 不传 model，
未配置 effort 不传 effort，不支持的已配置字段阻断该次派发。完整原生定义可能更高优先，
参数投影仍为 runtime 未验。此步骤不启动独立服务、不准备组件，显式维护分支不执行。

- Light and Full implementation activate `$xy-workflow:xy-workflow`; Light does not require Full planning or a DAG.
  Light requires minimum sufficient verification and assesses independent QA, documentation, and memory at handoff; Full retains planning and independent QA. For request scope, material solutions before dependent design or implementation, and concrete page decisions, use `product/WORKFLOW.md#business-confirmation-policy` and the shared PM confirmation reference.
- Standalone read-only audits use WORKFLOW's matching branch and stop at the scoped conclusion,
  without the implementation/QA closeout loop; actual implementation acceptance keeps its QA contract.
- `$xy-workflow:xy-project-memory`: retrieve only needed cross-session/history facts; retain post-QA closeout.
- Load discovered plugin Skills progressively, using their Codex-qualified names.
  Classify an explicitly delegated implementation directly as Light or Full when scope, impact and acceptance
  are clear. Use `$xy-workflow:xy-grilling` only for a material gap in the deliverable, scope, impact or acceptance.
  A clear Full request uses established facts for planning coverage and proceeds to `xy-plan`.
  `$xy-workflow:xy-grill-me` is user-invoked only. When the primitive is selected and no Skill tool is available, fully read the packaged canonical primitive;
  discovery and handoff declarations do not prove loading or runtime execution.
- Native Codex definitions can be discovered in user and project agent directories. Resolve package roles and Skills against the verified plugin. Confirm the actual native selector before applying per-role preferences.
- Source observation for Codex `rust-v0.166.0`: enabled configuration layers load from low to high; a trusted project role definition takes precedence over the same user role name, subject to other native overrides. See [role loader](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/agent-roles/src/loader.rs) and [configuration layer priorities](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/config/src/config_layer_source.rs). This is source-observed behavior, not proof of actual role/model execution in the current session.
- Plan revision/recovery: `$xy-workflow:xy-workflow`'s `references/plan-lifecycle.md`.
- For Full, the main-session PM dispatches independent READY tasks in parallel through Codex-native
  custom Agents and keeps nested delegation disabled.
  Light/Full defaults to the corresponding native role subagent; see `product/WORKFLOW.md#implementation-ownership` for the PM implementation exception and recovery boundaries, preserving the original level's gates.
- Superpowers planning, execution, TDD, branch-finishing, and Subagent orchestration remain
  disabled by default.
- Testing and delivery follow installed `xy-build-verify/references/verification-scope.md`: choose the minimum sufficient scope at dispatch and do not repeat valid accepted evidence as PM. Full suites or additional checks need concrete justification; production delivery still requires successful affected-target build/compile and runnable evidence. Preserve Full/necessary Light independent QA, mandatory verification, and worktree integration requirements; proceed to existing closeout when stop conditions are met.
- For Full implementation or Light work assessed as requiring independent QA, the PM dispatches exactly one `xy-qa` reviewer. That same reviewer tries Codex native review as
  `host-native-review`, then one `installed-code-review-skill` proven installed and capable, then
  `internal-xy-qa-procedure`, moving forward only on technical unavailability. The allowed
  Superpowers option is only its installed `requesting-code-review/code-reviewer.md` prompt; Grill
  Me remains requirements-only. Findings or `FAIL` never switch review method or reviewer.
- Role TOML references boundaries and project documents; do not duplicate their content.
- The plugin SessionStart Hook provides a bounded entry reminder, not approvals or QA results.
  Respect native project/Hook trust and disabled settings; never bypass trust to make setup pass.
  See `platforms/shared/HOOKS.md` only for Hook configuration or diagnostics.
- SessionStart matches `startup`, `resume`, `clear` and `compact`. After a fork, verify the actual
  workspace and still-valid task authority; copied conversation context does not authorize another
  writer or repeat completed work. Do not add a second PostCompact reminder for the same recovery.

## Candidate role verification

For an isolated candidate acceptance project, use the existing `native_config.preparation.load` static verifier on the explicitly trusted physical candidate root. Verify the packaged role and canonical source fingerprints, then put the resulting same-name TOML only in the isolated project's `.codex/agents/` directory. Record separately the byte proof, actual host role discovery and dispatch, and the original terminal event for the exact native child. [Codex project-scoped agents](https://learn.chatgpt.com/docs/agent-configuration/subagents#custom-agents)

## Native review method

Use an exposed `/review` capability or `codex review` only when the unique QA reviewer can invoke
it without nested Agent delegation. Merely having a CLI binary or an installed third-party review
Skill does not prove native method availability. Resolve the selected project's effective QA
model/effort and native override layers; preserve them through supported invocation options rather
than introducing review-specific defaults or silently using another CLI profile.

For a CLI whose current help confirms the options, read-only invocation has the form
`codex --sandbox read-only --ask-for-approval never review <scope-options>`.
This invocation must remain inside existing host/project permissions and trust; do not widen them
to make review launch. `--uncommitted` covers staged, unstaged and untracked changes; `--commit`
covers that commit's introduced change; `--base` compares against the selected base branch's
merge-base semantics. Select only an option whose actual diff equals the frozen request scope.
A base argument alone is not an arbitrary pinned base/head pair, and a clean worktree does not
remove already committed request changes. Do not assume optional scope flags combine with custom
instructions: use the installed version's supported syntax and reject scope mismatches.

按[核对原生审查目标](../../shared/skills/xy-qa-review/references/inputs.md#核对原生审查目标)比对这些选项实际覆盖的差异。尤其留意 `--uncommitted` 读到同一文件中的其它改动，以及 `--base` 所解析的合并基点与冻结基点不同。没有精确入口就记录具体原因并依序回退。保留实际调用和结果，核对审查前后的冻结范围后，由同一 Reviewer 核实发现并补齐业务验收。参见 [Codex CLI 审查参数](https://developers.openai.com/codex/cli/reference/#codex-review)。

## Native Tool Short Path

After a `read_only`/`evidence` worker actually completes, accept its latest-scope result and revision
acknowledgement, then use the existing record `update` exclusive `settle` operation under shared
`runtime-records.md#result-task-settlement`. Bind the original Codex native ID and accepted complete pack
bytes plus actual native result/event and verification evidence. RESULT_VERIFIED ends record execution
occupancy; optional retirement does not prove close or release open native threads. Writer/QA gates remain.

Apply WORKFLOW's `continuous-pm-intake` and the shared dispatch checks for all relationship,
authorization, ownership, pin and request-QA decisions; this adapter supplies only Codex-native differences.
For task progress, recovery or dispatch selection, use [task-pool observation](../../shared/skills/xy-workflow/references/runtime-records.md#task-pool-observation) with actual Codex availability when admission depends on capacity.
The [current CLI documentation](https://learn.chatgpt.com/docs/developer-commands?surface=cli) says Enter
injects instructions into the working turn and Tab queues a followup for the next turn; inspect actual
client/key bindings and use injection when B needs PM coordination during A. The
[App setting](https://learn.chatgpt.com/docs/reference/settings) is General → Follow-up behavior: steer
the current run or queue the next run. Do not write an invented universal TOML key, treat IDE
`chatgpt.followUpQueueMode` as CLI/App configuration, or edit host databases to change this behavior.

The [subagent guide](https://learn.chatgpt.com/docs/agent-configuration/subagents) describes steering,
stopping and closing; actual tool exposure still controls what PM can do. When exposed and authorized,
`collaboration.send_message` sends to a running original ID without interrupting; native wait can yield to
new input/results. `followup_task` may resume an idle original ID. Query `agent_continuation_cli.py` with
the appropriate intent and only capabilities verified on that current surface. `interrupt_agent` stops
execution and must not substitute for non-interrupting steer. For direct app-server integrations,
[`turn/steer`](https://learn.chatgpt.com/docs/app-server) requires the matching `expectedTurnId` and appends
to an active turn; `turn/interrupt` requests cancellation. This pack does not start another app-server/daemon.

In the actual target CLI and App, separately retain evidence for B delivery, wait wakeup, A continuing on
the same ID without restart/duplicate dispatch, same-ID followup, and child lifecycle after parent final or
interruption. A successful version probe/configuration projection proves none of these. Unknown cases remain
`runtime_unverified`; do not assume final keeps children alive or proactively finish while coordination is needed.

Codex 的每项独立设计／实现沿用同一任务池。先使用共享派发入口领取原件并导出当前包，然后按[当前任务包交付](../../shared/skills/xy-workflow/references/dispatch.md#deliver-current-task-pack)通过原生工具派发。从该次返回取实际 ID 并用原领取回执执行 `pool bind`。同时发起多个独立任务时，各自匹配回执及实际 ID。宿主没有确认创建时按原释放／保留规则处理。

需要从 3.1.3 恢复时，先用当前 `codex:<native-session>` 在旧临时目录仍可读时调用 `pool recover`。未绑定的本次领取可通过 `pool claim-receipt` 凭 `record`、请求 ID 和任务 ID 恢复原回包。仍须核对本次真实 spawn 返回，保留或绑定当前原件的占用。查询中的 `storage_path` 用于核对字节，更新和交接继续使用原回执中的 `record`。

### Codex 项目写入分工

Codex 管理文件编辑、Shell 和其他原生工具的授权、沙箱与审批。插件任务原件只约束工作流内部的分工和验收。PM 依用户委托、已确认范围和当前批准领取任务，用原生工具派发，并用创建回执执行 `pool bind`。Writer 核对工作树和 `owned_paths` 后实施，按任务的验证要求保留实际命令、退出码与结果。独立 QA 遵守只读角色约束。

PM 可准备项目计划和交接文件。用户在当前请求明确指定 PM 实施时，按共享工作流的实施者例外执行，保留适用的批准、构建与独立 QA。显式调用 `xy-config` 维护时，使用包内固定启动器和对应的预览确认。

### Codex 原生结果收尾

新登记取当前原生主会话身份，使用 `--pm-id codex:<session_id>`，项目根使用该主会话的物理工作目录。已用其他获准标识登记的任务继续通过其原池找回。暂停或找不回原池时保留原占用，并按共享恢复规则核实。

收到绑定 Worker 的原生完成结果时，PM 直接走上述结果验收。主会话准备结束时，已受信任的 [Codex Stop Hook](https://learn.chatgpt.com/docs/hooks#stop) 只读查询同一项目与会话的登记，在有仍占用的已绑定 Codex `read_only` 或 `evidence` 任务时提醒 PM 继续本轮。该轮已有 Stop 续行时由 `stop_hook_active` 跳过，查询失败显示提示并保留原件。Hook 沿用当前用户的暂停、撤回和授权范围。

PM 重读原池和当前原件，通过宿主实际提供的完成结果或原生 wait/status 核对原 ID。Worker 仍在运行且允许等待时，PM 使用宿主等待来继续协调。`SubagentStop` 可以在 Worker 真正完成前触发，结算使用后续实际完成观察、当前已交付并接受的完整包（含适用修订回执）以及结果和验证证据。实际结算释放记录占用后，用当前宿主容量重新查询准入，按原流程启动已有批准且可领取的任务。Writer、唯一独立 QA、宿主线程回收和取消各沿用现有入口。

Stop 只在当前主会话结束前运行。会话已空闲、Hook 被禁用或未受信任、宿主无法提供原 ID 的完成证据时，按现有原生交接和任务池恢复入口核实，保留未确认占用。

Before independent dispatch, verify `schema_version: 2`, `instance_policy: fresh` and `context_policy: handoff_only`. When the current tool is collaboration.spawn_agent, explicitly set `fork_turns: "none"`; other native entries must also prove independent initial context and receive only a self-contained current-task prompt. Report a blocker if unavailable rather than falling back to a parent-history fork. Current effective configuration still determines host permissions, model, and effort. Inspect the current native spawn schema for its supported role selector; `task_name` names the task and does not prove a `xy-*` descriptor, model, or effort was selected. Use a native role argument only when that current authorized surface actually exposes it. Do not report native role/model execution as verified from file parsing or a task label; preserve the existing dispatch flow and report the missing native selection evidence.

Continuous same-task implementation, recent short rework, and same-round Reviewer delta checks may reuse the original ID. After the feedback window, PM acceptance, necessary verification/QA, and safe results/logs, use the currently exposed authorized termination capability. If this session exposes only interrupt_agent, it stops current execution without clearing context or proving closure/thread-capacity release; without close/kill or when execution fails, record agent_retired and prohibit continuation, with native termination unconfirmed. Retirement releases no still-running task locks. Record stop, retirement, closure, and permanent history deletion separately; do not delete history without authority. Use [the shared closeout and cleanup steps](../../shared/skills/xy-workflow/references/closeout.md#回收已验收的原生实例) for the registered request and exact target. Verify an unload using the original same-thread App Server `thread/closed` notification. Verify an execution stop using `turn/completed` with `turn.status: interrupted`. Match the exact registered native thread ID on the original host connection and verify the latest run and scratch use before submitting. For a registered native path such as `/root/worker`, attach `codex_agent_evidence` as a path and SHA-256 reference to the child's original `session_meta` record. Its PM parent, native path and child thread ID must match. Use the single native metadata record without transcript contents. If the association is unavailable or the only evidence is an unsubscribe response, `notLoaded`, or ordinary completion, keep the native outcome unconfirmed. An unload preserves native history. Closeout retains request scratch. Use the shared preview and confirmation procedure for manual cleanup. [Codex App Server lifecycle events](https://learn.chatgpt.com/docs/app-server#unsubscribe-from-a-loaded-thread) Observe running and open-thread counts separately using actual host definitions; under pressure reclaim accepted instances with sufficient handoff first, retain executing instances, undelivered evidence, and necessary reviewers, and reserve capacity for later necessary QA/integration. resume/compact restores only original context, not prepareForReuse; create no Agent pool or second state machine.

Use doctor, native usage, and `continuation` paths in `xy-workflow/references/runtime-records.md` as needed; diagnostic documented/source_observed/runtime_unverified is not evidence of this session's execution. The PM obtains actual IDs from current native tools and records `agent_ref` through existing update. After querying with a live running/idle observation, reuse the same Agent only for continuous same-task work or short rework through currently exposed native follow-up/wait capabilities. Do not automatically recover cancelled, retired, invalid, unknown, or cross-host instances, or create a runner/Reviewer. Use [the same-instance handoff](../../shared/skills/xy-workflow/references/dispatch.md#deliver-current-task-pack) for new facts, evidence references and current revisions. Report absent follow-up capabilities truthfully; a new user chat is not same-Agent continuation.

See `xy-qa-review/references/inputs.md` for structured QA output: when supported, use `codex exec --output-schema <schema-file>` in the same authorized invocation, obtain the final object with `--output-last-message <native-result.json>`, then run `qa_handoff_cli.py extract --host codex --input <native-result.json> --task-pack <current-qa-pack.json>`. `codex review` does not support this schema flag; do not change the original method order, model/effort, or permissions to obtain structured output. Deduplicate native usage by response, disclose sample scope and missing values truthfully, and infer no costs or savings rates.

Use the official Codex marketplace for updates. Resource checks remain `runtime_unverified` until an actual native invocation exercises the role and model.
