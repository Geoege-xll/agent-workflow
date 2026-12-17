"""Native MCP settings forms for Claude Code and the Codex form fallback."""

from __future__ import annotations

from functools import partial

from .contracts import ConflictError, MODEL_ID
from .plugin_ui import PluginUiError, apply_result, result

MAX_MODEL_CORRECTIONS = 2


def _choice(title, choices, *, default=None, description=None):
    field = {"type": "string", "title": title,
             "oneOf": [{"const": value, "title": label} for value, label in choices]}
    if default is not None:
        field["default"] = default
    if description is not None:
        field["description"] = description
    return field


def _legacy_field(field):
    compatible = {key: value for key, value in field.items() if key not in {"oneOf", "default"}}
    if "oneOf" in field:
        compatible["enum"] = [entry["const"] for entry in field["oneOf"]]
        compatible["enumNames"] = [entry["title"] for entry in field["oneOf"]]
    return compatible


def _ask(message, properties, required, *, legacy):
    wire_properties = {key: _legacy_field(field) for key, field in properties.items()} if legacy else properties
    # A missing mode selects form in both the original and current elicitation protocol.
    reply = yield ("elicitation/create", {"message": message,
                   "requestedSchema": {"type": "object", "properties": wire_properties,
                                       "required": list(required)}}, 300)
    if isinstance(reply, dict) and reply.get("action") in ("decline", "cancel"):
        return None
    content = reply.get("content") if isinstance(reply, dict) and reply.get("action") == "accept" else None
    if (not isinstance(content, dict) or set(content) - properties.keys()
            or not set(required) <= content.keys()):
        raise PluginUiError("invalid_form_response", "没有收到完整的宿主表单答复。请重新打开模型设置。")
    for key, value in content.items():
        field = properties[key]
        choices = field.get("oneOf")
        if not isinstance(value, str) or (choices is not None and value not in {item["const"] for item in choices}):
            raise PluginUiError("invalid_form_response", f"“{field['title']}”的答复无效。请重新打开模型设置。")
    return content


def _cancelled():
    return result({"status": "cancelled", "saved": False, "runtime_verified": False},
                  text="已取消。模型设置未写入。")


def _targets(context):
    preferences = context.get("dispatch_preferences", {})
    return [
        *((True, row) for row in preferences.get("targets", []) if row["writable"]),
        *((False, row) for row in context["roles"] if row["writable"]),
    ]


def _label(preference, row):
    if preference:
        return "默认调用偏好" if row["target"] == "*" else f"调用偏好 · {row['name']}"
    return f"原生定义 · {row['name']}"


def _display(value):
    return "未设置" if value is None else value


def _correct_model(ask, model):
    for _ in range(MAX_MODEL_CORRECTIONS):
        field = {"type": "string", "title": "新模型标识", "minLength": 1, "maxLength": 200,
                 "description": "输入以字母或数字开头的单行模型标识，不能包含空格。"}
        if model.isprintable() and len(model) <= field["maxLength"]:
            field["default"] = model
        response = yield from ask("“新模型标识”无效。请修正该字段。所选范围、目标和推理档位已保留。",
                                  {"model_value": field}, ("model_value",))
        if response is None:
            return None
        model = response["model_value"]
        if MODEL_ID.fullmatch(model):
            return model
    raise PluginUiError("invalid_model", "新模型标识仍然无效。请重新打开设置后再试。")


