"""在私有测试池核对权限建议、目录准备和真实登记路径。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr
import errno
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.delivery.worktree_cli import git
from lib.harness.dispatch import harness_cli, pool_cli, pool_storage, state_contract, task_pool
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.platform_fs import DirectoryLockBusy
from tests.harness.dispatch import test_task_pool, test_writer_qa_handoff


class PermissionPlanTest(unittest.TestCase):
    def setUp(self):
        self.f = test_task_pool.TaskPoolTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def test_read_only_and_disjoint_even_with_the_same_project_name(self):
        f = self.f
        other = f.work / "other" / f.root.name
        other.mkdir(parents=True)
        with (patch.object(os, "mkdir", side_effect=AssertionError("probe mkdir")),
              patch.object(tempfile, "gettempdir", side_effect=AssertionError("temporary probe"))):
            for root in (f.root, other):
                plan = pool_storage.permission_plan(root)
                self.assertFalse(plan["ready"])
                sha = records.digest(str(root).encode())
                self.assertEqual([str(f.state / "projects" / sha), str(f.state / "originals" / sha[:12])],
                                 plan["writable_roots"])
                self.assertEqual(str(root), plan["project"])
        self.assertEqual([], list(f.state.iterdir()))
        # 默认用户目录还不存在时，预检同样不能隐式初始化运行时。
        os.environ.pop(pool_storage.STATE_HOME_ENV)
        home = f.work / "home" / ".xy-workflow"
        with patch.object(pool_storage, "user_storage_root", return_value=home):
            self.assertFalse(pool_storage.permission_plan(f.root)["ready"])
            self.assertFalse(home.exists())

    def test_reject_unsafe_ancestor_and_project_before_creating_any_directory(self):
        f = self.f
        alias = f.work / "alias"
        alias.symlink_to(f.root)
        for root in (alias, f.root / "..", Path("relative"), f.state):
            with self.subTest(root=root), self.assertRaises(ValueError):
                pool_storage.prepare_permissions(root)
        originals = f.state / "originals"
        originals.symlink_to(f.root)
        with self.assertRaises((OSError, ValueError)):
            pool_storage.prepare_permissions(f.root)
        originals.unlink()
        originals.mkdir(mode=0o755)
        originals.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "private"):
            pool_storage.prepare_permissions(f.root)
        self.assertFalse((f.state / "projects").exists())
        with (self.assertRaises(ValueError),
              pool_storage.state_directory(f.state / ".." / "unexpected", create=True)):
            self.fail("escaped the configured pool")
        self.assertFalse((f.work / "unexpected").exists())

    def test_concurrent_preparation_preserves_old_index_and_original(self):
        f = self.f
        original = f.record("persist")
        slot = Path(f.graph_call("scratch", "--request-id", "persist")["scratch_dir"])
        original = original.rename(slot / original.name)
        stored = Path(f.reg(original)["storage_path"])
        index = pool_storage.project_pool(f.root) / records.digest(f.pm.encode()) / "index.json"
        before = [(file.stat().st_ino, file.read_bytes()) for file in (stored, index)]
        git(f.root, "init")
        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = executor.map(pool_storage.prepare_permissions, (f.root, f.root))
        self.assertEqual(first, second)
        self.assertTrue(first["ready"])
        self.assertEqual([(file.stat().st_ino, file.read_bytes()) for file in (stored, index)], before)
        self.assertEqual([], f.call(["status", *f.capacity])["errors"])
        with pool_storage.admission_lock(f.root), self.assertRaises(DirectoryLockBusy):
            with pool_storage.admission_lock(f.root):
                self.fail("competing admission acquired the same lock")

    def test_denied_first_preparation_keeps_project_plan_without_replay(self):
        f = self.f
        git(f.root, "init")
        plan = pool_storage.permission_plan(f.root)
        self.assertFalse(plan["ready"])
        self.assertEqual(2, len(plan["lock_directories"]))
        self.assertNotIn(str(f.state / "projects"), plan["writable_roots"])
        pm = "claude:" + str(uuid4())
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        for code in (errno.EPERM, errno.EACCES, errno.EROFS):
            with self.subTest(code=code):
                with (patch.object(os, "mkdir", side_effect=OSError(code, "denied")) as mkdir,
                      self.assertRaises(TaskGraphError) as error):
                    harness_cli.main(f.root, {"host": "claude"}, "write", ["--pm-id", pm, "prepare-permissions"])
                self.assertEqual(1, mkdir.call_count)
                self.assertEqual("projects", mkdir.call_args.args[0])
                result = json.loads(str(error.exception))
                self.assertEqual("task_pool_permission_denied", result["reason"])
                self.assertEqual(plan, result["permission_plan"])
                self.assertIn("read permissions", result["next_action"])
                self.assertEqual([], list(f.state.iterdir()))

    def test_denied_registration_returns_scope_without_replay(self):
        f = self.f
        original = f.record("denied")
        argv = ["register", "--root", str(f.root), "--pm-id", f.pm, "--record", str(original),
                "--expect-sha256", f.sha(original)]
        error = StringIO()
        with (patch.object(os, "mkdir", side_effect=PermissionError(errno.EPERM, "denied")) as mkdir,
              redirect_stderr(error)):
            self.assertEqual(2, pool_cli.main(argv))
        self.assertEqual(1, mkdir.call_count)
        result = json.loads(error.getvalue())
        self.assertEqual("task_pool_permission_denied", result["reason"])
        self.assertEqual(pool_storage.permission_plan(f.root), result["permission_plan"])
        self.assertEqual([], list(f.state.iterdir()))

    def test_prepared_git_project_uses_only_two_writable_roots_through_handoff(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host), ExitStack() as stack:
                f = test_writer_qa_handoff.WriterQAHandoffTest()
                stack.callback(f.doCleanups)
                stack.enter_context(patch.object(tempfile, "tempdir", str(self.f.work)))
                f.setUp()
                git(f.root, "init", "-b", "main")
                plan = pool_storage.prepare_permissions(f.root)
                project, originals = map(Path, plan["writable_roots"])
                self.assertTrue(plan["ready"])
                self.assertEqual(2, len(plan["lock_directories"]))
                # 未登记的准备目录必须能直接通过历史升级检查，不能有占位文件或半成品账本。
                with state_contract.upgrade_guard(None) as summary:
                    self.assertEqual(0, summary["registrations"])
                state = pool_storage.state_home()
                shared = [state, project.parent, originals.parent, Path(plan["lock_directories"][1]).parent]
                shared_nodes = {(p.stat().st_dev, p.stat().st_ino) for p in shared}
                mkdir = os.mkdir

                def limited_mkdir(name, mode=0o777, *, dir_fd=None):
                    # 模拟 sandbox 先拒绝共享祖先 mkdir，再检查 EEXIST。锁依然走真实 flock。
                    if dir_fd is not None:
                        info = os.fstat(dir_fd)
                        if (info.st_dev, info.st_ino) in shared_nodes:
                            raise PermissionError(errno.EPERM, "ungranted ancestor", name)
                    elif Path(name).is_relative_to(state):
                        self.assertTrue(any(Path(name).is_relative_to(p) for p in (project, originals)), name)
                    return mkdir(name, mode, dir_fd=dir_fd)

                stack.enter_context(patch.object(os, "mkdir", limited_mkdir))
                f.original = f.scratch / "record.json"
                f.target["record"] = str(f.original)
                if host == "claude":
                    f.host, f.agent, f.pm = host, "fixture-writer", "claude:" + f.owner
                command = "test -s src/one"
                f.start(checks=[{"run": command, "inputs": ["src/one"], "expected": "exit 0"}])
                f.run_delivery(command, "src/one")
                if host == "claude":
                    text = "## Build-verify\nWriter verification SHA-256: " + f.verification["sha256"]
                    task_pool.observe_claude({"cwd": str(f.root), "session_id": f.owner,
                        "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "tool1",
                        "tool_response": {"agentId": f.agent, "status": "completed",
                                          "content": [{"type": "text", "text": text}]}}, project_dir=str(f.root))
                    result = f.advance()
                else:
                    result = f.advance(codex_rollout=f.rollout())
                self.assertEqual(("BUILD_VERIFIED", "ready"), (result["writer"]["state"], result["qa"]["status"]))
                self.assertTrue(records.record_path(f.original).is_relative_to(originals))
                self.assertTrue((project / ".admission" / "active.sqlite3").is_file())
                self.assertFalse((state / "staging").exists())
