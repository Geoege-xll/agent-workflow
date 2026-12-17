"""MCP 的容量负控与真实 stdio 握手；所有状态均放在临时目录。"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from native_config.console.lifecycle import read_connection
from native_config.mcp import MAX_LINE, McpSession, run_stdio
from native_config.plugin_ui import AGY_EXTENSION, APP_EXTENSION, APP_MIME, APP_RESOURCE
from native_config.transport import ROOT

AGENT_ID = "agent_" + "a" * 64
OPENED = {"url": "http://127.0.0.1:1234/?ticket=synthetic-query-marker#token=synthetic-fragment-marker",
          "token": "synthetic-field-marker", "reused": False,
          "protocol_version": 2, "service_version": "0.1.0-alpha.1"}


def initialize(request_id=1, version="2025-11-25", capabilities=None):
    return {"jsonrpc": "2.0", "id": request_id, "method": "initialize", "params": {
        "protocolVersion": version, "capabilities": capabilities or {},
        "clientInfo": {"name": "test-client", "version": "1"}}}


class FakeService:
    def context(self, host, scope="global", project=None):
        if host == "claude":
            raise ValueError("机密路径 /private/user/secret")
        return {"host": host, "scope": scope, "project": project, "roles": []}

    def resolve_subagent(self, host, role, project=None):
        if host == "antigravity":
            raise RuntimeError("机密路径 /private/user/secret")
        return {"role": role, "dispatch": {}, "dispatch_ready": False,
                "blocked_reason": "unknown_client_version", "runtime_verified": False}


class McpProtocolTest(unittest.TestCase):
    def setUp(self):
        self.session = McpSession(FakeService(), data_dir=Path("/tmp/unused-mcp-data"),
                                  version="0.1.0-alpha.1", console_opener=lambda *_args, **_kwargs: OPENED)

    def ready(self):
        result = self.session.handle(initialize())
        self.assertEqual(result["result"]["protocolVersion"], "2025-11-25")
        self.assertIsNone(self.session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def call(self, name, arguments=None):
        return self.session.handle({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {
            "name": name, "arguments": arguments or {}}})

    def test_lifecycle_notifications_ping_unknown_and_parameter_controls(self):
        self.assertEqual(self.call("get_model_preferences")["error"]["code"], -32002)
        self.assertEqual(self.session.handle({"jsonrpc": "2.0", "id": 0, "method": "ping"})["result"], {})
        self.ready()
        self.assertIsNone(self.session.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}}))
        self.assertIsNone(self.session.handle({"jsonrpc": "2.0", "method": "notifications/unknown"}))
        self.assertEqual(self.session.handle({"jsonrpc": "2.0", "id": 4, "method": "arbitrary/exec"})["error"]["code"], -32601)
        self.assertEqual(self.call("run_command", {"command": "whoami"})["error"]["code"], -32602)
        for name, arguments in (("get_model_preferences", {"scope": ["project"]}),
                                ("get_model_preferences", {"home": "/tmp/other-home"}),
                                ("get_model_preferences", {"project": "relative"}),
                                ("resolve_subagent", {"role": ""}),
                                ("resolve_subagent", {"role": AGENT_ID, "command": "whoami"}),
                                ("open_console", {"open_browser": "true"})):
            self.assertEqual(self.call(name, arguments)["error"]["code"], -32602)

    def test_three_tools_preserve_structured_result_and_redact_errors(self):
        self.ready()
        listed = self.session.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": {}}})["result"]["tools"]
        self.assertEqual({tool["name"] for tool in listed}, {"get_model_preferences", "resolve_subagent", "open_console"})
        self.assertTrue(all(tool["inputSchema"]["additionalProperties"] is False for tool in listed))
        resolved = self.call("resolve_subagent", {"role": AGENT_ID})["result"]
        self.assertFalse(resolved["isError"])
        self.assertFalse(resolved["structuredContent"]["dispatch_ready"])
        self.assertIn("blocked_reason", resolved["structuredContent"])
        self.assertEqual(json.loads(resolved["content"][0]["text"]), resolved["structuredContent"])
        opened = self.call("open_console")["result"]
        self.assertFalse(opened["isError"])
        self.assertEqual(opened["structuredContent"], {"url": "http://127.0.0.1:1234/", "reused": False,
                                                       "protocol_version": 2, "service_version": "0.1.0-alpha.1"})
        self.assertEqual(json.loads(opened["content"][0]["text"]), opened["structuredContent"])
        self.assertNotIn("synthetic-", json.dumps(opened))
        for name, arguments in (("get_model_preferences", {"host": "claude"}),
                                ("resolve_subagent", {"host": "antigravity", "role": AGENT_ID})):
            result = self.call(name, arguments)["result"]
            self.assertTrue(result["isError"])
            self.assertNotIn("secret", json.dumps(result))
            self.assertNotIn("机密", json.dumps(result, ensure_ascii=False))

    def test_existing_readonly_query_projects_actual_dispatch_preferences(self):
        from native_config import ModelService
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw).resolve()
            service = ModelService(home / "state", home)
            before = service.context("codex")
            plan = service.preview({"host": "codex", "revision": before["revision"],
                                    "dispatch_preferences": {"edits": {"*": {"model": "gpt-6", "effort": "high"}}}})
            self.assertTrue(service.apply(plan["preview_id"])["saved"])
            self.session.service = service
            self.ready()
            result = self.call("get_model_preferences")["result"]
            self.assertFalse(result["isError"])
            self.assertRegex(result["structuredContent"]["catalog_source_stamp"], r"^[0-9a-f]{64}$")
            preferences = result["structuredContent"]["dispatch_preferences"]
            self.assertEqual(preferences["targets"][0]["effective"], {"model": "gpt-6", "effort": "high"})
            self.assertFalse(preferences["runtime_verified"])
            self.assertFalse((home / "state").exists())

    def test_console_keeps_startup_preparation_identity(self):
        from native_config import ModelService
        from native_config.console.lifecycle import configuration_identity
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw).resolve()
            # 即使指定来源暂不可用，物理路径仍属于配置身份，打开页面不能改选其他服务。
            service = ModelService(home / "state", home, preparation_source=home / "plugin")
            def opener(data_dir, host, project, *, home, open_browser, preparation_source=None):
                opened_service = ModelService(data_dir, home, preparation_source=preparation_source)
                self.assertEqual(configuration_identity(opened_service), configuration_identity(service))
                return OPENED
            self.session = McpSession(service, data_dir=service.data_dir, home=home,
                                      version="test", console_opener=opener)
            self.ready()
            self.assertFalse(self.call("open_console")["result"]["isError"])

    def test_console_open_browser_failure_keeps_public_status_and_private_launch(self):
        from native_config import ModelService
        with tempfile.TemporaryDirectory() as raw:
            home = Path(raw).resolve()
            service = ModelService(home / "state", home)
            self.session = McpSession(service, data_dir=service.data_dir, home=home, version="test")
            self.ready()
            secret = "synthetic-browser-marker"
            record = {"port": 43210, "token": secret, "protocol_version": 2, "service_version": "0.1.0-alpha.1"}
            for browser_outcome in (True, False, RuntimeError(secret)):
                with self.subTest(browser_outcome=browser_outcome), \
                        mock.patch("native_config.console.lifecycle.reusable_connection", return_value=record), \
                        mock.patch("native_config.console.lifecycle.webbrowser.open", return_value=browser_outcome is True,
                                   side_effect=browser_outcome if isinstance(browser_outcome, Exception) else None) as browser:
                    result = self.call("open_console", {"open_browser": True})["result"]
                    browser.assert_called_once_with(f"http://127.0.0.1:43210/#token={secret}&host=codex")
                    self.assertFalse(result["isError"])
                    public = result["structuredContent"]
                    self.assertEqual(public["url"], "http://127.0.0.1:43210/")
                    self.assertIs(public["browser_opened"], browser_outcome is True)
                    self.assertEqual(json.loads(result["content"][0]["text"]), public)
                    self.assertNotIn(secret, json.dumps(result))

    def test_version_negotiation_and_malformed_json_capacity_recovery(self):
        negotiated = self.session.handle(initialize(version="2099-01-01"))["result"]
        self.assertEqual(negotiated["protocolVersion"], "2025-11-25")
        messages = [b"{bad\n", b"x" * (MAX_LINE + 100) + b"\n", b"[]\n",
                    b'{"jsonrpc":"2.0","jsonrpc":"2.0","id":1,"method":"ping"}\n',
                    b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}\n',
                    b'{"jsonrpc":"2.0","id":1e999,"method":"ping"}\n',
                    b'{"jsonrpc":"2.0","id":9,"method":"ping"}\n']
        output = io.BytesIO()
        self.assertEqual(run_stdio(FakeService(), data_dir=Path("/tmp/unused"), input_stream=io.BytesIO(b"".join(messages)),
                                   output_stream=output, version="0.1.0-alpha.1", console_opener=lambda *_args, **_kw: {}), 0)
        results = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([value["error"]["code"] for value in results[:-1]], [-32700, -32600, -32600, -32700, -32700, -32700])
        self.assertEqual(results[-1], {"jsonrpc": "2.0", "id": 9, "result": {}})


class McpSubprocessTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temporary.name).resolve() / "model-data"
        self.project = Path(self.temporary.name).resolve() / "plain-project"
        self.project.mkdir()
        self.home = Path(self.temporary.name).resolve() / "home"
        self.home.mkdir()
        self.native_file = self.project / ".codex" / "agents" / "backend.toml"
        self.native_file.parent.mkdir(parents=True)
        self.native_before = (b'name = "backend"\ndescription = "test native agent"\n'
                              b'model = "gpt-old"\ndeveloper_instructions = "Keep native body"\n')
        self.native_file.write_bytes(self.native_before)
        self.children = []
        self.console_pid = None

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=5)
        if self.console_pid:
            try:
                os.kill(self.console_pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + 4
            while (self.data_dir / "console" / "connection.json").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
        self.temporary.cleanup()

    def start(self, *, host="codex", plugin_ui=False, capabilities=None, bound=True, version="2025-11-25"):
        command = [sys.executable, "-B", str(ROOT / "scripts" / "agent_config.py"), "mcp",
                   "--data-dir", str(self.data_dir), "--home", str(self.home), "--host", host]
        if bound:
            command.extend(("--project", str(self.project)))
        if plugin_ui:
            command.append("--plugin-ui")
        child = subprocess.Popen(command,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 cwd=self.temporary.name)
        self.children.append(child)
        self.send(child, initialize(version=version, capabilities=capabilities))
        result = self.read(child)
        self.assertEqual(result["result"]["protocolVersion"], version)
        self.assertEqual("resources" in result["result"]["capabilities"],
                         plugin_ui and host != "claude" and APP_MIME in
                         (capabilities or {}).get("extensions", {}).get(APP_EXTENSION, {}).get("mimeTypes", []))
        self.send(child, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        return child

    def test_stdio_startup_does_not_load_the_http_adapter(self):
        entry = ("import sys\nfrom native_config.cli import main\nresult = main(sys.argv[1:])\n"
                 "assert 'native_config.server' not in sys.modules\n"
                 "assert 'http.server' not in sys.modules\nraise SystemExit(result)")
        result = subprocess.run([sys.executable, "-B", "-c", entry, "mcp",
                                 "--data-dir", str(self.data_dir), "--home", str(self.home)], cwd=ROOT,
                                input=json.dumps(initialize()).encode() + b"\n", capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout)["result"]["protocolVersion"], "2025-11-25")

    def send(self, child, message):
        child.stdin.write(json.dumps(message).encode() + b"\n")
        child.stdin.flush()

    def read(self, child):
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(8), "MCP 未返回 JSON-RPC")
        line = child.stdout.readline()
        self.assertTrue(line, child.stderr.read().decode() if child.poll() is not None else "MCP 无响应")
        return json.loads(line)

    def call(self, child, name, arguments=None, request_id=3):
        self.send(child, {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {
            "name": name, "arguments": arguments or {}}})
        return self.read(child)

    def request(self, child, method, params=None, request_id=2):
        self.send(child, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        return self.read(child)

    def answer_host(self, child, request, reply):
        self.send(child, {"jsonrpc": "2.0", "id": request["id"], "result": reply})
        return self.read(child)

    @staticmethod
    def app_capabilities(**entries):
        return {"extensions": {APP_EXTENSION: {"mimeTypes": [APP_MIME]}, **entries}}

    def assert_tool_error(self, response, code):
        self.assertTrue(response["result"]["isError"], response)
        self.assertEqual(response["result"]["structuredContent"]["error"]["code"], code, response)

    def test_app_management_is_private_and_cannot_choose_another_project(self):
        child = self.start(plugin_ui=True, capabilities=self.app_capabilities())
        for tool in ("task_view", "version_view", "version_rollback"):
            self.assertEqual(self.call(child, tool, {"project": str(self.project)})["error"]["code"], -32602)
            reply = self.call(child, tool, {"scope": "project"})["result"]
            view = reply.pop("_meta")["management"]
            self.assertEqual(view["status"], "blocked" if tool == "version_rollback" else "unavailable")
            self.assertNotIn("structuredContent", reply)
            self.assertNotIn(str(self.project), json.dumps(reply))

    def test_claude_native_management_refresh_close_without_plugin(self):
        child = self.start(host="claude", plugin_ui=True, capabilities={"elicitation": {"form": {}}})
        for scope in ("tasks", "versions"):
            step = self.call(child, "open_model_settings")
            for key, value in (("scope", scope), ("action", "refresh"), ("action", "close")):
                self.assertEqual(step["method"], "elicitation/create")
                step = self.answer_host(child, step, {"action": "accept", "content": {key: value}})
            self.assertFalse(step["result"]["isError"])
            self.assertNotIn(str(self.project), json.dumps(step))
            self.assertNotIn("management", step["result"].get("_meta", {}))

    def test_plugin_app_scoped_preview_cancel_apply_readback_and_conflict(self):
        child = self.start(plugin_ui=True, capabilities={**self.app_capabilities(), "elicitation": {}})
        listed = self.request(child, "tools/list")["result"]["tools"]
        launch, *helpers = listed
        self.assertEqual(launch["name"], "open_model_settings")
        self.assertEqual(launch["_meta"]["ui"]["resourceUri"], APP_RESOURCE)
        self.assertNotIn(AGY_EXTENSION, launch["_meta"])
        self.assertEqual({tool["name"] for tool in helpers}, {"model_settings_context", "model_settings_catalog",
                                                            "model_settings_preview", "model_settings_apply",
                                                            "task_view", "version_view", "version_rollback"})
        self.assertTrue(all(tool["_meta"]["ui"]["visibility"] == ["app"] for tool in helpers))
        model_facing = self.call(child, "open_model_settings")["result"]
        self.assertFalse(model_facing["isError"])
        self.assertNotIn(str(self.project), json.dumps(model_facing))
        self.assertNotIn("structuredContent", model_facing)
        resources = self.request(child, "resources/list")["result"]["resources"]
        self.assertEqual([(row["uri"], row["mimeType"]) for row in resources], [(APP_RESOURCE, APP_MIME)])
        self.assertEqual(self.request(child, "resources/read", {"uri": "file:///tmp/not-a-resource"})["error"]["code"], -32602)
        view, = self.request(child, "resources/read", {"uri": APP_RESOURCE})["result"]["contents"]
        self.assertEqual(view["mimeType"], APP_MIME)
        self.assertIn('data-transport="mcp"', view["text"])
        context = self.call(child, "model_settings_context")["result"]["structuredContent"]
        self.assertEqual((context["scope"], context["project"]), ("project", str(self.project)))
        self.assertEqual(self.call(child, "model_settings_catalog", {"scope": "global"})["result"]["structuredContent"]["host"], "codex")
        role, = context["roles"]
        edit = {"revision": context["revision"], "edits": {role["role"]: {"model": "gpt-new"}}}
        cancelled = self.call(child, "model_settings_preview", edit)["result"]["structuredContent"]
        self.assertEqual(cancelled["changes"][0]["after"], "gpt-new")
        self.assertEqual(self.native_file.read_bytes(), self.native_before)
        self.assertFalse(self.data_dir.exists())
        second = self.start(plugin_ui=True, capabilities=self.app_capabilities())
        self.assert_tool_error(self.call(second, "model_settings_apply", {"preview_id": cancelled["preview_id"]}), "conflict")
        self.assertEqual(self.native_file.read_bytes(), self.native_before)
        self.assertEqual(self.call(child, "model_settings_context", {"project": str(self.project)})["error"]["code"], -32602)
        self.assertEqual(self.call(child, "model_settings_preview", {**edit, "workflow_activation": {}})["error"]["code"], -32602)
        self.assert_tool_error(self.call(child, "model_settings_preview", {"revision": context["revision"],
                               "dispatch_preferences": {"edits": {}, "reset": True}}), "invalid_request")
        accepted = self.call(child, "model_settings_preview", edit)["result"]["structuredContent"]
        self.assertNotEqual(accepted["preview_id"], cancelled["preview_id"])
        saved = self.call(child, "model_settings_apply", {"preview_id": accepted["preview_id"]})["result"]
        self.assertFalse(saved["isError"], saved)
        receipt = saved["structuredContent"]
        self.assertTrue(receipt["saved"])
        self.assertEqual(receipt["context"]["roles"][0]["overrides"], {"model": "gpt-new"})
        self.assertIn(b'model = "gpt-new"', self.native_file.read_bytes())
        self.assertIn(b'Keep native body', self.native_file.read_bytes())
        self.assertFalse(receipt["effect"]["runtime_verified"])
        self.assert_tool_error(self.call(child, "model_settings_apply", {"preview_id": accepted["preview_id"]}), "conflict")
        self.assert_tool_error(self.call(child, "model_settings_apply", {"preview_id": cancelled["preview_id"]}), "conflict")
        self.assert_tool_error(self.call(child, "model_settings_preview", edit), "conflict")
        self.assertFalse((self.data_dir / "console").exists())

    def test_plugin_app_verified_root_and_changed_root_deny_save(self):
        child = self.start(plugin_ui=True, bound=False, capabilities={**self.app_capabilities(), "roots": {}})
        roots = {"roots": [{"uri": self.project.as_uri()}]}
        exchange = self.call(child, "model_settings_context")
        self.assertEqual(exchange["method"], "roots/list")
        context = self.answer_host(child, exchange, roots)["result"]["structuredContent"]
        self.assertEqual(context["project"], str(self.project))
        exchange = self.call(child, "model_settings_preview", {"scope": "project", "revision": context["revision"],
                             "dispatch_preferences": {"edits": {"*": {"model": "gpt-project"}}, "reset": False}})
        preview = self.answer_host(child, exchange, roots)["result"]["structuredContent"]
        other_project = Path(self.temporary.name).resolve() / "other-project"
        other_project.mkdir()
        exchange = self.call(child, "model_settings_apply", {"preview_id": preview["preview_id"]})
        self.assert_tool_error(self.answer_host(child, exchange, {"roots": [{"uri": other_project.as_uri()}]}), "conflict")
        exchange = self.call(child, "model_settings_context")
        mixed_roots = {"roots": [roots["roots"][0], {"uri": other_project.as_uri()}]}
        global_context = self.answer_host(child, exchange, mixed_roots)["result"]["structuredContent"]
        self.assertEqual((global_context["scope"], global_context["project"]), ("global", None))
        exchange = self.call(child, "model_settings_context", {"scope": "project"})
        self.assert_tool_error(self.answer_host(child, exchange, mixed_roots), "project_unavailable")
        self.assertFalse((self.home / ".codex").exists())

    def test_plugin_capability_gate_and_antigravity_unsupported_effort(self):
        no_ui = self.start(host="antigravity", plugin_ui=True,
                           capabilities={"extensions": {APP_EXTENSION: {"mimeTypes": ["text/plain"]}}})
        tools = self.request(no_ui, "tools/list")["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], ["open_model_settings"])
        self.assert_tool_error(self.call(no_ui, "open_model_settings"), "host_ui_unavailable")
        self.assertEqual(self.call(no_ui, "model_settings_apply", {"preview_id": "unknown"})["error"]["code"], -32602)
        self.assertEqual(self.request(no_ui, "resources/read", {"uri": APP_RESOURCE})["error"]["code"], -32601)
        agy = self.start(host="antigravity", plugin_ui=True,
                         capabilities=self.app_capabilities(**{AGY_EXTENSION: {"entrypoints": ["global"]}}))
        launch = self.request(agy, "tools/list")["result"]["tools"][0]
        self.assertEqual(launch["_meta"][AGY_EXTENSION]["entrypoints"][0]["type"], "global")
        context = self.call(agy, "model_settings_context")["result"]["structuredContent"]
        self.assert_tool_error(self.call(agy, "model_settings_preview", {"revision": context["revision"],
                               "dispatch_preferences": {"edits": {"*": {"effort": None}}}}), "unsupported_field")
        preview = self.call(agy, "model_settings_preview", {"revision": context["revision"],
                            "dispatch_preferences": {"edits": {"*": {"model": "pro"}}}})["result"]["structuredContent"]
        saved = self.call(agy, "model_settings_apply", {"preview_id": preview["preview_id"]})["result"]["structuredContent"]
        self.assertTrue(saved["saved"])
        defaults = saved["context"]["dispatch_preferences"]["targets"][0]
        self.assertEqual(defaults["overrides"], {"model": "pro"})
        self.assertFalse(defaults["runtime_verified"])

    def native_forms_to_edit(self, child, scope, target_label, *, legacy=False):
        request = self.call(child, "open_model_settings")
        self.assertEqual(request["method"], "elicitation/create")
        if legacy:
            self.assertIn("未提供嵌入式编辑器所需的 MCP Apps 能力", request["params"]["message"])
            self.assertIn("预览变更并确认保存", request["params"]["message"])
        request = self.answer_host(child, request, {"action": "accept", "content": {"scope": scope}})
        target = request["params"]["requestedSchema"]["properties"]["target"]
        if legacy:
            self.assertNotIn("oneOf", target)
            selected = target["enum"][target["enumNames"].index(target_label)]
        else:
            selected = next(row["const"] for row in target["oneOf"] if row["title"] == target_label)
        request = self.answer_host(child, request, {"action": "accept", "content": {"target": selected}})
        self.assertEqual(request["method"], "elicitation/create")
        return request

    def native_forms_to_confirmation(self, child, scope, target_label, edit, *, legacy=False):
        request = self.native_forms_to_edit(child, scope, target_label, legacy=legacy)
        confirmation = self.answer_host(child, request, {"action": "accept", "content": edit})
        self.assertEqual(confirmation["method"], "elicitation/create", confirmation)
        self.assertEqual(confirmation["params"]["requestedSchema"]["required"], ["decision"])
        return confirmation

    def test_claude_forms_cancel_invalid_and_separate_confirmed_save(self):
        path = self.home / ".claude" / "agents" / "operator.md"
        path.parent.mkdir(parents=True)
        original = b"---\nname: operator\ndescription: Test role\nmodel: haiku\neffort: low\n---\nKeep native text.\n"
        path.write_bytes(original)
        child = self.start(host="claude", plugin_ui=True, capabilities={"elicitation": {"form": {}, "url": {}}})
        advertised = self.request(child, "tools/list")["result"]["tools"]
        self.assertEqual([tool["name"] for tool in advertised], ["open_model_settings"])
        self.assertEqual(self.call(child, "open_model_settings", {"model": "opus"})["error"]["code"], -32602)
        edit = {"model": "set", "model_value": "claude-model-id", "effort": "clear"}
        confirmation = self.native_forms_to_confirmation(child, "global", "原生定义 · operator", edit)
        self.assertIn("haiku → claude-model-id", confirmation["params"]["message"])
        self.assertIn("low → 未设置", confirmation["params"]["message"])
        cancelled = self.answer_host(child, confirmation, {"action": "cancel"})["result"]["structuredContent"]
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(path.read_bytes(), original)
        confirm = self.native_forms_to_confirmation(child, "global", "原生定义 · operator", edit)
        self.assert_tool_error(self.answer_host(child, confirm, {"action": "accept", "content": {}}), "invalid_form_response")
        self.assertEqual(path.read_bytes(), original)
        confirm = self.native_forms_to_confirmation(child, "global", "原生定义 · operator", edit)
        self.send(child, {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 3}})
        self.assertEqual(self.read(child)["params"]["requestId"], confirm["id"])
        self.send(child, {"jsonrpc": "2.0", "id": confirm["id"], "result": {"action": "accept", "content": {"decision": "save"}}})
        self.assertEqual(self.request(child, "ping")["result"], {})
        self.assertEqual(path.read_bytes(), original)
        confirm = self.native_forms_to_confirmation(child, "global", "原生定义 · operator", edit)
        saved = self.answer_host(child, confirm, {"action": "accept", "content": {"decision": "save"}})["result"]
        self.assertFalse(saved["isError"], saved)
        self.assertEqual(saved["structuredContent"], {"status": "saved", "saved": True, "runtime_verified": False,
                                                       "readback": {"model": "claude-model-id", "effort": None}})
        self.assertIn(b'model: "claude-model-id"', path.read_bytes())
        self.assertIn(b"Keep native text.", path.read_bytes())
        self.assertNotIn(b"effort:", path.read_bytes())
        self.assertFalse((self.data_dir / "console").exists())

    def test_codex_legacy_native_forms_fallback_with_full_model_id(self):
        child = self.start(plugin_ui=True, version="2025-06-18", capabilities={"elicitation": {}})
        args = {"model": "set", "model_value": "gpt-example", "effort": "high"}
        confirm = self.native_forms_to_confirmation(child, "project", "原生定义 · backend", args, legacy=True)
        decision = confirm["params"]["requestedSchema"]["properties"]["decision"]
        self.assertEqual(decision["enum"], ["cancel", "save"])
        self.assertEqual(self.native_file.read_bytes(), self.native_before)
        saved = self.answer_host(child, confirm, {"action": "accept", "content": {"decision": "save"}})["result"]
        self.assertEqual(saved["structuredContent"]["readback"], {"model": "gpt-example", "effort": "high"})
        self.assertFalse(saved["structuredContent"]["runtime_verified"])
        self.assertIn(b'model_reasoning_effort = "high"', self.native_file.read_bytes())

    def test_claude_corrects_invalid_model_without_losing_scope_target_or_effort(self):
        path = self.project / ".claude" / "agents" / "operator.md"
        path.parent.mkdir(parents=True)
        original = b"---\nname: operator\ndescription: Test role\nmodel: haiku\neffort: low\n---\nKeep native text.\n"
        path.write_bytes(original)
        child = self.start(host="claude", plugin_ui=True, capabilities={"elicitation": {"form": {}}})

        def correction_prompt():
            edit = self.native_forms_to_edit(child, "project", "原生定义 · operator")
            return self.answer_host(child, edit, {"action": "accept", "content": {
                "model": "set", "model_value": "invalid model", "effort": "high"}})

        correction = correction_prompt()
        self.assertEqual(correction["method"], "elicitation/create")
        schema = correction["params"]["requestedSchema"]
        self.assertEqual(schema["required"], ["model_value"])
        self.assertEqual(set(schema["properties"]), {"model_value"})
        self.assertEqual(schema["properties"]["model_value"]["default"], "invalid model")
        cancelled = self.answer_host(child, correction, {"action": "cancel"})["result"]["structuredContent"]
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(path.read_bytes(), original)

        correction = correction_prompt()
        invalid = {"action": "accept", "content": {"model_value": "still invalid"}}
        second = self.answer_host(child, correction, invalid)
        self.assertEqual(second["method"], "elicitation/create")
        self.assert_tool_error(self.answer_host(child, second, invalid), "invalid_model")
        self.assertEqual(path.read_bytes(), original)

        correction = correction_prompt()
        confirm = self.answer_host(child, correction, {"action": "accept", "content": {"model_value": "claude-model-id"}})
        message = confirm["params"]["message"]
        self.assertIn("当前项目", message)
        self.assertIn("原生定义 · operator", message)
        self.assertIn("haiku → claude-model-id", message)
        self.assertIn("low → high", message)
        self.assertEqual(confirm["params"]["requestedSchema"]["required"], ["decision"])
        self.assertEqual(path.read_bytes(), original)
        saved = self.answer_host(child, confirm, {"action": "accept", "content": {"decision": "save"}})["result"]
        self.assertFalse(saved["isError"], saved)
        self.assertEqual(saved["structuredContent"]["readback"], {"model": "claude-model-id", "effort": "high"})
        self.assertIn(b'model: "claude-model-id"', path.read_bytes())
        self.assertFalse((self.home / ".claude" / "agents" / "operator.md").exists())

    def test_plugin_home_isolates_default_data_dir(self):
        entry = ("import sys\nfrom pathlib import Path\nfrom unittest.mock import patch\n"
                 "from native_config.cli import main\n"
                 "with patch('native_config.mcp.run_stdio', return_value=0) as stdio:\n"
                 "    result = main(sys.argv[1:])\n"
                 "    data_dir = stdio.call_args.kwargs['data_dir']\n"
                 "    assert data_dir.is_relative_to(Path(sys.argv[-1])), data_dir\n"
                 "raise SystemExit(result)\n")
        completed = subprocess.run([sys.executable, "-B", "-c", entry, "mcp", "--plugin-ui",
                                    "--home", str(self.home)], cwd=ROOT, capture_output=True, timeout=5)
        self.assertEqual(completed.returncode, 0, completed.stderr.decode())

    def test_real_stdio_three_tools_share_http_and_persistent_service(self):
        first, second = self.start(), self.start()
        self.assertFalse((self.data_dir / "console").exists(), "MCP 初始化不应绑定端口或写连接记录")
        self.send(first, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = self.read(first)["result"]["tools"]
        self.assertEqual(len(tools), 3)
        preferences = self.call(first, "get_model_preferences")["result"]
        self.assertFalse(preferences["isError"])
        self.assertEqual(preferences["structuredContent"]["host"], "codex")
        self.assertEqual(preferences["structuredContent"]["project"], str(self.project))
        resolved = self.call(second, "resolve_subagent", {"role": preferences["structuredContent"]["roles"][0]["role"]})["result"]
        self.assertFalse(resolved["isError"])
        self.assertFalse((self.data_dir / "console").exists(), "模型查询不应启动 HTTP")
        # 两个独立宿主进程并发请求控制台，必须复用同一个持久化数据目录和随机端口。
        for child in (first, second):
            self.send(child, {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {
                "name": "open_console", "arguments": {"open_browser": False}}})
        opened = [self.read(child)["result"] for child in (first, second)]
        for result in opened:
            self.assertFalse(result["isError"], result)
        first_url, second_url = [result["structuredContent"]["url"] for result in opened]
        self.assertEqual(first_url, second_url)
        record = read_connection(self.data_dir / "console")
        self.console_pid = record["pid"]
        self.assertEqual(first_url, f"http://127.0.0.1:{record['port']}/")
        for result in opened:
            self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
            self.assertNotIn(record["token"], json.dumps(result))
        self.assertNotIn(self.console_pid, [first.pid, second.pid])
        self.assertEqual(sorted(result["structuredContent"]["reused"] for result in opened), [False, True])
        self.assertFalse((self.project / ".agent-workflow").exists())
        self.assertFalse((self.project / ".awf").exists(), "查询和打开网页不能保存项目模型配置")
        for child in (first, second):
            child.stdin.close()
            child.stdin = None
            self.assertEqual(child.wait(timeout=5), 0)
            self.assertEqual(child.stdout.read(), b"", "stdout 只能包含已读取的协议响应")
            self.assertEqual(child.stderr.read(), b"")
        self.assertTrue((self.data_dir / "console" / "connection.json").exists(), "MCP 结束不应关闭其他会话复用的网页服务")

    def test_real_stdio_keeps_native_inspection_when_preferences_are_invalid(self):
        from native_config.preference_contract import preference_path
        target = preference_path("codex", self.home)
        target.parent.mkdir(parents=True)
        limit = sys.int_info.str_digits_check_threshold
        body = b'{"synthetic-private-marker":' + b"1" * (limit + 1) + b"}"
        target.write_bytes(body)
        with mock.patch.dict(os.environ, {"PYTHONINTMAXSTRDIGITS": str(limit)}):
            child = self.start()
            doctor = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / "agent_config.py"), "doctor",
                                     "--data-dir", str(self.data_dir), "--home", str(self.home), "--host", "codex"],
                                    capture_output=True, cwd=self.temporary.name, timeout=5)
        result = self.call(child, "get_model_preferences")["result"]
        self.assertFalse(result["isError"], result)
        context = result["structuredContent"]
        self.assertEqual(json.loads(result["content"][0]["text"]), context)
        self.assertNotIn("dispatch_preferences", context)
        row, = context["roles"]
        resolved = self.call(child, "resolve_subagent", {"role": row["role"]})["result"]
        self.assertFalse(resolved["isError"], resolved)
        view = resolved["structuredContent"]
        self.assertEqual(json.loads(resolved["content"][0]["text"]), view)
        self.assertEqual(view["dispatch"], {})
        for native in (row, view):
            self.assertEqual(native["overrides"], {"model": "gpt-old"})
            self.assertEqual(native["sources"], {"model": "project", "effort": "host_unresolved"})
            self.assertFalse(native["dispatch_ready"])
            self.assertFalse(native["writable"])
        for response in (context, view):
            issue = next(row for row in response["diagnostics"] if row["code"] == "dispatch_preferences_invalid")
            self.assertEqual(issue["source"], str(target))
            self.assertNotIn("synthetic-private-marker", json.dumps(response))
        self.assertEqual(doctor.returncode, 1)
        self.assertEqual(json.loads(doctor.stdout)["code"], "dispatch_preferences_invalid")
        self.assertNotIn(b"synthetic-private-marker", doctor.stdout)
        self.assertEqual(target.read_bytes(), body)
        self.assertFalse(self.data_dir.exists())

    def test_real_stdio_unknown_method_and_sigterm(self):
        child = self.start()
        self.send(child, {"jsonrpc": "2.0", "method": "notifications/unknown"})
        self.send(child, {"jsonrpc": "2.0", "id": 11, "method": "ping"})
        self.assertEqual(self.read(child), {"jsonrpc": "2.0", "id": 11, "result": {}})
        self.send(child, {"jsonrpc": "2.0", "id": 12, "method": "run_agent"})
        self.assertEqual(self.read(child)["error"]["code"], -32601)
        child.terminate()
        self.assertEqual(child.wait(timeout=5), -signal.SIGTERM)
        self.assertFalse((self.data_dir / "console").exists())

    def test_project_session_can_select_global_preferences(self):
        child = self.start()
        # 启动时带项目，缺省查询应沿用它；显式全局查询应排除项目配置与独有的 Agent。
        request = self.call(child, "get_model_preferences", {"scope": "global"})
        self.assertFalse(request["result"]["isError"], request)
        context = request["result"]["structuredContent"]
        self.assertIsNone(context["project"])
        self.assertEqual(context["roles"], [])
        conflict = self.call(child, "get_model_preferences", {"scope": "global", "project": str(self.project)})
        self.assertEqual(conflict["error"]["code"], -32602)
        inherited = self.call(child, "get_model_preferences")["result"]["structuredContent"]
        self.assertEqual(inherited["project"], str(self.project))
        self.assertEqual(len(inherited["roles"]), 1)


if __name__ == "__main__":
    unittest.main()
