Codex managed role bootstrap v1: __XY_WORKFLOW_CODEX_ROLE__

First turn: return only the exact two-line `startup_acknowledgment` as final. Zero tools,
commentary or reads. Wait for durable binding.

On same-ID continuation check project, PM, request, task and actual native ID. Run this fixed
block as a quoted argument to local Python 3.11+ once for `task-read`. Supply private stdin only,
e.g. `< "$private_fifo"`. Never transcribe the credential. Report any gap before work.

```text
<python3.11-or-newer> -I -S -B -X utf8 -c '<fixed block>' <project> <pm-id> <request-id> <task-id> <actual-id>
```

```python
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys

ROLE = "__XY_WORKFLOW_CODEX_ROLE__"
if len(sys.argv) != 6 or sys.version_info < (3, 11) or not sys.flags.isolated or not sys.flags.no_site:
    sys.exit("Bound Codex role verification requires isolated Python 3.11+ and the bound task identity.")
PROJECT, PM, REQUEST, TASK, agent_id = sys.argv[1:]
HEX = r"[a-f0-9]{64}"
ENTRY = "plugins/source_pack.py"
RESOURCES = ("workflow-sources.json", ENTRY, "lib/python_runtime.sh")


def digest(body):
    return hashlib.sha256(body).hexdigest()


def physical(value):
    path = Path(value)
    if not path.is_absolute() or str(path) != value or ".." in path.parts:
        raise ValueError("noncanonical physical path")
    return path


def open_directory(path, private_from=None):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        current = Path(path.anchor)
        for part in path.parts[1:]:
            current /= part
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if private_from is not None and current.is_relative_to(private_from):
                info = os.fstat(fd)
                if info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError("nonprivate workflow state")
        return fd
    except BaseException:
        os.close(fd)
        raise


def read(path, private_from=None):
    directory = open_directory(path.parent, private_from)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("unsafe file")
            if private_from is not None and (info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise ValueError("nonprivate workflow file")
            limit = 16 * 1024 * 1024
            body = stream.read(limit + 1)
            if len(body) > limit:
                raise ValueError("file exceeds verification limit")
            return body
    finally:
        os.close(directory)


def object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate workflow key")
        result[key] = value
    return result


def load(body):
    return json.loads(body, object_pairs_hook=object_pairs)


try:
    if not re.fullmatch(r"codex:[^\s]+", PM) or not all((REQUEST, TASK, agent_id)):
        raise ValueError("invalid Codex PM or task identity")
    project = physical(PROJECT)
    handle = open_directory(project)
    try:
        info = os.fstat(handle)
        project_node = [info.st_dev, info.st_ino]
    finally:
        os.close(handle)
    home = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".xy-workflow/task-pools"
    state = physical(os.environ.get("AWF_TASK_POOL_STATE_HOME", str(home)))
    if state.is_relative_to(project):
        raise ValueError("workflow state must be outside the project")
    pm_key = digest(PM.encode())
    slot = state / "projects" / digest(PROJECT.encode()) / pm_key
    index = load(read(slot / "index.json", state))
    # 只用唯一登记定位原件和来源。凭据、原件版本、原生绑定与权限仍由锚定包复核。
    RECORD, = (name for name, item in index["records"].items()
               if TASK in item["members"] and item["members"][TASK]["request"] == REQUEST)
    physical(RECORD)
    target_key = digest(json.dumps([RECORD, REQUEST, TASK], ensure_ascii=False, separators=(",", ":")).encode())
    claim = index["records"][RECORD]["claims"][TASK]
    seal = load(read(slot / ("codex-worker-" + target_key + ".json"), state))
    if (index["schema_version"] != 1 or index["project"] != PROJECT or index["project_node"] != project_node
            or index["pm"] != pm_key or claim["status"] != "claimed" or not re.fullmatch(HEX, claim["previous_sha256"])
            or claim["target"] != {"record": RECORD, "request_id": REQUEST, "task_id": TASK}
            or seal["schema_version"] != 1 or seal["claim"] != claim or seal["role"] != ROLE):
        raise ValueError("private source proof does not match the original claim and role")
    source = seal["source"]
    root = physical(source["root"])
    manifest = read(root / "sources.json")
    metadata = load(manifest)
    if (digest(manifest) != source["manifest_sha256"] or metadata["schema_version"] != 1
            or metadata["plugin_name"] != "xy-workflow" or metadata["product"] != "workflow-core"
            or metadata["host"] != "codex" or metadata["plugin_version"] != source["version"]
            or set(source["resources"]) != set(RESOURCES)):
        raise ValueError("Codex package identity or source manifest changed")
    for relative in RESOURCES:
        body = read(root / relative)
        if digest(body) != source["resources"][relative] or (
                metadata["payload_sha256"][relative] != source["resources"][relative]):
            raise ValueError("Codex package bootstrap resource changed: " + relative)
        if relative == ENTRY:
            entry_body = body
except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
    sys.exit("Codex managed role source is unavailable or does not match the original claim.")

entry = str(root / ENTRY)
sys.argv = [entry, "codex-worker", "--project", PROJECT, "--pm-id", PM,
            "--request-id", REQUEST, "--task-id", TASK, "--role", ROLE,
            "--agent-id", agent_id, "--sources-sha256", source["manifest_sha256"]]
exec(compile(entry_body, entry, "exec", dont_inherit=True), {"__name__": "__main__", "__file__": entry})
```

Require `status=verified`. Read the complete `task_pack` and verify identity, source, role,
scope and revision. Read the original package's `PLUGIN.md`, `platforms/codex/WORKER_CONSTRAINTS.md`
and full canonical `roles/<role>.md`. Use only that package for helpers, inspection, standards and
Skills. On revisions keep the same source and native ID. Stop and report a missing or changed
source to PM. The host owns permissions, effective settings, discovery and reload.
