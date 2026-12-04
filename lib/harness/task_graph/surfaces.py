"""校验计划的角色和交付表面、UI 授权及原型依赖。"""

from __future__ import annotations

import re
from typing import Any

from lib.documents.standard_paths import canonical_standard_path, standard_domain

from .fields import (
    AUTHORITY_ID_RE, SHA256_RE, is_within, nonempty_string, paths_overlap,
    safe_relative_path, string_list,
)
from .model import TaskGraphError


UI_CHANGE_FIELDS = {
    "route",
    "design_delta",
    "prototype_policy",
    "prototype_decision",
    "design_authority_refs",
    "affected_surfaces",
    "justification",
}
PROTOTYPE_DECISION_FIELDS = {
    "source",
    "choice_ref",
    "requirement_fingerprint",
    "affected_surfaces",
    "recommended_policy",
    "recommendation_reason",
    "selected_policy",
}
UI_AUTHORITY_REF_FIELDS = {
    "kind",
    "authority_id",
    "path",
    "anchor",
    "content_fingerprint",
    "resolution_state",
}
UI_CONTRACT_FIELDS = {"prototype_paths"}
UI_ROUTES = {"UI-Conformance", "UI-Patch", "UI-Page", "UI-Flow"}
UI_DESIGN_ROUTES = UI_ROUTES - {"UI-Conformance"}
PROTOTYPE_POLICIES = {"not_applicable", "required", "waived_by_user"}
USER_SELECTABLE_PROTOTYPE_POLICIES = {"required", "waived_by_user"}
UI_AUTHORITY_KINDS = {
    "controlled_document",
    "prototype_contract",
    "design_standard",
    "production_baseline",
}
USER_CHOICE_REF_RE = re.compile(r"user:[a-z0-9][a-z0-9._:/-]*\Z")


def resolve_ui_contract(payload: dict[str, Any], required: bool) -> tuple[str, ...]:
    """读取 PM 从 project.yaml 解析并冻结到快照中的原型路径边界。"""

    value = payload.get("ui_contract")
    if value is None:
        if required:
            raise TaskGraphError(
                "production_ui or design_ui tasks require ui_contract prototype_paths"
            )
        return ()
    if not isinstance(value, dict):
        raise TaskGraphError("ui_contract must be an object")
    missing = UI_CONTRACT_FIELDS - set(value)
    unknown = set(value) - UI_CONTRACT_FIELDS
    if missing:
        raise TaskGraphError(f"ui_contract is missing field(s): {', '.join(sorted(missing))}")
    if unknown:
        raise TaskGraphError(
            f"ui_contract has unsupported field(s): {', '.join(sorted(unknown))}"
        )
    raw_paths = string_list(value["prototype_paths"], "ui_contract.prototype_paths")
    if not raw_paths:
        raise TaskGraphError("ui_contract.prototype_paths must not be empty")
    paths = tuple(
        safe_relative_path(path, f"ui_contract.prototype_paths[{position}]")
        for position, path in enumerate(raw_paths)
    )
    if len(set(paths)) != len(paths):
        raise TaskGraphError("ui_contract.prototype_paths must not contain duplicates")
    return paths


