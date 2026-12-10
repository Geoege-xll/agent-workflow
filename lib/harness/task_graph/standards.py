"""解析冻结的规范来源，核验每个 Writer 的读取和修改范围。"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
from typing import Any

from lib.documents.standard_paths import (
    BUILTIN_STANDARD_SOURCES, builtin_source_path, canonical_standard_source_path, source_domain,
)
from lib.documents.validate_project_docs import (
    STANDARD_RULE_RE, builtin_standard_rule_catalog, validate_rule_definitions,
)
from lib.runtime.plugin_resources import PLUGIN_ENV, read_builtin_source, read_source
from lib.runtime.safe_text import read_file

from .fields import (
    AUTHORITY_ID_RE, EXCEPTIONAL_GATE_RE, SHA256_RE, is_within, nonempty_string,
    paths_overlap, safe_relative_path, string_list,
)
from .model import TaskGraphError


STANDARDS_CONTRACT_FIELDS = {
    "index_path",
    "root",
    "index_fingerprint",
    "required_engineering_rule_ids",
    "required_design_rule_ids",
    "leaves",
    "protected_paths",
}
STANDARD_LEAF_FIELDS = {"path", "domain", "content_fingerprint", "rule_ids"}
PROTECTED_PATH_FIELDS = {
    "path",
    "rule_id",
    "direct_edit",
    "allowed_paths",
}
CONTROLLED_DOCUMENT_ACCESS_FIELDS = {"adapter", "documents"}
CONTROLLED_DOCUMENT_FIELDS = {
    "path",
    "mode",
    "reason",
    "sections_or_queries",
    "content_fingerprint",
    "applies_to",
    "rule_ids",
}
STANDARDS_EXCEPTION_FIELDS = {
    "rule_id",
    "gate",
    "reason",
    "patch_surface",
    "rollback_plan",
    "verification_commands",
}
PACK_ROOT = Path(__file__).resolve().parents[3]
# 此摘要对应 e5dbb0588bc7aac6ec5498e6ebb3f682ff14c3a0 的工程规则原字节，
# 与旧 Codex 3.1.6 候选一致。同版本号、原件自报路径或用户缓存均不构成来源授权。
_REGISTERED_BUILTIN_HISTORY = {
    ("platforms/shared/skills/xy-code-standards/references/rules.md",
     "c1f00aa29c8395a376463e7c1ca940b70b7d511b663103d05201557404909e25"),
    # 3e9b41516603b0b3e066ad666199ab85b2aa9886 的原组件规范字节。
    ("platforms/shared/skills/xy-ui-design/references/components-rules.md",
     "492abfae0a42c86e187efea88f181f216c0cdc3abf13b77680ff2513435ab675"),
}


def _stable_id_list(value: Any, label: str) -> tuple[str, ...]:
    """验证稳定规则编号；规则编号用于跨计划、实现和 QA 结果做确定性关联。"""

    values = string_list(value, label)
    if any(not AUTHORITY_ID_RE.fullmatch(item) for item in values):
        raise TaskGraphError(f"{label} contains an invalid stable rule ID")
    if len(set(values)) != len(values):
        raise TaskGraphError(f"{label} must not contain duplicates")
    return values


def verify_known_qa_standards(pack: dict, applicable: Any, root: Path) -> None:
    """Check explicitly applicable sources and rule IDs against the exact prospective QA pack."""
    contract = pack["standards_contract"]
    if not isinstance(applicable, list) or not applicable:
        raise TaskGraphError("QA standards preflight requires a non-empty list of applicable leaves")
    index = read_file(root / contract["index_path"])
    if (hashlib.sha256(index).hexdigest() if index is not None else None) != contract["index_fingerprint"]:
        raise TaskGraphError("prospective QA standards index is stale: " + contract["index_path"])
    leaves = {builtin_source_path(leaf["path"]) or leaf["path"]: leaf for leaf in contract["leaves"]}
    seen = set()
    for entry in applicable:
        if not isinstance(entry, dict) or set(entry) != STANDARD_LEAF_FIELDS - {"domain"}:
            raise TaskGraphError("each applicable QA leaf requires path, content_fingerprint and rule_ids")
        relative = safe_relative_path(entry["path"], "applicable QA standards source")
        if not canonical_standard_source_path(relative, contract["root"]):
            raise TaskGraphError(f"invalid applicable QA standards source: {relative}")
        builtin = builtin_source_path(relative)
        name = builtin or relative
        if name in seen:
            raise TaskGraphError(f"duplicate applicable QA standards source: {relative}")
        seen.add(name)
        rule_ids = _stable_id_list(entry["rule_ids"], f"applicable QA standards rules: {relative}")
        if not rule_ids:
            raise TaskGraphError(f"applicable QA standards source requires an explicit rule: {relative}")
        frozen = leaves.get(name)
        if frozen is None:
            raise TaskGraphError(f"prospective QA pack omits applicable standards source: {relative}")
        fingerprint = entry["content_fingerprint"]
        body = (read_builtin_source(builtin) if builtin and PLUGIN_ENV in os.environ
                else read_file(PACK_ROOT / builtin if builtin else root / relative))
        if body is None or fingerprint != frozen["content_fingerprint"] or hashlib.sha256(body).hexdigest() != fingerprint:
            raise TaskGraphError(f"prospective QA standards source is stale: {relative}")
        source_errors: list[str] = []
        text = body.decode("utf-8")
        validate_rule_definitions(text, relative, source_errors)
        if source_errors:
            raise TaskGraphError(f"invalid applicable QA standards rules in {relative}: " + "; ".join(source_errors))
        source_rules = {rule_id for rule_id, _ in STANDARD_RULE_RE.findall(text)}
        missing = sorted(set(rule_ids) - (set(frozen["rule_ids"]) & source_rules))
        if missing:
            raise TaskGraphError(f"prospective QA pack omits applicable standards rules in {relative}: {', '.join(missing)}")


def historical_builtin_catalog(payload: dict, sources: dict[str, bytes], *,
                               current_catalog: dict | None = None) -> dict | None:
    """Recover rule definitions from exact bytes pinned by the original graph's built-in leaves."""
    if not sources:
        return None
    contract = payload.get("standards_contract")
    leaves = contract.get("leaves") if isinstance(contract, dict) else None
    if not isinstance(leaves, list):
        raise TaskGraphError("historical standards require the original graph's frozen leaves")
    catalog = (builtin_standard_rule_catalog(PACK_ROOT) if current_catalog is None else current_catalog.copy())
    for source, body in sources.items():
        domain = BUILTIN_STANDARD_SOURCES.get(source)
        if domain is None:
            raise TaskGraphError("historical standards require a canonical built-in source")
        matches = [leaf for leaf in leaves if isinstance(leaf, dict) and isinstance(leaf.get("path"), str)
                   and builtin_source_path(leaf["path"]) == source]
        digest = hashlib.sha256(body).hexdigest()
        if (len(matches) != 1 or matches[0].get("content_fingerprint") != digest
                or matches[0].get("domain") != domain):
            raise TaskGraphError(f"historical standards bytes do not match the original frozen leaf: {source}")
        content = body.decode("utf-8")
        errors: list[str] = []
        validate_rule_definitions(content, source, errors)
        rules = STANDARD_RULE_RE.findall(content)
        if (errors or re.findall(r"(?im)^- Domain: (engineering|design)\s*$", content) != [domain]
                or not rules or len(dict(rules)) != len(rules)):
            raise TaskGraphError(f"invalid original historical built-in standards source: {source}")
        catalog[source] = {"domain": domain, "content_fingerprint": digest, "rules": dict(rules)}
    return catalog


