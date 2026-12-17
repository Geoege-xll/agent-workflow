#!/usr/bin/env python3
"""Prepare QA standards, capture authorized verification and validate independent handoffs."""

from __future__ import annotations

# 直接脚本只信任自身物理位置确定的核心根，避免异 cwd 或 PYTHONPATH 中的
# 同名模块劫持内部依赖；正常包导入沿用调用方已选择的固定核心。
if not __package__:
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from lib.delivery.native_handoff import (
    HOSTS, MAX_HANDOFF_BYTES, NativeHandoffError, decode_handoff_json, extract_native_handoff, read_handoff_json,
)
from lib.skills.qa_review_policy import METHODS
from lib.skills.role_skills import IMPLEMENTER_ROLES
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.cli import _execute
from lib.harness.task_graph.records import decode, digest, read_record
from lib.harness.dispatch.continuation import validate_reference
from lib.documents.standard_paths import builtin_source_path, source_domain, canonical_standard_source_path
from lib.documents.validate_project_docs import builtin_standard_rule_catalog


SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
STABLE_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]*\Z")
REVIEW_METHOD_FIELDS = {
    "selected", "external_skill", "capability_evidence", "fallback_reason", "scope_ref"
}
REVIEW_FALLBACK_REASONS = {
    "missing", "launch-failed", "timeout", "malformed-output", "unsafe-mutation",
    "recursive-delegation",
}
REPOSITORY_FIELDS = {
    "path",
    "base_revision",
    "head_revision",
    "diff_fingerprint",
    "changed_paths",
}
PATH_CHECK_FIELDS = {"path", "applicable_rule_ids", "reason"}
RULE_CHECK_FIELDS = {
    "rule_id",
    "source_path",
    "source_fingerprint",
    "source_anchor",
    "domain",
    "severity",
    "disposition",
    "affected_paths",
    "evidence_refs",
    "not_applicable_reason",
    "exception_ref",
}
STANDARDS_COVERAGE_FIELDS = {
    "index_path",
    "root",
    "index_fingerprint",
    "task_pack_rule_ids",
    "required_engineering_rule_ids",
    "required_design_rule_ids",
    "path_checks",
    "rule_checks",
}
SKILL_EVIDENCE_FIELDS = {"skills_used", "unavailable_required_skills", "uncovered_audit_surfaces"}
HANDOFF_REF_FIELDS = {"request_id", "task_id", "agent_alias", "agent_ref", "task_pack_sha256"}
MANDATORY_AUDIT_SURFACES = {"standards-conformance", "ui", "accessibility"}
REVIEW_DETAILS_FIELDS = {"findings", "verification"}
FINDING_FIELDS = {"severity", "blocking", "detail", "evidence_refs", "owner_role", "next_step"}
FINDING_SEVERITIES = ("P0", "P1", "P2", "P3")
REWORK_ROLES = IMPLEMENTER_ROLES | {"pm", "xy-uiux"}
VERIFICATION_FIELDS = {"command", "exit_code", "log_ref"}


class QAHandoffError(ValueError):
    """QA handoff 缺少固定范围、规则覆盖或证据时抛出。"""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate fixed QA scope and standards-policy coverage JSON."
    )
    parser.add_argument("command", choices=("validate", "schema", "extract", "compose", "compare-target",
                                            "preflight-standards", "run-verification", "check-verification", "read-standards",
                                            "verify-release"))
    parser.add_argument("--input", type=Path, help="JSON file; omit to read UTF-8 JSON from stdin")
    parser.add_argument("--host", choices=HOSTS, help="Native terminal envelope host; extract only")
    parser.add_argument("--task-pack", type=Path, help="current self-contained pack for file-based operations")
    parser.add_argument("--task-pack-sha256", help="exact original-byte SHA-256 of the delivered bound pack")
    parser.add_argument("--record", type=Path, help="original registered task record")
    parser.add_argument("--request-id", help="exact registered request ID")
    parser.add_argument("--task-id", help="use the accepted delivery on the bound instance "
                                          "(Codex Harness, private stdin for Claude Code and source mode)")
    parser.add_argument("--changed-path", action="append", default=[], help="delivered Writer path in this run's scope")
    parser.add_argument("--outcome", help="bound Writer delivery: code (default), operation or no_change")
    parser.add_argument("--reason", help="explain why no_change satisfies the task")
    parser.add_argument("--pm-id", help="original native PM identity")
    parser.add_argument("--agent-id", help="current bound native Writer or Reviewer ID")
    parser.add_argument("--check-command", help="exact command selected from the current verification plan")
    parser.add_argument("--artifact", action="append", default=[], metavar="FILE",
                        help="bound Writer or Reviewer: retain a file produced in AWF_VERIFICATION_ARTIFACT_DIR "
                             "by this run (repeat for each simple filename)")
    parser.add_argument("--evidence-sha256", help="exact byte SHA-256 of the original verification run")
    parser.add_argument("--offset", type=int, help="continue a read-standards page")
    parser.add_argument("--limit", type=int, help="maximum project standards characters per page")
    parser.add_argument("--reading-version", help="page continuation for read-standards")
    parser.add_argument("--known-reading", help="prior complete reading still held by this same instance")
    parser.add_argument("--timeout", type=float, default=300, help="verification process deadline in seconds")
    parser.add_argument("--writer-evidence", action="store_true",
                        help="check-verification: review the current checkpoint's original Writer runs")
    parser.add_argument("--summary", action="store_true",
                        help="return the validated handoff outcome or compact Writer check references")
    return parser


def qa_handoff_schema(*, writer_outcomes: bool = False) -> dict[str, Any]:
    """导出同一次原生调用可生成的完整 QA 回执，不以结构约束代替真实证据核验。

    每层对象完整 required 且禁止额外字段，以兼容原生 strict schema。没有发现或
    命令时显式输出空数组。已有内部回执可省略新增字段，结果语义仍由校验器核对。
    """
    def obj(fields: set[str], properties: dict[str, Any]) -> dict[str, Any]:
        return {"type": "object", "properties": properties, "required": sorted(fields),
                "additionalProperties": False}

    def strings() -> dict[str, Any]:
        return {"type": "array", "items": {"type": "string"}}

    repository = obj(REPOSITORY_FIELDS, {
        "path": {"type": "string"}, "base_revision": {"type": "string"},
        "head_revision": {"type": "string"}, "diff_fingerprint": {"type": "string"},
        "changed_paths": strings(),
    })
    scope_fields = {"repositories": {"type": "array", "items": repository}}
    if writer_outcomes:
        # strict 输出不允许可选字段。有非文件交付时按实际 QA 包选择相应的严格结构。
        ref = obj({"path", "sha256"}, {"path": {"type": "string"}, "sha256": {"type": "string"}})
        variants = []
        for kind in ("operation", "no_change"):
            fields = {"kind": {"type": "string", "enum": [kind]}, "reviewed_paths": strings()}
            if kind == "no_change":
                fields["reason"] = {"type": "string"}
            variants.append(obj(set(fields), fields))
        item = obj({"task_id", "outcome", "verification", "runs"}, {
            "task_id": {"type": "string"}, "outcome": {"anyOf": variants},
            "verification": ref, "runs": {"type": "array", "items": ref}})
        scope_fields["writer_outcomes"] = {"type": "array", "items": item}
    scope = obj(set(scope_fields), scope_fields)
    method = obj(REVIEW_METHOD_FIELDS, {
        "selected": {"type": "string", "enum": list(METHODS)},
        "external_skill": {"type": ["string", "null"]},
        "capability_evidence": strings(),
        "fallback_reason": {"type": ["string", "null"],
                            "enum": [None, *sorted(REVIEW_FALLBACK_REASONS)]},
        "scope_ref": scope,
    })
    path_check = obj(PATH_CHECK_FIELDS, {
        "path": {"type": "string"}, "applicable_rule_ids": strings(),
        "reason": {"type": "string"},
    })
    rule_check = obj(RULE_CHECK_FIELDS, {
        "rule_id": {"type": "string"}, "source_path": {"type": "string"},
        "source_fingerprint": {"type": "string"}, "source_anchor": {"type": "string"},
        "domain": {"type": "string", "enum": ["engineering", "design"]},
        "severity": {"type": "string", "enum": ["hard", "advisory"]},
        "disposition": {"type": "string", "enum": ["pass", "fail", "not_applicable"]},
        "affected_paths": strings(), "evidence_refs": strings(),
        "not_applicable_reason": {"type": "string"}, "exception_ref": {"type": "string"},
    })
    coverage = obj(STANDARDS_COVERAGE_FIELDS, {
        "index_path": {"type": "string"}, "root": {"type": "string"},
        "index_fingerprint": {"type": ["string", "null"]}, "task_pack_rule_ids": strings(),
        "required_engineering_rule_ids": strings(), "required_design_rule_ids": strings(),
        "path_checks": {"type": "array", "items": path_check},
        "rule_checks": {"type": "array", "items": rule_check},
    })
    finding = obj(FINDING_FIELDS, {
        "severity": {"type": "string", "enum": list(FINDING_SEVERITIES)},
        "blocking": {"type": "boolean"}, "detail": {"type": "string"},
        "evidence_refs": strings(),
        "owner_role": {"type": ["string", "null"], "enum": [None, *sorted(REWORK_ROLES)]},
        "next_step": {"type": ["string", "null"]},
    })
    verification = obj(VERIFICATION_FIELDS, {
        "command": {"type": "string"}, "exit_code": {"type": "integer"},
        "log_ref": {"type": "string"},
    })
    from lib.harness.qa.acceptance import ROW_FIELDS, UI_FIELDS, SUPPLEMENT_FIELDS
    variants = [obj(fields, {name: {"type": "string"} for name in sorted(fields)})
                for fields in (ROW_FIELDS, ROW_FIELDS | {"baseline"}, ROW_FIELDS | UI_FIELDS,
                               ROW_FIELDS | UI_FIELDS | SUPPLEMENT_FIELDS)]
    exclusion = obj({"paths", "reason"}, {"paths": strings(), "reason": {"type": "string"}})
    reading = obj({"sha256", "excluded"}, {"sha256": {"type": "string"},
                                        "excluded": {"type": "array", "items": exclusion}})
    details = obj(REVIEW_DETAILS_FIELDS | {"acceptance", "project_read"}, {
        "project_read": {"anyOf": [reading, {"type": "null"}]},
        "acceptance": {"type": "array", "items": {"anyOf": variants}},
        "findings": {"type": "array", "items": finding},
        "verification": {"type": "array", "items": verification},
    })
    return obj({"schema_version", "handoff_ref", "audit_result", "review_method",
                "standards_policy_coverage", "skill_evidence", "review_details"}, {
        "schema_version": {"type": "integer", "enum": [2]},
        "handoff_ref": obj(HANDOFF_REF_FIELDS, {
            "request_id": {"type": "string"}, "task_id": {"type": "string"},
            "agent_alias": {"type": "string"}, "task_pack_sha256": {"type": "string"},
            "agent_ref": obj({"host", "agent_id"}, {
                "host": {"type": "string", "enum": list(HOSTS)}, "agent_id": {"type": "string"},
            }),
        }),
        "audit_result": {"type": "string", "enum": ["PASS", "FAIL"]},
        "review_method": method, "standards_policy_coverage": coverage,
        "skill_evidence": obj(SKILL_EVIDENCE_FIELDS, {field: strings() for field in sorted(SKILL_EVIDENCE_FIELDS)}),
        "review_details": details,
    })