def _validate_authority_refs(value: Any, label: str) -> tuple[dict[str, str], ...]:
    """验证已解析且冻结的设计依据，防止自由文本引用伪装成机器证据。"""

    if not isinstance(value, list):
        raise TaskGraphError(f"{label} must be an array of resolved authority objects")
    refs: list[dict[str, str]] = []
    identities: set[tuple[str, str, str]] = set()
    for position, raw_ref in enumerate(value):
        ref_label = f"{label}[{position}]"
        if not isinstance(raw_ref, dict):
            raise TaskGraphError(f"{ref_label} must be an object")
        missing = UI_AUTHORITY_REF_FIELDS - set(raw_ref)
        unknown = set(raw_ref) - UI_AUTHORITY_REF_FIELDS
        if missing:
            raise TaskGraphError(
                f"{ref_label} is missing field(s): {', '.join(sorted(missing))}"
            )
        if unknown:
            raise TaskGraphError(
                f"{ref_label} has unsupported field(s): {', '.join(sorted(unknown))}"
            )
        if not all(isinstance(raw_ref[field], str) for field in UI_AUTHORITY_REF_FIELDS):
            raise TaskGraphError(f"{ref_label} fields must all be strings")

        kind = raw_ref["kind"]
        authority_id = raw_ref["authority_id"]
        anchor = raw_ref["anchor"]
        fingerprint = raw_ref["content_fingerprint"]
        if kind not in UI_AUTHORITY_KINDS:
            raise TaskGraphError(f"{ref_label}.kind is unsupported: {kind!r}")
        if not AUTHORITY_ID_RE.fullmatch(authority_id):
            raise TaskGraphError(f"{ref_label}.authority_id has an invalid stable identifier")
        path = safe_relative_path(raw_ref["path"], f"{ref_label}.path")
        if not anchor.strip():
            raise TaskGraphError(f"{ref_label}.anchor must be non-empty")
        if not SHA256_RE.fullmatch(fingerprint):
            raise TaskGraphError(f"{ref_label}.content_fingerprint must be lowercase SHA-256")
        if raw_ref["resolution_state"] != "resolved":
            raise TaskGraphError(f"{ref_label}.resolution_state must be 'resolved'")

        identity = (authority_id, path, anchor)
        if identity in identities:
            raise TaskGraphError(f"{label} must not contain duplicate authorities")
        identities.add(identity)
        refs.append(
            {
                "kind": kind,
                "authority_id": authority_id,
                "path": path,
                "anchor": anchor,
                "content_fingerprint": fingerprint,
                "resolution_state": "resolved",
            }
        )
    return tuple(refs)


def _validate_authority_path_bindings(
    authority_refs: tuple[dict[str, str], ...],
    prototype_paths: tuple[str, ...],
    design_standards_root: str | None,
    design_standard_fingerprints: dict[str, str],
    label: str,
) -> None:
    """把结构化 authority 的类型绑定到适配器冻结路径，阻止只改 kind 标签的伪证据。"""

    for position, ref in enumerate(authority_refs):
        ref_label = f"{label}[{position}]"
        kind = ref["kind"]
        path = ref["path"]
        inside_prototype = any(
            is_within(path, prototype_path) for prototype_path in prototype_paths
        )
        inside_design_standards = (
            design_standards_root is not None
            and standard_domain(path, design_standards_root) == "design"
        )
        configured_design_standard = path in design_standard_fingerprints

        if (
            design_standards_root is not None
            and is_within(path, design_standards_root)
            and not inside_prototype
            and standard_domain(path, design_standards_root) is None
        ):
            raise TaskGraphError(f"{ref_label} standards authority must be a shallow Markdown leaf")

        if kind == "prototype_contract" and not inside_prototype:
            raise TaskGraphError(
                f"{ref_label} prototype_contract path must be inside ui_contract.prototype_paths"
            )
        if kind == "design_standard" and not configured_design_standard:
            raise TaskGraphError(
                f"{ref_label} design_standard path must match a frozen design leaf "
                "in standards_contract.leaves"
            )
        # 规范依据与读取合同必须指向同一个已采用版本，不能只刷新读集合后
        # 仍把旧 authority 标记为 resolved。原型使用依赖指纹，不做逐文档比较。
        if kind == "design_standard" and (
            ref["content_fingerprint"] != design_standard_fingerprints[path]
        ):
            raise TaskGraphError(
                f"{ref_label} design_standard fingerprint must match the current "
                "standards_contract leaf"
            )
        if inside_prototype and kind != "prototype_contract":
            raise TaskGraphError(
                f"{ref_label} path inside ui_contract.prototype_paths must use "
                "kind prototype_contract"
            )
        if inside_design_standards and kind != "design_standard":
            raise TaskGraphError(
                f"{ref_label} design leaf inside standards_contract.root must use "
                "kind design_standard"
            )


