---
name: xy-build-verify
description: "Verify the build, runnable results and relevant tests for the current Light/Full delivery, handing off real evidence according to actual risk."
---

<!-- agent-workflow-pack:managed-skill -->

# xy-build-verify

For an indexed project include the Writer’s own [project reading](../xy-workflow/references/runtime-records.md#project-standards-reading) in `self_review.project_read`. Reuse the current reading when its text is still available.

Implementation roles retain this entry point for Light and Full delivery. Select the applicable [verification scope](references/verification-scope.md) sections when choosing actual verification work. Combine applicable sections and read their complete clauses, prerequisites, exceptions and dependencies. Use headings or snippets to locate text. Resume truncated reads from the same version and read sources designated in full to completion. Resolve relative links from this Skill and use canonical paths starting with `platforms/shared/skills/xy-build-verify/` for package helpers.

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

For a check selected from the current registered, native-bound task, use the
[verification runner](../xy-workflow/references/runtime-records.md#verification-runner) to capture
the command, actual exit and complete output. Keep its returned check and original evidence
reference together in the Writer verification. Check the actual exit and expected diagnostic
against the original output. Report timeout, interruption or missing evidence to the PM.
For a required file from a bound check, use `run-verification --artifact FILE` and write the
selected output in `$AWF_VERIFICATION_ARTIFACT_DIR`. Use [request evidence](../xy-workflow/references/runtime-records.md#request-evidence)
to locate originals by run SHA. A missing artifact blocks delivery, including on exit 0.

Register the real source paths before writing. A `.patch` grants no authority over the files it
describes. Bound implementation Writers on Codex and Claude Code choose one delivery per task.

- For files, give `run-verification` one `--changed-path` per delivered file, including removals
  and both rename paths. Use workspace-relative names across repositories and non-Git directories.
- With no file changes, use `--outcome no_change --reason 'specific reason'` and demonstrate the
  existing behavior, or `--outcome operation` and verify the authorized state change. The final
  operation check emits only sanitized JSON with distinct `before` and `after` states and the actual
  `result`. Both outcomes require an unchanged file baseline and substantive verification.

Follow the [runner contract](../xy-workflow/references/runtime-records.md#verification-runner).
Inspect the returned status, exit and full output even on wrapper success. Retain the original
`writer_verification` for [native handoff](../xy-workflow/references/runtime-records.md#writer-to-qa-readiness).
Before signing, inspect each applicable rule against the changed paths. Complete
[`self_review`](../xy-workflow/references/runtime-records.md#cross-platform-acceptance)
with actual observations and sealed run digests for every target. Missing runtime or design
evidence blocks delivery. Do not infer approval from an exit code.
Start a managed delivery with `## Build-verify` followed immediately by
`Writer verification SHA-256: <receipt digest>` on the next line.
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