def _validate_skill_evidence(payload: dict[str, Any], task: dict[str, Any], audit_result: str) -> None:
    """核对当前包的强制技能与审查面，缺项只能随明确的阻断发现交回。"""
    evidence = _object(payload.get("skill_evidence"), "skill_evidence")
    missing = SKILL_EVIDENCE_FIELDS - set(evidence)
    if missing:
        raise QAHandoffError("skill_evidence is missing field(s): " + ", ".join(sorted(missing)))
    for field in ("skills_used", "unavailable_required_skills"):
        _string_list(evidence[field], f"skill_evidence.{field}")

    required_skills = task.get("required_skills", [])
    _string_list(required_skills, "task.required_skills")
    # 技能标识按当前包的原值比较；附加技能不妨碍 PASS，也不能替代明确要求的名称。
    # 只有既有强制面构成硬门槛；并发等任务事实仍可如实记录缺少可选的补充审查。
    missing_skills = set(required_skills) - set(evidence["skills_used"])
    declared_surfaces = set(_string_list(task.get("audit_surfaces", []), "task.audit_surfaces"))
    reported_uncovered = _string_list(
        evidence["uncovered_audit_surfaces"], "skill_evidence.uncovered_audit_surfaces",
    )
    uncovered = declared_surfaces & MANDATORY_AUDIT_SURFACES & set(reported_uncovered)
    unavailable = set(evidence["unavailable_required_skills"])
    if audit_result != "PASS":
        return
    if unavailable:
        raise QAHandoffError("PASS requires empty skill_evidence.unavailable_required_skills")
    if missing_skills:
        raise QAHandoffError("PASS omits current task pack required Skill(s): " + ", ".join(sorted(missing_skills)))
    if uncovered:
        raise QAHandoffError("PASS leaves mandatory audit surface(s) uncovered: " + ", ".join(sorted(uncovered)))


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise QAHandoffError(f"{label} must be an object")
    return value


