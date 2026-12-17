"""Bounded observation of original Codex parent rollouts."""

from array import array
import hashlib
import json
import os
import stat
import time

from lib.delivery import writer_native_receipts as native
from lib.delivery.codex_rollout import read_record
from lib.harness.dispatch import pool_storage
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.platform_fs import directory_lock
from lib.runtime.safe_text import open_file


# 限制单次新解析量。单条记录由宿主上限单独约束，跨预算行消费至完整换行后停。
SCAN_BYTES = 128 * 1024 * 1024
SCAN_ROWS = 200_000
MAX_SAVED_POSITIONS = 100_000


class ParentAdvanced(native.NativeResultPending):
    """An append raced this observation. Only a fresh check can use the new tail."""


def _identity(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise TaskGraphError("Codex parent evidence requires an owned, single-link original rollout")
    return [info.st_dev, info.st_ino]


def _stamp(info):
    return _identity(info), info.st_size, info.st_ctime_ns, info.st_mtime_ns


def _relevant(row):
    item = row.get("payload")
    if not isinstance(item, dict):
        return False
    if row.get("type") == "response_item":
        return ("call_id" in item or item.get("type") in ("function_call", "function_call_output"))
    activity = item.get("item")
    return row.get("type") == "event_msg" and isinstance(activity, dict) and activity.get("type") in (
        "SubAgentActivity", "CollabAgentToolCall")


def _read(path):
    body = pool_storage.read_private_bytes(path)
    if body is None:
        return None
    value = records.decode(body)
    if not isinstance(value, dict):
        raise TaskGraphError("invalid Codex parent observation")
    return value


def _fingerprint(data):
    return records.digest(json.dumps(data, sort_keys=True, separators=(",", ":")).encode())


def _binding_anchor(index, marker):
    return index.parent / "codex-parent" / ("binding-" + _fingerprint(marker) + ".json")


def bound_parent(index, marker):
    """只从首绑锚取回原段定位。随后仍须以 ParentRollouts 核实范围、原前缀和创建证明。"""
    anchor = _read(_binding_anchor(index, marker))
    if anchor is None:
        return None
    binding = anchor.get("binding")
    if (not isinstance(binding, dict) or binding.get("marker") != marker
            or not isinstance(binding.get("parent"), str)):
        raise TaskGraphError("invalid original Codex parent binding")
    return binding["parent"]


class ParentRollouts:
    """Observe a fixed set of original PM files outside the pool lock.

    The optional pool index enables private per-segment continuation and the
    separate per-claim binding proof. Standalone inspections stay read-only.
    """

    def __init__(self, root, owner, selected, paths, *, index=None, marker=None, bound=False, read_only=False):
        self.paths = paths
        self._root = root
        self._scope = {"version": 1, "owner": owner, "root": str(root),
                       "node": pool_storage.node_identity(root)}
        self._stamps = {}
        self._positions = {}
        self._prefixes = {}
        self._remaining = SCAN_BYTES
        self._rows = SCAN_ROWS
        self._anchor = None
        self._expected = {}
        self._read_only = read_only
        if index is None:
            for path in paths:
                self._scan(path, root, owner, None)
            return

        # 缓存按物理项目和 PM 隔离。绑定锚单独随原领取保留，游标失效可从头解析，
        # 但已发布绑定绝不能通过删除游标或降级到一次全扫来绕开原件锚。
        slot = index.parent / "codex-parent"
        self._anchor = _binding_anchor(index, marker)
        self._binding = {**self._scope, "marker": marker, "parent": str(selected)}
        with pool_storage.state_directory(slot, create=not bound):
            anchor = _read(self._anchor)
            if bound and anchor is None:
                raise TaskGraphError("Codex binding lacks its original parent evidence")
            if anchor is not None:
                prefixes = anchor.get("prefixes")
                if (anchor.get("binding") != self._binding or not isinstance(prefixes, dict)
                        or str(selected) not in prefixes or not prefixes.keys() <= {str(p) for p in paths}):
                    raise TaskGraphError("Codex binding lost an original PM segment or changed scope")
                self._expected = prefixes
            # 与准入和任务池锁分离。并发追加或预算耗尽仅更新私有进度，不触碰领取和原件。
            with directory_lock(slot, "codex-parent-scan", deadline=time.monotonic() + 2):
                for path in paths:
                    self._scan(path, root, owner, slot / ("cursor-" + _fingerprint(str(path)) + ".json"))

    def refresh(self, paths):
        """Revalidate a racing append against the prior physical files and protected ranges."""
        if paths != self.paths:
            raise native.NativeResultPending("original PM segments changed during observation")
        for path in paths:
            if _stamp(path.lstat()) != self._stamps[path]:
                self._scan(path, self._root, self._scope["owner"], None)

    @staticmethod
    def _verified_positions(stream, protected, positions, digest):
        # 只有首次绑定的独立证明（或同一次进程观察）才可认证定位表。可变游标
        # 不能自行声明其匹配完整。锚不一致时丢弃加速路径，重新从原件找全候选行。
        if not protected or not positions:
            return 0, array("Q")
        count = protected.get("count")
        if (type(count) is not int or not 0 < count <= len(positions)
                or _fingerprint(positions[:count]) != protected.get("locations_sha256")):
            return 0, array("Q")
        remaining = protected["end"]
        while remaining:
            block = stream.read(min(remaining, 1024 * 1024))
            if not block:
                raise TaskGraphError("Codex parent evidence was truncated")
            digest.update(block)
            remaining -= len(block)
        if digest.hexdigest() != protected.get("sha256"):
            raise TaskGraphError("native_creation_conflicts_with_binding")
        return protected["end"], array("Q", positions[:count])

    def _scan(self, path, root, owner, cursor):
        with open_file(path) as stream:
            if stream is None:
                raise native.NativeResultPending("await the original native parent log")
            stamp = _stamp(os.fstat(stream.fileno()))
            node, size = pool_storage.node_identity(stream.fileno()), stamp[1]
            key = {**self._scope, "path": str(path), "file": node}
            previous = _read(cursor) if cursor else None
            offset = previous.get("end") if previous and previous.get("scope") == key else 0
            if type(offset) is not int or not 0 <= offset <= size:
                offset = 0
            protected = self._expected.get(str(path))
            saved = previous.get("locations") if previous else None
            if not isinstance(saved, list):
                saved = None
            if path in self._stamps:
                # 同一命令内发生追加，定位表可沿用刚从原件计算的结果，不信任跨进程缓存。
                protected = self._prefixes[str(path)]
                saved = list(self._positions[path])
                offset = 0
            if (str(path) in self._expected or protected is not None) and (
                    not isinstance(protected, dict) or protected.get("file") != node
                    or type(protected.get("end")) is not int or not 0 < protected["end"] <= size):
                raise TaskGraphError("native_creation_conflicts_with_binding")

            # 只保留记录偏移，不缓存对话、参数或工具输出。每次均重读并核对原字节。
            digest = hashlib.sha256()
            end, positions = self._verified_positions(stream, protected, saved, digest)
            if end:
                protected = None
                if offset <= end:
                    offset = 0
            while end < size:
                if end >= offset and (self._remaining <= 0 or self._rows <= 0):
                    if cursor is not None and not self._read_only:
                        self._save(cursor, path, stamp, key, end, digest, positions)
                        raise native.NativeResultPending("Codex parent scan checkpoint saved; retry the original call")
                    if path in self._stamps:
                        raise native.NativeResultPending("Codex parent advanced beyond the current scan budget")
                    self._remaining, self._rows = SCAN_BYTES, SCAN_ROWS
                # 宿主可能仍在追加，只有完整行才能推进游标及首绑摘要。
                pending = digest.copy()
                record = read_record(stream, size - end, source="parent", prefix=pending)
                if record is None:
                    break
                if end >= offset:
                    self._remaining -= record.size
                    self._rows -= 1
                if end == 0 or _relevant(record.row):
                    positions.append(end)
                digest = pending
                end += record.size
                del record
                if protected is not None and end >= protected["end"]:
                    if end != protected["end"] or digest.hexdigest() != protected.get("sha256"):
                        raise TaskGraphError("native_creation_conflicts_with_binding")
                    protected = None
                if offset and end >= offset:
                    if end != offset or previous.get("sha256") != digest.hexdigest():
                        # 未绑定时，变化的候选不能继承已解析进度。只从相同文件的开头重建。
                        stream.seek(0)
                        positions = array("Q")
                        digest = hashlib.sha256()
                        end = 0
                    offset = 0
            if protected is not None:
                raise TaskGraphError("native_creation_conflicts_with_binding")
            if not positions or offset:
                raise native.NativeResultPending("await complete Codex parent rollout records")
            stream.seek(0)
            first = read_record(stream, end, source="parent")
            if first is None or native.codex_session_metadata(first.row, owner, root) is None:
                raise TaskGraphError("Codex parent log does not match the original PM and project")
            self._stamps[path] = stamp
            self._positions[path] = positions
            self._prefixes[str(path)] = {"file": node, "end": end, "sha256": digest.hexdigest(),
                                        "count": len(positions), "locations_sha256": _fingerprint(list(positions))}
            if cursor and not self._read_only and (previous is None or previous.get("end") != end
                           or previous.get("scope") != key or previous.get("sha256") != digest.hexdigest()):
                self._save(cursor, path, stamp, key, end, digest, positions)

    @staticmethod
    def _save(cursor, path, stamp, key, end, digest, positions):
        current = _stamp(path.lstat())
        if current[0] != stamp[0] or current[1] < stamp[1]:
            raise native.NativeResultPending("Codex parent log changed during observation")
        # 定位量过大时仅保存继续位置。上限只影响加速，绝不丢弃实际匹配或永久拒绝日志。
        pool_storage.save_json(cursor, {"scope": key, "end": end, "sha256": digest.hexdigest(),
                                        "locations": list(positions) if len(positions) <= MAX_SAVED_POSITIONS else []})

    def events(self, path, project, *, limit=2):
        """Project matching rows directly from the original file, including its first metadata row."""
        matches = []
        with open_file(path) as stream:
            if stream is None or _stamp(os.fstat(stream.fileno())) != self._stamps[path]:
                raise ParentAdvanced("Codex parent log changed during observation")
            for number, start in enumerate(self._positions[path]):
                stream.seek(start)
                record = read_record(stream, self._prefixes[str(path)]["end"] - start, source="parent")
                if record is None:
                    raise native.NativeResultPending("Codex parent record changed during observation")
                event = project(number, record.row)
                if event is not None:
                    matches.append((event, record.sha256))
                    if len(matches) > limit:
                        raise TaskGraphError("native creation evidence is ambiguous for this claim and call")
        if _stamp(path.lstat()) != self._stamps[path]:
            raise ParentAdvanced("Codex parent log changed during observation")
        return matches

    def check_current(self, paths):
        """Reject segment rotation, replacement, appends and in-place edits since observation."""
        if paths != self.paths or any(_stamp(path.lstat()) != self._stamps[path] for path in paths):
            raise ParentAdvanced("original PM segments changed during observation")

    def check_complete(self, paths):
        """核销时还须排除写了一半的后续派发。首绑仍允许采用完整的已配对前缀。"""
        self.check_current(paths)
        if any(self._prefixes[str(path)]["end"] != self._stamps[path][1] for path in paths):
            raise ParentAdvanced("await complete original PM log rows before terminal review")

    def binding(self, evidence, *, publish=False):
        """Compare the claim's original creation and child proof, or pin it at first publication."""
        if self._anchor is None:
            return
        with pool_storage.state_directory(self._anchor.parent, create=False):
            anchor = _read(self._anchor)
            fingerprint = _fingerprint(evidence)
            if anchor is not None:
                if (anchor.get("binding") != self._binding or anchor.get("evidence") != fingerprint
                        or anchor.get("prefixes") != (self._expected or self._prefixes)):
                    raise TaskGraphError("native_creation_conflicts_with_binding")
            elif publish and not self._expected:
                pool_storage.save_json(self._anchor, {"binding": self._binding, "evidence": fingerprint,
                                                       "prefixes": self._prefixes})
            else:
                raise TaskGraphError("Codex binding lacks its original parent evidence")
