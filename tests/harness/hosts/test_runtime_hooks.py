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
        env = {**isolated_environment(home), "HOME": str(home), "CLAUDE_PROJECT_DIR": str(project)}
        env.pop("CLAUDE_CODE_SESSION_ID", None)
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
                if event == "Stop":
                    self.assertEqual(("", ""), (result.stdout, result.stderr))
                return json.loads(result.stdout or "{}")

            with self.subTest(host=host):
                start = {"agent_type": "xy-workflow:pm"} if host == "claude" else {}
                output = invoke("SessionStart", source="resume", **start)
                context = output["hookSpecificOutput"]["additionalContext"]
                # Both packaged PM entry points must surface the decisions after resume.
                self.assertIn("consent and exclusions per deliverable", context)
                self.assertIn("verified changes with configured topics and navigation", context)
                self.assertNotIn('session-authorize {"id":', context)
                self.assertIn(pm, context)
                self.assertIn(str(fixed), context)
                command, = (line for line in context.splitlines() if line.startswith("/bin/bash -p "))
                record, = (data / "sessions").glob("*.json")
                if host == "codex":
                    parent = data / "workflows"
                    self.assertEqual(0o700, parent.stat().st_mode & 0o777)
                    self.assertEqual([], list(parent.iterdir()))
                launcher = ["/bin/bash", "-p", str(fixed / "plugins/xy-harness"), "read", "--session-data", str(record)]
                identity = ["--pm-id", pm] if host == "claude" else ["--compact"]
                self.assertEqual([*launcher, *identity, "session-view"], shlex.split(command))
                env["CODEX_THREAD_ID" if host=="codex" else "CLAUDE_CODE_SESSION_ID"] = session
                before = set(data.rglob("*"))
                preview = subprocess.run(["bash", "-c", command], cwd=project, capture_output=True,
                                         env=env, text=True, timeout=30)
                self.assertEqual(0, preview.returncode, preview.stderr)
                self.assertEqual([], json.loads(preview.stdout)["tasks"])
                if host == "codex":
                    self.assertIs(json.loads(preview.stdout)["compact"], True)
                    self.assertIn(str(selected / "skills/xy-workflow/SKILL.md"), context)
                    limit = hooks["SessionStart"][0]["hooks"][0]["additionalContextLimit"]
                    self.assertLessEqual(len(context.encode()), limit * 4)
                if host == "claude":
                    self.assertNotIn("PreToolUse", hooks)
                    prompt = invoke("UserPromptSubmit", **start)
                    reminder = prompt["hookSpecificOutput"]["additionalContext"]
                    self.assertIn("assessments and audits read-only", reminder)
                    self.assertNotIn("session-authorize", reminder)
                    self.assertEqual({}, invoke("UserPromptSubmit", agent_type="xy-workflow:xy-backend",
                                                agent_id="unbound"))
                stop = {"stop_hook_active": False, "turn_id": str(uuid4())}
                self.assertEqual({}, invoke("Stop", **stop))
                self.assertEqual(before, set(data.rglob("*")))

                # 仅破坏隔离用户的生效实体。若 Hook 偷用固定包继续执行，这些检查会失败。
                (selected / "product/WORKFLOW.md").write_text("invalid", encoding="utf-8")
                failure = invoke("SessionStart", source="resume", success=False, **start)
                self.assertNotIn("hookSpecificOutput", failure)
                self.assertEqual({}, invoke("Stop", **stop))
