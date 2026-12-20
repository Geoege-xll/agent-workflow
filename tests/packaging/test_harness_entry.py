"""在隔离用户下通过真实双端 ZIP 核对 PM 命令、原件和权限边界。"""

import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.harness.dispatch.test_writer_qa_handoff import writer_graph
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
        self.state = folder / "private pool"
        self.state.mkdir(mode=0o700)
        self.env = isolated_environment(folder)
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)
        self.env.update(AWF_TASK_POOL_STATE_HOME=str(self.state), CLAUDE_PROJECT_DIR=str(self.project),
                        TMPDIR=str(folder))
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

    def test_project_permissions_and_original_cas(self):
        plan = self.call("read", "--project", self.project, "permissions")
        self.assertEqual(str(self.project), plan["project"])
        self.assertFalse(plan["ready"])
        self.assertTrue(plan["missing_directories"])
        self.assertEqual([], list(self.state.iterdir()))
        prepared = self.call("write", "prepare-permissions")
        self.assertEqual(plan["writable_roots"], prepared["writable_roots"])
        self.assertTrue(prepared["ready"])
        self.assertFalse(any(path.is_file() for path in self.state.rglob("*")))
        self.assertEqual(prepared, self.call("read", "permissions"))

        graph, _ = writer_graph(self.project)
        body = json.dumps(graph).encode()
        original = self.project / "graph with spaces.json"
        original.write_bytes(body)
        record = ["--record", original, "--expect-sha256"]
        stale = self.call("write", "register", *record, "0" * 64, expected=2)
        self.assertIn("error", json.loads(stale))
        self.assertEqual(body, original.read_bytes())
        digest = hashlib.sha256(body).hexdigest()
        self.call("write", "register", *record, digest)
        view = self.call("read", "resume-view", "--display", "concise")
        self.assertEqual(["api"], view["qa_checkpoints"][0]["pending_writer_ids"])
        source = self.call("read", "source")
        self.assertEqual(hashlib.sha256((self.packages["claude"] / "sources.json").read_bytes()).hexdigest(),
                         source["sources_sha256"])
        target = ["--record", original, "--request-id", graph["request_id"], "--task-id", "api"]
        prepare = ["prepare-agent", *target, "--expect-sha256", digest, "--role", "xy-backend",
                   "--selector", "xy-workflow:xy-backend", "--host-available-subagents", "2",
                   "--sources-sha256", source["sources_sha256"], "--native-access"]
        blocked = self.call("write", *prepare, "denied", expected=2)
        self.assertIn("observed native creation access: denied", json.loads(blocked)["reason"])
        self.assertEqual(body, original.read_bytes())
        prepared = self.call("write", *prepare, "available")
        self.assertEqual("prepared", prepared["status"])
        self.assertEqual(digest, prepared["claim_sha256"])
        claim = self.call("read", "claim-receipt", *target)
        self.assertEqual(digest, claim["previous_sha256"])
        # 不创建 Agent。缺少原生调用时不能签发凭据，原领取仍可恢复。
        observed = self.call("write", "host-event", "creation", *target, "--claim-sha256", digest)
        self.assertEqual("waiting", observed["status"])
        self.assertNotIn("delivery_credential", observed)
        self.assertEqual(claim, self.call("read", "claim-receipt", *target))

    def test_rejects_scope_overrides_and_non_pm_commands(self):
        for args in (
            ("read", "--pm-id", self.pm, "status"), ("read", "--project", self.home, "permissions"),
            ("read", "resume-view", "--ro=" + str(self.home)), ("read", "status", "--pm", self.pm),
            ("read", "recovery-diagnostics", "--all"), ("read", "view", "--rece", "file"),
            ("read", "prepare-permissions"), ("write", "prepare-permissions", "--editor", "sh"),
            ("read", "recover"), ("write", "task-read"), ("write", "run-verification"),
            ("write", "helper", "lib/task_pool_cli.py", "register"), ("write", "host-event", "observe-claude"),
        ):
            with self.subTest(args=args):
                self.assertTrue(self.call(*args, expected=2))
        self.env["CLAUDE_CODE_SESSION_ID"] = str(uuid4())
        self.assertIn("PM identity", self.call("write", "prepare-permissions", expected=2))
        self.assertEqual([], list(self.state.iterdir()))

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
        plan = self.invoke(read)
        self.assertFalse(plan["ready"])
        self.assertTrue(all(Path(p).is_relative_to(data / "task-pools") for p in plan["writable_roots"]))
        self.assertEqual([record], list(record.parent.iterdir()))
        self.assertFalse((data / "task-pools").exists())
        # 普通 PM 的非 Harness 命令也需要恢复同一数据根。下游 helper 读取同一原生池。
        source = [sys.executable, "-IB", root / "plugins/source_pack.py", *read[4:6]]
        resource = "product/WORKFLOW.md"
        self.assertEqual(str(root / resource), self.invoke([*source, "resource", resource])["path"])
        helper = [*source, "helper", "--project", self.project, "lib/task_pool_cli.py",
                  "resume-view", "--root", self.project, "--pm-id"]
        self.assertEqual("observed", self.invoke([*helper, self.pm])["status"])
        self.invoke([*helper, "claude:" + str(uuid4())], expected=2)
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
            self.assertFalse((moved / "task-pools").exists())
        finally:
            moved.rename(data)
        self.assertTrue(self.invoke(write)["ready"])
        self.assertTrue(self.invoke(read)["ready"])
        self.assertFalse(list(self.state.iterdir()))
        self.assertFalse(Path(self.env["PLUGIN_DATA"]).exists())
        record.write_text("[]")
        self.invoke(read, expected=2)

    def test_fresh_worker_shell_uses_only_bound_delivery_and_verification(self):
        from tests.harness.dispatch import test_plugin_task_pool as pool

        fixture = pool.PackagedTaskPoolTest()
        fixture.root, fixture.plugins = self.home, self.packages
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        for host, key in (("codex", "PLUGIN_DATA"), ("claude", "CLAUDE_PLUGIN_DATA")):
            with self.subTest(host=host):
                fixture.register(host, host, host, runnable=True)
                claimed = fixture.claim(host, fixture.locate(host, host))
                bound = fixture.creation(host, claimed, "xy-backend")
                credential = bound.get("delivery_credential")
                root = self.packages[host]
                data = fixture.env.pop(key)
                entry = [sys.executable, "-IB", str(root / "plugins/source_pack.py"),
                         "--worker-data", data, "helper", "--project", str(fixture.project)]
                # 沿用原生启动、签收和验证夹具，仅换为普通 Shell 的真实入口。进程间不共享变量。
                def command(package, project, helper, **options):
                    return [*entry, helper]

                with patch.object(pool, "plugin_helper", command):
                    accepted = fixture.writer_call(bound, credential, "task-read")
                    self.assertEqual(("verified", data), (accepted["status"], accepted["plugin_data"]))
                    if host == "claude":
                        recovered = fixture.writer_call(bound, credential, "task-read", "--recover-read")
                        self.assertTrue(recovered["recovered"])
                    fixture.verify_writer(bound, credential, accepted)
                for helper, action in (("lib/task_pool_cli.py", "recover"),
                                       ("lib/delivery/qa_handoff_cli.py", "compose")):
                    rejected = subprocess.run([*entry, helper, action], cwd=fixture.project, env=fixture.env,
                                              capture_output=True, timeout=45)
                    self.assertEqual((2, b""), (rejected.returncode, rejected.stdout))
                # 同一完整命令、真实原件和路径在丢失私有凭据或原生线程时必须拒绝。
                rejected = subprocess.run([*entry, "lib/delivery/qa_handoff_cli.py", "read-standards",
                                           "--agent-id", bound["agent_ref"]["agent_id"],
                                           "--request-id", host, "--task-id", bound["target"]["task_id"],
                                           "--pm-id", fixture.pm_ids[host]], cwd=fixture.project, env=fixture.env,
                                          stdin=subprocess.DEVNULL, capture_output=True, timeout=45)
                self.assertEqual((2, b""), (rejected.returncode, rejected.stdout))
                fixture.env[key] = data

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
                    recovered = self.invoke(command)
                    self.assertEqual("observed", recovered["status"])
                    self.assertIn("other_pms", recovered)  # 由原 SessionStart 入口验证活动实体的 PM 权限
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