def registered_builtin_history(payload: dict) -> dict | None:
    """只为池内已登记原件解析内置历史规则，原合同继续决定须校验的叶。"""
    contract = payload.get("standards_contract")
    leaves = contract.get("leaves") if isinstance(contract, dict) else None
    if not isinstance(leaves, list):
        return None
    frozen = []
    for leaf in leaves:
        if not isinstance(leaf, dict) or not isinstance(leaf.get("path"), str):
            continue
        source = builtin_source_path(leaf["path"])
        digest = leaf.get("content_fingerprint")
        if source is not None and isinstance(digest, str) and SHA256_RE.fullmatch(digest):
            frozen.append((source, digest))
    if not frozen:
        return None
    current = builtin_standard_rule_catalog(PACK_ROOT)
    sources = {}
    for source, digest in frozen:
        if digest == current[source]["content_fingerprint"]:
            continue
        if (source, digest) not in _REGISTERED_BUILTIN_HISTORY:
            raise TaskGraphError(f"unrecognized historical builtin standards source: {source} (SHA-256 {digest})")
        archive = f"{source.rsplit('/', 1)[0]}/history/{digest}.md"
        try:
            body = read_source(archive) if PLUGIN_ENV in os.environ else read_file(PACK_ROOT / archive)
        except (OSError, ValueError) as exc:
            raise TaskGraphError(f"historical builtin standards source unavailable: {archive}: {exc}") from exc
        if body is None:
            raise TaskGraphError(f"missing historical builtin standards source: {archive}")
        if hashlib.sha256(body).hexdigest() != digest:
            raise TaskGraphError(f"historical builtin standards source SHA-256 mismatch: {archive}")
        sources[source] = body
    return historical_builtin_catalog(payload, sources, current_catalog=current)


