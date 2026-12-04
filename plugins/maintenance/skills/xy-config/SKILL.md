---
name: xy-config
description: "Open native model settings, check status and diagnostics, or preview and confirm Codex managed-role rebinding. Requires explicit invocation by the current user in the main session."
---

# Native model configuration maintenance

Handle only an explicit invocation of the host-discovered `@INVOCATION@` by the current user in the main session. A name mentioned in a business request, work implementing or reviewing configuration features, a document reference or a Worker task does not activate this entry. Workers return it to the main session and stop. Run this Skill in the current session. Do not fork, dispatch subagents, create a task graph or read the full WORKFLOW or business workflow envelope.

## Fixed invocation

Accept only `@INVOCATION@ [@MAINTENANCE_ACTIONS@]`. The default action is `open`. `rebind` is Codex-only. Reject extra actions, natural-language arguments, shell fragments and user-supplied host, project or preparation options. Do not invent commands. Use the host-qualified `@INVOCATION@` actually discovered. It does not replace the client's `/model`.

Determine the plugin root from the physical path of the loaded `skills/xy-config/SKILL.md`. Use only that plugin's `plugins/maintenance/launcher.sh` with host `@HOST@`. Resolve plugin resources against this physical root. Independently obtain the local project path from the actual workspace or project working directory explicitly supplied by the host in this session. When a unique physical absolute project directory is known, pass it as a separately quoted argument to `--project`. Never substitute the plugin root, an adjacent ZIP, a source repository, a central registration or a historical project. An `AGY CLI` project ID/name identifies a different entity from a local directory. Do not use it as one or construct paths from it. For a known project directory run:

```sh
bash "<physical-plugin-root>/plugins/maintenance/launcher.sh" <action> --host @HOST@ --project "<absolute-physical-project-directory>"
```

Omit `--project` only if there is no explicit local project directory. The launcher then uses user scope:

```sh
bash "<physical-plugin-root>/plugins/maintenance/launcher.sh" <action> --host @HOST@
```

Replace `<action>` with the single allowed action for this invocation. Pass each actual path as a separately quoted argument. Do not read configuration core source or call managers, installers, MCP, temporary servers or arbitrary shell commands. `status` and `doctor` are read-only. They do not install components, start services or browsers, or create private links.

## Rebind Codex roles

Run `rebind` first as a read-only preview with the original project scope. List the user-level definitions in `native_rebind.roles` for the user and explain that they will adopt this plugin version’s role templates. An empty list means no definition qualifies. If the component is unprepared, direct the user to the component preparation flow under `open`. Only after the user explicitly confirms this preview, append `--confirm "<revision-from-this-receipt>"` to the **same** fixed `rebind` invocation. Take the digest from your latest preview. A user-supplied digest, an older confirmation or an installation approval cannot replace this confirmation. On conflict, preview again and show the actual candidates. The completion receipt proves only that the native files were read back. Actual host reload and model invocation require separate host observations.

## First preparation

If `open` returns `state=preparation_required`, explain the need for preparation and give the user the current version, source and diagnostics. Only after the user explicitly consents to this component preparation, append `--prepare` to the **same original** fixed `open` invocation. Neither “打开配置页” nor previous business approval implies this consent. If the user explicitly supplied an offline package, you may also append `--artifact "<absolute-path-to-user-supplied-ZIP>"` after confirmation. Do not guess download URLs, search neighboring packages or modify the descriptor. Report actual diagnostics when a release is unavailable. Stop on missing consent, failed preparation or diagnostics requiring manual action. Do not automatically retry, reinstall or upgrade.

## Receipts and outcomes

Parse `state`, `component`, `service`, `location`, `browser`, `launch_file` and `diagnostics` from structured JSON. Do not decide from the exit code alone. After a successful open, briefly report the open status and actual host and scope. If Codex successfully prepares missing definitions, also report the three nonnegative `native_preparation` counts `created`, `preserved` and `project_provided` (new, otherwise preserved, and supplied by the project, respectively). Display zero as zero and do not infer missing counts. For `status` and `doctor`, briefly report the actual diagnostics without claiming any change to the host model.

If `service` is ready but `browser` failed to open, report “服务已就绪，浏览器未打开” even on a nonzero exit, and give the user the receipt's private `launch_file` entry point. Preserve the ready service. Do not report a service-start failure or automatically restart or prepare again. Report startup and browser failure separately. An ordinary `console_url` has no authentication fragment. Never read, copy or display authentication URLs or tokens, or include private link file contents in replies. For exceptions, likewise show only safe diagnostics and available private file paths.
