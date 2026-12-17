"""Dedicated MCP settings surface for negotiated native host UI capabilities."""

from __future__ import annotations

import time
from urllib.parse import unquote, urlsplit

from .contracts import ConfigError, ConflictError, absolute_path
from .storage import project_identity
from .transport import service_error

APP_EXTENSION = "io.modelcontextprotocol/ui"
APP_MIME = "text/html;profile=mcp-app"
APP_RESOURCE = "ui://native-agent-config/model-settings-v1.html"
AGY_EXTENSION = "com.google.antigravity/ui"
LAUNCH_TOOL = "open_model_settings"
SCOPE = {"type": "string", "enum": ["global", "project"]}
EDITS = {"type": "object", "additionalProperties": {
    "type": "object", "properties": {"model": {"type": ["string", "null"]},
                                    "effort": {"type": ["string", "null"]}},
    "additionalProperties": False,
}}
NO_RESET = {"type": "boolean", "const": False}


class PluginUiError(Exception):
    """A fixed public diagnostic owned by the native settings adapter."""

    def __init__(self, code, message):
        self.code, self.message = code, message


def result(content=None, *, text="模型设置请求已处理。", is_error=False):
    response = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if content is not None:
        response["structuredContent"] = content
    return response


def error_result(exc):
    if isinstance(exc, PluginUiError):
        content = {"error": {"code": exc.code, "message": exc.message}}
    elif isinstance(exc, ValueError):
        _, content = service_error(exc)
    else:
        content = {"error": {"code": "internal_error", "message": "本地模型设置暂时无法完成请求。"}}
    return result(content, text=content["error"]["message"], is_error=True)


def apply_result(receipt):
    if not receipt["saved"] and (receipt.get("error_type") or receipt.get("finalization_failed")):
        code = "partial_failure" if receipt["partial_failure"] else "save_failed"
        message = ("保存未完整完成。请核对逐项状态及恢复记录。" if receipt["namespace_touched"]
                   else "原生配置未保存。请重新读取后再试。")
        return result({**receipt, "error": {"code": code, "message": message}},
                      text=message, is_error=True)
    return result(receipt)


def _tool(name, title, description, properties, *, required=(), ui=None, readonly=False):
    tool = {"name": name, "title": title, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": list(required),
                            "additionalProperties": False},
            "annotations": {"readOnlyHint": readonly, "destructiveHint": False, "openWorldHint": False}}
    if ui is not None:
        tool["_meta"] = ui
    return tool


def _file_root(reply):
    roots = reply.get("roots") if isinstance(reply, dict) else None
    if not isinstance(roots, list) or len(roots) != 1 or not isinstance(roots[0], dict):
        return None
    uri = roots[0].get("uri")
    if not isinstance(uri, str) or len(uri) > 16384 or not uri.startswith("file:///"):
        return None
    try:
        parsed = urlsplit(uri)
        if parsed.netloc or parsed.query or parsed.fragment:
            return None
        root = absolute_path(unquote(parsed.path, errors="strict"))
        project_identity(root)
        return str(root)
    except (OSError, ValueError):
        return None


