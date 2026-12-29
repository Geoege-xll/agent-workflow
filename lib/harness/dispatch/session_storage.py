"""Locate one physical native PM history across marketplace directories.

A native host's plugin data is scoped to an installation. The history lives
in the host account namespace, but old histories retain their original path
and inode: object keys and receipt ownership depend on both.
"""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from lib.runtime.contracts import Fault, require
from lib.runtime import record_io
from lib.runtime.platform_fs import directory_lock, directory_path_binding
from lib.runtime.private_files import node_identity, json_body, store_bytes_at, MAX_INDEX_BYTES
from lib.harness.dispatch import plan_objects


PREFIX = 'xy-workflow-'
STABLE = '.xy-workflow-history'
LOCATION_FORMAT = 'native-history-receipt-locators-v1'
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z')
_bound = ContextVar('native_history_location', default=None)
_invocation = ContextVar('native_history_generation', default=None)


@contextmanager
def invocation(generation):
    token = _invocation.set(generation)
    try:
        yield
    finally:
        _invocation.reset(token)


def _exists(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _directory(path, *, private=True):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and path.resolve(strict=True) == path
            and info.st_uid == os.getuid() and not info.st_mode & (0o077 if private else 0o022),
            'unsafe native history directory', code=Fault.PERMISSION)
    return info


def namespace(data, host):
    """Recognize the native data namespace, never search a different account.

    Other supported callers (unpackaged source and explicit independent data
    directories) retain their existing storage layout.
    """
    data = Path(data)
    parent = data.parent
    if (host not in ('codex', 'claude') or not data.name.startswith(PREFIX)
            or not data.name[len(PREFIX):] or parent.name != 'data' or parent.parent.name != 'plugins'):
        return None
    config = parent.parent.parent
    if config.name != ('.codex' if host == 'codex' else '.claude'):
        require(host == 'claude' and os.environ.get('CLAUDE_CONFIG_DIR') == str(config),
                'native history host account mismatch', code=Fault.PERMISSION)
    for path in (config, parent.parent, parent):
        _directory(path, private=False)
    if _exists(data):
        _directory(data, private=False)
    return parent


def _candidate_bases(data, parent):
    if parent is None:
        return [data]
    candidates = {data, parent / STABLE}
    candidates.update(path for path in parent.iterdir() if path.name.startswith(PREFIX))
    return sorted(candidates)


def roots(data, host):
    """Only this host's product data siblings and the stable history root.

    No candidate executable is imported. Unsafe candidate nodes fail closed.
    """
    parent = namespace(data, host)
    candidates = _candidate_bases(data, parent)
    if parent is None:
        return candidates
    for base in candidates:
        if _exists(base):
            _directory(base, private=base == parent / STABLE)
    return candidates


def _key(root, pm):
    return hashlib.sha256(json_body([str(root), pm])).hexdigest()


def _session_binding(entry, root, pm, data):
    identities = [[str(entry)]]
    for path in (root, data):
        info = path.stat()
        identities.append([str(path), info.st_dev, info.st_ino])
    return json.dumps([1, pm.partition(':')[0], pm, 'plugin', identities], separators=(',', ':')).encode()


