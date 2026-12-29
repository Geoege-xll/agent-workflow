"""Record PM-selected results. Host logs are optional evidence adapters, not a scheduler."""
import json
import os
from pathlib import Path
import re

from lib.harness.task_graph import records
from lib.hosts import native_generation
from lib.hosts.native_generation import prompt, codex_task_name, stop_stamp
from lib.hosts.dispatch_contract import native_event_settlement
from lib.runtime.contracts import Fault, TaskGraphError, require


def activation_path(binding):
    marker = binding["marker"]
    require(re.fullmatch(r"xy-[0-9a-f]{32}", marker), "invalid activation marker")
    return Path(binding["workspace"]).parent / (marker + ".activation.txt")


def design_resource_env(host):
    from plugins.runtime_store import plugin_data_root
    key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
    return {key: str(plugin_data_root(host))} if os.environ.get(key) else {}


def parallel_message(root, pm, task, phase):
    from lib.harness.dispatch import session_roles
    from lib.runtime.safe_text import read_material
    binding = task["binding"]
    require(binding.get("codex_resume") and binding["kind"] == "writer", "expected an isolated Codex Writer")
    if phase == "probe":
        return dict(target=binding["agent"], message="Report availability without starting work.")
    path = activation_path(binding)
    activation, (_, skills) = session_roles.bound_activation_bundle(binding)
    require(read_material(path) == activation.encode(), "handoff changed")
    message = dict(activation_file=str(path), skill_files=[name for name, _ in skills],
                   scope=task["approval"]["scope"])
    if task.get("prototype_templates"):
        from lib.harness.qa.session_delivery import bound_templates
        message["prototype_templates"] = bound_templates(task["prototype_templates"])
    if task.get("rectifications"):
        message["rectifications"] = task["rectifications"]
    return dict(target=binding["agent"], message="Read the handoff and applicable Skills. " +
                json.dumps(message, ensure_ascii=False))


def _report(text, result, binding):
    """Import existing structured reports without requiring a particular closing line."""
    body = text.strip()
    last = body.splitlines()[-1] if body else ""
    terminal = re.fullmatch(r"(PASS|FAIL|CONSULTED|DELIVERED|STOPPED|READY)(?: (xy-[0-9a-f]{32}))?", last)
    if terminal:
        require(terminal[1] == result and terminal[2] in (None, binding["marker"]),
                "reported result conflicts with original")
        body = body[:-len(last)].strip()
    structured = body.startswith(("{", "SKILL_EVIDENCE ", "CONSULTATION "))
    try:
        value = records.decode(body.removeprefix("SKILL_EVIDENCE ").removeprefix("CONSULTATION "))
    except (ValueError, RecursionError):
        require(not structured, "malformed original structured report")
        return None
    require(not structured or isinstance(value, dict) and value, "empty or malformed original structured report")
    return value if isinstance(value, dict) else None


def recovery_result(root, pm, binding):
    """Offline recovery can import an explicit historical outcome, never choose one."""
    turns, _, _ = native_generation.read(root, pm, binding)
    last = turns[-1].strip().splitlines()[-1:]
    allowed = {"writer": ("DELIVERED",), "reviewer": ("PASS", "FAIL"), "consultant": ("CONSULTED",)}
    for result in allowed[binding["kind"]]:
        if last == [result + " " + binding["marker"]]:
            return result
    raise TaskGraphError("no original outcome; PM review required", code=Fault.PENDING)


def _facts(pm, binding, events):
    return native_event_settlement(pm.partition(":")[0], events, workspace=binding["workspace"])


def verify_protection(root, pm, binding, *, result=None):
    """Automatic recovery requires positive termination evidence, never log absence."""
    turns, _, events = native_generation.read(root, pm, binding, stopping=True)
    if result == "STOPPED":
        require(turns[-1].strip() == "STOPPED " + binding["marker"],
                "no original stop receipt; PM may record confirmed host release", code=Fault.PENDING)
    facts = _facts(pm, binding, events)
    require(not facts.resource_risk and not facts.write_risk,
            "outstanding work may affect protected resources", code=Fault.PENDING)


def observe(root, pm, binding, result=None, data=None, *, approved_commands=None,
            resource_protection=False):
    """Import a report and existing receipts only when requested. Never launch or wait."""
    if result is None:
        return {"source": "pm", "agent": binding["agent"]}
    if result == "STOPPED":
        return verify_protection(root, pm, binding, result=result)
    if data is None:
        data = {}
    require(type(data.get("auto_evidence", False)) is bool, "auto_evidence must be a boolean")
    auto = data.get("auto_evidence") is True
    require(not (auto and "runs" in data), "choose automatic capture or supplied receipts")
    report = data.get("report")
    runtime = {"source": "automatic" if auto else "pm", "agent": binding["agent"]}
    if auto or (report is None and result in {"PASS", "FAIL", "CONSULTED"}):
        stamp = stop_stamp(pm, binding) if resource_protection and "release" not in data else None
        turns, events, generation = native_generation.read(root, pm, binding)
        text = turns[-1]
        if data.get("original_outcome"):
            require(text.strip().splitlines()[-1:] == [result + " " + binding["marker"]],
                    "original outcome changed", code=Fault.CHANGED)
        imported = _report(text, result, binding)
        if imported is not None:
            require(report is None or report == imported, "supplied report conflicts with original")
            report = imported
        if result == "FAIL":
            objection = text.strip().removesuffix("FAIL " + binding["marker"]).strip()
            if not report:
                require(objection and text.strip().endswith("FAIL " + binding["marker"]),
                        "supply the independent review objection", code=Fault.PENDING)
                report = {"finding": objection}
            runtime["finding"] = objection
        facts = _facts(pm, binding, events)
        if binding["kind"] != "writer":
            require(not facts.changed_files and not facts.write_risk, "independent role changed files")
        elif facts.write_risk:
            runtime["write_pending"] = True
        if auto and result in {"PASS", "DELIVERED"}:
            from lib.harness.dispatch import session_auto_evidence
            runs, bodies, _ = session_auto_evidence.prepare(root, pm, binding, events,
                                                           approved_commands, settlement=facts)
            session_auto_evidence.publish(root, runs, bodies)
            data["runs"] = runs
        if stamp:
            active = facts if events is generation else _facts(pm, binding, generation)
            if not active.resource_risk and not active.write_risk:
                runtime.update(protection_stamp=stamp, protection_result=result)
    if report is not None:
        require(isinstance(report, dict) and report, "expected a nonempty report object")
        require(report.get("verdict", result) == result, "conflicting report verdict")
        if "agent" in report:
            require(report["agent"] == binding["agent"], "report belongs to a different agent")
        runtime["report"] = report
    if result == "CONSULTED":
        require(report and all(isinstance(report.get(k), list) and report[k]
                and all(isinstance(v, str) and v.strip() for v in report[k])
                for k in ("facts", "options", "tradeoffs")), "expected facts, options and tradeoffs")
        runtime["consultation"] = report
    elif result == "FAIL":
        finding = (report or {}).get("finding") or runtime.get("finding")
        if not finding and report and report.get("acceptance_results"):
            finding = "Independent review rejected the delivery"
        require(isinstance(finding, str) and finding.strip(), "record the review objection")
        runtime["finding"] = finding
    elif result == "PASS":
        require(report or not binding["profile"].get("audit_surfaces"), "supply the independent review report")
    return runtime
