---
name: xy-build-verify
description: "Verify the build, runnable results and relevant tests for the current Light/Full delivery, handing off real evidence according to actual risk."
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-build-verify

If a compiler is absent from PATH, inspect the project wrapper, configured SDK and existing local toolchain caches before reporting a blocker. Record the actual version and distinguish compilation, packaging, launch and device checks. Never count placeholder resources as a production build.

For an indexed project include the Writer’s own [project reading](../xy-workflow/references/runtime-records.md#project-standards-reading) in `self_review.project_read`. Reuse the current reading when its text is still available.

Implementation roles retain this entry point for Light and Full delivery. Select the applicable [verification scope](references/verification-scope.md) sections when choosing actual verification work. Combine applicable sections and read their complete clauses, prerequisites, exceptions and dependencies. Reuse applicable sections already read from the current source version; use headings or snippets to locate missing text. If the applicable scope is unclear, read the full reference. Independent, already-authorized ordinary-reference reads may share one round; inspect every result separately and keep dependent operations sequential. Activation, required Skill entry reads and acceptance-command native receipts remain separate under their existing contracts. Resume truncated reads from the same version and read sources designated in full to completion. Resolve relative links from this Skill and use canonical paths starting with `platforms/shared/skills/xy-build-verify/` for package helpers.

For a long ordinary reference, locate the linked headings first. Read each applicable section through its last clause in one pass, including the introduction and related exceptions. For example, a fresh interpreted-code check with no retry, reuse or new tests needs the production, selection, change-type and handoff sections plus any applicable role-specific sections. Revisit the selection when facts change. Do not reread the entire file for each link.

- When selecting commands, read [scope and command selection](references/verification-scope.md#determine-minimum-sufficient-verification-first) and [change types](references/verification-scope.md#verification-by-change-type). Check each mandatory task/project check's conditions, dependencies and existing evidence. Run checks required for this version and record each actual exit code. For a single resource change, [compare inputs for each command](references/verification-scope.md#check-evidence-reuse-for-one-command) and also build and load the affected target. For ordinary copy, follow `Light UI copy` in the packaged `product/WORKFLOW.md` to check consumers, actual loading and packaging. Use [xy-prototype-verify](../xy-prototype-verify/SKILL.md) for static prototypes.
- For production code (including CLIs) and compiled or packaged resources, read [build and run](references/verification-scope.md#production-delivery-must-build-and-run). Require successful build/compile and startup, smoke or key-entry execution for the current affected target. For interpreted projects, check actual import/syntax and execution. Check inputs, dependencies, configuration and environment before reusing evidence.
- When project evidence still lacks production Web browser interaction, read the complete [browser verification policy](references/web-browser-verification.md).
- Before adding or rerunning tests, read [incremental evidence](references/verification-scope.md#information-gained-from-continued-work) and the applicable [new test](references/verification-scope.md#new-tests-and-stopping-conditions) or [scope expansion](references/verification-scope.md#expansion-or-repetition-needs-specific-grounds) section. On failure, read [diagnosis](references/verification-scope.md#failure-diagnosis-and-repair-limits) and retain original evidence. Return to the PM early if progress stalls. Stop after two failed repair attempts.
- At handoff, read [stopping conditions](references/verification-scope.md#handoff-and-valid-evidence). The PM and QA read [review and delivery](references/verification-scope.md#independent-qa-review-and-pm-delivery) for their responsibilities. Bind isolated worktrees, bases and checkpoints under the [delivery contract](../xy-workflow/references/worktree-delivery.md) and verify the actual composed candidate.

<!-- workflow-contract: references/verification-scope.md -->
<!-- workflow-contract: references/web-browser-verification.md -->

## Evidence contract

Keep execution details and complete output in the request, outside project documents and memory.
Use the original exit code even with `tail` or `tee`. Return the assertion, exit, failure location
when applicable and resolvable original references to the PM and independent QA.

For C+ follow [session closeout](../xy-workflow/references/closeout.md#session-closeout).
Run every approved command in order in the final result turn, from the bound workspace.
Use native build and test tools under host permissions.
Keep original native calls and successful outputs, including real exit codes. Verify required
artifacts separately. A missing artifact or truncated evidence blocks delivery even on exit 0.
Keep changes inside the approved paths, including both endpoints of renames and deletions.
Verify applicable rules, individual acceptance targets and approved design expectations.
Report findings, actual scope, warnings and missing checks before acknowledging completion.
End a verified Writer result with exactly `DELIVERED MARKER`. Never assert independent PASS.

`git diff --check` checks formatting and `git apply --check` checks applicability. Neither proves
an implementation builds or runs. Verify an explicitly requested document or patch by its own scope.

```text
## Build-verify
- Role: xy-*
- Scope: <changes, mandatory coverage, fresh or validly reused checks, relevant unverified items>
- Build / runnable result: <target, environment, actual build and execution results, or applicable checks for non-production delivery>
- Commands: <each actual command>
- Exit code: <actual exit code for each command>
- Evidence summary: <last success line and relevant warnings, or failure summary and Status: BLOCKED>
- Full log: <QA-readable full thread reference or ignored local log path>
```

Report `Status: BLOCKED` when verification fails or mandatory evidence is missing. Mark `BUILD_VERIFIED` only for successful implementation verification. Independent QA remains read-only. The native implementer verifies Light work by default. At Light handoff the PM assesses the need for independent review, documentation and memory by risk. Full delivery and any independent QA selected as mandatory require independent review.