def _model_edits(ask, context, preference, row, models):
    capabilities = (context["dispatch_preferences"] if preference else context)["capabilities"]
    overrides = row["overrides"]
    model_description = f"当前覆盖值：{_display(overrides.get('model'))}。"
    effective = row.get("effective", {})
    sources = row.get("sources", {})
    if preference:
        model_description += f"预计调用值：{effective.get('model') or '继承宿主'}，来源：{sources.get('model', '宿主')}。"
    catalog = {str(i): item["id"] for i, item in enumerate(models[:64])}
    keep_clear = [("keep", "保留当前覆盖值"), ("clear", "清除当前覆盖值")]
    if preference and capabilities["model_format"] == "alias":
        choices = keep_clear + [(value, value) for value in capabilities["model_aliases"]]
        properties = {"model": _choice("模型", choices, default="keep", description=model_description)}
        required = ["model"]
    else:
        properties = {
            "model": _choice("模型", keep_clear + [("set", "手动输入模型标识"), *catalog.items()],
                             default="keep", description=model_description),
            "model_value": {"type": "string", "title": "新模型标识", "maxLength": 200,
                            "description": "仅在选择“设置模型标识”时填写，可用别名或完整模型标识。"},
        }
        required = ["model"]
    if capabilities.get("effort"):
        effort_description = f"当前覆盖值：{_display(overrides.get('effort'))}。"
        if capabilities["effort_capability_status"] == "model_dependent_unverified":
            effort_description += "实际模型和调用对档位的支持须由宿主确认。"
        properties["effort"] = _choice("推理档位", keep_clear + [(item, item) for item in capabilities["efforts"]],
                                      default="keep", description=effort_description)
        required.append("effort")
    answer = yield from ask(f"编辑{_label(preference, row)}。", properties, required)
    if answer is None:
        return None
    model = answer["model"]
    if model in catalog and not (preference and capabilities["model_format"] == "alias"):
        edits = {"model": catalog[model]}
    elif model == "set":
        model = answer.get("model_value", "")
        if not MODEL_ID.fullmatch(model):
            model = yield from _correct_model(ask, model)
            if model is None:
                return None
        # The editable text can itself name a model with the same spelling as an action.
        edits = {"model": model}
    else:
        edits = {} if model == "keep" else {"model": None if model == "clear" else model}
    effort = answer.get("effort", "keep")
    if effort != "keep":
        edits["effort"] = None if effort == "clear" else effort
    return edits


def _preview_message(label, scope_label, changes, target):
    direct = [change for change in changes if change["role"] == target]
    fields = {"model": "模型", "effort": "推理档位"}
    lines = [f"即将保存{scope_label}的{label}。", *(
        f"{fields[change['field']]}：{_display(change['before'])} → {_display(change['after'])}"
        for change in direct)]
    inherited = {change["role"] for change in changes if change["role"] != target}
    if inherited:
        lines.append(f"还有 {len(inherited)} 个调用目标的继承值随此默认设置更新。")
    lines.append("选择“保存”并提交后才会写入。宿主加载和实际运行仍有待验证。")
    return "\n".join(lines)


def _receipt(receipt, preference, target, fields):
    applied = apply_result(receipt)
    if applied["isError"]:
        failure = {key: receipt[key] for key in ("saved", "partial_failure", "namespace_touched")}
        failure["error"] = applied["structuredContent"]["error"]
        failure["runtime_verified"] = False
        message = failure["error"]["message"]
        if failure["namespace_touched"]:
            message += "请打开独立控制台核对当前设置。"
        return result(failure, text=message, is_error=True)
    status = {"status": "saved", "saved": receipt["saved"], "runtime_verified": False}
    text = "设置已保存。当前宿主加载及实际运行仍有待验证。"
    context = receipt.get("context")
    if context is not None:
        rows = context.get("dispatch_preferences", {}).get("targets", []) if preference else context["roles"]
        row = next((row for row in rows if row["target" if preference else "role"] == target), None)
        if row is not None or (preference and "dispatch_preferences" in context):
            overrides = row["overrides"] if row is not None else {}
            values = {field: overrides.get(field) for field in fields}
            status["readback"] = values
            labels = {"model": "模型", "effort": "推理档位"}
            text = "已保存并回读。" + "，".join(f"{labels[field]}：{_display(value)}" for field, value in values.items())
            text += "。当前宿主加载及实际运行仍有待验证。"
    if "readback" not in status:
        status["context_unavailable"] = True
        text += "本次无法回读设置，请重新打开核对。"
    return result(status, text=text)


