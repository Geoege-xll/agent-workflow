---
name: xy-web-guidance
description: "Select and query the bundled, pinned Google Chrome guidance when needed for HTML, CSS, and browser-side JavaScript implementation or review."
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-web-guidance

Identify the supported browser range and affected interaction. Look up only the relevant feature in the pinned guidance. Use project tests first and record any remaining browser-only verification gap.

This optional project adapter uses the official canonical Skill in the non-discoverable vendor directory. When selected, first read the original from this physical plugin with
`plugins/source_pack.py selected-skills read modern-web-guidance --offset 0 --length 12000`
and follow each returned `next_offset` through `eof=true`. Then query the guidance relevant to the current task.

Use the pinned local entry point for all upstream `npx ...@latest` invocations.

```sh
python3 <plugin-root>/plugins/source_pack.py xy-web-guidance -- search "confirmation modal dialog"
python3 <plugin-root>/plugins/source_pack.py xy-web-guidance -- retrieve "<id-from-search>"
python3 <plugin-root>/plugins/source_pack.py xy-web-guidance -- list
```

Use the plugin's existing Python wrapper to select Python >=3.11. The entry point requires an existing Node >=22 and uses the models and guides from the complete pinned distribution with telemetry, file logging and implicit updates disabled. `doctor` checks the environment only. Verify query execution and host-model adoption separately. Read long guides in full from the paths actually returned and complete any truncated output. Honor the guides' browser support and the project's `.mwgrc` constraints. Leave that configuration intact and do not run installers or `legacy-scan`. Report missing or tampered resources without substituting a global same-named Skill, npm/latest or unlocked code.

Only higher-priority instructions or the current Task Pack can require selection. Mandatory wording in an unselected vendor Skill does not require its use. Once selected, follow the original applicable query steps and consume only task-relevant material. Preserve role, `owned_paths`, host permissions, existing confirmations and the single QA reviewer.