def _registered(base, root, pm, state):
    """A legacy plan needs a matching native SessionStart original.

    Compute only exact possible locator names. A bound runtime origin also
    proves the old fixed entry name even after the host cache is removed.
    """
    folder = base / 'sessions'
    require(_exists(folder), 'legacy history lacks native SessionStart registration', code=Fault.MISSING)
    _directory(folder)
    cache = base.parent.parent / 'cache' / base.name[len(PREFIX):] / 'xy-workflow'
    entries = set()
    if _exists(cache):
        _directory(cache, private=False)
        entries.update(path for path in cache.iterdir() if path.is_dir() and not path.is_symlink())
    for origin in (state or {}).get('runtime_origins', {}):
        path = Path(origin)
        if path.parent == cache:
            entries.add(path)
    registrations = []
    for entry in entries:
        current = _session_binding(entry, root, pm, base)
        bindings = [current]
        if _exists(entry):
            info = _directory(entry, private=False)
            # 0.4.2 的原生记录还绑定固定入口 inode 和当时来源摘要。仅在原件节点和
            # 可核验摘要仍在时匹配其精确文件名，不扫描其他 PM 的会话记录。
            source = (state or {}).get('runtime_origins', {}).get(str(entry))
            if source is None and _exists(entry / 'sources.json'):
                source = record_io.file_digest(entry, 'sources.json')
            if source and re.fullmatch(r'[0-9a-f]{64}', source):
                prior = json.loads(current)
                prior[3] = source
                prior[4][0] = [str(entry), info.st_dev, info.st_ino]
                bindings.append(json.dumps(prior, separators=(',', ':')).encode())
        for expected in bindings:
            path = folder / (hashlib.sha256(expected).hexdigest() + '.json')
            actual = plan_objects.read_bytes(path, 65536)
            if actual is not None:
                require(actual == expected, 'legacy native SessionStart registration changed', code=Fault.CHANGED)
                registrations.append([str(entry), str(path)])
    require(registrations, 'legacy history lacks matching native SessionStart registration', code=Fault.MISSING)
    return sorted(registrations)


def _record(parent, key):
    stable = parent / STABLE
    if not _exists(stable):
        return None
    _directory(stable)
    index = stable / 'locations'
    if not _exists(index):
        return None
    _directory(index)
    raw = plan_objects.read_bytes(index / key, MAX_INDEX_BYTES)
    if raw is None:
        return None
    value = record_io.decode(raw)
    require(isinstance(value, dict) and set(value) in (
                {'identity', 'base', 'nodes', 'active', 'active_node', 'entry', 'entry_sha256', 'generation', 'checksum'},
                {'identity', 'base', 'nodes', 'active', 'active_node', 'entry', 'entry_sha256', 'generation', 'checksum', 'receipt_locators'})
            and isinstance(value.get('receipt_locators', []), list)
            and all(isinstance(row, list) and len(row) == 2 and all(isinstance(item, str) for item in row)
                    for row in value.get('receipt_locators', []))
            and value['checksum'] == record_io.json_digest({key: item for key, item in value.items() if key != 'checksum'})
            and re.fullmatch(r'[0-9a-f]{32}', value['generation'])
            and re.fullmatch(r'[0-9a-f]{64}', value['entry_sha256']),
            'invalid native history location record', code=Fault.CORRUPT)
    return value


def locate(data, root, pm):
    key = _key(root, pm)
    parent = namespace(data, pm.partition(':')[0])
    if parent is None:
        return data / 'workflows' / key
    bound = _bound.get()
    if bound is not None and bound[:3] == (parent, root, pm):
        return bound[3]
    require(UUID.fullmatch(pm.partition(':')[2]), 'invalid native PM history identity')
    stable = parent / STABLE
    candidates = []
    for base in roots(data, pm.partition(':')[0]):
        workflows = base / 'workflows'
        if _exists(workflows):
            _directory(workflows)
        folder = workflows / key
        if _exists(folder):
            _directory(folder)
            candidates.append(folder)
    require(len(candidates) < 2, 'conflicting native PM histories; preserve both originals', code=Fault.CHANGED)
    identity = [str(root), node_identity(root), pm]
    record = _record(parent, key)
    if record is not None:
        base = Path(record['base'])
        require(record['identity'] == identity and base in roots(data, pm.partition(':')[0]),
                'native history location identity changed', code=Fault.CHANGED)
        folder = base / 'workflows' / key
        require(candidates == [folder], 'original native PM history missing or conflicting', code=Fault.CHANGED)
        require(record['nodes'] == [node_identity(base), node_identity(folder)],
                'native history physical identity changed', code=Fault.CHANGED)
        if base != stable:
            # 旧单体计划没有对象提交标志，原文件遗失也绝不能变成空计划。
            require(_exists(folder / 'plan.json'), 'missing original legacy workflow plan', code=Fault.MISSING)
        active = Path(record['active'])
        require(active.parent == parent and active.name.startswith(PREFIX)
                and (not _exists(active) or node_identity(active) == record['active_node']),
                'native history active installation changed', code=Fault.CHANGED)
    else:
        folder = candidates[0] if candidates else stable / 'workflows' / key
        if folder.parent.parent == stable and _exists(folder):
            require(not any(folder.iterdir()), 'missing committed native history location record', code=Fault.MISSING)
    if folder.parent.parent != stable and record is None:
        # 首次接受旧市场的物理账本时核对完整旧计划及原生定位记录；后续使用持久节点绑定，
        # 每次读写仍按计划锁及对象所有权重新验证原件。
        with directory_lock(folder, shared=True, deadline=time.monotonic()+5):
            from lib.harness.dispatch import private_storage
            state = private_storage.read_plan(folder / 'plan.json')
            require(state is not None and state.get('identity') == identity,
                    'legacy native PM history missing or identity changed', code=Fault.CHANGED)
            _registered(folder.parent.parent, root, pm, state)
    return folder