def resolve_standards_contract(payload: dict[str, Any], *,
                               builtin_catalog: dict | None = None) -> dict[str, Any] | None:
    """读取 PM 从统一规范目录冻结的机器合同。

    索引与目录边界由 ``project.yaml`` 解析，规则正文仍通过任务自己的
    ``controlled_document_access`` 按需携带，避免把整棵规范树塞入上下文。
    """

    if "engineering_contract" in payload:
        raise TaskGraphError(
            "engineering_contract is unsupported after the direct STANDARDS upgrade"
        )
    value = payload.get("standards_contract")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TaskGraphError("standards_contract must be an object")
    missing = STANDARDS_CONTRACT_FIELDS - set(value)
    unknown = set(value) - STANDARDS_CONTRACT_FIELDS
    if missing:
        raise TaskGraphError(
            "standards_contract is missing field(s): " + ", ".join(sorted(missing))
        )
    if unknown:
        raise TaskGraphError(
            "standards_contract has unsupported field(s): "
            + ", ".join(sorted(unknown))
        )

    index_path = safe_relative_path(
        value["index_path"], "standards_contract.index_path"
    )
    root = safe_relative_path(value["root"], "standards_contract.root")
    if is_within(index_path, root):
        raise TaskGraphError(
            "standards_contract.index_path must stay outside standards_contract.root"
        )
    fingerprint = value["index_fingerprint"]
    if fingerprint is not None and (not isinstance(fingerprint, str) or not SHA256_RE.fullmatch(fingerprint)):
        raise TaskGraphError(
            "standards_contract.index_fingerprint must be lowercase SHA-256"
        )
    required_engineering_rule_ids = _stable_id_list(
        value["required_engineering_rule_ids"],
        "standards_contract.required_engineering_rule_ids",
    )
    required_design_rule_ids = _stable_id_list(
        value["required_design_rule_ids"],
        "standards_contract.required_design_rule_ids",
    )
    raw_leaves = value["leaves"]
    if not isinstance(raw_leaves, list) or not raw_leaves:
        raise TaskGraphError("standards_contract.leaves must be a non-empty array")
    leaves: dict[str, dict[str, Any]] = {}
    domain_contract_rule_ids: dict[str, set[str]] = {
        "engineering": set(),
        "design": set(),
    }
    source_identities: set[str] = set()
    for position, raw_leaf in enumerate(raw_leaves):
        label = f"standards_contract.leaves[{position}]"
        if not isinstance(raw_leaf, dict):
            raise TaskGraphError(f"{label} must be an object")
        missing_leaf = STANDARD_LEAF_FIELDS - set(raw_leaf)
        unknown_leaf = set(raw_leaf) - STANDARD_LEAF_FIELDS
        if missing_leaf:
            raise TaskGraphError(
                f"{label} is missing field(s): {', '.join(sorted(missing_leaf))}"
            )
        if unknown_leaf:
            raise TaskGraphError(
                f"{label} has unsupported field(s): {', '.join(sorted(unknown_leaf))}"
            )
        leaf_path = safe_relative_path(raw_leaf["path"], f"{label}.path")
        identity = builtin_source_path(leaf_path) or leaf_path
        if identity.casefold() in source_identities:
            raise TaskGraphError("standards_contract.leaves must not duplicate paths")
        source_identities.add(identity.casefold())
        domain = raw_leaf["domain"]
        if domain not in {"engineering", "design"}:
            raise TaskGraphError(f"{label}.domain must be engineering or design")
        if not canonical_standard_source_path(leaf_path, root) or source_domain(leaf_path, root) != domain:
            raise TaskGraphError(f"{label}.path must be an exact builtin source or direct {domain} Markdown leaf inside {root}")
        leaf_fingerprint = raw_leaf["content_fingerprint"]
        if not isinstance(leaf_fingerprint, str) or not SHA256_RE.fullmatch(
            leaf_fingerprint
        ):
            raise TaskGraphError(f"{label}.content_fingerprint must be lowercase SHA-256")
        leaf_rule_ids = _stable_id_list(raw_leaf["rule_ids"], f"{label}.rule_ids")
        if not leaf_rule_ids:
            raise TaskGraphError(f"{label}.rule_ids must not be empty")
        builtin = builtin_source_path(leaf_path)
        if builtin is not None:
            # 固定内置来源可以由当前运行时直接核对；任意伪ID/陈旧SHA不能冒充平台底线。
            try:
                if builtin_catalog is None:
                    builtin_catalog = builtin_standard_rule_catalog(
                        Path(__file__).resolve().parents[3])
            except (OSError, UnicodeError, ValueError) as exc:
                raise TaskGraphError(f"invalid builtin standards sources: {exc}") from exc
            current = builtin_catalog[builtin]
            if leaf_fingerprint != current["content_fingerprint"]:
                raise TaskGraphError(f"{label} builtin standards fingerprint is stale")
            if set(leaf_rule_ids) - set(current["rules"]):
                raise TaskGraphError(f"{label} builtin standards source claims unknown rule(s)")
        duplicate_rule_ids = domain_contract_rule_ids[domain].intersection(leaf_rule_ids)
        if duplicate_rule_ids:
            raise TaskGraphError(
                f"standards_contract {domain} rule IDs must have one leaf owner: "
                + ", ".join(sorted(duplicate_rule_ids))
            )
        domain_contract_rule_ids[domain].update(leaf_rule_ids)
        leaves[leaf_path] = {
            "path": leaf_path,
            "domain": domain,
            "content_fingerprint": leaf_fingerprint,
            "rule_ids": leaf_rule_ids,
        }
    if fingerprint is None and any(builtin_source_path(path) is None for path in leaves):
        raise TaskGraphError("null index_fingerprint requires no project standards leaves")
    for domain, required_ids in (
        ("engineering", required_engineering_rule_ids),
        ("design", required_design_rule_ids),
    ):
        missing_from_leaves = sorted(
            set(required_ids) - domain_contract_rule_ids[domain]
        )
        if missing_from_leaves:
            raise TaskGraphError(
                f"standards_contract {domain} leaves are missing required rule(s): "
                + ", ".join(missing_from_leaves)
            )
    raw_protected = value["protected_paths"]
    if not isinstance(raw_protected, list):
        raise TaskGraphError("standards_contract.protected_paths must be an array")

    protected_paths: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for position, raw_policy in enumerate(raw_protected):
        label = f"standards_contract.protected_paths[{position}]"
        if not isinstance(raw_policy, dict):
            raise TaskGraphError(f"{label} must be an object")
        missing_policy = PROTECTED_PATH_FIELDS - set(raw_policy)
        unknown_policy = set(raw_policy) - PROTECTED_PATH_FIELDS
        if missing_policy:
            raise TaskGraphError(
                f"{label} is missing field(s): {', '.join(sorted(missing_policy))}"
            )
        if unknown_policy:
            raise TaskGraphError(
                f"{label} has unsupported field(s): {', '.join(sorted(unknown_policy))}"
            )
        protected_path = safe_relative_path(raw_policy["path"], f"{label}.path")
        if protected_path in seen_paths:
            raise TaskGraphError("standards_contract.protected_paths must not duplicate paths")
        seen_paths.add(protected_path)
        rule_id = nonempty_string(raw_policy["rule_id"], f"{label}.rule_id")
        if not AUTHORITY_ID_RE.fullmatch(rule_id):
            raise TaskGraphError(f"{label}.rule_id has an invalid stable identifier")
        if raw_policy["direct_edit"] != "forbidden_without_exception":
            raise TaskGraphError(
                f"{label}.direct_edit must be 'forbidden_without_exception'"
            )
        allowed_paths = tuple(
            safe_relative_path(item, f"{label}.allowed_paths[{item_position}]")
            for item_position, item in enumerate(
                string_list(raw_policy["allowed_paths"], f"{label}.allowed_paths")
            )
        )
        if len(set(allowed_paths)) != len(allowed_paths):
            raise TaskGraphError(f"{label}.allowed_paths must not contain duplicates")
        if any(not is_within(item, protected_path) for item in allowed_paths):
            raise TaskGraphError(f"{label}.allowed_paths must stay inside its protected path")
        protected_paths.append(
            {
                "path": protected_path,
                "rule_id": rule_id,
                "direct_edit": "forbidden_without_exception",
                "allowed_paths": allowed_paths,
            }
        )

    return {
        "index_path": index_path,
        "root": root,
        "index_fingerprint": fingerprint,
        "required_engineering_rule_ids": required_engineering_rule_ids,
        "required_design_rule_ids": required_design_rule_ids,
        "leaves": leaves,
        "protected_paths": tuple(protected_paths),
    }