def configure(service, host, project_for_call, *, legacy):
    ask = partial(_ask, legacy=legacy)
    project = yield from project_for_call()
    project_label = f"当前项目 · {project}" if project is not None else None
    scopes = [("global", "用户级")]
    if project_label is not None:
        scopes.append(("project", project_label))
    if project is not None:
        scopes.append(("tasks", "当前项目 · 任务与 QA"))
    scopes.append(("versions", "本端版本管理"))
    scope_prompt = "选择模型设置范围，或查看任务、验收与本端版本。实际运行参数须以宿主观测为准。"
    if host == "codex":
        scope_prompt = ("当前 Codex 未提供嵌入式编辑器所需的 MCP Apps 能力。"
                        "你可以在此原生表单中预览变更并确认保存。\n" + scope_prompt)
    selected = yield from ask(scope_prompt, {
        "scope": _choice("设置范围", scopes, default="project" if project_label else "global"),
    }, ("scope",))
    if selected is None:
        return _cancelled()
    scope = selected["scope"]
    if scope == "versions":
        return (yield from _versions(ask, service, host, project, project_for_call))
    if scope == "tasks":
        return (yield from _tasks(ask, service, host, project, project_for_call))
    project = project if scope == "project" else None
    scope_label = project_label if project is not None else "用户级"
    context = service.context(host, scope, project)
    targets = _targets(context)
    if not targets:
        raise PluginUiError("no_writable_targets", "此范围没有可写的模型设置。请检查设置格式或文件权限。")
    selection = yield from ask(f"选择{scope_label}的设置目标。", {
        "target": _choice("设置目标", [(str(index), _label(*row)) for index, row in enumerate(targets)]),
    }, ("target",))
    if selection is None:
        return _cancelled()
    preference, row = targets[int(selection["target"])]
    try:
        models = service.catalog(host, project)["models"] if host == "claude" else []
    except (OSError, ValueError):
        models = []
    edits = yield from _model_edits(ask, context, preference, row, models)
    if edits is None:
        return _cancelled()
    if not edits:
        return result({"status": "unchanged", "saved": False, "runtime_verified": False},
                      text="没有需要保存的模型设置变更。")
    target = row["target" if preference else "role"]
    request = {"host": host, "scope": scope, "project": project, "revision": context["revision"]}
    if preference:
        request["dispatch_preferences"] = {"edits": {target: edits}}
    else:
        request["edits"] = {target: edits}
    preview = service.preview(request)
    if not preview["changes"]:
        return result({"status": "unchanged", "saved": False, "runtime_verified": False},
                      text="没有需要保存的模型设置变更。")
    decision = yield from ask(_preview_message(_label(preference, row), scope_label, preview["changes"], target), {
        "decision": _choice("保存变更", [("cancel", "取消"), ("save", "保存")], default="cancel"),
    }, ("decision",))
    if decision is None or decision["decision"] != "save":
        return _cancelled()
    if project is not None and project != (yield from project_for_call()):
        raise ConflictError("宿主当前项目已变化，请重新预览")
    return _receipt(service.apply(preview["preview_id"]), preference, target, edits)


def _build_label(build):
    if not build:
        return "未确认"
    return f"{build['version']} · {build['sha256'][:12]}"


def _viewed():
    # Task IDs, local paths and rollback handles stay in the interactive channel.
    return result({"status": "closed"}, text="已关闭管理界面。")


