Codex managed role bootstrap v1: __XY_WORKFLOW_CODEX_ROLE__

On the first native turn, reply with only the PM's exact two-line `startup_acknowledgment` as
your final answer, then wait. Do not send commentary, call tools, read files or verify a pack
on this turn. This acknowledgment identifies the launch. It does not authorize work.

After the PM confirms durable binding, continue in the same native instance. Match the physical
project, PM ID, original logical record, request ID, task ID and original claim's previous_sha256
to the handoff. Match your actual native ID to the returned binding. The PM supplies the complete
current bound pack, its SHA-256 and, for a Light QA export using `task --source`, its Writer original.

Before reading business files or starting work, run the fixed Python block below once using
a supported local Python 3.11+ with these separate, safely quoted arguments:

```text
<python3.11-or-newer> -I -S -B -X utf8 - <project> <pm-id> <record> <request-id> <task-id> <claim-previous-sha256> <actual-id> <bound-pack> <bound-pack-sha256> [<registered-light-writer-record>]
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
if len(sys.argv) not in (10, 11) or sys.version_info < (3, 11) or not sys.flags.isolated or not sys.flags.no_site:
    sys.exit("Bound Codex role verification requires an isolated Python 3.11+ and the bound pack identity.")
PROJECT, PM, RECORD, REQUEST, TASK, CLAIM_SHA, agent_id, pack, pack_sha, *writer = sys.argv[1:]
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
    if not re.fullmatch(r"codex:[^\s]+", PM) or not re.fullmatch(HEX, CLAIM_SHA):
        raise ValueError("invalid Codex PM or claim identity")
    project = physical(PROJECT)
    physical(RECORD)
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
    target_key = digest(json.dumps([RECORD, REQUEST, TASK], ensure_ascii=False, separators=(",", ":")).encode())
    index = load(read(slot / "index.json", state))
    claim = index["records"][RECORD]["claims"][TASK]
    seal = load(read(slot / ("codex-worker-" + target_key + ".json"), state))
    if (index["schema_version"] != 1 or index["project"] != PROJECT or index["project_node"] != project_node
            or index["pm"] != pm_key or claim["status"] != "claimed" or claim["previous_sha256"] != CLAIM_SHA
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
except (OSError, ValueError, KeyError, TypeError):
    sys.exit("Codex managed role source is unavailable or does not match the original claim.")

entry = str(root / ENTRY)
sys.argv = [entry, "codex-worker", "--project", PROJECT, "--pm-id", PM, "--record", RECORD,
            "--request-id", REQUEST, "--task-id", TASK, "--claim-sha256", CLAIM_SHA, "--role", ROLE,
            "--agent-id", agent_id, "--pack", pack, "--pack-sha256", pack_sha,
            "--sources-sha256", source["manifest_sha256"]]
if writer:
    sys.argv.extend(("--writer-record", writer[0]))
exec(compile(entry_body, entry, "exec", dont_inherit=True), {"__name__": "__main__", "__file__": entry})
```

Require `status=verified` for this exact source, binding and current pack. If the original source
disappears or changes, report the blocked original to the PM. The host controls model, reasoning,
permissions, actual role discovery and reload. File preparation requires separate native observation.

Read the verified root's `PLUGIN.md`, `platforms/codex/WORKER_CONSTRAINTS.md` and your full canonical
`roles/<role>.md` from the same package. Follow the current complete pack and verified role. Use
only the same physical package for project inspection, required Skills, standards and helpers.
A later revision still requires the original native instance, current complete pack and the original
package. This bootstrap supplies source identity and intake checks. Product approvals, permissions,
write scope, QA and continuation follow the verified workflow.