def _overlaps_design_path(
    owned_path: str, prototype_paths: tuple[str, ...], standards_root: str | None
) -> bool:
    """浅层化后仍拒绝生产 Writer 占有设计叶、原型或它们的祖先目录。

    设计文件前缀形成可在文件尚未生成时检查的边界；无需赋予 UI Agent 整个
    standards/ 的写权限，也不能借由修改 domain 标签获得工程规范的修改权。
    """

    return any(paths_overlap(owned_path.casefold(), path.casefold()) for path in prototype_paths) or (
        standards_root is not None
        and (
            is_within(standards_root.casefold(), owned_path.casefold())
            or standard_domain(owned_path, standards_root) == "design"
        )
    )


def validate_plan_contract(
    raw: dict[str, Any],
    index: int,
    prototype_paths: tuple[str, ...],
    design_standards_root: str | None,
    request_scope: str | None,
) -> None:
    """校验带角色任务的计划外壳，并显式标记生产 UI，避免漏掉 ui_change。"""

    # 设计路径的写入资格是全图不变量，不能依赖任务自报的 role/surface_kind 才触发。
    # 因此先检查每个 Writer；这样非设计角色、无角色任务和过宽父目录都无法改写
    # 一致性路由引用的冻结原型后，再让生产任务跳过视觉批准。
    if raw.get("task_type") == "writer" and (prototype_paths or design_standards_root):
        owned_paths = tuple(
            safe_relative_path(path, f"tasks[{index}].owned_paths[{position}]")
            for position, path in enumerate(
                string_list(raw["owned_paths"], f"tasks[{index}].owned_paths")
            )
        )
        overlaps_design_boundary = any(
            _overlaps_design_path(owned_path, prototype_paths, design_standards_root)
            for owned_path in owned_paths
        )
        # 规范正文直接存放于根目录；旧层级或任意嵌套文件不能恢复平行权威。
        for owned_path in owned_paths:
            if (
                design_standards_root is not None
                and is_within(owned_path.casefold(), design_standards_root.casefold())
                and owned_path != design_standards_root
                and not any(is_within(owned_path, path) for path in prototype_paths)
                and not canonical_standard_path(owned_path, design_standards_root)
            ):
                raise TaskGraphError(f"tasks[{index}] standards writes require exact shallow Markdown leaves")
        is_design_writer = (
            raw.get("role") == "xy-uiux"
            and raw.get("surface_kind") == "design_ui"
        )
        # production_ui 有更具体的 ui_change 路径错误，交给后续路由校验输出；
        # 其他 Writer 在这里统一拒绝角色伪装或缺失角色。
        if (
            overlaps_design_boundary
            and raw.get("surface_kind") != "production_ui"
            and not is_design_writer
        ):
            raise TaskGraphError(
                f"tasks[{index}] writer overlapping a typed design path must use "
                "role xy-uiux and surface_kind design_ui"
            )

    # 纯规范维护沿用设计角色，不另造一个宿主角色；显式模式只缩小写入权限，
    # 不能被生产角色或无角色任务拿来规避原型选择和设计路径的保护。
    if "design_mode" in raw:
        mode = raw["design_mode"]
        if not isinstance(mode, str) or mode not in {"prototype", "standards_only"}:
            raise TaskGraphError(f"tasks[{index}].design_mode is unsupported")
        if raw.get("role") != "xy-uiux" or raw.get("surface_kind") != "design_ui":
            raise TaskGraphError(f"tasks[{index}].design_mode requires xy-uiux + design_ui")

    if "role" not in raw:
        # 运行时快照中的 Writer 必须能追溯到唯一实现角色；否则它既能绕过角色路由，
        # 也能绕过工程规范必读门禁。只读、证据和 QA 任务仍可省略实现角色。
        if raw.get("task_type") == "writer":
            raise TaskGraphError(f"tasks[{index}] writer requires a non-empty role")
        if "surface_kind" in raw or "qa_scope" in raw or "ui_change" in raw:
            raise TaskGraphError(
                f"tasks[{index}] plan-only UI fields require a non-empty role"
            )
        return
    role = raw["role"]
    if not isinstance(role, str) or not role.strip():
        raise TaskGraphError(f"tasks[{index}].role must be non-empty")
    if raw.get("task_type") == "writer" and role == "xy-qa":
        raise TaskGraphError(f"tasks[{index}] writer cannot use role xy-qa")
    if "surface_kind" not in raw:
        raise TaskGraphError(f"tasks[{index}] with role requires surface_kind")
    if "qa_scope" not in raw and raw.get("workflow_level") != "Light":
        raise TaskGraphError(f"tasks[{index}] with role requires qa_scope")
    if "qa_scope" in raw and raw["qa_scope"] != "request":
        raise TaskGraphError(f"tasks[{index}].qa_scope must be 'request'")
    surface_kind = raw["surface_kind"]
    if not isinstance(surface_kind, str) or surface_kind not in {"production_ui", "design_ui", "non_ui"}:
        raise TaskGraphError(f"tasks[{index}].surface_kind is unsupported: {surface_kind!r}")
    if "solution_consultation" in raw:
        from lib.project.project_discovery import IMPLEMENTATION_ROLES
        # 普通历史证据任务可能用路径作资源锁；明确的方案咨询从创建到正式交接都
        # 没有项目文件所有权。所读源码、规范及独立结果证据由各自读取合同表达。
        if (raw["solution_consultation"] is not True or raw.get("workflow_level") != "Full"
                or raw.get("task_type") != "read_only" or raw.get("owned_paths") != []
                or {"design_mode", "ui_change", "standards_exceptions"} & raw.keys()
                or (role, surface_kind) != ("xy-uiux", "design_ui")
                and not (role in IMPLEMENTATION_ROLES and surface_kind == "non_ui")):
            raise TaskGraphError(f"tasks[{index}] solution_consultation requires a Full read_only engineering "
                                 "or design role, empty owned_paths and no design or production write mode")
    if role == "xy-uiux" and surface_kind != "design_ui":
        raise TaskGraphError(
            f"tasks[{index}] role xy-uiux requires surface_kind design_ui"
        )
    audit_surfaces = set(
        string_list(raw.get("audit_surfaces"), f"tasks[{index}].audit_surfaces")
    )

    if surface_kind == "production_ui":
        if raw.get("task_type") != "writer":
            raise TaskGraphError(f"tasks[{index}] production_ui must be a writer")
        if role in {"xy-uiux", "xy-qa"}:
            raise TaskGraphError(f"tasks[{index}] production_ui cannot use role {role}")
        if not isinstance(raw.get("ui_change"), dict):
            raise TaskGraphError(f"tasks[{index}] production_ui requires ui_change")
        if not {"ui", "accessibility"}.issubset(audit_surfaces):
            raise TaskGraphError(
                f"tasks[{index}] production_ui requires ui and accessibility audit surfaces"
            )
        return

    if surface_kind == "design_ui":
        # 仅原型的每个设计委托可以直接使用原 Light 单包。请求范围取自包顶层；
        # 角色、精确路径、需求和方案批准仍走同一校验，不能靠自称原型降级生产 UI。
        if raw.get("workflow_level") == "Light" and request_scope != "prototype_only":
            raise TaskGraphError(f"tasks[{index}] design work requires Full or an explicit prototype_only pack")
        if role != "xy-uiux":
            raise TaskGraphError(f"tasks[{index}] design_ui must use role xy-uiux")
        if raw.get("solution_consultation") is True:
            # 正常实施委托中，PM 可先请设计角色核实现状或说明选项。咨询复用设计
            # 领域的读取依据，但只有 Writer 才可以申请文件、原型模式或生产变更。
            # 原请求范围仍由公共校验检查；此节点不能替代下游要求的原型 Writer。
            return
        if raw.get("task_type") != "writer":
            raise TaskGraphError(f"tasks[{index}] design_ui must be a writer or an explicit read_only solution_consultation")
        if "ui_change" in raw:
            raise TaskGraphError(f"tasks[{index}] design_ui must not carry production ui_change")
        gates = string_list(raw["gates"], f"tasks[{index}].gates")
        if "requirements_approved" not in gates:
            raise TaskGraphError(f"tasks[{index}] design_ui requires requirements_approved")
        if not {"ui", "accessibility"}.issubset(audit_surfaces):
            raise TaskGraphError(
                f"tasks[{index}] design_ui requires ui and accessibility audit surfaces"
            )
        owned_paths = tuple(
            safe_relative_path(path, f"tasks[{index}].owned_paths[{position}]")
            for position, path in enumerate(
                string_list(raw["owned_paths"], f"tasks[{index}].owned_paths")
            )
        )
        if not owned_paths:
            raise TaskGraphError(f"tasks[{index}] design_ui requires owned_paths")
        if raw.get("design_mode", "prototype") == "standards_only":
            # 标准维护不制作原型，也不消费或制造视觉批准。这里按路径交集检查，
            # 同时拒绝整个 design 根目录、prototype 父目录、HTML/CSS 与生产源码。
            if any(gate == "visual_approved" or gate.startswith("visual_approved:") for gate in gates):
                raise TaskGraphError(f"tasks[{index}] standards_only must not declare a visual gate")
            for owned_path in owned_paths:
                if (
                    design_standards_root is None
                    or standard_domain(owned_path, design_standards_root) != "design"
                ):
                    raise TaskGraphError(
                        f"tasks[{index}] standards_only owns only exact design-standard Markdown leaves: {owned_path!r}"
                    )
            return
        for owned_path in owned_paths:
            # 原型与设计规范都是目录边界，但 Writer 只能拥有其中的具体叶路径，
            # 不能把整个设计规范根目录声明为自己的写权限。
            inside_prototype = any(
                is_within(owned_path, boundary) for boundary in prototype_paths
            )
            inside_design_standards = (
                design_standards_root is not None
                and standard_domain(owned_path, design_standards_root) == "design"
            )
            if not inside_prototype and not inside_design_standards:
                raise TaskGraphError(
                    f"tasks[{index}] design_ui owned path must be inside a configured "
                    f"prototype or design-standards path: {owned_path!r}"
                )
        return

    if "ui_change" in raw:
        raise TaskGraphError(f"tasks[{index}] non_ui must not carry ui_change")
    # QA/read-only 任务可以审计 UI，但只有 Writer 把 UI 审计面标成 non_ui 时才构成
    # 生产分类矛盾；否则会误伤统一 QA 对多表面的请求级审计。
    if raw.get("task_type") == "writer" and (
        "ui" in audit_surfaces or "accessibility" in audit_surfaces
    ):
        raise TaskGraphError(
            f"tasks[{index}] non_ui conflicts with ui or accessibility audit surfaces"
        )


