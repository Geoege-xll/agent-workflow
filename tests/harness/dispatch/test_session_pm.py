"""Dedicated Claude PM gating and native Harness decisions with private temporary state."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import harness_cli, native_evidence, session_flow as flow, session_pm, write_guard
from lib.harness.task_graph.model import TaskGraphError
from lib.skills import playwright_runtime
from platforms.claude.hooks import session_start as hook
from plugins import source_pack
from tests.harness.qa import test_session_delivery as delivery_fixtures


class OperatorBoundaryTest(unittest.TestCase):
    """Exercise the actual final dispatcher. Never start a CLI, browser or real helper."""

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.home / "client"
        self.root.mkdir()
        self.enterContext(contextlib.chdir(self.root))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(sys, "path", list(sys.path)))
        self.enterContext(patch.object(sys, "argv", list(sys.argv)))
        self.enterContext(patch.object(sys, "dont_write_bytecode", True))
        self.enterContext(patch.object(source_pack, "_resolve_runtime", return_value=source_pack.ROOT))
        self.enterContext(patch.object(source_pack, "verify", return_value={"host": "codex"}))
        self.browser = self.enterContext(patch.object(playwright_runtime, "run", return_value=0))
        self.helper = self.enterContext(patch.object(source_pack.runpy, "run_module"))
        self.errors = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.prefix = ["helper", "--project", str(self.root)]
        self.qa_run = [*self.prefix, "lib/project/validate_project_config.py"]

    def test_host_variables_do_not_deny_native_worker_tools(self):
        for identity in (dict(CODEX_THREAD_ID=str(uuid4())), dict(CLAUDE_CODE_SESSION_ID=str(uuid4())),
                         dict(CLAUDE_PROJECT_DIR=str(self.root)), dict(CLAUDECODE="1")):
            with self.subTest(identity=identity), patch.dict(os.environ, identity):
                self.assertEqual(0, source_pack.main(["xy-playwright", "--", "-s=test", "open"]))
                self.assertEqual(0, source_pack.main(self.qa_run))
        self.assertEqual(self.browser.call_count, 4)
        self.assertEqual(self.helper.call_count, 4)

    def test_existing_pm_record_does_not_limit_native_workers(self):
        entry = self.home / "fixed"
        entry.mkdir()
        (entry / "sources.json").write_text("{}")
        for host, variable in (("codex", "PLUGIN_DATA"), ("claude", "CLAUDE_PLUGIN_DATA")):
            data = self.home / host
            source_pack._session_directory(data, self.root, entry, create=True)
            path, body = source_pack._session_binding(entry, host, host + ":" + str(uuid4()), self.root, data)
            path.write_bytes(body)
            path.chmod(0o600)
            child = self.root / host
            child.mkdir()
            with self.subTest(host=host), patch.dict(os.environ, {variable: str(data)}, clear=True):
                with contextlib.chdir(child):
                    self.assertEqual(0, source_pack._run_command(["xy-playwright", "--", "open"]))
                with contextlib.chdir(self.home):
                    self.assertEqual(0, source_pack._run_command(self.qa_run))
                renamed = self.home / "renamed"
                self.root.rename(renamed)
                try:
                    self.assertEqual(0, source_pack._run_command(["xy-playwright", "--", "open"]))
                finally:
                    renamed.rename(self.root)
        self.assertEqual(self.browser.call_count, 4)
        self.assertEqual(self.helper.call_count, 2)

    def test_standalone_operator_and_managed_inspection_remain_available(self):
        os.environ["PLUGIN_DATA"] = str(self.home / "standalone")
        self.assertEqual(0, source_pack._run_command(["xy-playwright", "--", "open"]))
        self.browser.assert_called_once()
        self.assertEqual(0, source_pack._run_command(self.qa_run))
        self.helper.assert_called_once_with("lib.project.validate_project_config", run_name="__main__", alter_sys=True)
        self.helper.reset_mock()
        os.environ["CODEX_THREAD_ID"] = str(uuid4())
        self.assertEqual(0, source_pack._run_command([*self.prefix, "plugins/project_context.py", "inspect"]))
        self.helper.assert_called_once_with("plugins.project_context", run_name="__main__", alter_sys=True)
        for args in (["resource", "product/WORKFLOW.md"], ["selected-skills", "read", "xy-impeccable"],
                     ["selected-skills", "query", "chart", "orders"],
                     ["xy-web-guidance", "--", "search", "orders"], ["apple-skills", "check"]):
            self.assertTrue(harness_cli.pm_source_command(self.root, args))


class SessionPMTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.entry = home / "Claude's $(false) plugin"
        self.record = home / "record file"
        self.enterContext(patch.object(flow, "user_storage_root", return_value=home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=home / "guards"))
        self.enterContext(patch.object(hook, "ENTRY", self.entry, create=True))
        self.enterContext(patch.object(source_pack, "SESSION_ENTRY", self.entry))
        self.projects = home / "projects"
        self.enterContext(patch.object(session_pm.host_events, "_claude_projects", return_value=self.projects))
        self.enterContext(patch.object(hook, "package_identity", return_value=("xy-workflow", "source")))
        self.locator = self.enterContext(patch.object(source_pack, "session_data", return_value=self.record))
        self.docs = delivery_fixtures.SessionDocumentTest()
        self.addCleanup(self.docs.doCleanups)
        self.docs.setUp()
        self.root = self.docs.root
        self.pm = "claude:" + str(uuid4())
        self.enterContext(patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=self.pm[7:],
                                    CLAUDE_PROJECT_DIR=str(self.root), PLUGIN_DATA="", CLAUDE_PLUGIN_DATA=""))
        self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="claude"))
        task = self.docs.task
        task.update(solution="添加导出", acceptance="可导出全部订单")
        scope = {k: v for k, v in task.items() if k in flow.FIELDS}
        approval = flow.session_inception._snapshot(self.root, self.pm, scope)
        approval.update(key="user", event=dict(current="user"))
        task.update(approval=approval, generation=1)
        self.binding = dict(kind="reviewer", profile=dict(native_arguments={"subagent_type": "xy-workflow:xy-qa"}),
                            marker="xy-" + "a" * 32, workspace=str(home / "workspace"), reuse=False)
        self.launch = dict(prompt=flow.session_native.prompt(self.binding["marker"], "reviewer"),
                           description=self.binding["marker"], **self.binding["profile"]["native_arguments"])

    def plan(self, status, **changes):
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["export"] = dict(self.docs.task, status=status, **changes)
            if status == "reviewing":
                state["agents"].append("audit")
            save()

    def invoke(self, tool, **args):
        return hook.hook_output(dict(hook_event_name="PreToolUse", session_id=self.pm[7:], cwd=str(self.root),
                                     agent_type=hook.PM_AGENT, tool_name=tool, tool_input=args))

    def native(self, tool, **args):
        self.assertIsNone(self.invoke(tool, **args))

    def test_native_shell_commands_are_never_classified_by_the_plugin(self):
        for query in ("cat docs/.gitignore", 'grep -n "<title>" docs/*.html', "ls -la . 2>&1; echo ---; ls docs 2>&1", "rg -n 'title$' docs", "grep -n 'Hello!' docs", "ls -la docs 2> /dev/null",
                      r'grep -n "title\|\"prompt\"" docs', 'find docs -type f | head -50 && echo "---" && ls -la docs',
                      r'grep -n "title\|file\." docs/index.md | head -30', "ls .", "ls -la . && ls docs", "pwd; grep foo docs | head -2", "ls -la docs/prototype .xy-prototype-entry 2>/dev/null",
                      'grep -rIl "画布" docs src 2>/dev/null | head -30', "find . -name '*.html'",
                      'grep -nE "@keyframes|animation|transition" docs/style.css | head -30',
                      "ls -la ~/.ssh/", "ls -la ~", "find ~/.ssh -maxdepth 1 -type f | head -20",
                      'grep -rn "192.0.2.1" /tmp/project/deploy/ 2>/dev/null | head -20',
                      'rg -rn "192.0.2.1" /tmp/project/deploy/ 2>/dev/null | head -20',
                      'rg -n --no-heading --glob "*.sh" "192.0.2.1" /tmp/project/deploy/ 2>/dev/null | head -20',
                      'rg -C 2 --color=never -e "192.0.2.1" /tmp/project/deploy/ | head -20',
                      "ssh -F ssh-vps.conf mtshop-vps 'echo CONNECT_OK; hostname; uname -a; uptime; df -h / /data 2>/dev/null | head -5'",
                      'git status --short', 'python3 -c "print(1)"', 'curl --head https://example.invalid',
                      'printf "%s" "$HOME"', 'echo query || pwd', 'ls /tmp > /dev/null'):
            self.assertIsNone(self.invoke("Bash", command=query))
        for mixed in ('ls 2> &1', 'ls 2>&1 & rm file', 'ls 2>&2', 'ls 2>&1 > out', 'grep "x" "$(touch file)"', "grep 'ok' x; rm file", 'ls && echo "---" && rm a', 'echo test > file', 'grep "a|b" x | sh', "ls && rm a", "ls & pwd", "ls && grep foo docs; touch x", "ls | sh", 'grep "$(touch x)" docs', "ls > a", "find . -delete", "find . -exec sh",
                      "grep x $(touch file)", "rg --pre=cmd x", "rg --pre cmd x", "rg --hostname-bin=cmd x",
                      "rg --hostname-bin cmd x", "ls ~/.ssh/ | sh", "rg -n x ~/deploy | sh",
                      "rg -rn x ~/deploy; touch file", "find . *", "ls 2>/dev/null; node test", "ls || pwd"):
            self.native("Bash", command=mixed)

    def test_native_tools_do_not_create_a_commission(self):
        filename = "golden-monkey-cycling.html"
        for tool, args in (("Skill", {"skill": "artifact-design"}),
                           ("Write", {"file_path": filename, "content": "page"}),
                           ("Bash", {"command": "echo page > " + filename})):
            self.native(tool, **args)
        self.assertFalse((self.root / filename).exists())
        for name in ("xy-workflow:xy-ui-design", "xy-workflow:xy-workflow"):
            self.assertIsNone(self.invoke("Skill", skill=name))
        for name in ("other:xy-ui-design", "xy-ui-design", "xy-workflow:xy-build-verify"):
            self.native("Skill", skill=name)
        for tool in ("Read", "Glob", "Grep", "TaskList", "TaskGet"):
            self.assertIsNone(self.invoke(tool))
        self.native("Bash", command="node --test")
        self.native("Agent", subagent_type="xy-workflow:xy-web")
        self.assertEqual([], flow.view(self.root, self.pm)["tasks"])

    def check(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(harness_cli.main(self.root, {"host": "claude"}, "read",
                                              ["session-pm-check", *args]), 0)
        return json.loads(output.getvalue())

    def test_blocked_work_never_becomes_a_pm_task(self):
        for status in (None, "queued", "failed", "paused", "cancelled", "awaiting_qa", "starting"):
            if status:
                self.plan(status, binding=self.binding)
            with self.subTest(status=status):
                self.assertIsNone(self.invoke("Read", file_path="orders"))
                self.assertIsNone(self.invoke("AskUserQuestion"))
                self.assertIsNone(self.invoke("Bash", command="cat orders"))
                self.native("Bash", command="python -m unittest")
                self.native("mcp__playwright__browser_navigate", url="about:blank")
                self.native("Skill", skill="xy-workflow:xy-qa-review")
                self.native("Write", file_path="orders", content="PM")
                self.native("Edit", file_path="docs/PROJECT.md")
                self.native("SendMessage", to="audit", message="start now")
                for action in ("test", "qa", "browser", "takeover", "report"):
                    with self.assertRaises(TaskGraphError):
                        self.check(action, "export")
                self.assertEqual(self.docs.source.read_text(), "baseline")

    def test_deferred_send_message_discovery_does_not_authorize_dispatch(self):
        lookup = dict(query="select:SendMessage", max_results=1)
        self.assertIsNone(self.invoke("ToolSearch", **lookup))
        self.plan("starting", binding=self.binding)
        self.assertIsNone(self.invoke("ToolSearch", **lookup))
        self.native("SendMessage", to="audit", message="start")
        self.plan("reviewing", binding=dict(self.binding, agent="audit"))
        self.assertIsNone(self.invoke("ToolSearch", **lookup))
        self.assertIsNone(self.invoke("ToolSearch", query=lookup["query"]))
        self.assertIsNone(self.invoke("ToolSearch", **dict(lookup, max_results=5)))
        for args in (dict(lookup, query="SendMessage"),
                     dict(lookup, query="select:SendMessage,Bash"), dict(lookup, query="select:Agent"),
                     dict(lookup, max_results=0), dict(lookup, max_results=True),
                     dict(lookup, max_results=1.0), dict(lookup, extra=True)):
            with self.subTest(args=args):
                self.assertIsNone(self.invoke("ToolSearch", **args))
        self.native("SendMessage", to="other", message="start")
        self.assertIsNone(self.invoke("SendMessage", to="audit", message="check coverage"))
        self.plan("failed", binding=dict(self.binding, agent="audit"))
        self.assertIsNone(self.invoke("ToolSearch", **lookup))

    def test_native_coordination_calls_do_not_create_or_move_a_task(self):
        self.native("Agent", **self.launch)
        self.plan("starting", binding=self.binding)
        self.assertIsNone(self.invoke("Agent", **self.launch))
        for changes in (dict(description="another display label"), dict(run_in_background=True)):
            self.assertIsNone(self.invoke("Agent", **{**self.launch, **changes}))
        for changes in (dict(prompt="go"), dict(subagent_type="general-purpose"), dict(cwd=str(self.root))):
            self.native("Agent", **{**self.launch, **changes})
        self.native("SendMessage", to="audit", message="start")
        self.plan("reviewing", binding=dict(self.binding, agent="audit"))
        self.native("Agent", **self.launch)
        self.native("SendMessage", to="other", message="start")
        self.assertIsNone(self.invoke("SendMessage", to="audit", message="check coverage"))
        self.assertIsNone(self.invoke("Bash", command="cat orders"))
        self.native("TaskStop", task_id="audit")
        self.plan("stopping", binding=dict(self.binding, agent="audit"))
        self.assertIsNone(self.invoke("TaskStop", task_id="audit"))
        self.native("TaskStop", task_id="other")
        self.plan("failed", binding=dict(self.binding, agent="audit"))
        self.native("SendMessage", to="audit", message="try again")

    def test_ordinary_queries_do_not_require_session_data(self):
        self.assertIsNone(self.invoke("Read"))
        self.locator.assert_not_called()
        self.locator.side_effect = ValueError(str(self.root))
        self.native("Read")
        self.native("Bash", command="ssh localhost hostname")
        self.locator.assert_not_called()
        for identity in (None, "another:pm"):
            self.assertIsNone(hook.hook_output(dict(agent_type=identity, hook_event_name="PreToolUse",
                                                    tool_name="Bash", tool_input=dict(command="other"))))
        with patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=str(uuid4())):
            self.native("Read")
        root = Path(__file__).resolve().parents[3]
        for path, events in (("platforms/codex/hooks/hooks.json", {"SessionStart", "Stop"}),
                             ("platforms/claude/hooks.json", {"SessionStart", "UserPromptSubmit", "Stop", "PreToolUse", "PostToolUse"})):
            self.assertEqual(set(json.loads((root / path).read_bytes())["hooks"]), events)
        route = (root / "plugins/main-session-context.md").read_text()
        self.assertIn("never permit PM tests, business edits or takeover", route)
        self.assertIn("one independent read-only QA for final integration", route)

    def test_literal_payload_validation_is_separate_from_native_shell(self):
        prefix = ["/bin/bash", "-p", str(self.entry / "plugins/xy-harness")]
        args = ["--session-data", str(self.record), "--pm-id", self.pm]
        read = shlex.join([*prefix, "read", *args, "session-view"])
        write = shlex.join([*prefix, "write", *args, "session-visual"])
        source = ["/bin/bash", "-p", str(self.entry / "lib/python_runtime.sh"), "-ISB", "-X", "utf8",
                  str(self.entry / "plugins/source_pack.py"), *args[:2]]
        template = shlex.join([*source, "document-resources", "provision", "templates"])
        self.assertIsNone(self.invoke("Bash", command=template))
        self.entry.mkdir()
        (self.entry / "sources.json").write_text("{}")
        generated = harness_cli.session_command(self.entry, "claude", self.pm, "session-view", session_project=self.root)
        self.assertEqual(generated, read)
        self.assertIsNone(self.invoke("Bash", command=generated))
        alternate = read.replace("/bin/bash", '"/bin/bash"').replace(" read ", "  read  ")
        self.assertIsNone(self.invoke("Bash", command=alternate))
        self.locator.assert_called_with(self.entry, "claude", self.pm, self.root, publish=True)
        payload = """ <<'XY_JSON'
{"id":"export","phase":"prepare","plan":"docs/plans/export.md"}
XY_JSON"""
        self.assertIsNone(self.invoke("Bash", command=write + payload))
        inline = write + " " + shlex.quote(payload.splitlines()[1])
        self.assertIsNone(self.invoke("Bash", command=inline, dangerouslyDisableSandbox=False))
        for bad in ("NaN", "Infinity", "-Infinity", "1e999"):
            with self.assertRaises(ValueError):
                harness_cli.session_payload(('{"value":' + bad + '}').encode())
        self.assertEqual(harness_cli.claude_invocation(write + payload), harness_cli.claude_invocation(inline))
        for bad in ("; true", " | cat", " > out", " extra", " $(pwd)", " &", " < input"):
            self.native("Bash", command=inline + bad)
        for bad in ('{"id":"a","id":"b"}', '[]', '{"a":', '{} {}'):
            self.native("Bash", command=write + " " + shlex.quote(bad))
        self.native("Bash", command=read + " '{}'")
        for action, phase in (("session-integrate", "bind"), ("session-deliver", "patch")):
            compact = shlex.join([*prefix, "write", *args, "--compact", action])
            self.assertIsNone(self.invoke("Bash", command=compact + payload.replace("prepare", phase)))
            if action == "session-deliver":
                self.assertIsNone(self.invoke("Bash", command=compact + """ '{"id":"export","auto_evidence":true}'"""))
            self.native("Bash", command=compact + payload)
            self.native("Bash", command=compact.replace("--compact", "--compact --launch-transport cli")
                        + payload.replace("prepare", phase))
        self.native("Bash", command=read, run_in_background=True)
        self.native("Bash", command=read, dangerouslyDisableSandbox=True)
        for cmd in (read + "; test", "xy-harness read session-view", read.replace(str(self.record), "other"),
                    read.replace(self.pm, "other"), read.replace("session-view", "session-review"),
                    read.replace("xy-harness", "fake/xy-harness"), read + " $(test)", write + payload + "\ntest",
                    write + payload.replace("'XY_JSON'", "XY_JSON"), write + payload.replace("export", "a\nb")):
            self.native("Bash", command=cmd)
        for tail in (["xy-playwright", "open"], ["helper", "--project", str(self.root),
                     "lib/delivery/qa_handoff_cli.py", "run"], ["helper", "--project", str(self.root),
                     "lib/prototype/feedback_cli.py", "prepare-delivery"], ["selected-skills", "query"]):
            self.assertFalse(harness_cli.pm_source_command(self.root, tail))
            self.native("Bash", command=shlex.join([*source, *tail]))

    def test_exact_live_document_scope_and_independent_report(self):
        digest = self.docs.accepted()
        self.plan("accepted")
        topic = delivery_fixtures.TOPIC
        self.native("Write", file_path=topic)
        with self.assertRaises(TaskGraphError):
            self.check("document", "export", topic)
        with self.assertRaisesRegex(TaskGraphError, "accepted.*--compact session-view"):
            self.check("report", "export")
        body = dict(id="export", **self.docs.projection)
        flow.change(self.root, self.pm, "documents", body)
        self.assertIsNone(self.check("document", "export", topic)["before"])
        self.assertIsNone(self.invoke("Write", file_path=topic))
        self.assertIsNone(self.invoke("Edit", file_path=str(self.docs.index)))
        for name in ("orders", "docs/unrelated.md", "docs/plans/../PROJECT.md", "docs/ARCHITECTURE.md"):
            self.native("Write", file_path=name)
            with self.assertRaises(TaskGraphError):
                self.check("document", "export", name)
        final = (delivery_fixtures.DRAFT.replace("版本: none", "版本: v1") + "\n## 验收结果与当前已交付行为\n订单可导出。\n"
                 + "\n## 批准依据与必要证据\n- 批准依据: " + self.docs.task["approval"]["digest"] + "\n- 验收证据: " + digest + "\n")
        self.docs.topic.write_text(final)
        self.native("Write", file_path=topic)
        self.assertIsNone(self.invoke("Edit", file_path=str(self.docs.index)))
        self.docs.index.write_text("# 项目\n## 主题目录\n- [导出](plans/export.md)\n")
        self.native("Edit", file_path=str(self.docs.index))
        flow.change(self.root, self.pm, "close", body)
        self.assertEqual(self.check("report", "export")["status"], "closed")
        self.assertEqual(write_guard.view(self.root), [])
        self.docs.source.write_text("changed")
        with self.assertRaisesRegex(TaskGraphError, "evidence is no longer current"):
            self.check("report", "export")

    def test_missing_guard_or_current_review_denies_document_preflight(self):
        self.docs.accepted()
        self.plan("accepted")
        flow.change(self.root, self.pm, "documents", dict(id="export", **self.docs.projection))
        path = str(self.docs.index)
        self.docs.source.write_text("drift")
        self.native("Edit", file_path=path)
        with self.assertRaises(TaskGraphError):
            self.check("document", "export", "docs/PROJECT.md")
        self.docs.source.write_text("verified")
        self.assertIsNone(self.invoke("Edit", file_path=path))
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            del state["tasks"]["export"]["document_generation"]
            save()
        self.native("Edit", file_path=path)
        with self.assertRaises(TaskGraphError):
            self.check("document", "export", "docs/PROJECT.md")

    def test_failed_close_allows_only_proven_correction_under_same_guard(self):
        self.docs.accepted()
        self.plan("accepted")
        body = dict(id="export", **self.docs.projection)
        flow.change(self.root, self.pm, "documents", body)
        path = self.docs.index
        name = path.relative_to(self.root).as_posix()
        preflight = self.check("document", "export", name)
        command = shlex.join(["/bin/bash", "-p", str(self.entry / "plugins/xy-harness"), "read",
                              "--session-data", str(self.record), "--pm-id", self.pm,
                              "session-pm-check", "document", "export", name])
        folder = self.projects / "project"
        folder.mkdir(parents=True)
        log = folder / (self.pm[7:] + ".jsonl")
        def tool(name, args, result):
            cid = str(uuid4())
            def event(role, block, **kwargs):
                return dict(sessionId=self.pm[7:], cwd=str(self.root), isSidechain=False, type=role,
                            message=dict(role=role, content=[block]), **kwargs)
            with log.open("a") as output:
                print(json.dumps(event("assistant", dict(type="tool_use", id=cid, name=name, input=args),
                                       uuid=cid)), file=output)
                print(json.dumps(event("user", dict(type="tool_result", tool_use_id=cid, is_error=False),
                                       parentUuid=cid, uuid=str(uuid4()), toolUseResult=result)), file=output)
        tool("Bash", dict(command=command), dict(stdout=json.dumps(preflight)))
        original = path.read_text()
        path.write_text("incomplete")
        with self.assertRaises(TaskGraphError):
            flow.change(self.root, self.pm, "close", body)
        self.native("Write", file_path=str(path))
        tool("Write", dict(file_path=str(path), content="incomplete"),
             dict(filePath=str(path), content="incomplete", originalFile=original))
        self.assertIsNone(self.invoke("Write", file_path=str(path)))
        self.assertEqual(self.check("document", "export", name)["document_generation"], preflight["document_generation"])
        path.write_text("user change")
        self.native("Write", file_path=str(path))
        with self.assertRaises(TaskGraphError):
            self.check("document", "export", name)

    def test_codex_only_original_checked_add_under_current_guard_can_be_corrected(self):
        owner, turn = str(uuid4()), str(uuid4())
        self.pm = "codex:" + owner
        task = self.docs.task
        task["approval"] = flow.session_inception._snapshot(self.root, self.pm, task["approval"]["scope"])
        task["approval"].update(key="user", event=dict(current="user"))
        self.docs.accepted()
        self.plan("accepted")
        body = dict(id="export", **self.docs.projection)
        flow.change(self.root, self.pm, "documents", body)
        name, path = delivery_fixtures.TOPIC, self.docs.topic
        args = ["document", "export", name]
        def check():
            return session_pm.check(self.root, self.pm, args)
        before = check()
        command = shlex.join(["/bin/bash", "-p", str(self.entry / "plugins/xy-harness"), "read",
                              "--session-data", str(self.record), "session-pm-check", *args])
        sessions = self.projects / "sessions"
        self.enterContext(patch.object(session_pm.host_events.native, "_codex_sessions", return_value=sessions))
        parent = sessions / "2026/12/23" / f"rollout-2026-12-23T16-00-33-{owner}.jsonl"
        parent.parent.mkdir(parents=True)
        index = self.docs.index
        content = "待修正\n\n"
        path.write_text(content)
        index.write_text(index.read_text() + "- [导出](plans/export.md)\n")
        patch_text = (f"*** Begin Patch\n*** Add File: {path}\n+待修正\n+\n*** Update File: {index}\n"
                      "@@\n ## 主题目录\n+- [导出](plans/export.md)\n*** End Patch")
        call = dict(type="custom_tool_call", name="exec", status="completed",
                    input="text(await tools.apply_patch(" + json.dumps(patch_text) + "));\n")
        execution = dict(type="CommandExecution", id="check", cwd=str(self.root), source="unified_exec_startup",
                         command=["/bin/zsh", "-lc", command], status="completed", exit_code=0,
                         aggregated_output=json.dumps(before))
        change = dict(type="FileChange", id="patch", status="completed", stderr="",
                      stdout=f"Success. Updated the following files:\nA {path}\nM {index}\n",
                      changes={str(path): dict(type="add", content=content),
                               str(index): dict(type="update", move_path=None,
                                                unified_diff="@@ -2 +2,2 @@\n ## 主题目录\n+- [导出](plans/export.md)\n")})

        def publish(command_item=execution, invocation=call, result=change, **updates):
            rows = [dict(type="session_meta", payload=dict(id=owner, cwd=str(self.root), source="cli")),
                    dict(type="event_msg", payload=dict(type="item_completed", thread_id=owner, turn_id=turn,
                                                        started_at_ms=2, completed_at_ms=4, item=command_item)),
                    dict(type="response_item", payload=invocation), dict(type="token_usage_record"),
                    dict(type="event_msg", payload=dict(dict(type="item_completed", thread_id=owner,
                         turn_id=turn, started_at_ms=5, completed_at_ms=7, item=result), **updates))]
            parent.write_text("".join(json.dumps(row) + "\n" for row in rows))
        for invalid in (
                dict(command_item=dict(execution, exit_code=1)),
                dict(command_item=dict(execution, cwd=self.root.as_uri() + "/other")),
                dict(command_item=dict(execution, cwd=self.root.as_uri().replace("file://", "file://other"))),
                dict(command_item=dict(execution, command=["/bin/zsh", "-lc", "echo " + json.dumps(before)])),
                dict(command_item=dict(execution, aggregated_output=json.dumps(dict(before, document_generation="old")))),
                dict(invocation=dict(call, input="text('extra');" + call["input"])),
                dict(invocation=dict(call, input=call["input"].replace("*** Begin", "*** Delete"))),
                dict(result=dict(change, status="failed")), dict(result=dict(change, type="Message")),
                dict(turn_id="other"), dict(thread_id="other"), dict(started_at_ms=2)):
            publish(**invalid)
            with self.subTest(invalid=invalid.keys()), self.assertRaises(TaskGraphError):
                check()
        publish()
        with self.assertRaises(TaskGraphError):
            flow.change(self.root, self.pm, "close", body)
        self.assertEqual(check(), dict(before, before=flow.records.digest(content.encode())))
        publish(command_item=dict(execution, cwd=self.root.as_uri()))
        self.assertEqual(check(), dict(before, before=flow.records.digest(content.encode())))
        # Multi-segment Codex rollouts remain verifiable without ambiguous-log failure.
        earlier = sessions / "2026/12/22" / f"rollout-2026-12-22T09-00-00-{owner}.jsonl"
        earlier.parent.mkdir(parents=True, exist_ok=True)
        earlier.write_text(json.dumps(dict(type="session_meta", payload=dict(id=owner, cwd=str(self.root), source="cli"))) + "\n")
        self.assertEqual(check(), dict(before, before=flow.records.digest(content.encode())))
        earlier.unlink()
        with self.assertRaises(TaskGraphError):
            session_pm.check(self.root, self.pm, ["document", "export", "docs/PROJECT.md"])
        path.write_text(content.rstrip() + "\n")
        with self.assertRaises(TaskGraphError):
            check()
        self.assertFalse(write_guard.view(self.root))

    def test_native_evidence_file_tools_do_not_certify_a_receipt(self):
        self.plan("reviewing", binding=dict(self.binding, agent="audit"))
        call = dict(type="assistant", message=dict(content=[dict(type="tool_use", name="Bash", id="c",
                                                                 input=dict(command="cat orders"))]))
        result = dict(type="user", message=dict(content=[dict(type="tool_result", tool_use_id="c", is_error=False)]))
        text = "\n".join(map(json.dumps, [call, result]))
        path = ".awf/evidence/" + self.binding["marker"] + "-0.jsonl"
        with patch.object(flow.session_native, "_claude", return_value=([], [call, result], [])):
            self.assertIsNone(self.invoke("Write", file_path=path, content=text))
            self.native("Write", file_path=path, content=text.replace("cat orders", "run tests"))
            self.native("Write", file_path=path, content=text.replace("false", "true"))
            self.native("Write", file_path=path.replace("-0", "-1"), content=text)
            (self.root / path).parent.mkdir(parents=True)
            (self.root / path).write_text("prior")
            self.native("Write", file_path=path, content=text)

    def test_parent_log_exceeding_64_mib_streams_with_base64_compaction_and_keeps_permission_check(self):
        log = self.projects / "large-parent.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        image_payload = "A" * (1024 * 1024)
        codex_row = (json.dumps(dict(
            type="response_item",
            payload=dict(
                type="function_call_output",
                call_id="call_img",
                output=[dict(type="input_image", image_url="data:image/jpeg;base64," + image_payload)],
            ),
        )) + "\n").encode("utf-8")
        claude_row = (json.dumps(dict(
            type="user",
            message=dict(
                role="user",
                content=[dict(
                    type="tool_result",
                    tool_use_id="toolu_img",
                    content=[dict(type="image", source=dict(type="base64", media_type="image/png", data=image_payload))],
                )],
            ),
        )) + "\n").encode("utf-8")
        marker_row = (json.dumps(dict(type="marker", id="tail-ok")) + "\n").encode("utf-8")
        with open(log, "wb") as handle:
            for _ in range(33):
                handle.write(codex_row)
                handle.write(claude_row)
            handle.write(marker_row)
        log.chmod(0o600)
        self.assertGreater(log.stat().st_size, 64 * 1024 * 1024)
        found = session_pm.host_events._native_events(
            log,
            lambda _, row: row.get("id") if row.get("type") == "marker" else None,
            source="parent",
        )
        self.assertEqual(["tail-ok"], found)
        # World/group-writable logs are still rejected.
        log.chmod(0o622)
        with self.assertRaisesRegex(TaskGraphError, "writable by other accounts"):
            session_pm.host_events._native_events(log, lambda _, row: None, source="parent")

    def test_verify_native_pm_session_validates_codex_rollout_and_rejects_subagents(self):
        owner = str(uuid4())
        fake_home = self.projects / "fake-home"
        rollout = fake_home / ".codex" / "sessions" / "2026" / "12" / "26" / f"rollout-2026-12-26T10-00-00-{owner}.jsonl"
        rollout.parent.mkdir(parents=True)
        fake_pw = type("PW", (), {"pw_dir": str(fake_home)})()
        with patch.object(session_pm.host_events.pwd, "getpwuid", return_value=fake_pw):
            rollout.write_text(json.dumps({"type": "session_meta", "payload": {
                "id": owner, "cwd": str(self.root), "source": "vscode",
            }}) + "\n", encoding="utf-8")
            rollout.chmod(0o600)
            self.assertTrue(native_evidence.verify_pm_session("codex", owner, self.root))
            # Long metadata and resumed segments use the same record reader as authorization.
            segment = rollout.with_name(f"{rollout.stem}_{uuid4()}.jsonl")
            header = json.loads(rollout.read_text())
            header["payload"]["instructions"] = "x" * 70000
            segment.write_text(json.dumps(header) + "\n")
            self.assertTrue(native_evidence.verify_pm_session("codex", owner, self.root))
            header["payload"]["cwd"] = str(self.root.parent)
            segment.write_text(json.dumps(header) + "\n")
            self.assertFalse(native_evidence.verify_pm_session("codex", owner, self.root))
            segment.unlink()
            # Subagent rollout is rejected.
            rollout.write_text(json.dumps({"type": "session_meta", "payload": {
                "id": owner, "cwd": str(self.root), "source": {"subagent": {"thread_spawn": {}}},
            }}) + "\n", encoding="utf-8")
            self.assertFalse(native_evidence.verify_pm_session("codex", owner, self.root))
            # Different project cwd is rejected.
            rollout.write_text(json.dumps({"type": "session_meta", "payload": {
                "id": owner, "cwd": str(self.root.parent), "source": "cli",
            }}) + "\n", encoding="utf-8")
            self.assertFalse(native_evidence.verify_pm_session("codex", owner, self.root))
            # Group/world-writable rollout is rejected.
            rollout.write_text(json.dumps({"type": "session_meta", "payload": {
                "id": owner, "cwd": str(self.root), "source": "cli",
            }}) + "\n", encoding="utf-8")
            rollout.chmod(0o622)
            self.assertFalse(native_evidence.verify_pm_session("codex", owner, self.root))

    def test_rebind_requires_one_claude_parent_and_physical_project(self):
        owner = str(uuid4())
        path = self.projects / "original" / f"{owner}.jsonl"
        path.parent.mkdir(parents=True)
        row = dict(type="user", sessionId=owner, isSidechain=False, cwd=str(self.root),
                   entrypoint="cli", userType="external", message=dict(role="user", content="继续"))
        path.write_text(json.dumps(row) + "\n")
        self.assertTrue(native_evidence.verify_pm_session("claude", owner, self.root))
        other = self.projects / "duplicate" / path.name
        other.parent.mkdir()
        other.write_bytes(path.read_bytes())
        self.assertFalse(native_evidence.verify_pm_session("claude", owner, self.root))
        other.unlink()
        escape = self.root / "outside"
        escape.symlink_to(self.projects, target_is_directory=True)
        for change in (dict(cwd=str(escape)), dict(isSidechain=True), dict(entrypoint="sdk")):
            path.write_text(json.dumps(dict(row, **change)) + "\n")
            self.assertFalse(native_evidence.verify_pm_session("claude", owner, self.root))
