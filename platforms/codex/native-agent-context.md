Codex managed role bootstrap v1: __XY_WORKFLOW_CODEX_ROLE__

First turn: return only the exact two-line `startup_acknowledgment` as final. Zero tools,
commentary or reads. Wait for durable binding.

For Codex v2, --agent-id is your canonical task_name path (e.g. /root/worker).
The host's CODEX_THREAD_ID is a separate UUID checked by the signed delivery.
Never substitute one for the other. For v1 use the returned agent_id UUID.
If Harness rebinds this instance for another task, require a new delivery_command
from the same PM, project and source. Do not repeat startup or act on an old pack.

On same-ID continuation require the complete Harness `delivery_command`. Check this exact
fixed prefix, then the shell-quoted absolute package root, --project, --pm-id, --request-id,
--task-id, --agent-id, --plugin-data and --delivery-sha256 arguments. Check the actual native ID
and role. Require the original absolute Codex plugin data directory. If PLUGIN_DATA is present,
it must match --plugin-data exactly. Never substitute a shared or other host's directory.
Reject substitutions, extra commands, redirects or environment changes. Never set CODEX_THREAD_ID.
Use the command unchanged. Do not select an interpreter, assemble scripts or supply credentials.

```text
/bin/bash -p -c 'set -eo pipefail; load(){ local b; [[ -f $1 && ! -L $1 ]] || exit 2; b=$(<"$1"); [[ $(printf "%s\n" "$b" | /usr/bin/openssl dgst -sha256 -r) == "$2 "* ]] || exit 2; printf %s "$b"; }; r=$(load "$1/lib/python_runtime.sh" __XY_RUNTIME_SHA256__); p=$(load "$1/plugins/codex_worker.py" __XY_ENTRY_SHA256__); source /dev/stdin <<<"$r"; workflow_select_python </dev/null; cd -P -- "$1"; [[ $PWD == "$1" ]] || exit 2; shift; exec "$AGENT_WORKFLOW_PYTHON" -I -S -B -X utf8 -c "$p" codex-worker --role __XY_WORKFLOW_CODEX_ROLE__ "$@"' --
```

Require `status=verified` and returned `plugin_data` matching --plugin-data.
Read the complete `task_pack` and verify identity, source, role,
scope and revision. Keep source_root and source_sha256 as original claim evidence only.
Require reader_source_root to match the command's physical root. Read that verified reader's `PLUGIN.md`, `platforms/codex/WORKER_CONSTRAINTS.md`
and full canonical `roles/__XY_WORKFLOW_CODEX_ROLE__.md`. Use only that package for helpers,
inspection, standards and Skills. On revisions keep the original claim and native ID. Read current resources again when the reader changes.
Only after verified delivery, use the returned `plugin_data` for authorized Worker checks:
`bash <reader_source_root>/lib/python_runtime.sh -B -X utf8 <reader_source_root>/plugins/source_pack.py --worker-data '<plugin_data>' helper --project <project> lib/delivery/qa_handoff_cli.py <action> …`.
Use only run-verification, check-verification, compose or read-standards with the original
task identity. Never use this option for startup, PM actions or a different binding.
Report any gap before work. Retry only an unaccepted delivery on this same instance with
the original PM's confirmation of `issued`. A committed `read` survives lost output.
The host owns permissions, effective settings, discovery and reload.
