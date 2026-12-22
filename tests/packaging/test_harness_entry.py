"""在隔离用户下通过真实双端 ZIP 核对 PM 命令、原件和权限边界。"""

import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from tests.harness.task_graph.test_task_graph_init import ADAPTER
from tests.packaging.test_plugin_delivery import builder, isolated_environment
from tests.packaging.test_runtime_store import build_pair


class HarnessEntryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cls.manifest, cls.pin = build_pair(cls.home)
        cls.packages = {}
        for row in json.loads(cls.manifest.read_bytes())["artifacts"]:
            entry = cls.home / ("Agent's plugin " + row["host"])
            builder.unpack_archive(cls.home / row["path"], entry)
            cls.packages[row["host"]] = entry

    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.home)))
        self.project = folder / "PM's project"
        self.project.mkdir()
        (self.project / "project.yaml").write_text(ADAPTER)
        self.env = isolated_environment(folder)
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)
        self.env["CLAUDE_PROJECT_DIR"] = str(self.project)
        self.pm = "claude:" + str(uuid4())
        self.entry = ["/bin/bash", "-p", self.packages["claude"] / "plugins/xy-harness"]

    def invoke(self, command, *, expected=0, stdin="", cwd=None):
        result = subprocess.run(command, cwd=cwd or self.project, env=self.env, input=stdin,
                                text=True, capture_output=True, timeout=90)
        self.assertEqual(expected, result.returncode, result.stderr or result.stdout)
        if expected:
            self.assertFalse(result.stdout)
            return result.stderr
        return json.loads(result.stdout)

    def call(self, mode, *arguments, **options):
        return self.invoke([*self.entry, mode, "--pm-id", self.pm, *arguments], **options)

    def test_project_permissions_and_session_scope(self):
        plan = self.call("read", "--project", self.project, "permissions")
        self.assertEqual(str(self.project), plan["project"])
        self.assertEqual([plan["session"], plan["shared_guard"]], plan["writable_roots"])
        self.assertFalse(plan["ready"])
        self.env["CLAUDE_CODE_SESSION_ID"] = self.pm.split(":")[1]
        self.assertEqual([], self.call("read", "session-view")["tasks"])
        self.assertFalse(Path(plan["session"]).exists())

    def test_rejects_scope_overrides_and_non_pm_commands(self):
        for args in (
            ("read", "--pm-id", self.pm, "session-view"), ("read", "--project", self.home, "permissions"),
            ("read", "session-view", "--root", str(self.home)), ("read", "session-bind"),
            ("read", "prepare-permissions"), ("write", "prepare-permissions", "--editor", "sh"),
            ("write", "session-view"), ("write", "helper"),
        ):
            with self.subTest(args=args):
                self.assertTrue(self.call(*args, expected=2))
        self.env["CLAUDE_CODE_SESSION_ID"] = str(uuid4())
        self.assertIn("PM identity", self.call("read", "permissions", expected=2))

    def test_sessionstart_survives_missing_hook_variables_without_allowing_relocation(self):
        root = self.packages["claude"]
        data = self.project.parent / "Claude's data $(false)"
        self.env["CLAUDE_PLUGIN_DATA"] = str(data)
        event = {"hook_event_name": "SessionStart", "source": "startup", "agent_type": "xy-workflow:pm",
                 "cwd": str(self.project), "session_id": self.pm.split(":")[1]}

        def start():
            hook = self.invoke([sys.executable, "-IB", root / "hooks/session_start.py"], stdin=json.dumps(event))
            context = hook["hookSpecificOutput"]["additionalContext"]
            line, = (line for line in context.splitlines() if line.startswith("/bin/bash -p "))
            return shlex.split(line)

        read = start()
        record, = (data / "sessions").iterdir()
        self.assertEqual(["--session-data", str(record)], read[4:6])
        self.assertEqual(0o600, record.stat().st_mode & 0o777)
        initial = record.stat().st_mtime_ns
        self.assertEqual(read, start())
        self.assertEqual(initial, record.stat().st_mtime_ns)
        self.env.pop("CLAUDE_PLUGIN_DATA")
        self.env.pop("CLAUDE_PROJECT_DIR")
        self.assertEqual("session-view", read[-1])
        plan = self.invoke([*read[:-1], "permissions"])
        self.assertFalse(plan["ready"])
        self.assertTrue(Path(plan["session"]).is_relative_to(data / "workflows"))
        self.assertEqual([record], list(record.parent.iterdir()))
        source = [sys.executable, "-IB", root / "plugins/source_pack.py", *read[4:6]]
        resource = "product/WORKFLOW.md"
        self.assertEqual(str(root / resource), self.invoke([*source, "resource", resource])["path"])
        self.invoke(read, cwd=self.project.parent, expected=2)
        self.invoke([*read[:4], *read[6:]], expected=2)
        write = [*read[:3], "write", *read[4:-1], "prepare-permissions"]
        self.env["CLAUDE_PLUGIN_DATA"] = self.env["PLUGIN_DATA"]
        self.invoke(write, expected=2)
        self.env.pop("CLAUDE_PLUGIN_DATA")
        moved = data.rename(self.project.parent / "moved")
        try:
            target = moved / record.relative_to(data)
            self.invoke([*write[:5], target, *write[6:]], expected=2)
            self.assertFalse((moved / "workflows").exists())
        finally:
            moved.rename(data)
        record.write_text("[]")
        self.invoke(read, expected=2)

    def test_fixed_entry_checks_the_selected_runtime(self):
        # 仅激活隔离 HOME 的本次候选。正式验证子进程不继承原线程 ID，
        # 因此 Codex 即使带显式 PM 也必须拒绝，Claude 使用原生 SessionStart 标识。
        for host, root in self.packages.items():
            with self.subTest(host=host):
                self.invoke([sys.executable, "-IB", root / "plugins/runtime_store.py",
                             "activate", "--manifest", self.manifest, "--sha256", self.pin])
                event = {"hook_event_name": "SessionStart", "source": "resume",
                         "cwd": str(self.project), "session_id": self.pm.split(":")[1]}
                if host == "claude":
                    event["agent_type"] = "xy-workflow:pm"
                hook = self.invoke(["/bin/bash", "-p", root / "lib/python_runtime.sh", "-IB",
                                    root / "hooks/session_start.py"], stdin=json.dumps(event))
                context = hook["hookSpecificOutput"]["additionalContext"]
                line, = (line for line in context.splitlines() if line.startswith("/bin/bash -p "))
                command = shlex.split(line)
                self.assertEqual(str(root / "plugins/xy-harness"), command[2])
                if host == "claude":
                    self.env["CLAUDE_CODE_SESSION_ID"] = event["session_id"]
                    recovered = self.invoke(command)
                    self.assertEqual([], recovered["tasks"])
                    self.assertNotIn("other_pms", recovered)
                else:
                    self.assertIn("native PM", self.invoke(command, expected=2))
                    explicit = command[:6] + ["--pm-id", "codex:" + event["session_id"]] + command[6:]
                    self.assertIn("native PM", self.invoke(explicit, expected=2))
                key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
                selected = Path(self.env[key]) / "runtime" / self.pin / host
                (selected / "lib/harness/dispatch/harness_cli.py").write_text("raise SystemExit(0)")
                # Codex 缺少线程的隔离环境会先拒绝会话记录，用固定资源入口独立核对损坏的运行时。
                check = ([sys.executable, "-IB", root / "plugins/source_pack.py", "resource",
                          "product/WORKFLOW.md"] if host == "codex" else command)
                self.assertIn("运行时", self.invoke(check, expected=2))