def _versions(ask, service, host, project, project_for_call):
    scope = "project" if project else "global"
    while True:
        view = service.management("version_view", host, scope, project)
        summary = "\n".join([
            view["message"], "安装入口  " + _build_label(view["installed"]),
            "生效构建  " + _build_label(view["active"]),
            "回滚目标  " + _build_label(view["previous"]),
            "配置组件  " + view["component_version"], view["impact"], view["management"],
        ])
        options = [("close", "关闭"), ("refresh", "重新核验")]
        if view["can_rollback"]:
            options.append(("preview", "预检回滚影响"))
        choice = yield from ask(summary, {"action": _choice("版本管理", options, default="close")}, ("action",))
        if not choice or choice["action"] == "close":
            return _viewed()
        if choice["action"] != "preview":
            continue
        preview = service.management("version_rollback", host, scope, project)
        if preview["status"] != "preview":
            raise PluginUiError("rollback_blocked", preview["message"])
        message = ("即将切换本端运行时  " + _build_label(preview["active"]) + " → "
                   + _build_label(preview["previous"]) + "\n" + preview["impact"])
        answer = yield from ask(message, {"decision": _choice("确认回滚", [
            ("cancel", "取消"), ("rollback", "确认回滚本端运行时")], default="cancel")}, ("decision",))
        if not answer or answer["decision"] != "rollback":
            return result({"status": "cancelled"}, text="已取消回滚。")
        if project != (yield from project_for_call()):
            raise ConflictError("宿主项目已变化，请重新预检")
        receipt = service.management("version_rollback", host, scope, project, confirm=preview["confirm"])
        if receipt["status"] != "rolled_back":
            raise PluginUiError("rollback_blocked", receipt["message"])
        after = service.management("version_view", host, scope, project)
        if after["status"] != "ready" or after["active"] != preview["previous"]:
            raise PluginUiError("readback_failed", "回滚后无法核对生效构建，请刷新版本管理。")
        return result({"status": "rolled_back"}, text="已回滚并核验本端运行时。")


def _tasks(ask, service, host, project, project_for_call):
    mode, page = "all", 0
    while True:
        if project != (yield from project_for_call()):
            raise ConflictError("宿主项目已变化，请重新打开")
        view = service.management("task_view", host, "project", project)
        rows = view["qa" if mode == "qa" else "tasks"]
        if mode == "blocked":
            rows = [row for row in rows if row["blocker"]]
        page = min(page, max(0, (len(rows) - 1) // 10))
        choices = [("close", "关闭"), ("refresh", "刷新"), ("all", "全部任务"),
                   ("blocked", "仅阻断"), ("qa", "QA 与综合验收")]
        if page:
            choices.append(("prev", "上一页"))
        if len(rows) > (page + 1) * 10:
            choices.append(("next", "下一页"))
        for i in range(page * 10, min(len(rows), (page + 1) * 10)):
            item = rows[i]
            choices.append((str(i), f"{item['request_id']} / {item['task_id']} · {item['state']}"))
        message = "\n".join([f"当前项目 · {project}", view["message"], *view["blockers"][:3],
                             f"共 {len(rows)} 项 · 第 {page + 1} 页"])
        answer = yield from ask(message, {"action": _choice("任务与 QA", choices, default="close")}, ("action",))
        if not answer or answer["action"] == "close":
            return _viewed()
        action = answer["action"]
        if action.isdigit():
            row = rows[int(action)]
            lines = [f"{row['request_id']} / {row['task_id']} · {row['state']}", f"原 PM 摘要  {row['pm']}"]
            if mode == "qa":
                lines += [f"验收类型  {row['kind']} · 证据 {row['evidence']} · 返工 {row['rework']}",
                          "范围  " + "、".join(row["scope"][:16])]
            else:
                lines += [f"{row['role']} · {row['execution']} · 路径 {row['paths']} · 语义锁 {row['locks']}",
                          row["blocker"], row["next_action"]]
            lines.append("请在原 PM 会话进行恢复、返工或验收。")
            more = yield from ask("\n".join(filter(None, lines)), {
                "action": _choice("详情", [("return", "返回列表"), ("close", "关闭")], default="return")}, ("action",))
            if not more or more["action"] == "close":
                return _viewed()
        elif action in ("prev", "next"):
            page += 1 if action == "next" else -1
        elif action != "refresh":
            mode, page = action, 0