def _validate_prototype_decision(
    value: Any,
    label: str,
    affected_surfaces: tuple[str, ...],
    current_requirement_fingerprint: Any,
    current_prototype_policy: str,
) -> None:
    """验证需求确认中的原型选择，防止 PM 用默认值替代用户决定。

    设计变更的两条生产路径都必须携带同一份选择记录：PM 先给出建议和理由，
    用户再选择制作原型或直接开发。记录同时绑定冻结需求与精确 UI 表面，避免
    旧选择被复用到扩大的范围；推荐结果可以与用户选择不同，但最终策略必须
    与用户选择一致。
    """

    if not isinstance(value, dict):
        raise TaskGraphError(f"{label} requires prototype_decision")
    missing = PROTOTYPE_DECISION_FIELDS - set(value)
    unknown = set(value) - PROTOTYPE_DECISION_FIELDS
    if missing:
        raise TaskGraphError(f"{label} is missing field(s): {', '.join(sorted(missing))}")
    if unknown:
        raise TaskGraphError(
            f"{label} has unsupported field(s): {', '.join(sorted(unknown))}"
        )
    if value["source"] != "requirements_confirmation_user_choice":
        raise TaskGraphError(
            f"{label}.source must be 'requirements_confirmation_user_choice'"
        )
    choice_ref = nonempty_string(
        value["choice_ref"], f"{label}.choice_ref"
    )
    if not USER_CHOICE_REF_RE.fullmatch(choice_ref):
        raise TaskGraphError(
            f"{label}.choice_ref must be a stable user:<reference>"
        )
    requirement_fingerprint = value["requirement_fingerprint"]
    if not isinstance(requirement_fingerprint, str) or not SHA256_RE.fullmatch(
        requirement_fingerprint
    ):
        raise TaskGraphError(
            f"{label}.requirement_fingerprint must be lowercase SHA-256"
        )
    if (
        not isinstance(current_requirement_fingerprint, str)
        or not SHA256_RE.fullmatch(current_requirement_fingerprint)
        or requirement_fingerprint != current_requirement_fingerprint
    ):
        raise TaskGraphError(
            f"{label}.requirement_fingerprint must match task graph "
            "requirements_fingerprint"
        )
    decision_surfaces = string_list(
        value["affected_surfaces"], f"{label}.affected_surfaces"
    )
    if not decision_surfaces or any(not item.strip() for item in decision_surfaces):
        raise TaskGraphError(
            f"{label}.affected_surfaces must contain non-empty values"
        )
    if len(set(decision_surfaces)) != len(decision_surfaces):
        raise TaskGraphError(f"{label}.affected_surfaces must not contain duplicates")
    if set(decision_surfaces) != set(affected_surfaces):
        raise TaskGraphError(
            f"{label}.affected_surfaces must exactly match ui_change.affected_surfaces"
        )
    recommended_policy = value["recommended_policy"]
    selected_policy = value["selected_policy"]
    if recommended_policy not in USER_SELECTABLE_PROTOTYPE_POLICIES:
        raise TaskGraphError(
            f"{label}.recommended_policy must be 'required' or 'waived_by_user'"
        )
    nonempty_string(
        value["recommendation_reason"], f"{label}.recommendation_reason"
    )
    if selected_policy not in USER_SELECTABLE_PROTOTYPE_POLICIES:
        raise TaskGraphError(
            f"{label}.selected_policy must be 'required' or 'waived_by_user'"
        )
    if selected_policy != current_prototype_policy:
        raise TaskGraphError(
            f"{label}.selected_policy must match ui_change.prototype_policy"
        )