def _validated_standards_exceptions(
    raw: dict[str, Any], index: int, owned_paths: tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    """验证受保护上游修改的显式例外，防止用一句自由文本绕过硬规则。"""

    value = raw.get("standards_exceptions", [])
    if not isinstance(value, list):
        raise TaskGraphError(f"tasks[{index}].standards_exceptions must be an array")
    result: dict[str, dict[str, Any]] = {}
    gates = set(string_list(raw["gates"], f"tasks[{index}].gates"))
    for position, raw_exception in enumerate(value):
        label = f"tasks[{index}].standards_exceptions[{position}]"
        if not isinstance(raw_exception, dict):
            raise TaskGraphError(f"{label} must be an object")
        missing = STANDARDS_EXCEPTION_FIELDS - set(raw_exception)
        unknown = set(raw_exception) - STANDARDS_EXCEPTION_FIELDS
        if missing:
            raise TaskGraphError(f"{label} is missing field(s): {', '.join(sorted(missing))}")
        if unknown:
            raise TaskGraphError(
                f"{label} has unsupported field(s): {', '.join(sorted(unknown))}"
            )
        rule_id = nonempty_string(raw_exception["rule_id"], f"{label}.rule_id")
        if not AUTHORITY_ID_RE.fullmatch(rule_id):
            raise TaskGraphError(f"{label}.rule_id has an invalid stable identifier")
        if rule_id in result:
            raise TaskGraphError(
                f"tasks[{index}].standards_exceptions must not duplicate rule_id {rule_id!r}"
            )
        gate = nonempty_string(raw_exception["gate"], f"{label}.gate")
        if not EXCEPTIONAL_GATE_RE.fullmatch(gate):
            raise TaskGraphError(f"{label}.gate must be an exceptional:<id> gate")
        if gate not in gates:
            raise TaskGraphError(
                f"tasks[{index}] standards exception {rule_id!r} must declare its exceptional gate"
            )
        reason = nonempty_string(raw_exception["reason"], f"{label}.reason")
        rollback_plan = nonempty_string(
            raw_exception["rollback_plan"], f"{label}.rollback_plan"
        )
        patch_surface = tuple(
            safe_relative_path(item, f"{label}.patch_surface[{item_position}]")
            for item_position, item in enumerate(
                string_list(raw_exception["patch_surface"], f"{label}.patch_surface")
            )
        )
        if not patch_surface:
            raise TaskGraphError(f"{label}.patch_surface must not be empty")
        if len(set(patch_surface)) != len(patch_surface):
            raise TaskGraphError(f"{label}.patch_surface must not contain duplicates")
        # 例外记录描述的是本任务实际补丁面，而不是可任意扩张的上游授权。
        # 因此使用有方向的包含关系，不能用“相交”接受 owned_paths 外的父目录。
        if any(
            not any(is_within(item, owned_path) for owned_path in owned_paths)
            for item in patch_surface
        ):
            raise TaskGraphError(f"{label}.patch_surface must stay within task owned_paths")
        verification_commands = string_list(
            raw_exception["verification_commands"], f"{label}.verification_commands"
        )
        if not verification_commands or any(not command.strip() for command in verification_commands):
            raise TaskGraphError(f"{label}.verification_commands must contain real commands")
        result[rule_id] = {
            "gate": gate,
            "reason": reason,
            "rollback_plan": rollback_plan,
            "patch_surface": patch_surface,
            "verification_commands": verification_commands,
        }
    return result


def validate_standards_access(
    raw: dict[str, Any],
    index: int,
    standards_contract: dict[str, Any] | None,
) -> None:
    """验证 Writer 对统一规范索引和最小相关叶文档的按需读取合同。

    后端等非 UI Writer 只要求工程规则；生产 UI 同时要求工程与设计规则；
    原型设计 Writer 只要求设计规则。每个必需领域都必须独立覆盖全部写路径，
    防止用一份宽泛索引或另一领域的规则伪装成完整规范覆盖。
    """

    if raw.get("task_type") != "writer":
        return
    if standards_contract is None:
        raise TaskGraphError(f"tasks[{index}] writer requires standards_contract")
    if "controlled_document_access" not in raw:
        raise TaskGraphError(
            f"tasks[{index}] writer requires controlled_document_access"
        )
    audit_surfaces = set(
        string_list(raw.get("audit_surfaces"), f"tasks[{index}].audit_surfaces")
    )
    if "standards-conformance" not in audit_surfaces:
        raise TaskGraphError(
            f"tasks[{index}] writer requires standards-conformance audit surface"
        )

    value = raw["controlled_document_access"]
    if not isinstance(value, dict):
        raise TaskGraphError(f"tasks[{index}].controlled_document_access must be an object")
    missing = CONTROLLED_DOCUMENT_ACCESS_FIELDS - set(value)
    unknown = set(value) - CONTROLLED_DOCUMENT_ACCESS_FIELDS
    if missing:
        raise TaskGraphError(
            f"tasks[{index}].controlled_document_access is missing field(s): "
            f"{', '.join(sorted(missing))}"
        )
    if unknown:
        raise TaskGraphError(
            f"tasks[{index}].controlled_document_access has unsupported field(s): "
            f"{', '.join(sorted(unknown))}"
        )
    # 两种 3.x 适配器均归项目所有；具体文件的读取与插件来源认证各自独立。
    if value["adapter"] not in ("project.yaml", ".awf/project.yaml"):
        raise TaskGraphError(f"tasks[{index}].controlled_document_access.adapter must be project.yaml or .awf/project.yaml")
    documents = value["documents"]
    if not isinstance(documents, list):
        raise TaskGraphError(
            f"tasks[{index}].controlled_document_access.documents must be an array"
        )

    normalized_documents: list[dict[str, Any]] = []
    seen_document_paths: set[str] = set()
    for position, document in enumerate(documents):
        label = f"tasks[{index}].controlled_document_access.documents[{position}]"
        if not isinstance(document, dict):
            raise TaskGraphError(f"{label} must be an object")
        missing_document = CONTROLLED_DOCUMENT_FIELDS - set(document)
        unknown_document = set(document) - CONTROLLED_DOCUMENT_FIELDS
        if missing_document:
            raise TaskGraphError(
                f"{label} is missing field(s): {', '.join(sorted(missing_document))}"
            )
        if unknown_document:
            raise TaskGraphError(
                f"{label} has unsupported field(s): {', '.join(sorted(unknown_document))}"
            )
        path = safe_relative_path(document["path"], f"{label}.path")
        if path in seen_document_paths:
            raise TaskGraphError(
                f"tasks[{index}].controlled_document_access.documents must not duplicate paths"
            )
        seen_document_paths.add(path)
        mode = document["mode"]
        if mode not in {"targeted", "full", "skip"}:
            raise TaskGraphError(f"{label}.mode must be targeted, full, or skip")
        reason = nonempty_string(document["reason"], f"{label}.reason")
        sections = string_list(document["sections_or_queries"], f"{label}.sections_or_queries")
        if any(not item.strip() for item in sections) or len(set(sections)) != len(sections):
            raise TaskGraphError(
                f"{label}.sections_or_queries must contain unique non-empty values"
            )
        if mode == "targeted" and not sections:
            raise TaskGraphError(f"{label} targeted access requires sections_or_queries")
        fingerprint = document["content_fingerprint"]
        if not isinstance(fingerprint, str) or not SHA256_RE.fullmatch(fingerprint):
            raise TaskGraphError(f"{label}.content_fingerprint must be lowercase SHA-256")
        applies_to = tuple(
            safe_relative_path(item, f"{label}.applies_to[{item_position}]")
            for item_position, item in enumerate(
                string_list(document["applies_to"], f"{label}.applies_to")
            )
        )
        if len(set(applies_to)) != len(applies_to):
            raise TaskGraphError(f"{label}.applies_to must not contain duplicates")
        rule_ids = _stable_id_list(document["rule_ids"], f"{label}.rule_ids")
        if rule_ids and path not in standards_contract["leaves"]:
            raise TaskGraphError(f"{label} standards rule source is absent from contract: {path!r}")
        # 每条规范读取都必须验证，不能因领域不在 required_domains 中便静默过滤。
        # 原型是单独的证据分支；其余旧目录/未知叶子不允许假装普通文档加入读集合。
        standards_root = standards_contract["root"]
        if builtin_source_path(path) is not None or is_within(path.casefold(), standards_root.casefold()):
            prototype_root = f"{standards_root}/prototype"
            if not is_within(path, prototype_root):
                leaf = standards_contract["leaves"].get(path)
                if not canonical_standard_source_path(path, standards_root) or leaf is None:
                    raise TaskGraphError(f"{label} standards leaf is absent from contract or not canonical: {path!r}")
                if fingerprint != leaf["content_fingerprint"]:
                    raise TaskGraphError(f"tasks[{index}] {leaf['domain']} standards leaf fingerprint is stale: {path!r}")
                if set(rule_ids) - set(leaf["rule_ids"]):
                    raise TaskGraphError(f"{label} standards leaf claims unknown rule(s)")
            elif rule_ids:
                raise TaskGraphError(f"{label} prototype evidence must not claim standards rule IDs")
        normalized_documents.append(
            {
                "path": path,
                "mode": mode,
                "reason": reason,
                "sections_or_queries": sections,
                "content_fingerprint": fingerprint,
                "applies_to": applies_to,
                "rule_ids": rule_ids,
            }
        )

    index_documents = [
        document
        for document in normalized_documents
        if document["path"] == standards_contract["index_path"]
    ]
    index_required = standards_contract["index_fingerprint"] is not None
    if len(index_documents) != int(index_required):
        raise TaskGraphError(
            f"tasks[{index}] must include configured STANDARDS index exactly once when present, and omit it when absent"
        )
    index_document = index_documents[0] if index_required else None
    if index_document is not None and index_document["mode"] == "skip":
        raise TaskGraphError(f"tasks[{index}] must not skip the STANDARDS index")
    if index_document is not None and index_document["content_fingerprint"] != standards_contract["index_fingerprint"]:
        raise TaskGraphError(f"tasks[{index}] STANDARDS index fingerprint does not match contract")
    if index_document is not None and index_document["rule_ids"]:
        raise TaskGraphError(f"tasks[{index}] STANDARDS index must not claim leaf rule IDs")

    owned_paths = tuple(
        safe_relative_path(item, f"tasks[{index}].owned_paths[{position}]")
        for position, item in enumerate(
            string_list(raw["owned_paths"], f"tasks[{index}].owned_paths")
        )
    )
    for owned_path in owned_paths:
        if index_document is not None and not any(
            is_within(owned_path, access_path)
            for access_path in index_document["applies_to"]
        ):
            raise TaskGraphError(
                f"tasks[{index}] STANDARDS index does not cover owned path {owned_path!r}"
            )

    surface_kind = raw.get("surface_kind")
    required_domains = (
        ("design",)
        if surface_kind == "design_ui"
        else ("engineering", "design")
        if surface_kind == "production_ui"
        else ("engineering",)
    )
    domain_rule_ids: dict[str, set[str]] = {}
    for domain in required_domains:
        domain_documents = [
            document
            for document in normalized_documents
            if source_domain(document["path"], standards_contract["root"]) == domain
        ]
        if not domain_documents:
            raise TaskGraphError(
                f"tasks[{index}] requires at least one selected {domain} standards leaf"
            )
        if any(not document["path"].endswith(".md") for document in domain_documents):
            raise TaskGraphError(
                f"tasks[{index}] selected {domain} standards leaves must be Markdown files"
            )
        for document in domain_documents:
            leaf_contract = standards_contract["leaves"].get(document["path"])
            if leaf_contract is None or leaf_contract["domain"] != domain:
                raise TaskGraphError(
                    f"tasks[{index}] selected {domain} standards leaf is absent from contract: "
                    f"{document['path']!r}"
                )
            if document["content_fingerprint"] != leaf_contract["content_fingerprint"]:
                raise TaskGraphError(
                    f"tasks[{index}] {domain} standards leaf fingerprint is stale: "
                    f"{document['path']!r}"
                )
            unknown_leaf_rules = sorted(
                set(document["rule_ids"]) - set(leaf_contract["rule_ids"])
            )
            if unknown_leaf_rules:
                raise TaskGraphError(
                    f"tasks[{index}] {domain} standards leaf claims unknown rule(s): "
                    + ", ".join(unknown_leaf_rules)
                )
        if any(document["mode"] == "skip" for document in domain_documents):
            raise TaskGraphError(
                f"tasks[{index}] must not skip a selected {domain} standards leaf"
            )
        for owned_path in owned_paths:
            if not any(
                is_within(owned_path, access_path)
                for document in domain_documents
                for access_path in document["applies_to"]
            ):
                raise TaskGraphError(
                    f"tasks[{index}] {domain} standards do not cover owned path {owned_path!r}"
                )
        selected_rule_ids = {
            rule_id for document in domain_documents for rule_id in document["rule_ids"]
        }
        required_rule_ids = set(
            standards_contract[f"required_{domain}_rule_ids"]
        )
        if not required_rule_ids:
            raise TaskGraphError(
                f"tasks[{index}] requires non-empty applicable {domain} rule IDs"
            )
        missing_rules = sorted(required_rule_ids - selected_rule_ids)
        if missing_rules:
            raise TaskGraphError(
                f"tasks[{index}] {domain} standards are missing required rule(s): "
                f"{', '.join(missing_rules)}"
            )
        domain_rule_ids[domain] = selected_rule_ids

    # schema 2没有GENERAL替代内置来源的旧窗口。项目叶只补业务特有规则，每个适用领域
    # 都必须显式读取实际内置底线；索引/项目规则覆盖不能冒充内置来源覆盖。
    for domain in required_domains:
        baselines = [document for document in normalized_documents
                     if builtin_source_path(document["path"]) is not None
                     and source_domain(document["path"], standards_contract["root"]) == domain
                     and document["mode"] != "skip"]
        if not baselines:
            raise TaskGraphError(f"tasks[{index}] requires selected builtin {domain} baseline in standards_contract")
        for owned_path in owned_paths:
            if not any(
                is_within(owned_path, access_path)
                for document in baselines for access_path in document["applies_to"]
            ):
                raise TaskGraphError(
                    f"tasks[{index}] builtin {domain} baseline does not cover owned path {owned_path!r}"
                )

    exceptions = _validated_standards_exceptions(raw, index, owned_paths)
    touched_protected_rules: set[str] = set()
    engineering_rule_ids = domain_rule_ids.get("engineering", set())
    for policy in standards_contract["protected_paths"]:
        touched_paths: list[str] = []
        for owned_path in owned_paths:
            if not paths_overlap(owned_path, policy["path"]):
                continue
            # 父目录所有权同样包含其下的受保护源码。取两条路径交集的较窄边界，
            # 既阻止用 vendor 绕过 vendor/core，也不要求例外覆盖无关兄弟目录。
            touched_path = (
                owned_path
                if is_within(owned_path, policy["path"])
                else policy["path"]
            )
            # 只有整个交集都在明确允许的子树中才免例外。若任务拥有更宽目录，
            # 不能因为其中有一个 allowed_paths 子目录便把其余保护区域一并放行。
            if any(is_within(touched_path, allowed) for allowed in policy["allowed_paths"]):
                continue
            touched_paths.append(touched_path)
        if not touched_paths:
            continue
        rule_id = policy["rule_id"]
        touched_protected_rules.add(rule_id)
        if rule_id not in engineering_rule_ids:
            raise TaskGraphError(
                f"tasks[{index}] protected path requires engineering rule {rule_id!r}"
            )
        exception = exceptions.get(rule_id)
        if exception is None:
            raise TaskGraphError(
                f"tasks[{index}] writes protected path {policy['path']!r} "
                f"without an approved standards exception for {rule_id!r}"
            )
        for touched_path in touched_paths:
            if not any(
                is_within(touched_path, patch_path)
                for patch_path in exception["patch_surface"]
            ):
                raise TaskGraphError(
                    f"tasks[{index}] standards exception {rule_id!r} does not cover "
                    f"protected path {touched_path!r}"
                )
    unused_exceptions = sorted(set(exceptions) - touched_protected_rules)
    if unused_exceptions:
        raise TaskGraphError(
            f"tasks[{index}] declares unused standards exception(s): "
            f"{', '.join(unused_exceptions)}"
        )
