"""Derive review obligations from the delivered work, never from a PASS declaration."""

import hashlib
import os
from pathlib import Path

from lib.harness.task_graph.fields import is_within
from lib.harness.task_graph.model import TaskGraphError

TOOLS = {
    "web": {"project-e2e", "playwright", "browser-fallback"},
    "wechat": {"wechat-devtools", "wechat-device"},
    "apple": {"xcuitest", "apple-device", "apple-simulator"},
    "android": {"espresso", "compose-ui", "android-device", "android-emulator"},
    "desktop": {"electron", "tauri", "desktop-native"},
    "design": {"prototype-review"},
}
ROLES = {"xy-web": "web", "xy-apple": "apple", "xy-android": "android",
         "xy-desktop": "desktop", "xy-uiux": "design", "xy-backend": "backend"}
DIMENSIONS = ("interaction", "visual", "accessibility")
ROW_FIELDS = {"writer_id", "platform", "requirement", "state", "observed", "run_sha256"}
UI_FIELDS = {"visual", "accessibility", "baseline"}
SUPPLEMENT_FIELDS = {"visual_run_sha256", "accessibility_run_sha256"}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_probe(probe, label):
    """Probes are part of the approved command, including the expected assertions."""
    if not isinstance(probe, dict) or not _text(probe.get("platform")) or not _text(probe.get("tool")):
        raise TaskGraphError(f"{label}.probe requires platform and tool")
    tool = probe["tool"]
    if tool not in TOOLS.get(probe["platform"], ()):
        raise TaskGraphError(f"{label}.probe tool cannot establish this platform")
    dimensions = set(DIMENSIONS).intersection(probe)
    if not dimensions:
        raise TaskGraphError(f"{label}.probe requires at least one UI assertion")
    fields = {"platform", "tool", *dimensions}
    if tool == "browser-fallback":
        fields.update(("fallback_reason", "alternative"))
    if set(probe) != fields or not all(_text(value) for value in probe.values()):
        raise TaskGraphError(f"{label}.probe requires {sorted(fields)}")
    markers = [probe[key].strip() for key in dimensions]
    if len(set(markers)) != len(markers) or any(
            len(marker.splitlines()) != 1 or len(marker.encode()) > 4096 for marker in markers):
        raise TaskGraphError(f"{label}.probe requires distinct interaction, visual and accessibility assertions")


def _light_copy(writer):
    """Only the existing Light, zero-delta copy contract can use a loading smoke test."""
    change = writer.get("ui_change") or {}
    refs = change.get("design_authority_refs", [])
    commands = writer.get("verification_commands", [])
    return (writer.get("workflow_level") == "Light" and writer.get("surface_kind") == "production_ui"
            and change.get("route") == "UI-Conformance" and change.get("design_delta") == "none"
            and change.get("prototype_policy") == "not_applicable" and bool(refs)
            and all(ref.get("resolution_state") == "resolved" for ref in refs)
            and bool(commands) and not any(isinstance(c, dict) and "probe" in c for c in commands))


def target(writer):
    """Only project what the independent Reviewer must check, never sibling write authority."""
    role = writer["role"]
    ui = writer.get("surface_kind") in ("production_ui", "design_ui")
    if role not in ROLES:
        raise TaskGraphError(f"no acceptance platform for Writer role {role}")
    platforms = {ROLES[role]}
    if role == "xy-web" or (ui and role == "xy-backend"):
        platforms = {"web"}
        names = [Path(path) for path in writer["owned_paths"]]
        explicit = {plan["probe"]["platform"] for plan in writer.get("verification_commands", [])
                    if isinstance(plan, dict) and "probe" in plan}
        mini = any(p.suffix in (".wxml", ".wxss", ".wxs") or
                   set(p.parts) & {"miniprogram", "mini-program", "wechat"} for p in names)
        web = any(p.suffix in (".html", ".tsx", ".vue", ".svelte", ".jsx") for p in names)
        if mini or "wechat" in explicit:
            platforms = {"wechat"}
            if web or "web" in explicit:
                platforms.add("web")
    return {**({"light_copy": True} if _light_copy(writer) and len(platforms) == 1 else {}),
            "writer_id": writer["id"], "platforms": sorted(platforms), "ui": ui,
            "requirements": list(dict.fromkeys(writer.get("output_contracts") or [writer.get("goal") or writer["id"]])),
            "baselines": sorted({ref["authority_id"] for ref in writer.get("ui_change", {}).get("design_authority_refs", [])}),
            "agent_ref": writer.get("agent_ref")}


def check_plan(writer):
    """Reject incomplete new UI verification plans before allocating the Writer."""
    if writer["surface_kind"] != "production_ui":
        return
    item = target(writer)
    if item.get("light_copy"):
        return
    missing = {(platform, key) for platform in item["platforms"] for key in DIMENSIONS}
    for command in writer["verification_commands"]:
        if isinstance(command, dict) and "probe" in command:
            probe = command["probe"]
            missing.difference_update((probe["platform"], key) for key in probe)
    if missing:
        raise TaskGraphError(f"{writer['id']} missing verification probe assertions: {sorted(missing)}")


