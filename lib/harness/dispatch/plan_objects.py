"""会话计划的不可变内容原件。提交指针由 private_storage 在原锁内发布。"""
from copy import deepcopy
import json
import os
from pathlib import Path
import re

from lib.runtime import record_io as records
from lib.runtime.contracts import Fault, TaskGraphError, require
from lib.runtime.private_files import MAX_INDEX_BYTES, node_identity, store_bytes
from lib.runtime.safe_text import open_file

FORMAT = "xy-workflow-plan-objects-v1"
SHA = re.compile(r"[0-9a-f]{64}")
# 单段最多 32 项，每个内联字符串最多 4096 字符。即使 JSON 转义也低于单原件上限。
FANOUT = 32
TEXT_CHARS = 4096


def body(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def read_bytes(path, limit, *, parent_fd=None):
    with open_file(path, parent_fd=parent_fd) as stream:
        if stream is None:
            return None
        info = os.fstat(stream.fileno())
        require(info.st_uid == os.getuid() and not info.st_mode & 0o077,
                f"private storage file must be private: {path}")
        require(info.st_nlink == 1 and info.st_size <= limit,
                f"workflow plan exceeds its safe size limit of {limit} bytes", code=Fault.SIZE)
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        require(len(raw) <= limit and len(raw) == info.st_size and
                (info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
                "private plan original changed during reading")
        return raw


class PlanObjects:
    """只在单次计划事务内缓存经物理路径与摘要核验的原件。

    每个节点独立有界。引用按计划目录物理身份加盐，不可移植到其他计划。
    不删除历史或孤立的未发布节点；旧提交的全部依赖始终可读。
    """
    def __init__(self, path: Path):
        self.folder = path.parent / "plan-objects"
        self.owner = records.json_digest([str(path), node_identity(path.parent)])
        self.verified = {}
        self.decoded = {}
        self.text_refs = {}
        self.base_raw = None
        self.base_history = []
        self.base_history_ref = None

    def _directory(self, *, write=False):
        if write:
            self.folder.mkdir(mode=0o700, exist_ok=True)
        require(self.folder.is_dir() and self.folder.resolve(strict=True) == self.folder
                and self.folder.stat().st_uid == os.getuid() and not self.folder.stat().st_mode & 0o077,
                "unsafe plan object directory")

    def _digest(self, raw):
        return records.digest(self.owner.encode("ascii") + raw)

    def _path(self, key):
        require(isinstance(key, str) and SHA.fullmatch(key), "invalid plan object reference")
        return self.folder / key

    def _get(self, key):
        path = self._path(key)
        if key in self.verified:
            # 每次完整物化及发布前统一复核所有已读节点。重复历史引用无需再次打开或逐次 stat。
            return self.verified[key][1]
        self._directory()
        before = self._stamp(path)
        raw = read_bytes(path, MAX_INDEX_BYTES)
        require(raw is not None and self._digest(raw) == key and self._stamp(path) == before,
                "missing or corrupt plan object", code=Fault.CORRUPT)
        self.verified[key] = before, raw
        return raw

    @staticmethod
    def _stamp(path):
        try:
            info = path.lstat()
        except FileNotFoundError as exc:
            raise TaskGraphError("missing plan object", code=Fault.MISSING) from exc
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink,
                info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def _put(self, value):
        raw = body(value)
        require(len(raw) <= MAX_INDEX_BYTES, "private plan object exceeds safe read limit", code=Fault.SIZE)
        key = self._digest(raw)
        if key in self.verified:
            require(self.verified[key][1] == raw, "existing immutable plan object differs")
            return key
        path = self._path(key)
        if not os.path.lexists(path):
            self._directory(write=True)
            store_bytes(path, raw)
        require(self._get(key) == raw, "existing immutable plan object differs")
        return key

    def _tree(self, kind, entries):
        # 固定分组让追加一项仅替换尾段及其祖先；大列表无需无限增长的单索引。
        leaves = [self._put([kind, entries[i:i + FANOUT]]) for i in range(0, len(entries), FANOUT)]
        if not leaves:
            return self._put([kind, []])
        while len(leaves) > 1:
            leaves = [self._put([kind + "-parts", leaves[i:i + FANOUT]])
                      for i in range(0, len(leaves), FANOUT)]
        return leaves[0]

    def _value(self, value):
        if isinstance(value, dict):
            require(all(isinstance(key, str) for key in value), "invalid plan object field")
            key = self._tree("dict", [[self._value(k), self._value(v)] for k, v in sorted(value.items())])
        elif isinstance(value, (list, tuple)):
            key = self._tree("list", [self._value(item) for item in value])
        elif isinstance(value, str) and len(value) > TEXT_CHARS:
            key = self.text_refs.get(value)
            if key is None:
                key = self._tree("text", [value[i:i + TEXT_CHARS] for i in range(0, len(value), TEXT_CHARS)])
                self.text_refs[value] = key
        else:
            return ["value", value]
        return ["ref", key]

    def encode(self, value):
        require(isinstance(value, (dict, list)), "plan object root must be a container")
        return self._value(value)[1]

    def _history_entries(self, key):
        kind, entries = records.decode(self._get(key))
        if kind == "list":
            return entries
        require(kind == "list-parts", "invalid immutable history index")
        return [entry for part in entries for entry in self._history_entries(part)]

    def encode_history(self, history):
        """已有历史前缀在事务入口完整核验。追加时只编码新增快照，复用旧索引段。"""
        prior = self.base_history_ref
        if prior is not None and len(history) == len(self.base_history):
            return prior
        entries = self._history_entries(prior) if prior is not None else []
        start = len(self.base_history) if prior is not None else 0
        for index in range(start, len(history)):
            snapshot = history[index]
            if index and snapshot == history[index - 1]:
                entries.append(entries[-1])
            else:
                entries.append(self._value(snapshot))
        return self._tree("list", entries)

    def _unpack(self, entry):
        require(isinstance(entry, list) and len(entry) == 2 and entry[0] in ("value", "ref"),
                "invalid plan value")
        kind, value = entry
        if kind == "ref":
            result = self._load(value)
            if isinstance(result, str) and len(result) > TEXT_CHARS:
                self.text_refs[result] = value
            return result
        require(value is None or type(value) in (bool, int, float, str), "invalid inline plan value")
        return value

    def _load(self, key):
        # 缓存的是只读物化值。对调用者深拷贝，避免历史快照与当前任务共享可变对象。
        raw = self._get(key)
        if key in self.decoded:
            return deepcopy(self.decoded[key])
        node = records.decode(raw)
        require(isinstance(node, list) and len(node) == 2 and isinstance(node[1], list)
                and len(node[1]) <= FANOUT, "invalid plan object")
        kind, entries = node
        if kind == "dict":
            result = {}
            for pair in entries:
                require(isinstance(pair, list) and len(pair) == 2, "invalid plan field")
                field, value = map(self._unpack, pair)
                require(isinstance(field, str) and field not in result, "duplicate plan field")
                result[field] = value
        elif kind == "list":
            result = [self._unpack(item) for item in entries]
        elif kind == "text":
            require(all(isinstance(item, str) for item in entries), "invalid plan text")
            result = "".join(entries)
        elif kind in ("dict-parts", "list-parts", "text-parts"):
            parts = [self._load(item) for item in entries]
            if kind == "dict-parts":
                result = {}
                for part in parts:
                    require(isinstance(part, dict) and not result.keys() & part.keys(), "duplicate plan field")
                    result.update(part)
            elif kind == "list-parts":
                require(all(isinstance(part, list) for part in parts), "invalid plan list segment")
                result = [item for part in parts for item in part]
            else:
                require(all(isinstance(part, str) for part in parts), "invalid plan text segment")
                result = "".join(parts)
        else:
            raise TaskGraphError("unknown plan object type")
        self.decoded[key] = result
        return deepcopy(result)

    def verify_unchanged(self):
        self._directory()
        require(all(self._stamp(self._path(key)) == stamp for key, (stamp, _) in self.verified.items()),
                "verified plan object changed during transaction")

    def verify_reference(self, key):
        self._get(key)
        self.verify_unchanged()

    def load(self, key):
        self._directory()
        result = self._load(key)
        self.verify_unchanged()
        return result
