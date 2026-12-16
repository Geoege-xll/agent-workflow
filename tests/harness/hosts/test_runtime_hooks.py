"""用隔离 HOME 和实际打包命令验证固定宿主入口与生效实体的边界。"""

import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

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
        roots = {}
        for item in json.loads(manifest.read_bytes())["artifacts"]:
            fixed = roots[item["host"]] = home / ("installed " + item["host"])
            builder.unpack_archive(home / item["path"], fixed)
        result = subprocess.run([sys.executable, "-IB", roots["codex"] / "plugins/runtime_store.py",
                                 "activate", "--manifest", manifest, "--sha256", pin],
                                env=env, cwd=project, timeout=90, text=True, capture_output=True)
        self.assertEqual(0, result.returncode, result.stderr)
        for host, fixed in roots.items():
            variable = "PLUGIN_ROOT" if host == "codex" else "CLAUDE_PLUGIN_ROOT"
            env[variable] = str(fixed)
            hooks = json.loads((fixed / "hooks/hooks.json").read_bytes())["hooks"]
            pm = host + ":" + session
            selected = home / ".xy-workflow/runtime" / pin / host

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
                command, = (line for line in context.splitlines() if line.startswith("bash "))
                args = shlex.split(command)
                if host == "codex":
                    self.assertIn(str(selected / "skills/xy-workflow/SKILL.md"), context)
                    self.assertIn("$P/plugins/source_pack.py", args)
                    limit = hooks["SessionStart"][0]["hooks"][0]["additionalContextLimit"]
                    self.assertLessEqual(len(context.encode()), limit * 4)
                else:
                    self.assertIn(str(fixed / "plugins/source_pack.py"), args)
                preview = subprocess.run(["bash", "-c", command], cwd=project, capture_output=True,
                                         env={**env, "P": str(fixed), "M": pm, "R": str(project)},
                                         text=True, timeout=30)
                self.assertEqual(0, preview.returncode, preview.stderr)
                self.assertEqual("observed", json.loads(preview.stdout)["status"])
                stop = {"stop_hook_active": False, "turn_id": str(uuid4())}
                self.assertEqual({}, invoke("Stop", **stop))

                # 仅破坏隔离用户的生效实体。若 Hook 偷用固定包继续执行，这些检查会失败。
                (selected / "product/WORKFLOW.md").write_text("invalid", encoding="utf-8")
                failure = invoke("SessionStart", source="resume", success=False, **start)
                self.assertNotIn("hookSpecificOutput", failure)
                invoke("Stop", success=False, **stop)
                if host == "claude":
                    denied = invoke("PreToolUse", agent_type="xy-workflow:xy-backend", agent_id="unbound")
                    self.assertEqual("deny", denied["hookSpecificOutput"]["permissionDecision"])