def _obligations(targets):
    return {(item["writer_id"], platform, requirement): item for item in targets
            for platform in item["platforms"] for requirement in item["requirements"]}


def complete_rows(rows, targets, run_ids):
    """Supply only unique routing facts. Preserve explicit values for strict validation."""
    if not isinstance(rows, list):
        return rows
    keys = ("writer_id", "platform", "requirement")
    expected = _obligations(targets)
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise TaskGraphError("acceptance requires an array of observations")
        item = dict(row)
        if not all(key in item for key in keys):
            matches = [key for key in expected if all(k not in item or item[k] == v for k, v in zip(keys, key))]
            if len(matches) != 1:
                raise TaskGraphError("ambiguous acceptance: specify writer_id, platform and requirement")
            item.update(zip(keys, matches[0]))
        if "run_sha256" not in item and len(run_ids) == 1:
            item["run_sha256"] = next(iter(run_ids))
        result.append(item)
    return result


def _strings(values):
    return isinstance(values, list) and all(_text(value) for value in values)


def _rules(pack, supplied, files):
    contract = pack["standards_contract"]
    required = set(contract["required_engineering_rule_ids"] + contract["required_design_rule_ids"])
    available = {rule for leaf in contract["leaves"] for rule in leaf["rule_ids"]}
    for doc in pack["task"].get("controlled_document_access", {}).get("documents", []):
        if doc["mode"] != "skip":
            required.update(available.intersection(doc["rule_ids"]))
    checked, covered = set(), set()
    by_path = {path: set() for path in files}
    if not isinstance(supplied, list) or not supplied:
        raise TaskGraphError("Writer self_review requires rule_checks")
    for group in supplied:
        if (not isinstance(group, dict) or set(group) != {"rule_ids", "paths", "observation"}
                or not _text(group["observation"]) or not _strings(group["paths"]) or (files and not group["paths"])
                or not _strings(group["rule_ids"]) or not group["rule_ids"]
                or set(group["rule_ids"]) - available or set(group["paths"]) - files):
            raise TaskGraphError("Writer self_review requires applicable rule IDs, actual paths and observations")
        checked.update(group["rule_ids"])
        covered.update(group["paths"])
        for path in group["paths"]:
            by_path[path].update(group["rule_ids"])
    for path, rules in by_path.items():
        selected = {policy["rule_id"] for policy in contract["protected_paths"] if is_within(path, policy["path"])}
        for doc in pack["task"].get("controlled_document_access", {}).get("documents", []):
            if doc["mode"] != "skip" and any(is_within(path, owner) for owner in doc["applies_to"]):
                selected.update(available.intersection(doc["rule_ids"]))
        if selected - rules:
            raise TaskGraphError(f"Writer self_review missing rules {sorted(selected - rules)} on {path}")
    if required - checked or files - covered:
        raise TaskGraphError(f"Writer self_review missing rules {sorted(required - checked)} or paths {sorted(files - covered)}")


def _check_rows(rows, targets, runs, rules, *, reviewer=None):
    expected = _obligations(targets)
    if not expected:
        if rows:
            raise TaskGraphError("acceptance rows require a corresponding Writer")
        return
    seen, errors = set(), []
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise TaskGraphError("acceptance must be an array of observations")
    for row in rows:
        if not isinstance(row, dict) or not all(_text(value) for value in row.values()):
            raise TaskGraphError("acceptance requires nonempty string fields")
        key = tuple(row.get(field) for field in ("writer_id", "platform", "requirement"))
        if key in seen or key not in expected:
            raise TaskGraphError(f"duplicate or unplanned acceptance {key}")
        seen.add(key)
        item = expected[key]
        copy = item.get("light_copy")
        detailed = item["ui"] and not copy
        fields = ROW_FIELDS | (UI_FIELDS if detailed else {"baseline"} if copy else set())
        optional = SUPPLEMENT_FIELDS if detailed else set()
        if not fields <= row.keys() <= fields | optional:
            errors.append(f"{key} requires state, observed, run_sha256" +
                          (" and visual, accessibility, baseline" if detailed else " and baseline" if copy else ""))
            continue
        if reviewer and item["agent_ref"] == reviewer["agent_ref"]:
            errors.append(f"{key} requires an independent Reviewer")
        for dimension in DIMENSIONS if detailed else ("execution",):
            sha = row.get(dimension + "_run_sha256", row["run_sha256"])
            run = runs.get(sha)
            if run is None:
                errors.append(f"{key} {dimension} requires a verified verification-run")
                continue
            owner = run["snapshot"]["identity"]
            if owner["task_id"] == item["writer_id"]:
                if owner["agent_ref"] != item["agent_ref"]:
                    errors.append(f"{key} verification differs from the bound Writer")
            elif not reviewer or owner["task_id"] != reviewer["id"] or owner["agent_ref"] != reviewer["agent_ref"]:
                errors.append(f"{key} verification belongs to another Writer")
            plan = run["snapshot"]["command_plan"]
            probe = plan.get("probe") if isinstance(plan, dict) else None
            if copy:
                from lib.harness.qa.verification_inputs import _structural_only
                command = plan["run"] if isinstance(plan, dict) else plan
                if _structural_only(command, include_trivial=True):
                    errors.append(f"{key} requires real resource loading or runnable smoke evidence")
            if detailed and (not probe or probe["platform"] != key[1] or dimension not in probe
                               or run["result"].get("probe_matched") is not True):
                errors.append(f"{key} requires matching platform {dimension} log assertion")
        if not item["ui"]:
            continue
        if row["baseline"] not in (item["baselines"] or rules):
            errors.append(f"{key} requires the approved design authority or design rule")
        if detailed and len({row[name].strip() for name in ("observed", "visual", "accessibility")}) < 3:
            errors.append(f"{key} requires separate runtime, visual and accessibility observations")
    errors.extend(f"missing acceptance {key}" for key in sorted(expected.keys() - seen))
    if errors:
        raise TaskGraphError("; ".join(errors))