def claim_plans(data, root, pm):
    """Yield authenticated (folder, plan or None) pairs for denial-only checks.

    No location selection, generation authorization, lock acquisition or write
    is performed. A verified durable locator can identify its private folder
    before a plan exists, but only a verified plan can identify agents or jobs.
    """
    from lib.harness.dispatch import private_storage

    parent = namespace(data, pm.partition(':')[0])
    identity = [str(root), node_identity(root), pm]
    key = _key(root, pm)
    failures = (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, IndexError)
    record = None
    if parent is not None:
        require(UUID.fullmatch(pm.partition(':')[2]), 'invalid native PM history identity')
        try:
            record = _record(parent, key)
        except failures:
            # 损坏的定位器不能为计划提供身份，但独立旧 SessionStart 原件仍可证明旧实例归属。
            pass
    for base in _candidate_bases(data, parent):
        folder = base / 'workflows' / key
        try:
            if not _exists(folder):
                continue
            require(not folder.is_relative_to(root) and not root.is_relative_to(folder.parent),
                    'session state must be outside project')
            stable = parent is not None and base == parent / STABLE
            _directory(base, private=stable)
            _directory(folder.parent)
            _directory(folder)
            nodes = [node_identity(base), node_identity(folder)]
            located = record is not None and record['base'] == str(base)
            # 持久定位器独立证明原目录归属；无可读计划时仍保护该目录，绝不推定代理或任务身份。
            if located:
                require(record['identity'] == identity and record['nodes'] == nodes,
                        'native history physical identity changed', code=Fault.CHANGED)
            try:
                state = private_storage.read_plan(folder / 'plan.json', current_only=True)
            except failures:
                if not located:
                    raise
                state = None
            if state is not None and state.get('identity') != identity:
                state = None
            if not located:
                if state is None:
                    continue
                if parent is not None:
                    # 无定位器的候选必须持有自身旧原生注册，空目录、伪造副本及链接不能证明归属。
                    require(not stable, 'stable native history lacks verified registration', code=Fault.MISSING)
                    _registered(base, root, pm, state)
            require(nodes == [node_identity(base), node_identity(folder)],
                    'native history changed during claim check', code=Fault.CHANGED)
            yield folder, state
        except failures:
            # 一个候选无法核验时继续独立核实其他原件；未知实例仍由宿主处理。
            continue


@contextmanager
def transaction(data, root, pm, *, write=False):
    parent = namespace(data, pm.partition(':')[0])
    lock = directory_lock(parent, shared=True, deadline=time.monotonic()+5) if parent else nullcontext()
    with lock as descriptor:
        verify = directory_path_binding(parent, descriptor) if parent else None
        folder = locate(data, root, pm)
        if parent is not None and write:
            record = _record(parent, _key(root, pm))
            from lib.harness.dispatch import private_storage
            offline = private_storage.offline_active(pm.partition(':')[0], data, root, pm, folder)
            require(offline or (record is not None and record['active'] == str(data)
                    and record['generation'] == _invocation.get()),
                    'native PM location is read-only; resume through current SessionStart', code=Fault.INCOMPATIBLE)
        token = _bound.set((parent, root, pm, folder))
        try:
            if verify:
                verify()
            yield folder
            if verify:
                verify()
        finally:
            _bound.reset(token)