def validate_ui_change(
    raw: dict[str, Any],
    index: int,
    prototype_paths: tuple[str, ...],
    design_standards_root: str | None,
    design_standard_fingerprints: dict[str, str],
    requirement_fingerprint: Any,
) -> None:
    """校验四种 UI 路由、冻结依据、路径边界和视觉 Gate 的一一绑定。"""

    value = raw.get("ui_change")
    if value is None:
        return
    if not isinstance(value, dict):
        raise TaskGraphError(f"tasks[{index}].ui_change must be an object")
    missing = UI_CHANGE_FIELDS - set(value)
    unknown = set(value) - UI_CHANGE_FIELDS
    if missing:
        raise TaskGraphError(
            f"tasks[{index}].ui_change is missing field(s): {', '.join(sorted(missing))}"
        )
    if unknown:
        raise TaskGraphError(
            f"tasks[{index}].ui_change has unsupported field(s): {', '.join(sorted(unknown))}"
        )

    route = value["route"]
    design_delta = value["design_delta"]
    prototype_policy = value["prototype_policy"]
    justification = value["justification"]
    if not isinstance(route, str) or route not in UI_ROUTES:
        raise TaskGraphError(f"tasks[{index}].ui_change has unsupported route: {route!r}")
    if raw.get("workflow_level") == "Light" and route != "UI-Conformance":
        raise TaskGraphError(f"tasks[{index}] Light UI copy requires UI-Conformance; design changes require Full")
    expected_delta = "none" if route == "UI-Conformance" else "changed"
    if not isinstance(design_delta, str) or design_delta != expected_delta:
        raise TaskGraphError(
            f"tasks[{index}].ui_change route {route!r} requires design_delta {expected_delta!r}"
        )
    if not isinstance(prototype_policy, str) or prototype_policy not in PROTOTYPE_POLICIES:
        raise TaskGraphError(
            f"tasks[{index}].ui_change has unsupported prototype_policy: "
            f"{prototype_policy!r}"
        )
    authority_refs = _validate_authority_refs(
        value["design_authority_refs"],
        f"tasks[{index}].ui_change.design_authority_refs",
    )
    _validate_authority_path_bindings(
        authority_refs,
        prototype_paths,
        design_standards_root,
        design_standard_fingerprints,
        f"tasks[{index}].ui_change.design_authority_refs",
    )
    affected_surfaces = string_list(
        value["affected_surfaces"], f"tasks[{index}].ui_change.affected_surfaces"
    )
    if not isinstance(justification, str) or not justification.strip():
        raise TaskGraphError(f"tasks[{index}].ui_change.justification must be non-empty")
    if not affected_surfaces or any(not item.strip() for item in affected_surfaces):
        raise TaskGraphError(
            f"tasks[{index}].ui_change.affected_surfaces must contain non-empty values"
        )
    if prototype_policy != "waived_by_user" and not authority_refs:
        raise TaskGraphError(
            f"tasks[{index}].ui_change {route} requires non-empty design_authority_refs"
        )
    if raw.get("role") == "xy-uiux":
        raise TaskGraphError(f"tasks[{index}].ui_change cannot use role xy-uiux")
    gates = string_list(raw["gates"], f"tasks[{index}].gates")
    if raw.get("workflow_level") == "Full" and "requirements_approved" not in gates:
        raise TaskGraphError(
            f"tasks[{index}].ui_change {route} requires requirements_approved"
        )
    owned_paths = tuple(
        safe_relative_path(path, f"tasks[{index}].owned_paths[{position}]")
        for position, path in enumerate(
            string_list(raw["owned_paths"], f"tasks[{index}].owned_paths")
        )
    )
    for owned_path in owned_paths:
        if _overlaps_design_path(owned_path, prototype_paths, design_standards_root):
            raise TaskGraphError(
                f"tasks[{index}].ui_change must not overlap configured design path: {owned_path!r}"
            )

    visual_gates = [gate for gate in gates if gate.startswith("visual_approved")]
    if route == "UI-Conformance":
        if prototype_policy != "not_applicable":
            raise TaskGraphError(
                f"tasks[{index}].ui_change UI-Conformance requires "
                "prototype_policy 'not_applicable'"
            )
        if value["prototype_decision"] is not None:
            raise TaskGraphError(
                f"tasks[{index}].ui_change UI-Conformance must not declare prototype_decision"
            )
        if visual_gates:
            raise TaskGraphError(
                f"tasks[{index}].ui_change UI-Conformance must not declare a visual gate"
            )
        return

    if prototype_policy == "not_applicable":
        raise TaskGraphError(
            f"tasks[{index}].ui_change {route} requires prototype_policy "
            "'required' or 'waived_by_user'"
        )

    # 设计变更不再采用 PM 默认原型策略。无论最终走原型还是直接开发，
    # 都必须能证明该策略来自同一次需求确认中的用户选择。
    _validate_prototype_decision(
        value["prototype_decision"],
        f"tasks[{index}].ui_change {prototype_policy}",
        affected_surfaces,
        requirement_fingerprint,
        prototype_policy,
    )
    if prototype_policy == "waived_by_user":
        if any(ref["kind"] == "prototype_contract" for ref in authority_refs):
            raise TaskGraphError(
                f"tasks[{index}].ui_change waived_by_user must not use "
                "prototype_contract authority"
            )
        if visual_gates:
            raise TaskGraphError(
                f"tasks[{index}].ui_change waived_by_user must not declare a visual gate"
            )
        return

    prototype_refs = [ref for ref in authority_refs if ref["kind"] == "prototype_contract"]
    if not prototype_refs:
        raise TaskGraphError(
            f"tasks[{index}].ui_change {route} requires a resolved prototype_contract authority"
        )
    prototype_authority_ids = [ref["authority_id"] for ref in prototype_refs]
    if len(set(prototype_authority_ids)) != len(prototype_authority_ids):
        raise TaskGraphError(
            f"tasks[{index}].ui_change prototype authority_id values must be unique"
        )
    prototype_ref_paths = [ref["path"] for ref in prototype_refs]
    if len(set(prototype_ref_paths)) != len(prototype_ref_paths):
        raise TaskGraphError(f"tasks[{index}].ui_change prototype paths must be unique")
    for ref_path in prototype_ref_paths:
        if not any(is_within(ref_path, boundary) for boundary in prototype_paths):
            raise TaskGraphError(
                f"tasks[{index}].ui_change prototype authority must be inside a configured "
                f"prototype path: {ref_path!r}"
            )
    expected_visual_gates = {
        f"visual_approved:{ref['authority_id']}@{ref['content_fingerprint']}"
        for ref in prototype_refs
    }
    if set(visual_gates) != expected_visual_gates or len(visual_gates) != len(
        expected_visual_gates
    ):
        raise TaskGraphError(
            f"tasks[{index}].ui_change {route} requires exact visual gate(s): "
            f"{', '.join(sorted(expected_visual_gates))}"
        )


