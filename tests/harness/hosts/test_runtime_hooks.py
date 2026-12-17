"""用隔离 HOME 和实际打包命令验证固定宿主入口与生效实体的边界。"""

import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

from lib.harness.task_graph.records import digest
from tests.harness.task_graph.test_task_graph_records import graph
from tests.packaging.test_plugin_delivery import builder, isolated_environment
from tests.packaging.test_runtime_store import build_pair


class RuntimeHooksTest(unittest.TestCase):
    def test_resume_and_closeout_follow_activation_without_moving_pm_entry(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        project = home / "PM's project"
        project.mkdir()
        session = str(uuid4())
        manifest, pin = build_pair(home)
        env = {**isolated_environment(home), "HOME": str(home), "CLAUDE_PROJECT_DIR": str(project),
               "AWF_TASK_POOL_STATE_HOME": str(home / "pool")}
        env.pop("CLAUDE_CODE_SESSION_ID", None)
        state = Path(env["AWF_TASK_POOL_STATE_HOME"])
        state.mkdir(mode=0o700)
        roots = {}
        for item in json.loads(manifest.read_bytes())["artifacts"]:
            fixed = roots[item["host"]] = home / ("installed " + item["host"])
            builder.unpack_archive(home / item["path"], fixed)
        for host, fixed in roots.items():
            result = subprocess.run([sys.executable, "-IB", fixed / "plugins/runtime_store.py",
                                     "activate", "--manifest", manifest, "--sha256", pin],
                                    env=env, cwd=project, timeout=90, text=True, capture_output=True)
            self.assertEqual(0, result.returncode, result.stderr)
            variable = "PLUGIN_ROOT" if host == "codex" else "CLAUDE_PLUGIN_ROOT"
            env[variable] = str(fixed)
            hooks = json.loads((fixed / "hooks/hooks.json").read_bytes())["hooks"]
            pm = host + ":" + session
            data = Path(env["PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"])
            selected = data / "runtime" / pin / host

            def invoke(event, *, success=True, **extra):
                command = hooks[event][0]["hooks"][0]["command"]
                body = {"hook_event_name": event, "session_id": session, "cwd": str(project), **extra}
                result = subprocess.run(["bash", "-c", command], cwd=project, input=json.dumps(body),
                                        text=True, env=env, timeout=30, capture_output=True)
                self.assertEqual(0 if success else 1, result.returncode, result.stderr)
                return json.loads(result.stdout or "{}")

            with self.subTest(host=host):
                start = {"agent_type": "xy-workflow:pm"} if host == "claude" else {}
                output = invoke("SessionStart", source="resume", **start)
                context = output["hookSpecificOutput"]["additionalContext"]
                self.assertIn(pm, context)
                self.assertIn(str(fixed), context)
                command, = (line for line in context.splitlines() if line.startswith("/bin/bash -p "))
                record, = (data / "sessions").glob("*.json")
                launcher = ["/bin/bash", "-p", str(fixed / "plugins/xy-harness"), "read", "--session-data", str(record)]
                identity = ["--pm-id", pm] if host == "claude" else []
                self.assertEqual([*launcher, *identity, "resume-view", "--display", "concise"], shlex.split(command))
                before = set(data.rglob("*"))
                preview = subprocess.run(["bash", "-c", command], cwd=project, capture_output=True,
                                         env=env, text=True, timeout=30)
                if host == "codex":
                    self.assertIn(str(selected / "skills/xy-workflow/SKILL.md"), context)
                    limit = hooks["SessionStart"][0]["hooks"][0]["additionalContextLimit"]
                    self.assertLessEqual(len(context.encode()), limit * 4)
                    # 验证子进程不继承外层的真实线程。缺少原生身份时不能误报空池成功。
                    self.assertEqual(2, preview.returncode, preview.stderr)
                    self.assertIn("native PM", preview.stderr)
                else:
                    self.assertEqual(0, preview.returncode, preview.stderr)
                    view = json.loads(preview.stdout)
                    self.assertEqual(("observed", "concise", []), (view["status"], view["display"], view["blockers"]))
                stop = {"stop_hook_active": False, "turn_id": str(uuid4())}
                self.assertEqual({}, invoke("Stop", **stop))
                self.assertEqual(before, set(data.rglob("*")))
                self.assertFalse(list(state.iterdir()))

                if host == "codex":
                    # 仅登记隔离池的在办样例，Stop 不得结算或改写它。提示经固定包发起，
                    # 在另一个目录使用或缺少原始线程时都应失败。
                    source = graph()
                    source.update(active_paths=[], active_semantic_locks=[])
                    source["tasks"][0].pop("controlled_document_projection", None)
                    source["tasks"][0].update(task_type="evidence", state="RUNNING", semantic_locks=[],
                                              agent_ref={"host": "codex", "agent_id": "/root/worker"})
                    original = project / "pending.json"
                    body = json.dumps(source).encode()
                    original.write_bytes(body)
                    registration = subprocess.run([
                        sys.executable, "-IB", fixed / "plugins/source_pack.py", "helper", "--project", project,
                        "lib/task_pool_cli.py", "register", "--root", project, "--pm-id", pm,
                        "--record", original, "--expect-sha256", digest(body),
                    ], cwd=project, env=env, capture_output=True, text=True, timeout=30)
                    self.assertEqual(0, registration.returncode, registration.stderr)
                    reminder = invoke("Stop", **stop)
                    self.assertEqual("block", reminder["decision"])
                    report, = (part for part in reminder["reason"].split("`")[1::2] if "batch-reports" in part)
                    self.assertEqual([*launcher, "--project", str(project), "--pm-id", pm, "batch-reports",
                                      "--request-id", source["request_id"]], shlex.split(report))
                    for folder, reason in ((home, "project mismatch"), (project, "native PM")):
                        rejected = subprocess.run(["bash", "-c", report], cwd=folder, env=env,
                                                  capture_output=True, text=True, timeout=30)
                        self.assertEqual(2, rejected.returncode, rejected.stderr)
                        self.assertIn(reason, rejected.stderr)
                    self.assertEqual(body, original.read_bytes())

                # 仅破坏隔离用户的生效实体。若 Hook 偷用固定包继续执行，这些检查会失败。
                (selected / "product/WORKFLOW.md").write_text("invalid", encoding="utf-8")
                failure = invoke("SessionStart", source="resume", success=False, **start)
                self.assertNotIn("hookSpecificOutput", failure)
                invoke("Stop", success=False, **stop)
                if host == "claude":
                    denied = invoke("PreToolUse", agent_type="xy-workflow:xy-backend", agent_id="unbound")
                    self.assertEqual("deny", denied["hookSpecificOutput"]["permissionDecision"])
