"""Host permissions, PM history and verified document receipts with private temporary state."""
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
from lib.hosts import host_events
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
        for args in (["xy-playwright", "open"], [*self.prefix, "lib/delivery/qa_handoff_cli.py", "run"],
                     [*self.prefix, "lib/prototype/feedback_cli.py", "prepare-delivery"], ["selected-skills", "query"]):
            self.assertFalse(harness_cli.pm_source_command(self.root, args))


class SessionPMTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.entry = home / "Claude's $(false) plugin"
        self.record = home / "record file"
        self.enterContext(patch.object(flow, "user_storage_root", return_value=home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=home / "guards"))
        self.enterContext(patch.object(source_pack, "SESSION_ENTRY", self.entry))
        self.projects = home / "projects"
        self.enterContext(patch.object(host_events, "_claude_projects", return_value=self.projects))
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

    def plan(self, status):
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["export"] = dict(self.docs.task, status=status)
            save()

    def test_native_tools_remain_with_host_and_cannot_change_pm_records(self):
        root = Path(__file__).resolve().parents[3]
        for path, events in (("platforms/codex/hooks/hooks.json", {"SessionStart", "Stop"}),
                             ("platforms/claude/hooks.json", {"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"})):
            self.assertEqual(events, set(json.loads((root / path).read_bytes())["hooks"]))

        pointer = flow.location(self.root, self.pm) / "plan.json"
        for status in (None, "starting", "reviewing", "stopping", "failed"):
            if status:
                self.plan(status)
            before = pointer.read_bytes() if status else None
            for tool, args in (("Read", dict(file_path="orders")), ("Bash", dict(command="cat orders | head")),
                               ("Write", dict(file_path="orders", content="PM")), ("Edit", dict(file_path="docs/PROJECT.md")),
                               ("Agent", dict(subagent_type="xy-workflow:xy-qa")), ("ToolSearch", dict(query="select:SendMessage")),
                               ("SendMessage", dict(to="audit", message="start")), ("TaskStop", dict(task_id="audit")),
                               ("Skill", dict(skill="xy-workflow:xy-qa-review")), ("mcp__playwright__browser_navigate", {})):
                with self.subTest(status=status, tool=tool):
                    event = dict(hook_event_name="PreToolUse", session_id=self.pm[7:], cwd=str(self.root),
                                 agent_type=hook.PM_AGENT, tool_name=tool, tool_input=args)
                    self.assertIsNone(hook.hook_output(event))
            self.assertEqual(before, pointer.read_bytes() if pointer.exists() else None)
            self.assertEqual("baseline", self.docs.source.read_text())
        self.locator.assert_not_called()

    def check(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(harness_cli.main(self.root, {"host": "claude"}, "read",
                                              ["session-pm-check", *args]), 0)
        return json.loads(output.getvalue())

    def test_pm_check_does_not_report_unfinished_work_or_run_tools(self):
        for status in (None, "queued", "failed", "paused", "cancelled", "awaiting_qa", "starting"):
            if status:
                self.plan(status)
            for action in ("test", "qa", "browser", "takeover", "report"):
                with self.subTest(status=status, action=action), self.assertRaises(TaskGraphError):
                    self.check(action, "export")

    def test_literal_payload_validation_is_separate_from_native_shell(self):
        prefix = ["/bin/bash", "-p", str(self.entry / "plugins/xy-harness")]
        args = ["--session-data", str(self.record), "--pm-id", self.pm]
        read = shlex.join([*prefix, "read", *args, "session-view"])
        write = shlex.join([*prefix, "write", *args, "session-visual"])
        self.entry.mkdir()
        (self.entry / "sources.json").write_text("{}")
        generated = harness_cli.session_command(self.entry, "claude", self.pm, "session-view", session_project=self.root)
        self.assertEqual(generated, read)
        self.locator.assert_called_with(self.entry, "claude", self.pm, self.root, publish=True)
        payload = """ <<'XY_JSON'
{"id":"export","phase":"prepare","plan":"docs/plans/export.md"}
XY_JSON"""
        inline = write + " " + shlex.quote(payload.splitlines()[1])
        self.assertEqual(harness_cli.claude_invocation(write + payload), harness_cli.claude_invocation(inline))
        for bad in ("NaN", "Infinity", "-Infinity", "1e999"):
            with self.assertRaises(ValueError):
                harness_cli.session_payload(('{"value":' + bad + '}').encode())
        for bad in ('{"id":"a","id":"b"}', '[]', '{"a":', '{} {}'):
            with self.assertRaises(ValueError):
                harness_cli.session_payload(bad.encode())
        # A document receipt must identify a literal Harness invocation.
        for tail in ("; true", " | cat", " > out", " $(pwd)", " &", " < input"):
            with self.assertRaises(ValueError):
                harness_cli.claude_invocation(inline + tail)

    def test_exact_live_document_scope_and_independent_report(self):
        digest = self.docs.accepted()
        self.plan("accepted")
        topic = delivery_fixtures.TOPIC
        with self.assertRaises(TaskGraphError):
            self.check("document", "export", topic)
        with self.assertRaisesRegex(TaskGraphError, "accepted.*--compact session-view"):
            self.check("report", "export")
        body = dict(id="export", **self.docs.projection)
        flow.change(self.root, self.pm, "documents", body)
        self.assertIsNone(self.check("document", "export", topic)["before"])
        for name in ("orders", "docs/unrelated.md", "docs/plans/../PROJECT.md", "docs/ARCHITECTURE.md"):
            with self.assertRaises(TaskGraphError):
                self.check("document", "export", name)
        final = (delivery_fixtures.DRAFT.replace("版本: none", "版本: v1") + "\n## 验收结果与当前已交付行为\n订单可导出。\n"
                 + "\n## 批准依据与必要证据\n- 批准依据: " + self.docs.task["approval"]["digest"] + "\n- 验收证据: " + digest + "\n")
        self.docs.topic.write_text(final)
        self.docs.index.write_text("# 项目\n## 主题目录\n- [导出](plans/export.md)\n")
        flow.change(self.root, self.pm, "close", body)
        report = self.check("report", "export")
        self.assertEqual("closed", report["status"])
        self.assertEqual(write_guard.view(self.root), [])
        self.docs.source.write_text("changed")
        self.assertEqual(report, self.check("report", "export"))
        self.assertEqual("closed", flow.view(self.root, self.pm)["tasks"][0]["status"])
        self.assertEqual("recheck_required", flow.view(self.root, self.pm, recheck=True)["tasks"][0]["status"])
        with self.assertRaisesRegex(TaskGraphError, "evidence is no longer current"):
            session_pm.check(self.root, self.pm, ["report", "export"], recheck=True)

    def test_missing_generation_or_stale_review_denies_document_preflight(self):
        self.docs.accepted()
        self.plan("accepted")
        flow.change(self.root, self.pm, "documents", dict(id="export", **self.docs.projection))
        self.docs.source.write_text("drift")
        with self.assertRaises(TaskGraphError):
            self.check("document", "export", "docs/PROJECT.md")
        self.docs.source.write_text("verified")
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            del state["tasks"]["export"]["document_generation"]
            save()
        with self.assertRaises(TaskGraphError):
            self.check("document", "export", "docs/PROJECT.md")

    def test_failed_close_allows_only_proven_correction_under_same_generation(self):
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
        with self.assertRaisesRegex(TaskGraphError, "document changed"):
            self.check("document", "export", name)
        tool("Write", dict(file_path=str(path), content="incomplete"),
             dict(filePath=str(path), content="incomplete", originalFile=original))
        self.assertEqual(self.check("document", "export", name)["document_generation"], preflight["document_generation"])
        path.write_text("user change")
        with self.assertRaises(TaskGraphError):
            self.check("document", "export", name)

    def test_codex_only_original_checked_add_under_current_generation_can_be_corrected(self):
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
        self.enterContext(patch.object(host_events, "_codex_sessions", return_value=sessions))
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

    def test_document_preflight_requires_original_independent_qa_receipt(self):
        self.docs.accepted()
        self.plan("accepted")
        flow.change(self.root, self.pm, "documents", dict(id="export", **self.docs.projection))
        args = ("document", "export", delivery_fixtures.TOPIC)
        original = self.check(*args)
        receipt, = self.docs.task["review"]["runs"]
        path = self.root / receipt["path"]
        body = path.read_bytes()
        path.write_bytes((self.root / "author.jsonl").read_bytes())
        with self.assertRaises(TaskGraphError):
            self.check(*args)
        path.write_bytes(body)
        self.assertEqual(original, self.check(*args))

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
        found = host_events._native_events(
            log,
            lambda _, row: row.get("id") if row.get("type") == "marker" else None,
            source="parent",
        )
        self.assertEqual(["tail-ok"], found)
        # World/group-writable logs are still rejected.
        log.chmod(0o622)
        with self.assertRaisesRegex(TaskGraphError, "writable by other accounts"):
            host_events._native_events(log, lambda _, row: None, source="parent")

    def test_verify_native_pm_session_validates_codex_rollout_and_rejects_subagents(self):
        owner = str(uuid4())
        fake_home = self.projects / "fake-home"
        rollout = fake_home / ".codex" / "sessions" / "2026" / "12" / "26" / f"rollout-2026-12-26T10-00-00-{owner}.jsonl"
        rollout.parent.mkdir(parents=True)
        fake_pw = type("PW", (), {"pw_dir": str(fake_home)})()
        with patch.object(host_events.pwd, "getpwuid", return_value=fake_pw):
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