def validate_ui_dependencies(
    raw_tasks: list[dict[str, Any]], prototype_paths: tuple[str, ...]
) -> None:
    """校验 UI 生产任务对设计任务的依赖方向，阻止一致性路由伪装。"""

    tasks_by_id = {
        raw.get("id"): raw
        for raw in raw_tasks
        if isinstance(raw.get("id"), str) and raw.get("id")
    }
    for index, raw in enumerate(raw_tasks):
        ui_change = raw.get("ui_change")
        if not isinstance(ui_change, dict):
            continue
        route = ui_change.get("route")
        prototype_policy = ui_change.get("prototype_policy")
        pending = list(string_list(raw.get("depends_on"), f"tasks[{index}].depends_on"))
        visited: set[str] = set()
        design_dependencies: list[dict[str, Any]] = []
        while pending:
            dependency_id = pending.pop()
            if dependency_id in visited:
                continue
            visited.add(dependency_id)
            dependency = tasks_by_id.get(dependency_id)
            if dependency is None:
                continue
            if (
                dependency.get("role") == "xy-uiux"
                and dependency.get("surface_kind") == "design_ui"
                and dependency.get("task_type") == "writer"
            ):
                design_dependencies.append(dependency)
            pending.extend(
                string_list(
                    dependency.get("depends_on"),
                    f"task {dependency_id!r}.depends_on",
                )
            )

        if route == "UI-Conformance" and design_dependencies:
            raise TaskGraphError(
                f"tasks[{index}].ui_change UI-Conformance must not depend on xy-uiux: "
                f"{', '.join(sorted(str(item.get('id')) for item in design_dependencies))}"
            )
        # 用户跳过的是原型，不是已批准设计规则的文档维护。必须检查整个传递依赖闭包：
        # standards_only 后面如果藏着原型任务，仍然属于未经用户选择的原型依赖。
        prototype_dependencies = [
            dependency for dependency in design_dependencies
            if dependency.get("design_mode", "prototype") != "standards_only"
        ]
        if prototype_policy == "waived_by_user" and prototype_dependencies:
            raise TaskGraphError(
                f"tasks[{index}].ui_change waived_by_user must not depend on xy-uiux: "
                f"{', '.join(sorted(str(item.get('id')) for item in prototype_dependencies))}"
            )
        if route in UI_DESIGN_ROUTES and prototype_policy == "required":
            matching_dependencies = [
                dependency
                for dependency in prototype_dependencies
                if dependency.get("request_id") == raw.get("request_id")
            ]
            if not matching_dependencies:
                raise TaskGraphError(
                    f"tasks[{index}].ui_change {route} requires a matching xy-uiux design dependency"
                )
            prototype_refs = [
                ref
                for ref in ui_change.get("design_authority_refs", [])
                if isinstance(ref, dict) and ref.get("kind") == "prototype_contract"
            ]
            produced_paths = [
                safe_relative_path(
                    path,
                    f"design dependency {dependency.get('id')!r}.owned_paths[{position}]",
                )
                for dependency in matching_dependencies
                for position, path in enumerate(
                    string_list(
                        dependency.get("owned_paths"),
                        f"design dependency {dependency.get('id')!r}.owned_paths",
                    )
                )
            ]
            for ref in prototype_refs:
                ref_path = safe_relative_path(
                    ref.get("path"),
                    f"tasks[{index}].ui_change prototype authority path",
                )
                if not any(is_within(ref_path, boundary) for boundary in prototype_paths):
                    raise TaskGraphError(
                        f"tasks[{index}].ui_change {route} prototype authority must be inside "
                        "a configured prototype path"
                    )
                if not any(is_within(ref_path, path) for path in produced_paths):
                    raise TaskGraphError(
                        f"tasks[{index}].ui_change {route} prototype authority is not owned "
                        "by its matching xy-uiux dependency"
                    )
