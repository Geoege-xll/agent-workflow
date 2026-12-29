"""Capture original receipts from the host events supplied by the caller."""
import json
import hashlib
import os
from pathlib import Path
import re
import secrets
from contextlib import contextmanager, ExitStack

from lib.harness.dispatch import private_storage
from lib.harness.task_graph import records
from lib.harness.task_graph.model import require as _require
from lib.hosts.native_tools import select_receipts
from lib.runtime.contracts import Fault


def _base(root, pm):
    from lib.harness.dispatch.session_flow import location
    return location(root, pm) / "native-command-evidence" / records.digest(str(root).encode())


@contextmanager
def _directory(root, path, *, create):
    """Pin every directory with no-follow descriptors under the original PM plan."""
    from lib.harness.dispatch.session_flow import location, user_storage_root
    from lib.harness.dispatch import session_storage
    session = path.parent.parent.parent
    from lib.hosts.factory import packaged_host
    _require(session_storage.contains(user_storage_root(), packaged_host(), session)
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
                plan = private_storage.read_plan(session / 'plan.json', current_only=True)
                _require(plan is not None, 'automatic evidence requires original session plan')
                identity = plan['identity']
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


def prepare(root, pm, binding, events, commands, *, terminal=None, settlement=None):
    _require(isinstance(commands, list), "automatic evidence requires a command list")
    verified = select_receipts(events, commands, cwd=binding["workspace"], terminal=terminal, settlement=settlement)
    selected = [(item.command, *item.events) for item in verified]
    # Only selected command originals enter the private evidence directory.
    identity = [pm, binding['marker'], binding['agent'], binding.get('thread'), binding['workspace'], selected]
    # This is an identity, not a persisted JSON record. Hash the unchanged
    # historical serialization without applying the private index write limit.
    identity_hash = hashlib.sha256()
    for part in json.JSONEncoder(sort_keys=True, ensure_ascii=False).iterencode(identity):
        identity_hash.update(part.encode("utf-8"))
    directory = _base(root, pm) / identity_hash.hexdigest()
    runs, bodies, ids = [], [], set()
    for index, receipt in enumerate(verified):
        command, chain = receipt.command, receipt.events
        body = b''.join(json.dumps(event, ensure_ascii=False, separators=(',', ':')).encode() + b'\n'
                        for event in chain)
        _require(len(body) <= private_storage.MAX_INDEX_BYTES, "automatic evidence exceeds safe read size", code=Fault.SIZE)
        sha = records.digest(body)
        run = dict(command=command, exit_code=0, agent_id=binding['agent'],
                   path=str(directory / f'{index}-{sha}.jsonl'), sha256=sha)
        ids.add(receipt.call_id)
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
    # already verified each command. Match bytes without replaying host events.
    for run, body in zip(runs, bodies):
        _require(read(root, run['path']) == body, 'published automatic evidence changed')