def _array(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise QAHandoffError(f"{label} must be an array")
    return value


def _nonempty_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise QAHandoffError(f"{label} must be a non-empty string")
    return value.strip()


def _string_list(value: Any, label: str, *, allow_empty: bool = True) -> tuple[str, ...]:
    raw = _array(value, label)
    if not all(isinstance(item, str) and item.strip() for item in raw):
        raise QAHandoffError(f"{label} must contain non-empty strings")
    values = tuple(item.strip() for item in raw)
    if not allow_empty and not values:
        raise QAHandoffError(f"{label} must not be empty")
    if len(set(values)) != len(values):
        raise QAHandoffError(f"{label} must not contain duplicates")
    return values


def _details_record(value: Any, label: str, fields: set[str], *, optional: set[str] | None = None) -> dict[str, Any]:
    record = _object(value, label)
    if optional is None and set(record) != fields:
        raise QAHandoffError(f"{label} must contain exactly: {', '.join(sorted(fields))}")
    if optional is not None:
        missing = fields - record.keys()
        unknown = record.keys() - fields - optional
        if missing or unknown:
            raise QAHandoffError(f"{label} 缺少字段 {sorted(missing)}，未识别字段 {sorted(unknown)}")
    return record


def _validate_review_details(receipt: dict[str, Any], audit_result: str, pack: dict[str, Any],
                             expected: dict[str, Any], *, settled_review=None) -> dict:
    """结构化失败须给出补救责任及可复核证据；文件和命令引用只记录，不执行。"""
    details = _details_record(receipt["review_details"], "review_details", REVIEW_DETAILS_FIELDS,
                              optional={"acceptance", "project_read"})
    runs = {}
    has_blocker = False
    for index, raw_finding in enumerate(_array(details["findings"], "review_details.findings")):
        label = f"review_details.findings[{index}]"
        finding = _details_record(raw_finding, label, FINDING_FIELDS)
        if finding["severity"] not in FINDING_SEVERITIES:
            raise QAHandoffError(f"{label}.severity must be P0, P1, P2 or P3")
        blocking = finding["blocking"]
        if type(blocking) is not bool:
            raise QAHandoffError(f"{label}.blocking must be boolean")
        has_blocker |= blocking
        _nonempty_string(finding["detail"], f"{label}.detail")
        _string_list(finding["evidence_refs"], f"{label}.evidence_refs", allow_empty=False)
        owner = finding["owner_role"]
        if (blocking or owner is not None) and (not isinstance(owner, str) or owner not in REWORK_ROLES):
            raise QAHandoffError(f"{label}.owner_role must identify PM or a Writer role")
        if blocking or finding["next_step"] is not None:
            _nonempty_string(finding["next_step"], f"{label}.next_step")

    for index, raw_verification in enumerate(_array(details["verification"], "review_details.verification")):
        label = f"review_details.verification[{index}]"
        verification = _details_record(raw_verification, label, VERIFICATION_FIELDS)
        _nonempty_string(verification["command"], f"{label}.command")
        # Python 的 bool 是 int 子类；成功证据必须给出实际数值退出码，不能填 false。
        if type(verification["exit_code"]) is not int:
            raise QAHandoffError(f"{label}.exit_code must be an integer")
        reference = _nonempty_string(verification["log_ref"], f"{label}.log_ref")
        if reference.startswith("verification-run:"):
            from lib.harness.qa import verification_evidence

            try:
                sha, run = verification_evidence.validate_log_reference(
                    reference, verification, pack, expected, receipt, settled_review=settled_review)
                runs[sha] = run
            except (OSError, TaskGraphError) as exc:
                raise QAHandoffError(f"{label}.log_ref: {exc}") from exc

    if audit_result == "PASS" and has_blocker:
        raise QAHandoffError("PASS cannot contain blocking review_details findings")
    if audit_result == "FAIL" and not has_blocker:
        raise QAHandoffError("FAIL requires at least one actionable blocking review_details finding")
    return runs


def _safe_project_path(value: Any, label: str) -> str:
    """规范化项目相对路径；审计范围中的仓库根 `.` 由调用方单独处理。"""

    raw = _nonempty_string(value, label)
    if "\\" in raw:
        raise QAHandoffError(f"{label} must use forward slashes")
    normalized = raw.rstrip("/")
    path = PurePosixPath(normalized)
    if (
        path.is_absolute()
        or not normalized
        or any(part in {"", ".", ".."} for part in path.parts)
        or normalized != path.as_posix()
    ):
        raise QAHandoffError(f"{label} must be a normalized project-relative path")
    return path.as_posix()


def _is_within(path: str, boundary: str) -> bool:
    if boundary == ".":
        return True
    path_parts = PurePosixPath(path).parts
    boundary_parts = PurePosixPath(boundary).parts
    return len(path_parts) >= len(boundary_parts) and (
        path_parts[: len(boundary_parts)] == boundary_parts
    )


def _stable_ids(value: Any, label: str, *, allow_empty: bool = True) -> tuple[str, ...]:
    values = _string_list(value, label, allow_empty=allow_empty)
    if any(not STABLE_ID_RE.fullmatch(item) for item in values):
        raise QAHandoffError(f"{label} contains an invalid stable rule ID")
    return values


def _validate_review_method(review_method: dict[str, Any]) -> None:
    """验证唯一 QA 采用的方法及技术回退合同，不替 QA 宣布能力或执行成功。

    枚举复用源包策略，避免文档规定原生优先、交接却接受任意非空方法名。
    能力引用必须显式存在，但这里只校验引用的结构与方法间一致性；PM／QA 仍须
    读取真实能力及执行证据，并确认非原生方法的证据解释了前序方法为何技术不可用。
    """

    missing = REVIEW_METHOD_FIELDS - set(review_method)
    if missing:
        raise QAHandoffError(
            "review_method is missing field(s): " + ", ".join(sorted(missing))
        )
    selected = _nonempty_string(review_method["selected"], "review_method.selected")
    if selected not in METHODS:
        raise QAHandoffError("review_method.selected must be a supported QA review method")
    _string_list(
        review_method["capability_evidence"], "review_method.capability_evidence",
        allow_empty=False,
    )

    external_skill = review_method["external_skill"]
    if selected == "installed-code-review-skill":
        _nonempty_string(external_skill, "review_method.external_skill")
    elif external_skill is not None:
        raise QAHandoffError(
            "review_method.external_skill must be null unless using installed-code-review-skill"
        )

    # 缺字段已在上面拒绝：显式 null 只用于首选原生方法，不能掩盖未记录的回退。
    # 发现缺陷／FAIL 是审查结果，不属于技术不可用原因；FAIL 交接也遵守同一方法合同。
    fallback_reason = review_method["fallback_reason"]
    if selected == "host-native-review":
        if fallback_reason is not None:
            raise QAHandoffError(
                "review_method.fallback_reason must be null for host-native-review"
            )
    elif (
        not isinstance(fallback_reason, str)
        or fallback_reason not in REVIEW_FALLBACK_REASONS
    ):
        raise QAHandoffError(
            "review_method.fallback_reason must name technical unavailability for a fallback method"
        )


def _validate_scope(review_method: dict[str, Any]) -> tuple[str, ...]:
    """冻结每个仓库自己的 base/head 与 diff 指纹，避免子仓库已提交改动从 QA 消失。"""

    scope_ref = _object(review_method.get("scope_ref"), "review_method.scope_ref")
    repositories = _array(
        scope_ref.get("repositories"), "review_method.scope_ref.repositories"
    )
    if not repositories and "writer_outcomes" not in scope_ref:
        raise QAHandoffError("review_method.scope_ref.repositories must not be empty")

    changed_paths: list[str] = []
    seen_repositories: set[str] = set()
    for position, raw_repository in enumerate(repositories):
        label = f"review_method.scope_ref.repositories[{position}]"
        repository = _object(raw_repository, label)
        missing = REPOSITORY_FIELDS - set(repository)
        unknown = set(repository) - REPOSITORY_FIELDS
        if missing:
            raise QAHandoffError(f"{label} is missing field(s): {', '.join(sorted(missing))}")
        if unknown:
            raise QAHandoffError(
                f"{label} has unsupported field(s): {', '.join(sorted(unknown))}"
            )
        raw_path = _nonempty_string(repository["path"], f"{label}.path")
        repository_path = "." if raw_path == "." else _safe_project_path(raw_path, f"{label}.path")
        if repository_path in seen_repositories:
            raise QAHandoffError("review_method.scope_ref.repositories must not duplicate paths")
        seen_repositories.add(repository_path)
        _nonempty_string(repository["base_revision"], f"{label}.base_revision")
        _nonempty_string(repository["head_revision"], f"{label}.head_revision")
        fingerprint = repository["diff_fingerprint"]
        if not isinstance(fingerprint, str) or not SHA256_RE.fullmatch(fingerprint):
            raise QAHandoffError(f"{label}.diff_fingerprint must be lowercase SHA-256")
        repository_changes = tuple(
            _safe_project_path(item, f"{label}.changed_paths[{item_position}]")
            for item_position, item in enumerate(
                _string_list(repository["changed_paths"], f"{label}.changed_paths")
            )
        )
        if any(not _is_within(item, repository_path) for item in repository_changes):
            raise QAHandoffError(f"{label}.changed_paths must stay inside its repository path")
        changed_paths.extend(repository_changes)

    if repositories and not changed_paths and "writer_outcomes" not in scope_ref:
        raise QAHandoffError("review_method.scope_ref must include at least one changed path")
    if "writer_outcomes" in scope_ref:
        from lib.harness.qa.writer_outcome import review_paths

        try:
            changed_paths.extend(review_paths(scope_ref["writer_outcomes"]))
        except TaskGraphError as exc:
            raise QAHandoffError(str(exc)) from exc
    if len(set(changed_paths)) != len(changed_paths):
        raise QAHandoffError("review_method.scope_ref changed paths must not overlap repositories")
    return tuple(changed_paths)


def _validate_standards_coverage(
    coverage: dict[str, Any], changed_paths: tuple[str, ...], audit_result: str, *,
    builtin_catalog: dict | None = None,
) -> None:
    """逐条验证规范索引、叶规则、变更路径和证据的闭合关系。

    QA 必须独立声明真实适用规则。若 PM Task Pack 漏掉其中任何规则，FAIL 可以
    如实交接，但 PASS 会被拒绝，避免 QA 静默补读后掩盖派发合同缺陷。
    """

    missing_fields = STANDARDS_COVERAGE_FIELDS - set(coverage)
    unknown_fields = set(coverage) - STANDARDS_COVERAGE_FIELDS
    if missing_fields:
        raise QAHandoffError(
            "standards_policy_coverage is missing field(s): "
            + ", ".join(sorted(missing_fields))
        )
    if unknown_fields:
        raise QAHandoffError(
            "standards_policy_coverage has unsupported field(s): "
            + ", ".join(sorted(unknown_fields))
        )

    index_path = _safe_project_path(
        coverage["index_path"], "standards_policy_coverage.index_path"
    )
    standards_root = _safe_project_path(
        coverage["root"], "standards_policy_coverage.root"
    )
    if _is_within(index_path, standards_root):
        raise QAHandoffError(
            "standards_policy_coverage.index_path must stay outside its root"
        )
    index_fingerprint = coverage["index_fingerprint"]
    if index_fingerprint is not None and (not isinstance(index_fingerprint, str) or not SHA256_RE.fullmatch(
        index_fingerprint
    )):
        raise QAHandoffError(
            "standards_policy_coverage.index_fingerprint must be lowercase SHA-256"
        )
    task_pack_rule_ids = set(
        _stable_ids(
            coverage["task_pack_rule_ids"],
            "standards_policy_coverage.task_pack_rule_ids",
        )
    )
    required_engineering_rule_ids = _stable_ids(
        coverage["required_engineering_rule_ids"],
        "standards_policy_coverage.required_engineering_rule_ids",
    )
    required_design_rule_ids = _stable_ids(
        coverage["required_design_rule_ids"],
        "standards_policy_coverage.required_design_rule_ids",
    )
    required_rule_ids = set(required_engineering_rule_ids) | set(required_design_rule_ids)
    duplicated_domain_ids = set(required_engineering_rule_ids) & set(required_design_rule_ids)
    if duplicated_domain_ids:
        raise QAHandoffError(
            "engineering and design required rule IDs must be disjoint: "
            + ", ".join(sorted(duplicated_domain_ids))
        )
    if not required_rule_ids:
        raise QAHandoffError(
            "standards_policy_coverage must declare at least one independently applicable rule"
        )

    raw_rule_checks = _array(
        coverage["rule_checks"], "standards_policy_coverage.rule_checks"
    )
    rule_checks: dict[str, dict[str, Any]] = {}
    for position, raw_check in enumerate(raw_rule_checks):
        label = f"standards_policy_coverage.rule_checks[{position}]"
        check = _object(raw_check, label)
        missing = RULE_CHECK_FIELDS - set(check)
        unknown = set(check) - RULE_CHECK_FIELDS
        if missing:
            raise QAHandoffError(f"{label} is missing field(s): {', '.join(sorted(missing))}")
        if unknown:
            raise QAHandoffError(
                f"{label} has unsupported field(s): {', '.join(sorted(unknown))}"
            )
        rule_id = _nonempty_string(check["rule_id"], f"{label}.rule_id")
        if not STABLE_ID_RE.fullmatch(rule_id):
            raise QAHandoffError(f"{label}.rule_id has an invalid stable identifier")
        if rule_id in rule_checks:
            raise QAHandoffError(
                "standards_policy_coverage.rule_checks must not duplicate rule IDs"
            )
        source_path = _safe_project_path(check["source_path"], f"{label}.source_path")
        source_fingerprint = check["source_fingerprint"]
        if not isinstance(source_fingerprint, str) or not SHA256_RE.fullmatch(
            source_fingerprint
        ):
            raise QAHandoffError(f"{label}.source_fingerprint must be lowercase SHA-256")
        domain = check["domain"]
        if not isinstance(domain, str) or domain not in {"engineering", "design"}:
            raise QAHandoffError(f"{label}.domain must be engineering or design")
        # 扁平路径仍保留类型约束，不能通过改写 domain 将工程规范伪装成设计规范。
        if not canonical_standard_source_path(source_path, standards_root) or source_domain(source_path, standards_root) != domain:
            raise QAHandoffError(
                f"{label}.source_path must be a direct {domain} Markdown leaf inside {standards_root}"
            )
        source_anchor = _nonempty_string(check["source_anchor"], f"{label}.source_anchor")
        severity = check["severity"]
        if not isinstance(severity, str) or severity not in {"hard", "advisory"}:
            raise QAHandoffError(f"{label}.severity must be hard or advisory")
        builtin = builtin_source_path(source_path)
        if builtin is not None:
            # 默认使用当前运行时。历史恢复只能提供已按原图字节摘要核验的字典。
            try:
                if builtin_catalog is None:
                    builtin_catalog = builtin_standard_rule_catalog(
                        Path(__file__).resolve().parents[2])
            except (OSError, UnicodeError, ValueError) as exc:
                raise QAHandoffError(f"invalid builtin standards sources: {exc}") from exc
            current = builtin_catalog[builtin]
            if source_fingerprint != current["content_fingerprint"]:
                raise QAHandoffError(f"{label} builtin standards fingerprint is stale")
            if current["rules"].get(rule_id) != severity:
                raise QAHandoffError(f"{label} builtin rule ID/severity does not match its source")
        disposition = check["disposition"]
        if not isinstance(disposition, str) or disposition not in {"pass", "fail", "not_applicable"}:
            raise QAHandoffError(
                f"{label}.disposition must be pass, fail, or not_applicable"
            )
        affected_paths = tuple(
            _safe_project_path(item, f"{label}.affected_paths[{item_position}]")
            for item_position, item in enumerate(
                _string_list(check["affected_paths"], f"{label}.affected_paths")
            )
        )
        unknown_paths = sorted(set(affected_paths) - set(changed_paths))
        if unknown_paths:
            raise QAHandoffError(
                f"{label}.affected_paths contains paths outside fixed scope: "
                f"{', '.join(unknown_paths)}"
            )
        evidence_refs = _string_list(check["evidence_refs"], f"{label}.evidence_refs")
        not_applicable_reason = check["not_applicable_reason"]
        exception_ref = check["exception_ref"]
        if not isinstance(not_applicable_reason, str) or not isinstance(exception_ref, str):
            raise QAHandoffError(
                f"{label}.not_applicable_reason and exception_ref must be strings"
            )
        if disposition == "not_applicable":
            if not not_applicable_reason.strip():
                raise QAHandoffError(f"{label}.not_applicable_reason must explain N/A")
            if affected_paths:
                raise QAHandoffError(f"{label} not_applicable must not claim affected_paths")
        else:
            # 纯外部操作没有项目文件。规则仍需实审并引用证据，不生成虚构的文件路径。
            if changed_paths and not affected_paths:
                raise QAHandoffError(f"{label} {disposition} requires affected_paths")
            if not evidence_refs:
                raise QAHandoffError(f"{label} {disposition} requires evidence_refs")
        rule_checks[rule_id] = {
            "source_path": source_path,
            "source_fingerprint": source_fingerprint,
            "source_anchor": source_anchor,
            "domain": domain,
            "severity": severity,
            "disposition": disposition,
            "affected_paths": affected_paths,
        }

    if index_fingerprint is None and any(builtin_source_path(rule["source_path"]) is None for rule in rule_checks.values()):
        raise QAHandoffError("null index_fingerprint requires no project standards rule sources")

    missing_required = sorted(required_rule_ids - set(rule_checks))
    if missing_required:
        raise QAHandoffError(
            "missing required standards rule check(s): " + ", ".join(missing_required)
        )
    wrong_domain_rules = sorted(
        rule_id
        for rule_id in required_engineering_rule_ids
        if rule_checks[rule_id]["domain"] != "engineering"
    ) + sorted(
        rule_id
        for rule_id in required_design_rule_ids
        if rule_checks[rule_id]["domain"] != "design"
    )
    if wrong_domain_rules:
        raise QAHandoffError(
            "required standards rule has the wrong domain: "
            + ", ".join(wrong_domain_rules)
        )
    # 同一叶文档在一次冻结审计中只能有一个内容版本；否则不同规则可能来自不同时间点。
    fingerprints_by_path: dict[str, str] = {}
    for rule in rule_checks.values():
        previous = fingerprints_by_path.setdefault(
            rule["source_path"], rule["source_fingerprint"]
        )
        if previous != rule["source_fingerprint"]:
            raise QAHandoffError(
                "standards leaf uses inconsistent source fingerprints: "
                + rule["source_path"]
            )

    raw_path_checks = _array(
        coverage["path_checks"], "standards_policy_coverage.path_checks"
    )
    path_checks: dict[str, tuple[str, ...]] = {}
    for position, raw_check in enumerate(raw_path_checks):
        label = f"standards_policy_coverage.path_checks[{position}]"
        check = _object(raw_check, label)
        missing = PATH_CHECK_FIELDS - set(check)
        unknown = set(check) - PATH_CHECK_FIELDS
        if missing:
            raise QAHandoffError(f"{label} is missing field(s): {', '.join(sorted(missing))}")
        if unknown:
            raise QAHandoffError(
                f"{label} has unsupported field(s): {', '.join(sorted(unknown))}"
            )
        path = _safe_project_path(check["path"], f"{label}.path")
        if path in path_checks:
            raise QAHandoffError("standards_policy_coverage.path_checks must not duplicate paths")
        applicable = _stable_ids(check["applicable_rule_ids"], f"{label}.applicable_rule_ids")
        _nonempty_string(check["reason"], f"{label}.reason")
        unknown_rules = sorted(set(applicable) - set(rule_checks))
        if unknown_rules:
            raise QAHandoffError(
                f"{label} references unknown standards rule(s): {', '.join(unknown_rules)}"
            )
        for rule_id in applicable:
            rule = rule_checks[rule_id]
            if rule["disposition"] == "not_applicable":
                raise QAHandoffError(
                    f"{label} maps applicable rule {rule_id!r} to not_applicable"
                )
            if path not in rule["affected_paths"]:
                raise QAHandoffError(
                    f"{label} path is missing from rule {rule_id!r} affected_paths"
                )
        path_checks[path] = applicable

    if set(path_checks) != set(changed_paths):
        raise QAHandoffError(
            "standards_policy_coverage.path_checks must classify every changed path"
        )
    if audit_result == "PASS":
        # 完整回执也可能手工构造。逐条有适用处置的规则和逐路径映射已经表明 Reviewer
        # 实际采用了它们，不能通过删去 required 汇总中的 ID 把漏派规则洗成 PASS。
        applicable_rule_ids = {rule_id for rule_id, check in rule_checks.items()
                               if check["disposition"] != "not_applicable"}
        missing_from_task_pack = sorted((required_rule_ids | applicable_rule_ids) - task_pack_rule_ids)
        if missing_from_task_pack:
            raise QAHandoffError(
                "PASS cannot hide applicable rule(s) omitted from the PM Task Pack: "
                + ", ".join(missing_from_task_pack)
            )
        failed_hard_rules = sorted(
            rule_id
            for rule_id, rule in rule_checks.items()
            if rule["severity"] == "hard" and rule["disposition"] == "fail"
        )
        if failed_hard_rules:
            raise QAHandoffError(
                "PASS cannot contain hard standards rule failure(s): "
                + ", ".join(failed_hard_rules)
            )


def _current_qa_pack(task_pack_body: bytes, *,
                     builtin_catalog: dict | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """校验原始 QA 包并取得当前 Reviewer 的唯一身份，供生成和校验共用。"""

    # 对照真正交给Reviewer的包原字节，而非把回执自报身份或重序列化SHA当权威。
    # 这里只核对当前输入；哈希与fresh声明都不能证明宿主实际隔离或模型已阅读。
    try:
        pack = decode_handoff_json(task_pack_body)
        if not isinstance(pack, dict) or "task" not in pack:
            raise TaskGraphError("QA requires a self-contained task pack")
        _execute("validate", pack, builtin_catalog=builtin_catalog)
        task = pack["task"]
        if task.get("task_type") != "qa" or task.get("role") != "xy-qa":
            raise TaskGraphError("QA task pack requires task_type qa and role xy-qa")
        if task.get("agent_retired") or task.get("state") not in {"RUNNING", "QA"}:
            raise TaskGraphError("current QA task pack must identify an active, non-retired Reviewer")
        validate_reference(task.get("agent_ref"))
    except (TaskGraphError, ValueError, UnicodeError, TypeError) as exc:
        raise QAHandoffError(f"invalid current QA task pack: {exc}") from exc
    return pack, {"request_id": task["request_id"], "task_id": task["id"],
                  "agent_alias": task["agent_alias"], "agent_ref": task["agent_ref"],
                  "task_pack_sha256": digest(task_pack_body)}


def _frozen_rule_sources(contract: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """每个稳定 ID 在完整覆盖表中只有一行，跨领域重名时无法确定权威来源。"""
    sources = {}
    for leaf in contract["leaves"]:
        for rule in leaf["rule_ids"]:
            if rule in sources:
                raise QAHandoffError(f"当前 QA 包的规则 {rule} 存在多个来源")
            sources[rule] = leaf
    return sources


def validate_qa_handoff(payload: dict[str, Any], task_pack_body: bytes) -> None:
    """既有回执入口与 compose 共用相同的当前包约束与完整语义校验。"""
    _validate_receipt(payload, *_current_qa_pack(task_pack_body))


def validate_historical_qa_fail(payload: dict[str, Any], task_pack_body: bytes, *,
                                builtin_catalog: dict | None) -> None:
    """Apply the original receipt checks with the catalog verified by the recovery operation."""
    _validate_receipt(payload, *_current_qa_pack(task_pack_body, builtin_catalog=builtin_catalog),
                      builtin_catalog=builtin_catalog)
    if payload["audit_result"] != "FAIL":
        raise QAHandoffError("historical QA reconciliation requires FAIL")


def _validate_receipt(payload: dict[str, Any], pack: dict[str, Any], expected: dict[str, Any], *,
                      builtin_catalog: dict | None = None, settled_review=None, compose=False) -> None:
    """校验已绑定原始字节的当前包；只有整份回执通过才可向调用方返回。"""
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 2:
        raise QAHandoffError("QA schema_version must be integer 2")
    task = pack["task"]
    reference = _object(payload.get("handoff_ref"), "handoff_ref")
    if set(reference) != HANDOFF_REF_FIELDS:
        raise QAHandoffError("handoff_ref must contain exactly the schema 2 current task identity fields")
    if reference != expected:
        raise QAHandoffError("handoff_ref does not match the current QA task pack identity or original-byte SHA-256")
    audit_result = payload.get("audit_result")
    # 外部 JSON 可把枚举伪装为数组／对象；先核对类型，避免集合查询泄漏 TypeError。
    if not isinstance(audit_result, str) or audit_result not in {"PASS", "FAIL"}:
        raise QAHandoffError("audit_result must be PASS or FAIL")
    surfaces = set(task.get("audit_surfaces", []))
    if pack.get("reviewed_ui_changes") or any(item["ui"] for item in pack.get("acceptance_targets", [])):
        surfaces.update(("ui", "accessibility"))
    _validate_skill_evidence(payload, {**task, "audit_surfaces": sorted(surfaces)}, audit_result)
    review_method = _object(payload.get("review_method"), "review_method")
    _validate_review_method(review_method)
    changed_paths = _validate_scope(review_method)
    if "writer_outcomes" in review_method["scope_ref"] and "qa_scope_ref" not in task:
        raise QAHandoffError("Writer outcomes require the current PM-frozen qa_scope_ref")
    # 与 Foundation 最终验收沿用同一完整相等合同：仓库和路径数组保留冻结顺序，
    # 单改某个子仓的 head 或指纹也不再是原审计快照。三个回执入口在此共同把关。
    if "qa_scope_ref" in task and review_method["scope_ref"] != task["qa_scope_ref"]:
        raise QAHandoffError("QA handoff does not match the complete PM-frozen scope_ref (task.qa_scope_ref)")
    if "engineering_policy_coverage" in payload:
        raise QAHandoffError(
            "engineering_policy_coverage is unsupported after the direct STANDARDS upgrade"
        )
    coverage = _object(
        payload.get("standards_policy_coverage"), "standards_policy_coverage"
    )
    # 版本来自已经验证的当前 Task Pack；QA 结果自报路径或字段不能选择另一份核心。
    _validate_standards_coverage(coverage, changed_paths, audit_result, builtin_catalog=builtin_catalog)
    # 身份绑定不能掩盖旧覆盖表：当前包冻结的规范来源同样必须一致。QA可在FAIL中
    # 报告PM漏选的新规则，但PASS不能自报一组当前包根本没有采用的规则或旧来源。
    contract = pack["standards_contract"]
    if any(coverage[key] != contract[key] for key in ("index_path", "root", "index_fingerprint")):
        raise QAHandoffError("QA standards index does not match the current task pack")
    frozen_rules = _frozen_rule_sources(contract)
    for check in coverage["rule_checks"]:
        source = frozen_rules.get(check["rule_id"])
        if source is not None and (
                (builtin_source_path(check["source_path"]) or check["source_path"]) != (builtin_source_path(source["path"]) or source["path"])
                or check["source_fingerprint"] != source["content_fingerprint"]
                or check["domain"] != source["domain"]):
            raise QAHandoffError("QA rule source does not match the current task pack")
    if audit_result == "PASS":
        if set(coverage["task_pack_rule_ids"]) - set(frozen_rules):
            raise QAHandoffError("PASS cannot claim rules absent from the current task pack")
        for domain in ("engineering", "design"):
            key = f"required_{domain}_rule_ids"
            if not set(contract[key]) <= set(coverage[key]):
                raise QAHandoffError(f"PASS omits current task pack required {domain} rules")
    if "review_details" in payload:
        runs = _validate_review_details(payload, audit_result, pack, expected, settled_review=settled_review)
    elif audit_result == "FAIL":
        raise QAHandoffError("FAIL requires actionable review_details with a blocking finding")
    else:
        runs = {}
    if audit_result == "PASS":
        from lib.harness.qa.acceptance import independent_review
        try:
            if any(run["snapshot"].get("light_target", {}).get("ui") for run in runs.values()):
                _validate_skill_evidence(payload, {**task, "audit_surfaces": ["ui", "accessibility"]}, audit_result)
            independent_review(pack, payload.get("review_details", {}), runs, compose=compose)
        except (OSError, TaskGraphError) as exc:
            raise QAHandoffError(str(exc)) from exc


def _compose_coverage(decisions: dict[str, Any], contract: dict[str, Any], *,
                      builtin_catalog: dict | None = None) -> dict[str, Any]:
    """展开 Reviewer 的明确分组。每个路径的适用规则只输入一次，反向索引生成 affected_paths。"""
    coverage = {key: contract[key] for key in ("index_path", "root", "index_fingerprint")}
    frozen_rules = _frozen_rule_sources(contract)
    coverage["task_pack_rule_ids"] = sorted(frozen_rules)
    coverage["path_checks"] = []
    coverage["rule_checks"] = []
    paths_by_rule: dict[str, list[str]] = {}
    # 必审规则仍需显式判定，独立发现的适用规则也计入对应领域。只有派发清单从包
    # 复制，绝不把 PM 的选择当作 Reviewer 对每个变更或规则的自动适用性判断。
    required = {domain: set(contract[f"required_{domain}_rule_ids"]) for domain in ("engineering", "design")}
    remaining = MAX_HANDOFF_BYTES

    def append_row(key: str, row: dict[str, Any]) -> None:
        # 极小的分组可能形成很大的笛卡尔积。按实际行计算共享读取上限，超限时及时
        # 停止展开，既不消耗无界内存，也不产生后续 validate 无法读取的成功回执。
        nonlocal remaining
        remaining -= len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if remaining < 0:
            raise QAHandoffError("分组展开后的 QA 回执超过 4 MiB")
        coverage[key].append(row)

    for i, entry in enumerate(_array(decisions["path_groups"], "path_groups")):
        label = f"path_groups[{i}]"
        group = _details_record(entry, label, {"paths", "rule_ids", "reason"})
        paths = _string_list(group["paths"], f"{label}.paths", allow_empty=False)
        rules = list(_stable_ids(group["rule_ids"], f"{label}.rule_ids"))
        reason = _nonempty_string(group["reason"], f"{label}.reason")
        for path in paths:
            append_row("path_checks", {"path": path, "applicable_rule_ids": rules, "reason": reason})
        for rule in rules:
            paths_by_rule.setdefault(rule, []).extend(paths)

    for i, entry in enumerate(_array(decisions["rule_groups"], "rule_groups")):
        label = f"rule_groups[{i}]"
        group = _details_record(entry, label, {"rule_ids", "disposition", "evidence_refs"}, optional={
            "severity", "source_anchor", "source_path", "source_fingerprint", "not_applicable_reason", "exception_ref",
        })
        for rule in _stable_ids(group["rule_ids"], f"{label}.rule_ids", allow_empty=False):
            leaf = frozen_rules.get(rule, {})
            # 项目规则的严重性未冻结在包中，必须由 Reviewer 读叶文档后提供。内置规则
            # 以当前运行核心的固定目录为准。对于 QA 独立发现的漏派规则，允许给出真实
            # 来源、指纹和证据供 FAIL 交接；完整校验器会阻止用这组证据掩盖漏派并 PASS。
            path = _nonempty_string(group.get("source_path", leaf.get("path")), f"{label}.source_path")
            fingerprint = group.get("source_fingerprint", leaf.get("content_fingerprint"))
            domain = source_domain(path, contract["root"])
            severity = group.get("severity")
            builtin = builtin_source_path(path)
            if builtin is not None and "severity" not in group:
                if builtin_catalog is None:
                    builtin_catalog = builtin_standard_rule_catalog(Path(__file__).resolve().parents[2])
                severity = builtin_catalog[builtin]["rules"].get(rule)
            if group["disposition"] != "not_applicable" and domain in required:
                required[domain].add(rule)
            append_row("rule_checks", {
                "rule_id": rule, "source_path": path, "source_fingerprint": fingerprint,
                "source_anchor": group.get("source_anchor", rule), "domain": domain, "severity": severity,
                "disposition": group["disposition"], "affected_paths": paths_by_rule.get(rule, []),
                "evidence_refs": group["evidence_refs"], "not_applicable_reason": group.get("not_applicable_reason", ""),
                "exception_ref": group.get("exception_ref", ""),
            })
    for domain, rules in required.items():
        coverage[f"required_{domain}_rule_ids"] = sorted(rules)
    return coverage


def _compose_receipt(decisions: dict[str, Any], pack: dict[str, Any], reference: dict[str, Any], *,
                     builtin_catalog: dict | None = None) -> dict[str, Any]:
    """将同一 Reviewer 已给出的事实展开，构造过程只派生身份、冻结范围和重复元数据。"""
    _details_record(decisions, "compose", {"task_pack_sha256", "audit_result", "review_method", "skill_evidence",
                                          "review_details", "path_groups", "rule_groups"})
    if decisions["task_pack_sha256"] != reference["task_pack_sha256"]:
        raise QAHandoffError("判定的 task_pack_sha256 与本次 QA 原包字节不符")
    method = _details_record(decisions["review_method"], "review_method", {"selected", "capability_evidence"},
                             optional=REVIEW_METHOD_FIELDS - {"selected", "capability_evidence"})
    method = {"external_skill": None, "fallback_reason": None, **method}
    frozen_scope = pack["task"].get("qa_scope_ref")
    if frozen_scope is not None:
        # 若 Reviewer 给了显式范围，原样留给共用校验器与冻结包比较，不能覆盖分歧。
        method.setdefault("scope_ref", frozen_scope)
    elif "scope_ref" not in method:
        raise QAHandoffError("当前 QA 包没有 qa_scope_ref，Reviewer 必须提供实审 review_method.scope_ref")
    _details_record(method["scope_ref"], "review_method.scope_ref", {"repositories"},
                    optional={"writer_outcomes"})
    _details_record(decisions["skill_evidence"], "skill_evidence", SKILL_EVIDENCE_FIELDS)
    return {"schema_version": 2, "handoff_ref": reference, "audit_result": decisions["audit_result"],
            "review_method": method, "skill_evidence": decisions["skill_evidence"],
            "review_details": decisions["review_details"],
            "standards_policy_coverage": _compose_coverage(decisions, pack["standards_contract"],
                                                           builtin_catalog=builtin_catalog)}


def verify_release(record: Path, request_id: str, expected: dict, *, root: Path) -> str:
    """Return the accepted QA handoff SHA for the exact frozen release scope, without writes."""
    from lib.harness.dispatch.admission_cli import record_locator
    from lib.harness.qa.foundation import current_request_receipt
    from lib.harness.task_graph.snapshot import require_version

    if not isinstance(expected, dict) or set(expected) != {"repositories"}:
        raise QAHandoffError("invalid_release_scope")
    try:
        _validate_scope({"scope_ref": expected})
    except QAHandoffError as exc:
        raise QAHandoffError("invalid_release_scope") from exc
    # The review checkout can differ from the owning project of the durable original.
    # The original locator checks its project identity and physical storage independently.
    record = record_locator(str(record))
    graph_bytes = read_record(record)
    graph = decode(graph_bytes)
    if not isinstance(graph, dict):
        raise QAHandoffError("invalid_release_graph")
    require_version(graph)
    if not isinstance(graph.get("tasks"), list) or any(not isinstance(task, dict) for task in graph["tasks"]):
        raise QAHandoffError("invalid_release_graph")
    reviewers = [task for task in graph["tasks"]
                 if task.get("request_id") == request_id and task.get("task_type") == "qa" and "qa_batch_parent" not in task]
    if len(reviewers) != 1:
        raise QAHandoffError("release_reviewer_not_unique")
    reviewer, = reviewers
    if not current_request_receipt(graph, reviewer, root=root, record_path=record):
        raise QAHandoffError("release_receipt_not_current")
    evidence = reviewer["request_receipt"]["handoff"]
    body = read_record(Path(evidence["path"]))
    sha = digest(body)
    if sha != evidence["sha256"]:
        raise QAHandoffError("release_receipt_not_current")
    actual = decode_handoff_json(body)["review_method"]["scope_ref"]
    reviewed = sorted(actual["repositories"], key=lambda repo: repo["path"])
    requested = sorted(expected["repositories"], key=lambda repo: repo["path"])
    if reviewed != requested:
        raise QAHandoffError("release_scope_mismatch")
    if read_record(record) != graph_bytes:
        raise QAHandoffError("release_graph_changed")
    return sha


def _writer_options(args, task):
    if not (args.changed_path or args.outcome is not None or args.reason is not None):
        return None
    if task["task_type"] != "writer" or task.get("surface_kind") == "design_ui":
        raise QAHandoffError("Writer delivery requires the bound implementation Writer")
    if args.outcome in (None, "code"):
        if not args.changed_path or args.reason is not None:
            raise QAHandoffError("code requires --changed-path for each delivered file")
        return {}
    if args.changed_path or args.outcome not in ("operation", "no_change"):
        raise QAHandoffError("use code with --changed-path or operation/no_change without changed files")
    if args.outcome == "no_change":
        if not args.reason or not args.reason.strip():
            raise QAHandoffError("no_change requires --reason and current verification evidence")
        return {"kind": args.outcome, "reason": args.reason.strip()}
    if args.reason is not None:
        raise QAHandoffError("operation requires before, after and result in the final command output, not --reason")
    return {"kind": args.outcome}


def _verification_issue(reason, action, recovery, *, stage="verification"):
    return {"reason": reason, "stage": stage, "retained_state": "unchanged",
            "next_action": action, "recovery": recovery}


class _VerificationBlocked(QAHandoffError):
    """只在对应检查点生成固定诊断，避免按底层异常内容猜测失败阶段。"""

    def __init__(self, reason, message, stage, action, recovery):
        super().__init__(message)
        self.diagnostic = {"error": message, "status": "blocked",
                           **_verification_issue(reason, action, recovery, stage=stage)}


_CHECK_ERRORS = {
    "verification_log_invalid": ("verification log fingerprint could not be rechecked", "capture",
                                 "inspect_verification_log", "保留现有记录，核对原始日志、文件摘要和证据引用。"),
    "verification_evidence_unavailable": ("original verification evidence unavailable", "capture",
                                          "locate_verification_evidence", "核对原始 --input 和 --evidence-sha256，勿替换原件。"),
    "verification_scope_changed": ("verification scope changed", "scope", "recheck_verification_scope",
                                   "检查原工作树、文件内容、权限及输入。保留原日志，在当前范围重新验证。"),
    "verification_environment_changed": ("verification environment changed", "environment",
                                         "recheck_verification_environment", "核对工具链和验证环境，保留原运行记录。"),
    "verification_standards_changed": ("verification standards source is stale", "standards",
                                       "recheck_verification_standards", "核对当前批准版本和实际规范来源。"),
    "verification_authority_unavailable": ("check the registered native binding and approvals", "identity",
                                           "recheck_original_bound_delivery", "核对本次领取、绑定身份、修订和批准。"),
    "verification_review_unavailable": ("original verification could not be rechecked", "review",
                                        "inspect_verification_evidence", "保留原记录，核对本次签收包、验证引用及执行范围。"),
}


def _execution_result(result):
    # 复核复用原始退出状态和日志，绝不为生成诊断再次执行外部操作。
    if result["status"] != "passed":
        result.update(**_verification_issue("verification_" + result["status"], "inspect_verification_log",
                                           "保留原验证结果，核对退出码、原日志和超时后再处理失败的检查。",
                                           stage="execution"))
    return result


def _writer_evidence(authority, summary):
    from lib.harness.qa import verification_evidence

    result = verification_evidence.writer_evidence(*authority)
    for writer in result["writers"]:
        for row in writer["checks"]:
            if row["reuse"] == "recheck_required":
                row["next_action"] = ("inspect_verification_log" if row["reason"] == "verification_failed"
                                      else _CHECK_ERRORS[row["reason"]][2])
            elif row["reuse"] == "review_required":
                row["next_action"] = "review_undeclared_dependencies"
            elif row["reuse"] == "matched":
                row["next_action"] = "review_coverage_dependencies_and_log"
            if summary:
                # 只裁剪展示。原验证和运行引用可直接定位完整检查、命令输入、环境与日志。
                for key in ("command", "expected", "inputs", "output"):
                    row.pop(key, None)
    # 复用范围由 Reviewer 逐条判断，不把失效记录、Writer 交付或输出日志自动选入判定。
    result["compose_input"] = (
        "After review, put only verified writers[].checks[].evidence {path, sha256} in top-level "
        "verification_runs. Use evidence.sha256 for review_details.acceptance[].run_sha256. "
        "For gaps follow qa_guidance.supplement."
    )
    return result


def _run_verification(args, authority, task, pack_ref):
    from lib.harness.qa import evidence_store, verification_evidence
    from lib.harness.task_graph.records import scratch_workspace

    selection = _writer_options(args, task)
    if args.artifact:
        try:
            evidence_store.validate_names(args.artifact)
        except TaskGraphError as exc:
            raise QAHandoffError("invalid verification artifact selection") from exc
    if args.input is not None:
        raise QAHandoffError("run-verification does not accept --input")
    try:
        # 复用执行器的唯一匹配规则。实际执行仍会重新核对登记原件、授权和输入。
        verification_evidence._command(task, args.check_command)
    except TaskGraphError as exc:
        raise _VerificationBlocked(
            "verification_command_unavailable", "select one authorized verification command",
            "selection", "select_frozen_command", "使用已签收包中唯一且逐字一致的 --check-command。") from exc
    except (KeyError, TypeError) as exc:
        raise QAHandoffError("invalid task verification commands") from exc
    if args.task_id is not None:
        # 临时目录可被宿主清空。只重建本次日志目录；已接受的原包始终由持久槽提供。
        scratch_workspace(Path.cwd(), args.request_id)
    try:
        result = verification_evidence.run(*authority, args.check_command, args.timeout, artifacts=args.artifact)
    except verification_evidence.VerificationCaptureBusy:
        # 命令已经执行，忙在执行后的复核或封存。不能沿用尚未开始时的恢复提示，
        # 也不回显底层异常、命令或未经复核的私有日志位置。
        blocked = _VerificationBlocked(
            "verification_capture_busy", "verification executed but capture is unconfirmed", "capture",
            "inspect_verification_evidence", "验证命令已执行，锁忙导致证据无法确认。请保留原日志，由原 PM 核查"
            "执行结果和 evidence-view，勿自动重跑或重复提交。")
        blocked.diagnostic["retained_state"] = "unknown"
        raise blocked from None
    if result["review"] is not None:
        # 已采集的退出码和日志仍可用于定位；变更中的范围不能签发一份成功交付。
        result.update(status="stale", review="verification scope or authority changed",
                      **_verification_issue("verification_scope_changed", "recheck_verification_scope",
                                            "核对原任务、授权路径及输入变更，保留原日志，按当前范围验证。"))
        return result
    _execution_result(result)
    if result["status"] not in ("passed", "failed"):
        return result
    if selection is not None:
        run = verification_evidence._read_run(Path.cwd(), args.pm_id, args.request_id, result["evidence"])
        files = run["snapshot"]["scope"]["files"]
        if set(args.changed_path) - files.keys():
            raise QAHandoffError("changed paths must belong to the bound Writer's verification scope")
        # 变更文件和核验过但未改变的输入分别记录，不能用空文件表推断非代码交付。
        from lib.harness.qa.acceptance import target
        result["self_review_required"] = target(task)
        result["writer_verification"] = {
            **run["snapshot"]["identity"], "task_pack": pack_ref,
            "files": {name: files[name] for name in args.changed_path},
            "checks": [{**result["check"], "run_evidence": result["evidence"]}],
            **({"outcome": {**selection, "reviewed_paths": sorted(files)}} if selection else {})}
    return result


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    if args.artifact and (args.command != "run-verification" or not args.task_id):
        parser.error("--artifact requires run-verification by task ID")
    if args.command == "read-standards":
        if not args.task_id or args.input or args.check_command or args.evidence_sha256:
            parser.error("read-standards requires the current task ID and no verification input")
    elif any(value is not None for value in (args.offset, args.limit, args.reading_version, args.known_reading)):
        parser.error("reading options require read-standards")
    if (args.changed_path or args.outcome is not None or args.reason is not None) and (
            not args.task_id or args.command != "run-verification"):
        parser.error("--changed-path, --outcome and --reason require run-verification by task ID")
    if args.writer_evidence and (args.command != "check-verification" or args.input is not None
                                 or args.evidence_sha256 is not None or args.check_command is not None):
        parser.error("--writer-evidence requires check-verification without a manual command or evidence")
    if args.summary and not args.writer_evidence and (args.command != "validate" or args.input is None):
        parser.error("--summary requires validate with an original --input file or check-verification --writer-evidence")
    if args.command == "schema":
        if args.input is not None or args.host is not None:
            parser.error("schema does not accept --input or --host")
        outcomes = False
        if args.task_pack is not None:
            try:
                pack, reference = _current_qa_pack(read_record(args.task_pack))
                if args.task_pack_sha256 and args.task_pack_sha256 != reference["task_pack_sha256"]:
                    raise QAHandoffError("QA schema requires the original pack SHA-256")
                outcomes = "writer_outcomes" in pack["task"].get("qa_scope_ref", {})
            except (OSError, ValueError) as exc:
                print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
                return 2
        print(json.dumps(qa_handoff_schema(writer_outcomes=outcomes), ensure_ascii=False, sort_keys=True))
        return 0
    if args.command == "verify-release":
        if args.record is None or not args.request_id or args.request_id.strip() != args.request_id:
            parser.error("verify-release requires --record and --request-id")
        try:
            scope = read_handoff_json(args.input)
        except (OSError, ValueError):
            failure = "invalid_release_scope"
        else:
            try:
                sha = verify_release(args.record, args.request_id, scope, root=Path.cwd())
            except QAHandoffError as exc:
                failure = str(exc)
            except (OSError, ValueError, TypeError, KeyError):
                failure = "invalid_release_graph"
            else:
                print(json.dumps({"status": "verified", "handoff_sha256": sha}))
                return 0
        print(json.dumps({"status": "rejected", "reason": failure}))
        return 2
    if args.command == "extract" and (args.input is None or args.host is None):
        parser.error("extract requires --host and --input")
    if args.command != "extract" and args.host is not None:
        parser.error("--host is supported only for extract")
    from lib.harness.dispatch import pool_index, task_delivery
    from lib.harness.qa.verification_inputs import VerificationCheckError

    task = {}
    try:
        from lib.hosts.factory import packaged_host

        verification = args.command in {"run-verification", "check-verification", "read-standards"}
        # PM 可以用独立 QA 包组装 Reviewer 的原判定。带登记身份的正式交接和验证则
        # 必须在 Codex 原实例上取回已签收版本，不能改传手工导出文件来跳过线程校验。
        registered_compose = args.command == "compose" and any(
            value is not None for value in (args.record, args.pm_id, args.request_id, args.agent_id))
        if args.task_id is not None:
            if (not verification and args.command != "compose"
                    or not all((args.pm_id, args.request_id, args.agent_id, args.task_id))
                    or any(value is not None for value in (args.task_pack, args.record, args.task_pack_sha256))
                    or args.command == "compose" and (args.input is None or args.input == Path("-"))):
                raise QAHandoffError("use only the bound PM, agent, request and task IDs; compose requires --input FILE")
            # 仅实体 Codex 包由 Harness 核验原线程已签收的交付，不等待或读取 stdin。
            # 不能按调用方提供的 PM 前缀推断宿主，源码和 Claude 仍须提供私有凭据。
            installed = packaged_host()
            credential = None if installed == "codex" else sys.stdin.readline(128).strip()
            args.record, reference = task_delivery.read_task(
                Path.cwd(), args.pm_id, args.agent_id, args.request_id, args.task_id,
                credential, installed=installed, verification=args.command)
            args.task_pack, args.task_pack_sha256 = Path(reference["path"]), reference["sha256"]
        elif (verification or registered_compose) and packaged_host() == "codex":
            raise _VerificationBlocked(
                "verification_identity_required", "Codex verification requires the bound --task-id delivery",
                "identity", "use_bound_task_id", "请原实例使用已签收的 --task-id 和登记身份，勿替换为手工文件。")
        elif args.task_pack is None:
            parser.error(f"{args.command} requires --task-pack")
        task_pack_body = read_record(args.task_pack)
        pack_sha = digest(task_pack_body)
        if args.task_pack_sha256 is not None and args.task_pack_sha256 != pack_sha:
            raise QAHandoffError("current task pack SHA-256 differs from the delivered original")
        pack_ref = {"path": str(args.task_pack), "sha256": pack_sha}
        if verification:
            from lib.harness.qa import verification_evidence

            if not all((args.record, args.pm_id, args.agent_id, args.task_pack_sha256)):
                raise QAHandoffError("verification requires --record, --pm-id, --agent-id and --task-pack-sha256")
            authority = (Path.cwd(), args.pm_id, args.record, args.agent_id, pack_ref)
            pack = _object(decode_handoff_json(task_pack_body), "verification task pack")
            task = _object(pack.get("task"), "task")
            # 已签收的证据或只读任务也有身份，但不能选择 Writer / QA 的执行入口。
            if task.get("task_type") not in ("writer", "qa"):
                raise _VerificationBlocked(
                    "verification_role_invalid", "verification requires the current native Writer or independent Reviewer",
                    "role", "check_task_role", "核对已签收任务类型，证据和只读任务按原结果结算流程交付。")
            if args.command == "read-standards":
                from lib.documents.project_reading import page
                contract = pack["standards_contract"]
                if contract["index_fingerprint"] is None:
                    result = {"status": "no_project_index"}
                else:
                    result = page(Path.cwd(), pack, contract["index_path"], offset=args.offset or 0,
                                  limit=6000 if args.limit is None else args.limit,
                                  expected=args.reading_version, known=args.known_reading)
                print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
                return 0
            if args.command == "run-verification":
                result = _run_verification(args, authority, task, pack_ref)
            elif args.writer_evidence:
                result = _writer_evidence(authority, args.summary)
            else:
                if args.input is None or not SHA256_RE.fullmatch(args.evidence_sha256 or ""):
                    raise VerificationCheckError("verification_evidence_unavailable")
                result = verification_evidence.check(*authority, {"path": str(args.input),
                                                                  "sha256": args.evidence_sha256})
                _execution_result(result)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 1 if args.writer_evidence and result["status"] == "recheck_required" else 0
        if args.command == "preflight-standards":
            from lib.harness.qa import applicable_standards

            pack = _object(decode_handoff_json(task_pack_body), "prospective QA task pack")
            task = _object(pack.get("task"), "prospective QA task")
            if (task.get("task_type") != "qa" or task.get("role") != "xy-qa" or task.get("agent_retired")
                    or task.get("state") not in ("DECLARED", "BLOCKED", "READY", "RUNNING", "QA")):
                raise QAHandoffError("preflight-standards requires a pending or active QA pack")
            root = Path.cwd()
            _execute("validate", pack, root=root)
            explicit, supplied = None, True
            if args.input == Path("-"):
                explicit = read_handoff_json(None)
            elif args.input is not None:
                explicit = read_handoff_json(args.input)
            elif args.record is None and not args.pm_id and not sys.stdin.isatty():
                old_input = sys.stdin.buffer.read(MAX_HANDOFF_BYTES + 1)
                if len(old_input) > MAX_HANDOFF_BYTES:
                    raise QAHandoffError("QA standards input exceeds 4 MiB")
                supplied = bool(old_input)
                if old_input:
                    explicit = decode_handoff_json(old_input)
            else:
                supplied = False
            if supplied and explicit is None:
                raise QAHandoffError("QA standards preflight requires a non-empty list of applicable leaves")
            if args.record is not None or args.pm_id:
                from lib.harness.dispatch.writer_to_qa import preflight_standards
                if not args.record or not args.pm_id:
                    raise QAHandoffError("registered standards preflight requires --record and --pm-id")
                result = preflight_standards(root, args.pm_id, args.record, pack, explicit)
            else:
                result = applicable_standards.prepare(root, pack, explicit=explicit)
            print(json.dumps({**result, "task_pack_sha256": pack_sha}, ensure_ascii=False, sort_keys=True))
            return 0 if result["status"] == "matched" else 1
        payload = (extract_native_handoff(args.host, args.input) if args.command == "extract"
                   else _object(read_handoff_json(args.input), "QA handoff input"))
        pack, reference = _current_qa_pack(task_pack_body)
        if args.command == "compare-target":
            # 只读辅助命令沿用同一原包身份；直接返回机械诊断，避开回执生成及验收。
            from lib.delivery.review_target import compare_target
            print(json.dumps(compare_target(pack["task"], reference, payload, Path.cwd()),
                             ensure_ascii=False, sort_keys=True))
            return 0
        if args.command == "compose":
            if args.task_id is not None:
                payload.setdefault("task_pack_sha256", pack_sha)
            if "verification_runs" in payload:
                from lib.harness.qa import verification_evidence

                if not all((args.record, args.pm_id, args.agent_id, args.task_pack_sha256)):
                    raise QAHandoffError("verification run composition requires the bound Reviewer and original task pack")
                payload = verification_evidence.compose(Path.cwd(), args.pm_id, args.record, args.agent_id,
                                                        pack_ref, payload)
            payload = _compose_receipt(payload, pack, reference)
        _validate_receipt(payload, pack, reference, compose=args.command == "compose")
        if args.command == "compose" and payload["audit_result"] == "PASS" and args.task_id:
            from lib.documents.project_reading import verify
            verify(Path.cwd(), pack, payload.get("review_details", {}), coverage=payload["standards_policy_coverage"])
        if args.command == "extract" and payload["handoff_ref"]["agent_ref"]["host"] != args.host:
            raise QAHandoffError("native host does not match the current QA task pack")
        # 三个入口共用 schema 2 校验，extract 保留内层附加字段。过深的 JSON 即使
        # 通过了解析也可能无法重新编码，必须在写出任何成功结果前拒绝该类输入。
        result = {"status": "valid"} if args.command == "validate" else payload
        if args.summary:
            # 先校验完整包及回执，再返回决策和原件定位。有效的 FAIL 仍表示审查未通过。
            result.update(audit_result=payload["audit_result"], handoff=str(args.input.absolute()),
                          task_pack_sha256=reference["task_pack_sha256"])
        response = json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False,
                              separators=(",", ":") if args.command == "compose" else None)
        if args.command == "compose" and len(response.encode("utf-8")) + 1 > MAX_HANDOFF_BYTES:
            raise QAHandoffError("分组展开后的 QA 回执超过 4 MiB")
    except pool_index.PMIndexBusy:
        # 验证在签收引用之外还要复核实际授权；执行后的锁忙已由执行器单独区分。
        print(json.dumps(task_delivery.DeliveryError("pm_pool_busy").diagnostic(), ensure_ascii=False), file=sys.stderr)
        return 2
    except task_delivery.DeliveryError as exc:
        print(json.dumps(exc.diagnostic(), ensure_ascii=False), file=sys.stderr)
        return 2
    except _VerificationBlocked as exc:
        print(json.dumps(exc.diagnostic, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        if args.command == "check-verification":
            reason = exc.reason if isinstance(exc, VerificationCheckError) else None
            if reason not in _CHECK_ERRORS:
                reason = "verification_review_unavailable"
            error = _VerificationBlocked(reason, *_CHECK_ERRORS[reason]).diagnostic
        elif args.command == "run-verification":
            if isinstance(exc, QAHandoffError):
                # 只在原任务已确认后提供分角色指引。保留原始拒绝原因，不回显命令或凭据。
                recovery = ("Review with check-verification --writer-evidence --summary first. Use only "
                            "registered QA commands without --changed-path, --outcome or --reason. "
                            "Return gaps to PM." if task.get("task_type") == "qa" else
                            "核对已签收任务的交付类型、文件和必填参数。")
                issue = _verification_issue("verification_input_invalid", "check_verification_arguments",
                                            recovery, stage="selection")
                error = {"error": "check the bound task and verification arguments"}
            else:
                # 底层文件、Git 或启动错误可能带入用户数据。仅回传固定排查入口。
                issue = _verification_issue("verification_scope_unavailable", "recheck_verification_scope",
                                            "核对物理工作区、授权路径、批准、验证输入与证据目录。")
                error = {"error": "verify the registered native binding, approvals, scope and capture inputs"}
            error.update(status="blocked", **issue)
        else:
            error = {"error": str(exc)}
        print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
        return 2
    print(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