def _design_rules(pack):
    return {rule for leaf in pack["standards_contract"]["leaves"] if leaf["domain"] == "design"
            for rule in leaf["rule_ids"]}


def writer_review(pack, data, runs):
    review = data.get("self_review")
    if not isinstance(review, dict) or set(review) - {"project_read"} != {"rule_checks", "acceptance"}:
        raise TaskGraphError("Writer requires self_review with rule_checks and acceptance before BUILD_VERIFIED")
    files = set(data["files"] or data.get("outcome", {}).get("reviewed_paths", []))
    _rules(pack, review["rule_checks"], files or set(pack["task"]["owned_paths"]))
    targets = [target(pack["task"])]
    _check_rows(complete_rows(review["acceptance"], targets, runs), targets, runs, _design_rules(pack))


def independent_review(pack, details, runs, *, compose=False):
    targets = pack.get("acceptance_targets", [])
    task = pack["task"]
    if task.get("workflow_level") == "Light" and "qa_scope_ref" in task:
        captured = [run["snapshot"].get("light_target") for run in runs.values()]
        if not captured or not captured[0] or any(item != captured[0] for item in captured):
            raise TaskGraphError("Light acceptance requires verified runs for the same original Writer")
        targets = captured[:1]
    ids = {item["writer_id"] for item in targets}
    projected = {item["id"] for item in pack.get("reviewed_ui_changes", [])}
    if projected - {item["writer_id"] for item in targets if item["ui"]}:
        raise TaskGraphError("missing production UI acceptance targets")
    required = set(pack.get("qa_checkpoint", {}).get("writer_ids", []))
    required.update(item["task_id"] for item in pack.get("qa_supplemental_writers", []))
    if required - ids:
        raise TaskGraphError("missing Writer acceptance targets")
    if compose and "acceptance" in details:
        details["acceptance"] = complete_rows(details["acceptance"], targets, runs)
    _check_rows(details.get("acceptance"), targets, runs, _design_rules(pack), reviewer=task)


def matched(plan, output, digest):
    """Match distinct complete assertion lines against the exact output being sealed."""
    from lib.harness.qa.verification_inputs import _structural_only
    if _structural_only(plan["run"], include_trivial=True):
        return False
    markers = {plan["probe"][key].strip().encode() for key in DIMENSIONS if key in plan["probe"]}
    sha = hashlib.sha256()
    continued = False
    with os.fdopen(os.open(output, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        while line := stream.readline(65536):
            sha.update(line)
            if not continued:
                markers.discard(line.strip())
            continued = not line.endswith(b"\n")
    if sha.hexdigest() != digest:
        raise TaskGraphError("execution output changed while reading acceptance assertions")
    return not markers


def validate_targets(pack):
    from lib.harness.dispatch.continuation import validate_reference
    checkpoint = pack.get("qa_checkpoint")
    targets = pack["acceptance_targets"]
    if not checkpoint or not isinstance(targets, list):
        raise TaskGraphError("acceptance_targets require a Full QA checkpoint")
    expected = set(checkpoint["writer_ids"]) | {row["task_id"] for row in pack.get("qa_supplemental_writers", [])}
    for item in targets:
        if (not isinstance(item, dict) or set(item) != {"writer_id", "platforms", "ui", "requirements", "baselines", "agent_ref"}
                or not _text(item["writer_id"]) or item["writer_id"] not in expected
                or not _strings(item["platforms"]) or not item["platforms"]
                or set(item["platforms"]) - set(ROLES.values()) - {"wechat"}
                or type(item["ui"]) is not bool or not _strings(item["baselines"])
                or not _strings(item["requirements"]) or not item["requirements"]):
            raise TaskGraphError("invalid acceptance target for current Writer checkpoint")
        expected.remove(item["writer_id"])
        if item["agent_ref"] is not None:
            validate_reference(item["agent_ref"])
    if expected:
        raise TaskGraphError("incomplete acceptance targets for current Writer checkpoint")
