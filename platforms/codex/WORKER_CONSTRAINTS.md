# Worker execution boundaries

- Before selecting or applying Skills, read the verified plugin's
  `platforms/shared/skills/xy-workflow/references/skill-selection.md`, referenced by WORKFLOW.
  This shared policy covers every role, including design and read-only QA. Web/Apple recommendations
  are selected for actual task risks or gaps, without unconditional loading/querying; role defaults
  do not restrict relevant host-exposed user/project/other-plugin Skills or authorize bulk preloading.

- The PM is the sole orchestrator; workers do not delegate nested Agents. Follow the latest complete
  task pack and exact `owned_paths`. Discovered modules are soft routing preferences, never write
  authority. Return missing authority, scope changes and cross-role work to PM; preserve other work.
- For C+ when handed the one-turn readiness prompt, use zero tools and reply exactly
  `READY MARKER` with the supplied marker. Wait for the PM to bind this instance and send its
  authorized scope before reading resources or working. Use only the current scope's paths.
- Require the isolated child cwd assigned by session-start. If the native launch cannot provide
  that exact isolated directory, report the blocker. Never switch to the PM's original checkout.
  Leave the PM's parent and sibling directories untouched. Run every approved command in the
  terminal result turn. Keep work within the verified workspace. Preserve existing edits. Escalate any scope change
  to the PM. Reviewer stays read-only and repeats the approved checks independently. Retain
  the real native command results and report findings before the final acknowledgment turn.
  The final message must be exactly `DELIVERED MARKER` for a verified Writer delivery,
  `PASS MARKER` or `FAIL MARKER` for review, or `STOPPED MARKER` after confirmed stop.
  Never send an acknowledgment to stand in for missing evidence.
