"""标准输入输出 MCP，区分手动查询入口与官方插件模型设置入口。

协议依据 MCP 2025-11-25 的 lifecycle/transports/tools：每行一个 UTF-8
JSON-RPC 消息，stdout 绝不混入诊断；关闭 stdin 即结束当前宿主子进程。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import secrets
import select
import sys
import time
from typing import Generator

from .contracts import HOSTS
from .transport import parse_json, service_error, service_version, validate_location

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_LINE = 131072
MAX_OUTPUT = 1048576
MAX_PENDING = 8


class RpcError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


@dataclass
class _Pending:
    origin: int | str
    flow: Generator
    deadline: float


def tool_definitions():
    """固定工具白名单；不存在写文件、任意命令、Agent runner 或批准工具。"""
    common = {"host": {"type": "string", "enum": list(HOSTS)},
              "project": {"type": "string", "maxLength": 4096,
                          "description": "可选绝对项目目录，省略时使用启动上下文"}}
    definitions = []
    for name, description, extra, required in (
        ("get_model_preferences", "查询模型偏好、逐字段来源与能力；偏好无效时返回可读的原生定义和诊断。不发现模型目录、不保存配置。",
         {"scope": {"type": "string", "enum": ["global", "project"]}}, []),
        ("resolve_subagent", "读取发现清单中原生 Agent 的设置和已观察调用能力；不推断宿主未提供的调用字段，保存不代表运行生效。",
         {"role": {"type": "string", "maxLength": 200, "description": "get_model_preferences 返回的 opaque Agent ID"}}, ["role"]),
        ("open_console", "按需启动或复用独立原生 Agent 配置页面；不启动 Agent。",
         {"open_browser": {"type": "boolean", "default": False}}, []),
    ):
        definitions.append({"name": name, "description": description,
                            "inputSchema": {"type": "object", "properties": {**common, **extra},
                                            "required": required, "additionalProperties": False},
                            "annotations": {"readOnlyHint": name != "open_console",
                                            "destructiveHint": False, "openWorldHint": False}})
    return definitions


class McpSession:
    def __init__(self, service, *, data_dir: Path, host="codex", project=None,
                 home=None, version=None, console_opener=None, plugin_ui=False):
        self.service = service
        self.data_dir = Path(data_dir)
        self.host, self.project = validate_location(host, project)
        self.home = home
        self.version = version or service_version()
        self.initialized = False
        self.ready = False
        self.plugin_ui = None
        self.pending = {}
        if plugin_ui:
            from .plugin_ui import PluginUi
            self.plugin_ui = PluginUi(service, self.host, self.project)
        elif console_opener is None:
            from .console.lifecycle import open_console
            console_opener = open_console
        self.console_opener = console_opener

    @staticmethod
    def _end_exchange(request_id):
        return {"jsonrpc": "2.0", "method": "notifications/cancelled",
                "params": {"requestId": request_id}}

    def _advance(self, request_id, flow, reply):
        try:
            method, parameters, duration = flow.send(reply)
        except StopIteration as done:
            return {"jsonrpc": "2.0", "id": request_id, "result": done.value}
        exchange_id = "native-config:" + secrets.token_urlsafe(18)
        self.pending[exchange_id] = _Pending(request_id, flow, time.monotonic() + duration)
        return {"jsonrpc": "2.0", "id": exchange_id, "method": method, "params": parameters}

    def wait_timeout(self):
        if self.pending:
            return max(0, min(pending.deadline for pending in self.pending.values()) - time.monotonic())
        return None

    def expire(self):
        now = time.monotonic()
        for exchange_id, pending in tuple(self.pending.items()):
            if pending.deadline <= now:
                del self.pending[exchange_id]
                yield self._end_exchange(exchange_id)
                yield self._advance(pending.origin, pending.flow, None)

    def _receive_reply(self, message, request_id):
        pending = self.pending.pop(request_id, None)
        if pending is None:
            return None
        reply = message.get("result") if "error" not in message and pending.deadline > time.monotonic() else None
        if not isinstance(reply, dict):
            reply = None
        return self._advance(pending.origin, pending.flow, reply)

    def _cancel(self, message):
        params = message.get("params")
        origin = params.get("requestId") if isinstance(params, dict) else None
        if type(origin) not in {int, str}:
            return None
        for exchange_id, pending in self.pending.items():
            if pending.origin == origin:
                del self.pending[exchange_id]
                pending.flow.close()
                return self._end_exchange(exchange_id)
        return None

    def handle(self, message):
        """通知无响应；协议错误与工具执行错误分层，避免异常破坏后续会话。"""
        request_id = None
        try:
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise RpcError(-32600, "Invalid Request")
            request_id = message.get("id")
            if "id" in message and (request_id is None or type(request_id) not in {int, str}
                                    or (isinstance(request_id, str) and len(request_id) > 200)):
                request_id = None
                raise RpcError(-32600, "Invalid Request")
            if self.plugin_ui is not None and "method" not in message and "id" in message:
                return self._receive_reply(message, request_id)
            method = message.get("method")
            if not isinstance(method, str) or len(method) > 200:
                raise RpcError(-32600, "Invalid Request")
            if "id" not in message:
                if method == "notifications/initialized" and self.initialized:
                    self.ready = True
                elif method == "notifications/cancelled" and self.pending:
                    return self._cancel(message)
                return None
            params = message.get("params", {})
            if not isinstance(params, dict):
                raise RpcError(-32602, "Invalid params")
            if any(pending.origin == request_id for pending in self.pending.values()):
                raise RpcError(-32600, "Request already pending")
            if method == "ping":
                result = {}
            elif method == "initialize":
                if self.initialized:
                    raise RpcError(-32600, "Already initialized")
                if (not isinstance(params.get("protocolVersion"), str)
                        or len(params["protocolVersion"]) > 100
                        or not isinstance(params.get("capabilities"), dict)
                        or not isinstance(params.get("clientInfo"), dict)
                        or not isinstance(params["clientInfo"].get("name"), str)
                        or not isinstance(params["clientInfo"].get("version"), str)):
                    raise RpcError(-32602, "Invalid initialize params")
                requested = params["protocolVersion"]
                self.initialized = True
                result = {"protocolVersion": requested if requested in VERSIONS else VERSIONS[0],
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "native-agent-config", "version": self.version},
                          "instructions": ("Inspect native Agent definitions and their observed configuration capabilities. "
                                           "Use opaque IDs returned by get_model_preferences. This optional MCP does not "
                                           "run Agents or enforce a workflow. Saved native files do not prove that the "
                                           "current official-host session has loaded or executed them.")}
                if self.plugin_ui is not None:
                    self.plugin_ui.negotiate(params["capabilities"], result["protocolVersion"])
                    result["instructions"] = ("Open Agent settings, project tasks, QA and versions using open_model_settings. "
                                              "Settings apply only after user confirmation in the host UI.")
                    if self.plugin_ui.app:
                        result["capabilities"]["resources"] = {"listChanged": False}
            elif method in {"tools/list", "tools/call"}:
                if not self.ready:
                    raise RpcError(-32002, "Server not initialized")
                if method == "tools/list":
                    if (set(params) - {"cursor", "_meta"} or params.get("cursor") is not None
                            or ("_meta" in params and not isinstance(params["_meta"], dict))):
                        raise RpcError(-32602, "Invalid cursor")
                    result = {"tools": self._tools()}
                elif self.plugin_ui is not None:
                    name, arguments = self._tool_arguments(params)
                    if len(self.pending) >= MAX_PENDING:
                        raise RpcError(-32000, "Too many pending settings requests")
                    return self._advance(request_id, self.plugin_ui.call(name, arguments), None)
                else:
                    result = self._call(params)
            elif method in {"resources/list", "resources/templates/list", "resources/read"}:
                result = self._resource(method, params)
            else:
                raise RpcError(-32601, "Method not found")
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except RpcError as exc:
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": exc.code, "message": exc.message}}
        except Exception:
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32603, "message": "Internal error"}}

    def _tools(self):
        return tool_definitions() if self.plugin_ui is None else self.plugin_ui.tools()

    def _resource(self, method, params):
        if self.plugin_ui is None or not self.plugin_ui.app:
            raise RpcError(-32601, "Method not found")
        if not self.ready:
            raise RpcError(-32002, "Server not initialized")
        resource = self.plugin_ui.resource()
        if method == "resources/read":
            if (set(params) - {"uri", "_meta"} or params.get("uri") != resource["uri"]
                    or ("_meta" in params and not isinstance(params["_meta"], dict))):
                raise RpcError(-32602, "Unknown settings resource")
            from .plugin_ui import PluginUiError
            try:
                return self.plugin_ui.read_resource()
            except PluginUiError as exc:
                raise RpcError(-32000, exc.message) from None
        if (set(params) - {"cursor", "_meta"} or params.get("cursor") is not None
                or ("_meta" in params and not isinstance(params["_meta"], dict))):
            raise RpcError(-32602, "Invalid cursor")
        return {"resources": [resource]} if method == "resources/list" else {"resourceTemplates": []}

    def _tool_arguments(self, params):
        if set(params) - {"name", "arguments", "_meta"}:
            raise RpcError(-32602, "Invalid tool call")
        if self.plugin_ui is not None and "_meta" in params and not isinstance(params["_meta"], dict):
            raise RpcError(-32602, "Invalid tool call metadata")
        name = params.get("name")
        definitions = {tool["name"]: tool for tool in self._tools()}
        if not isinstance(name, str) or name not in definitions:
            raise RpcError(-32602, "Unknown tool")
        arguments = params.get("arguments", {})
        schema = definitions[name]["inputSchema"]
        if (not isinstance(arguments, dict) or set(arguments) - set(schema["properties"])
                or any(key not in arguments for key in schema["required"])):
            raise RpcError(-32602, "Invalid tool arguments")
        return name, arguments

    def _call(self, params):
        name, arguments = self._tool_arguments(params)
        try:
            host, project = validate_location(arguments.get("host", self.host),
                                              arguments.get("project", self.project))
            if name == "get_model_preferences":
                scope = arguments.get("scope", "project" if project else "global")
                if scope not in {"global", "project"} or (scope == "project" and project is None):
                    raise ValueError("无效范围")
                if scope == "global":
                    # 当前调用可覆盖启动时的项目默认值。只有调用本身同时指定了全局和
                    # 项目才是参数冲突；清除继承的项目可避免把项目定义带入全局查询。
                    if "project" in arguments:
                        raise ValueError("全局范围不能指定项目")
                    project = None
            elif name == "resolve_subagent":
                role = arguments["role"]
                if not isinstance(role, str) or not 1 <= len(role) <= 200:
                    raise ValueError("无效角色")
            elif type(arguments.get("open_browser", False)) is not bool:
                raise ValueError("无效浏览器选项")
        except (ValueError, TypeError):
            raise RpcError(-32602, "Invalid tool arguments") from None
        try:
            if name == "get_model_preferences":
                result = self.service.context(host, scope=scope, project=project)
            elif name == "resolve_subagent":
                result = self.service.resolve_subagent(host, role, project=project)
            else:
                from .console.lifecycle import public_console_result
                options = {"home": self.home, "open_browser": arguments.get("open_browser", False)}
                # 只转发会话服务启动时已绑定的来源。省略来源的旧调用沿用原参数，
                # 显式绑定的调用则与 CLI 使用相同服务身份，避免误启另一个控制台。
                source = getattr(self.service, "preparation_source", None)
                if source is not None:
                    options["preparation_source"] = source
                result = public_console_result(self.console_opener(self.data_dir, host, project, **options))
            # 同时提供 text 和 structuredContent，兼容旧客户端及结构化消费者。
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, allow_nan=False)}],
                    "structuredContent": result, "isError": False}
        except ValueError as exc:
            _, result = service_error(exc)
        except Exception:
            result = {"error": {"code": "internal_error", "message": "本地模型服务暂时无法完成请求"}}
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "structuredContent": result, "isError": True}


def _frames(source, session):
    """Bound raw lines and wake on outstanding host requests without blocking other MCP calls."""
    try:
        descriptor = source.fileno()
    except (AttributeError, OSError):
        descriptor = None
    read = getattr(source, "read1", source.read)
    line = bytearray()
    oversized = False
    while True:
        timeout = session.wait_timeout()
        if descriptor is not None and timeout is not None and not select.select([descriptor], [], [], timeout)[0]:
            yield None
            continue
        chunk = read(MAX_LINE + 1)
        if not chunk:
            if line or oversized:
                yield b"" if oversized else bytes(line)
            return
        parts = chunk.split(b"\n")
        for index, part in enumerate(parts):
            complete = index < len(parts) - 1
            if not oversized and len(line) + len(part) + complete > MAX_LINE:
                line.clear()
                oversized = True
            if not oversized:
                line.extend(part)
            if complete:
                yield b"" if oversized else bytes(line) + b"\n"
                line.clear()
                oversized = False


def run_stdio(service, *, data_dir, host="codex", project=None, input_stream=None,
              output_stream=None, home=None, version=None, console_opener=None, plugin_ui=False):
    """逐条有界读取；超长行排空后报告错误，后续完整消息仍可继续处理。"""
    source = input_stream if input_stream is not None else sys.stdin.buffer
    destination = output_stream if output_stream is not None else sys.stdout.buffer
    session = McpSession(service, data_dir=data_dir, host=host, project=project,
                         home=home, version=version, console_opener=console_opener, plugin_ui=plugin_ui)

    def send(response):
        encoded = json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        if len(encoded) > MAX_OUTPUT:
            encoded = json.dumps({"jsonrpc": "2.0", "id": response.get("id"),
                                  "error": {"code": -32603, "message": "Response exceeds size limit"}}).encode("utf-8")
        destination.write(encoded + b"\n")
        destination.flush()

    try:
        for raw in _frames(source, session):
            for expired in session.expire():
                send(expired)
            if raw is None:
                continue
            if not raw:
                response = {"jsonrpc": "2.0", "id": None,
                            "error": {"code": -32600, "message": "Message exceeds size limit"}}
            else:
                try:
                    message = parse_json(raw)
                except ValueError:
                    response = {"jsonrpc": "2.0", "id": None,
                                "error": {"code": -32700, "message": "Parse error"}}
                else:
                    response = session.handle(message)
            if response is not None:
                send(response)
    except (BrokenPipeError, ConnectionResetError):
        pass
    return 0