class PluginUi:
    def __init__(self, service, host, project):
        self.service, self.host, self.project = service, host, project
        self.app = self.agy_global = self.form = self.host_roots = False
        self.legacy_form = False
        self.previews = {}

    def negotiate(self, capabilities, protocol_version):
        extensions = capabilities.get("extensions")
        if isinstance(extensions, dict) and self.host in {"codex", "antigravity"}:
            app = extensions.get(APP_EXTENSION)
            mime_types = app.get("mimeTypes") if isinstance(app, dict) else None
            self.app = isinstance(mime_types, list) and APP_MIME in mime_types
            agy = extensions.get(AGY_EXTENSION)
            entrypoints = agy.get("entrypoints") if isinstance(agy, dict) else None
            self.agy_global = (self.app and self.host == "antigravity" and
                               isinstance(entrypoints, list) and "global" in entrypoints)
        elicitation = capabilities.get("elicitation")
        self.form = (self.host in {"claude", "codex"} and protocol_version >= "2025-06-18"
                     and isinstance(elicitation, dict)
                     and (not elicitation or isinstance(elicitation.get("form"), dict)))
        self.legacy_form = protocol_version == "2025-06-18"
        self.host_roots = isinstance(capabilities.get("roots"), dict)

    def tools(self):
        metadata = {"ui": {"resourceUri": APP_RESOURCE, "visibility": ["model"]}} if self.app else None
        if self.agy_global:
            metadata[AGY_EXTENSION] = {"entrypoints": [{"type": "global", "title": "模型设置"}]}
        tools = [_tool(LAUNCH_TOOL, "Agent 管理", "在当前宿主打开模型与推理设置、项目任务与 QA、版本管理。",
                       {}, ui=metadata)]
        if not self.app:
            return tools
        ui_only = {"ui": {"visibility": ["app"]}}
        tools.extend([
            _tool("model_settings_context", "读取设置", "读取当前范围的模型设置。", {"scope": SCOPE},
                  ui=ui_only, readonly=True),
            _tool("model_settings_catalog", "读取目录", "读取当前范围的模型目录。", {"scope": SCOPE},
                  ui=ui_only, readonly=True),
            _tool("model_settings_preview", "预览变更", "生成待确认的模型与推理变更。", {
                "scope": SCOPE, "revision": {"type": "string"}, "edits": EDITS, "reset": NO_RESET,
                "dispatch_preferences": {"type": "object", "properties": {"edits": EDITS, "reset": NO_RESET},
                                         "required": ["edits"], "additionalProperties": False},
            }, required=("revision",), ui=ui_only, readonly=True),
            _tool("model_settings_apply", "保存模型设置", "仅在界面明确确认后应用当前连接的预览。",
                  {"preview_id": {"type": "string", "minLength": 1, "maxLength": 128}},
                  required=("preview_id",), ui=ui_only),
        ])
        if self.host == "codex":
            tools.extend([
                _tool("task_view", "任务与 QA", "刷新当前项目的任务与验收摘要。", {"scope": SCOPE},
                      ui=ui_only, readonly=True),
                _tool("version_view", "版本管理", "核对本端组件与生效构建。", {"scope": SCOPE},
                      ui=ui_only, readonly=True),
                _tool("version_rollback", "预检或回滚", "先预检，确认后切换本端运行时。",
                      {"scope": SCOPE, "confirm": {"type": "string", "minLength": 1, "maxLength": 256}},
                      ui=ui_only),
            ])
            tools[-1]["annotations"]["destructiveHint"] = True
        return tools

    def project_for_call(self):
        if self.project is not None:
            return self.project
        if self.host_roots:
            return _file_root((yield ("roots/list", {}, 4)))
        return None

    def resource(self):
        return {"uri": APP_RESOURCE, "name": "Native Agent model settings", "mimeType": APP_MIME}

    def read_resource(self):
        try:
            from .mcp_view import render_model_settings
            html = render_model_settings()
        except (ImportError, OSError, ValueError) as exc:
            raise PluginUiError("settings_ui_unavailable", "组件缺少模型设置界面，请检查配套组件。") from exc
        return {"contents": [{**self.resource(), "text": html, "_meta": {"ui": {"csp": {}}}}]}

    def call(self, name, arguments):
        try:
            if name == LAUNCH_TOOL:
                if self.app:
                    return result(text="模型设置已就绪。")
                if self.form:
                    from .claude_forms import configure
                    return (yield from configure(self.service, self.host, self.project_for_call,
                                                 legacy=self.legacy_form))
                capability = {"claude": "交互表单", "codex": "MCP Apps 或交互表单",
                              "antigravity": "MCP Apps"}[self.host]
                raise PluginUiError("host_ui_unavailable", f"当前宿主未提供{capability}能力。请显式选择 xy-config browser 打开独立控制台。")
            if name == "model_settings_apply":
                return (yield from self._apply(arguments["preview_id"]))
            scope = arguments.get("scope")
            if "scope" in arguments and scope not in ("global", "project"):
                raise ConfigError("配置范围无效")
            project = None if scope == "global" else (yield from self.project_for_call())
            if scope == "project" and project is None:
                raise PluginUiError("project_unavailable", "当前宿主没有明确的项目。请使用用户级设置。")
            scope = scope or ("project" if project is not None else "global")
            if name in {"task_view", "version_view", "version_rollback"}:
                if "confirm" in arguments and not isinstance(arguments["confirm"], str):
                    raise ConfigError("确认标识无效")
                view = self.service.management(name, self.host, scope, project, confirm=arguments.get("confirm"))
                return {**result(text="管理界面已更新。"), "_meta": {"management": view}}
            if name == "model_settings_context":
                return result(self.service.context(self.host, scope, project))
            if name == "model_settings_catalog":
                return result(self.service.catalog(self.host, project))
            return result(self._preview(arguments, scope, project))
        except Exception as exc:
            return error_result(exc)

    def _preview(self, arguments, scope, project):
        updates = {key: arguments[key] for key in ("edits", "dispatch_preferences") if key in arguments}
        if len(updates) != 1 or ("reset" in arguments and arguments["reset"] is not False):
            raise ConfigError("只允许预览单组模型与推理编辑")
        if "dispatch_preferences" in updates:
            preferences = updates["dispatch_preferences"]
            if (not isinstance(preferences, dict) or set(preferences) - {"edits", "reset"}
                    or preferences.get("reset", False) is not False):
                raise ConfigError("调用偏好不支持批量重置或其他操作")
            edits = preferences.get("edits")
            updates["dispatch_preferences"] = {"edits": edits}
        else:
            edits = updates["edits"]
        if not isinstance(edits, dict):
            raise ConfigError("模型编辑必须按目标提供")
        if self.host == "antigravity" and any(isinstance(fields, dict) and "effort" in fields for fields in edits.values()):
            raise PluginUiError("unsupported_field", "Antigravity 不提供独立的推理档位字段。")
        preview = self.service.preview({"host": self.host, "scope": scope, "project": project,
                                        "revision": arguments["revision"], **updates})
        now = time.monotonic()
        self.previews = {key: value for key, value in self.previews.items() if now < value[1]}
        self.previews[preview["preview_id"]] = (project, now + 900)
        return preview

    def _apply(self, preview_id):
        if not isinstance(preview_id, str) or not 1 <= len(preview_id) <= 128:
            raise ConfigError("预览 ID 无效")
        plan = self.previews.pop(preview_id, None)
        if plan is None or time.monotonic() >= plan[1]:
            raise ConflictError("预览不存在、已使用或已过期")
        if plan[0] is not None and plan[0] != (yield from self.project_for_call()):
            raise ConflictError("宿主当前项目已变化，请重新预览")
        return apply_result(self.service.apply(preview_id))