def register(data, root, pm, entry=None, entry_sha256=None):
    """Trusted SessionStart prepares a locator, not a plan or an authorization.

    The durable locator remembers any legacy physical root. The old directory,
    plan object owner, handoff and command evidence remain untouched.
    """
    parent = namespace(data, pm.partition(':')[0])
    if parent is None:
        return None
    require(entry is not None and re.fullmatch(r'[0-9a-f]{64}', entry_sha256 or ''),
            'native SessionStart requires verified entry source')
    with directory_lock(parent, deadline=time.monotonic()+5) as account_fd:
        verify_account = directory_path_binding(parent, account_fd)
        folder = locate(data, root, pm)
        stable = parent / STABLE
        for path in (stable, stable / 'workflows', stable / 'locations'):
            path.mkdir(mode=0o700, exist_ok=True)
            _directory(path)
        base = folder.parent.parent
        if base == stable:
            folder.mkdir(mode=0o700, exist_ok=True)
        _directory(folder)
        # 新旧兼容入口共用命名空间锁；旧固定入口虽不识别定位记录，仍与原计划共用
        # 物理目录锁。接管前须等待已持有原件锁的交易完成，绝不复制进行中的原件。
        with directory_lock(folder, deadline=time.monotonic()+5) as plan_fd:
            verify_plan = directory_path_binding(folder, plan_fd)
            legacy = []
            if base != stable:
                from lib.harness.dispatch import private_storage
                state = private_storage.read_plan(folder / 'plan.json')
                require(state is not None and state.get('identity') == [str(root), node_identity(root), pm],
                        'missing or changed original legacy workflow plan', code=Fault.MISSING)
                if _record(parent, _key(root, pm)) is None:
                    legacy = _registered(base, root, pm, state)
            value = {'identity': [str(root), node_identity(root), pm], 'base': str(base),
                     'nodes': [node_identity(base), node_identity(folder)],
                     'active': str(data), 'active_node': node_identity(data),
                     'entry': str(entry), 'entry_sha256': entry_sha256}
            key = _key(root, pm)
            prior = _record(parent, key)
            require(prior is None or all(prior[name] == value[name] for name in ('identity', 'base', 'nodes')),
                    'native history location changed', code=Fault.CHANGED)
            if prior is not None and all(prior[name] == item for name, item in value.items()):
                verify_account()
                verify_plan()
                require(_record(parent, key) == prior, 'native history location changed', code=Fault.CHANGED)
                return prior['generation']
            # 保留已签发定位器的精确路径，用于同一原 PM 的文档回执核验。它们不能签发写权限。
            receipt_locators = list(prior.get('receipt_locators', [])) if prior else legacy
            if prior:
                previous = _generation_locator(prior, root, pm)
                if previous is not None and previous not in receipt_locators:
                    receipt_locators.append(previous)
            value['receipt_locators'] = receipt_locators
            value['generation'] = secrets.token_hex(16)
            value['checksum'] = record_io.json_digest(value)
            index = stable / 'locations'
            fd = os.open(index, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                verify_index = directory_path_binding(index, fd)

                def verify():
                    verify_account()
                    verify_plan()
                    verify_index()
                    require(node_identity(base) == value['nodes'][0]
                            and node_identity(folder) == value['nodes'][1]
                            and node_identity(data) == value['active_node'],
                            'native history location changed before publication', code=Fault.CHANGED)

                verify()
                require(_record(parent, key) == prior, 'native history location changed', code=Fault.CHANGED)
                body = json_body(value)
                require(len(body) <= MAX_INDEX_BYTES, 'native history location exceeds safe size limit', code=Fault.SIZE)
                store_bytes_at(fd, key, body, verify, replace=prior is not None,
                               rollback_publication=True)
            finally:
                os.close(fd)
            return value['generation']



def contains(data, host, session):
    """Cheap path membership check followed by full location/plan checks at caller."""
    return session.parent.name == 'workflows' and session.parent.parent in roots(data, host)


def origin_base(data, host, origin):
    """Map only known native cache or managed runtime paths to their data base."""
    parent = namespace(data, host)
    if parent is None or not origin.is_absolute():
        return None
    plugins = parent.parent
    if origin.parent.name == 'xy-workflow' and origin.parent.parent.parent == plugins / 'cache':
        base = parent / (PREFIX + origin.parent.parent.name)
    elif (origin.name == host and re.fullmatch(r'[0-9a-f]{64}', origin.parent.name)
          and origin.parent.parent.name == 'runtime' and origin.parent.parent.parent.parent == parent):
        base = origin.parent.parent.parent
    else:
        return None
    if base not in roots(data, host) or base == parent / STABLE:
        return None
    return base


def active_generation(data, root, pm, entry, entry_sha256):
    parent = namespace(data, pm.partition(':')[0])
    if parent is None:
        return None
    record = _record(parent, _key(root, pm))
    if (record and record['identity'] == [str(root), node_identity(root), pm]
            and record['active'] == str(data) and record['active_node'] == node_identity(data)
            and (record['entry'], record['entry_sha256']) == (str(entry), entry_sha256)):
        return record['generation']
    return None


def registered_identity(data, host, folder):
    parent = namespace(data, host)
    if parent is None:
        return None
    record = _record(parent, folder.name)
    if record is None:
        return None
    project, _, pm = record['identity']
    if locate(data, Path(project), pm) != folder:
        require(False, 'history registration points at another physical plan', code=Fault.CHANGED)
    return Path(project), pm


def _generation_locator(record, root, pm):
    data = Path(record['active'])
    if not _exists(data):
        return None
    require(node_identity(data) == record['active_node'], 'native history active installation changed', code=Fault.CHANGED)
    value = json.loads(_session_binding(Path(record['entry']), root, pm, data))
    value[0] = 2
    value.append(record['generation'])
    body = json.dumps(value, separators=(',', ':')).encode()
    return [record['entry'], str(data / 'sessions' / (hashlib.sha256(body).hexdigest() + '.json'))]


def document_locators(data, root, pm):
    """核验当前及历代原生定位器，只供同一原 PM 的文档回执匹配。

    调用方持账户共享锁和原计划锁。旧定位器绝不参与写代次判断。
    """
    host = pm.partition(':')[0]
    parent = namespace(data, host)
    if parent is None:
        return None
    record = _record(parent, _key(root, pm))
    require(record is not None and record['identity'] == [str(root), node_identity(root), pm],
            'missing native document receipt location', code=Fault.MISSING)
    candidates = [*record.get('receipt_locators', []), _generation_locator(record, root, pm)]
    verified = []
    for candidate in candidates:
        if candidate is None:
            continue
        entry, path = map(Path, candidate)
        base = path.parent.parent
        require(base.parent == parent and base.name.startswith(PREFIX)
                and path.parent.name == 'sessions' and path.suffix == '.json'
                and re.fullmatch(r'[0-9a-f]{64}', path.stem),
                'wrong native document receipt location', code=Fault.PERMISSION)
        if not _exists(base):
            # 缺失的旧定位器不能证明回执，但也不能否定其他仍可核验的回执。
            continue
        require(origin_base(data, host, entry) == base, 'wrong native document receipt entry', code=Fault.PERMISSION)
        if not _exists(path):
            continue
        _directory(path.parent)
        raw = plan_objects.read_bytes(path, 65536)
        require(raw is not None and path.stem == hashlib.sha256(raw).hexdigest(),
                'native document receipt locator changed', code=Fault.CHANGED)
        value = json.loads(raw)
        expected = json.loads(_session_binding(entry, root, pm, base))
        require(isinstance(value, list) and len(value) in (5, 6)
                and value[0] == (1 if len(value) == 5 else 2)
                and value[1:3] == expected[1:3]
                and isinstance(value[4], list) and len(value[4]) == 3
                and value[4][1:] == expected[4][1:]
                and isinstance(value[4][0], list) and value[4][0] and value[4][0][0] == str(entry)
                and (len(value) == 5 or (value[3] == 'plugin' and isinstance(value[5], str)
                     and re.fullmatch(r'[0-9a-f]{32}', value[5]))), 'native document receipt identity changed', code=Fault.CHANGED)
        verified.append((entry, path))
    return verified
