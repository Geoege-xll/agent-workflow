---
name: xy-apple-guidance
description: "Select and read Apple's SwiftUI Specialist and What's New in SwiftUI guidance from the locally selected Xcode when needed for SwiftUI implementation or review."
---

Resolve the plugin root two directories above this Skill's physical directory. Use the [host resource instructions](../../plugins/antigravity/plugin-context.md) from this package. This instance may reuse the complete instructions from the same physical source and version. Read them on an independent start or when missing. Reread them if the source or version changes.


<!-- agent-workflow-pack:managed-skill -->

# xy-apple-guidance

Identify the target OS, deployment target and actual UI framework before choosing guidance. Read only the matching platform references. Keep a simulator build distinct from a device run.

This discoverable, on-demand adapter locates Apple's guidance on the local machine. When selected, use Python >=3.11 through the existing Python wrapper in the current physical plugin.

```sh
python3 <plugin-root>/plugins/source_pack.py apple-skills check
python3 <plugin-root>/plugins/source_pack.py apple-skills read --skill swiftui-specialist --resource SKILL.md --expect-source-sha256 <source_sha256-from-check> --offset 0 --length 12000
```

`check` uses `xcode-select` or an explicit `--developer-dir` to locate Apple's original local Markdown and reports the actual Xcode version/build, physical source and resource identity. It supports only the observed Xcode 27.x template layout. Apple provides no stable export API for this layout. A successful check does not establish that Xcode launched, exported resources or that the host model used them.

For foundational SwiftUI practices, read the complete `swiftui-specialist` `SKILL.md`. For new or changed SDK 27 behavior, read the complete `swiftui-whats-new-27` `SKILL.md`. Follow the original links to the `references/<name>.md` needed for this task. Keep the same `source_sha256` and continue at each `next_offset` through `eof=true`. If the returned source changes, discard partial reads, run `check` again and restart. Report missing, damaged or unsupported resources.

Do not launch Xcode, export everything, modify the system or global Skill directories, vendor Apple's text or fall back to third-party mirrors. Only higher-priority instructions or the current Task Pack can require selection. After selection, follow the applicable original steps. Select other host-exposed Skills separately as needed and identify their actual provenance. Preserve role, `owned_paths`, host permissions, existing confirmations and the single QA reviewer.
