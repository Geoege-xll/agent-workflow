"""Capture approved commands from the already verified final native turn."""
import json
import os
from pathlib import Path
import re
import secrets
from contextlib import contextmanager, ExitStack

from lib.harness.dispatch import private_storage
from lib.harness.task_graph import records
from lib.harness.task_graph.model import require as _require
from lib.harness.dispatch.native_tools import approved_pairs, validate_transcript_pair


def _base(root, pm):
    from lib.harness.dispatch.session_flow import location
    return location(root, pm) / "native-command-evidence" / records.digest(str(root).encode())


@contextmanager
def _directory(root, path, *, create):
    """Pin every directory with no-follow descriptors under the original PM plan."""
    from lib.harness.dispatch.session_flow import location, user_storage_root
    session = path.parent.parent.parent
    _require(session.parent == user_storage_root() / 'workflows'
             and re.fullmatch(r'[0-9a-f]{64}', session.name)
             and path.parent.name == records.digest(str(root).encode())
             and path.parent.parent.name == 'native-command-evidence'
             and re.fullmatch(r'[0-9a-f]{64}', path.name), 'invalid automatic evidence directory')
    with ExitStack() as stack:
        parent = stack.enter_context(records._scratch_directory(path.anchor))
        current = Path(path.anchor)
        for part in path.parts[1:]:
            current /= part
            try:
                parent = stack.enter_context(records._scratch_directory(part, parent=parent))
            except FileNotFoundError:
                _require(create and current.is_relative_to(session) and current != session,
                         'missing original automatic evidence session')
                parent = stack.enter_context(records._scratch_directory(part, parent=parent, create=True))
            if current.is_relative_to(session):
                private_storage.require_private_directory(parent)
            if current == session:
                raw = private_storage.read_private_bytes(session / 'plan.json')
                _require(raw is not None, 'automatic evidence requires original session plan')
                identity = records.decode(raw)['identity']
                _require(identity[:2] == [str(root), private_storage.node_identity(root)]
                         and location(root, identity[2]) == session,
                         'automatic evidence belongs to another project or PM')
        yield parent


def read(root, path):
    """Read only project-bound private capture paths; never arbitrary absolute files."""
    path = Path(path)
    _require(path.is_absolute() and '..' not in path.parts
             and re.fullmatch(r'[0-9]+-[0-9a-f]{64}\.jsonl', path.name), 'invalid automatic evidence path')
    with _directory(root, path.parent, create=False):
        body = private_storage.read_private_bytes(path)
        _require(body is not None and path.stem.split('-', 1)[1] == records.digest(body),
                 'missing or changed automatic evidence')
        return body


def prepare(root, pm, binding, events, commands):
    _require(isinstance(commands, list) and commands and all(isinstance(c, str) and c for c in commands)
             and len(set(commands)) == len(commands), 'automatic evidence requires approved distinct commands')
    selected = approved_pairs(events, commands)
    # The full turn was checked for collisions and order. Only the approved
    # pairs belong to the receipt. Progress and unrelated output can be huge.
    identity = [pm, binding['marker'], binding['agent'], binding.get('thread'), binding['workspace'], selected]
    directory = _base(root, pm) / records.digest(private_storage.json_body(identity))
    runs, bodies, ids = [], [], set()
    for index, (command, call, result) in enumerate(selected):
        body = b''.join(json.dumps(event, ensure_ascii=False, separators=(',', ':')).encode() + b'\n'
                        for event in (call, result))
        _require(len(body) <= 4 * 1024 * 1024, "automatic evidence exceeds safe read size")
        sha = records.digest(body)
        run = dict(command=command, exit_code=0, agent_id=binding['agent'],
                   path=str(directory / f'{index}-{sha}.jsonl'), sha256=sha)
        # Reuse the exact ordinary transcript validation before creating any file.
        cid, _, _ = validate_transcript_pair(run, call, result, binding['workspace'])
        ids.add(cid)
        runs.append(run)
        bodies.append(body)
    return runs, bodies, frozenset(ids)


def publish(root, runs, bodies):
    """Exclusive private publication, with byte-exact retry after downstream failure."""
    _require(runs and len(runs) == len(bodies), 'incomplete automatic evidence')
    directory = Path(runs[0]['path']).parent
    with _directory(root, directory, create=True) as parent:
        # Preflight the complete batch before publishing even its first member.
        pending = []
        for index, (run, body) in enumerate(zip(runs, bodies)):
            path = Path(run['path'])
            sha = records.digest(body)
            _require(path == directory / f"{index}-{sha}.jsonl" and run['sha256'] == sha,
                     'changed automatic evidence batch')
            existing = private_storage.read_private_bytes(path)
            _require(existing is None or existing == body, 'automatic evidence conflicts with existing file')
            if existing is None:
                pending.append((path, body))
        for path, body in pending:
            temporary = '.capture-' + secrets.token_hex(16)
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=parent)
            try:
                with os.fdopen(descriptor, 'wb') as stream:
                    stream.write(body)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                except FileExistsError:
                    _require(read(root, path) == body, 'automatic evidence publication conflict')
            finally:
                os.unlink(temporary, dir_fd=parent)
        os.fsync(parent)
    # Reopen every published file through the project-bound reader. prepare()
    # already proved origin and order. Match bytes without replaying host events.
    for run, body in zip(runs, bodies):
        _require(read(root, run['path']) == body, 'published automatic evidence changed')
