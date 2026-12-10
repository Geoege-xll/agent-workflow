---
name: xy-config
description: "Open native model settings, check status and diagnostics, or preview and confirm Codex managed-role rebinding. Requires explicit invocation by the current user in the main session."
---

# Native model configuration maintenance

Handle only an explicit invocation of the host-discovered `@INVOCATION@` by the current user in the main session. A name mentioned in a business request, work implementing or reviewing configuration features, a document reference or a Worker task does not activate this entry. Workers return it to the main session and stop. Run this Skill in the current session. Do not fork, dispatch subagents, create a task graph or read the full WORKFLOW or business workflow envelope.

## Fixed invocation

Accept only `@INVOCATION@ [@MAINTENANCE_ACTIONS@]`. The default action is `open`. `rebind` is Codex-only. Reject extra actions, natural-language arguments, shell fragments and user-supplied host, project or preparation options. Do not invent commands. Use the host-qualified `@INVOCATION@` actually discovered. It does not replace the client's `/model`.

## Open in this host

For `open`, find this plugin's registered `model-settings` server in the current host and call its discovered `open_model_settings` tool with an empty object. Codex and Antigravity App display the embedded editor when the host advertises MCP Apps. Claude Code presents native forms, and Codex can also present forms when its client advertises form support. The server selects an explicit or verified project, with user scope available when the host has no verified project. Follow the editor or forms for changes and confirmation. If the host exposes the Antigravity App global plugin entry, the user can also open the same editor there.

If the tool is absent or the host rejects the call, report the actual reason when available. Use the fixed read-only `status` below if you need to distinguish an unprepared component from missing host support. The user can explicitly invoke `@INVOCATION@ browser` for the independent browser console and any needed preparation.

## Browser and diagnostics

Determine the plugin root from the physical path of the loaded `skills/xy-config/SKILL.md`. Use only that plugin's `plugins/maintenance/launcher.sh` with host `@HOST@`. Resolve plugin resources against this physical root. Independently obtain the local project path from the actual workspace or project working directory explicitly supplied by the host in this session. When a unique physical absolute project directory is known, pass it as a separately quoted argument to `--project`. Never substitute the plugin root, an adjacent ZIP, a source repository, a central registration or a historical project. An `AGY CLI` project ID/name identifies a different entity from a local directory. Do not use it as one or construct paths from it. For a known project directory run:

```sh
bash "<physical-plugin-root>/plugins/maintenance/launcher.sh" <action> --host @HOST@ --project "<absolute-physical-project-directory>"
```

Omit `--project` only if there is no explicit local project directory. The launcher then uses user scope:

```sh
bash "<physical-plugin-root>/plugins/maintenance/launcher.sh" <action> --host @HOST@
```

Use the shell action `open` only for the explicit `browser` invocation. For `status`, `doctor` and Codex `rebind`, use the corresponding shell action. Pass each actual path as a separately quoted argument. Use the fixed launcher for these actions. `status` and `doctor` are read-only and do not install components, start services or browsers, or create private links.

## Rebind Codex roles

Run `rebind` first as a read-only preview with the original project scope. List the user-level definitions in `native_rebind.roles` and explain that they will adopt this package's managed role bootstrap. Use `native_rebind.inspection` to report the package version and each user definition's eligibility. Report matching project files from `project_definitions` with their role names and paths. If `project_definitions_omitted` is present, report the additional count. An empty selection may include current definitions and blocked ones. If the component is unprepared, direct the user to the component preparation flow under `browser`. Only after the user explicitly confirms this preview, append `--confirm "<revision-from-this-receipt>"` to the **same** fixed `rebind` invocation. Take the digest from your latest preview. A user-supplied digest, an older confirmation or an installation approval cannot replace this confirmation. On conflict, preview again and show the actual candidates. The completion receipt records the disk write and readback. Actual host reload, named role invocation and effective settings require separate host observations.

For `definition_format_unsupported`, explain that the existing role was authenticated and its
TOML layout could not be updated losslessly. The file remains byte-for-byte intact.

## First preparation

If the `browser` invocation's launcher returns `state=preparation_required`, explain the need for preparation and give the user the current version, source and diagnostics. Only after the user explicitly consents to this component preparation, append `--prepare` to the **same original** fixed shell `open` invocation. An open request or previous business approval does not imply preparation consent. If the user explicitly supplied an offline package, you may also append `--artifact "<absolute-path-to-user-supplied-ZIP>"` after confirmation. Do not guess download URLs, search neighboring packages or modify the descriptor. Report actual diagnostics when a release is unavailable. Stop on missing consent, failed preparation or diagnostics requiring manual action. Once prepared, the host may need to reconnect to the plugin MCP server before `open` is available.

## Receipts and outcomes

For the native `open`, use the tool or host outcome. An opened editor alone does not establish a save, host reload, or model execution. For the shell launcher's structured JSON, parse `state`, `component`, `service`, `location`, `browser`, `launch_file` and `diagnostics`. Do not decide from the exit code alone. After a successful browser open, report the actual host and scope. For Codex preparation, use the observed `created` and `preserved` counts. Report same-name project role paths from `native_preparation.project_role_conflicts` and any additional counts from `project_role_conflicts_omitted`. Older components may report a nonzero `project_provided` count. For `status` and `doctor`, briefly report the actual diagnostics. Codex doctor can expose `native_role_upgrade` with the current package digest, user-level reasons and any same-name `project_definitions` paths.

If `service` is ready but `browser` failed to open, report “服务已就绪，浏览器未打开” even on a nonzero exit, and give the user the receipt's private `launch_file` entry point. Preserve the ready service. Do not report a service-start failure or automatically restart or prepare again. Report startup and browser failure separately. An ordinary `console_url` has no authentication fragment. Never read, copy or display authentication URLs or tokens, or include private link file contents in replies. For exceptions, likewise show only safe diagnostics and available private file paths.
