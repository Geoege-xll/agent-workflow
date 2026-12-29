"""Freeze new production criteria and bind them to the native Reviewer evidence."""

from lib.harness.task_graph import records

from lib.harness.task_graph.fields import SHA256_RE
from lib.harness.task_graph.model import TaskGraphError, require


VERSION = 2


def rejection(task, runtime):
    """A native objection can stop a retry suggestion, never establish acceptance."""
    text = (runtime or {}).get("finding")
    if not isinstance(text, str):
        return None
    report = runtime.get("report", {})
    if "acceptance_results" in report or text.startswith("SKILL_EVIDENCE "):
        try:
            if "acceptance_results" not in report:
                report = records.decode(text.removeprefix("SKILL_EVIDENCE "))
            rows = _validated_rows(task, report)
        except (ValueError, RecursionError, TaskGraphError):
            return "review_rejected"
        # 所有冻结行都须先通过同一字段、类型及索引校验。原生 FAIL 不签发
        # 运行回执；这里只按完整异议分类，不能据此认定 PASS 或改动已有交付。
        if any(row["verdict"] == "FAIL" for _, row in rows):
            return "implementation_defect"
        if any(row["verdict"] == "UNCOVERED" for _, row in rows):
            return "evidence_gap"
    return "review_rejected"


def _production(spec):
    return (not spec.get("solution_consultation") and not spec.get("reverify")
            and spec.get("ui") not in {"prototype_only", "prototype_first"}
            and spec.get("design_mode") != "standards_only" and spec.get("paths") and spec.get("commands"))


def admit(spec):
    """Freeze PM-selected criteria; prose is not an instruction grammar."""
    require("acceptance_version" not in spec, "acceptance version is assigned at intake")
    current = spec
    if _production(spec):
        current = dict(spec, acceptance_version=VERSION)
        if "acceptance_items" not in current:
            text = spec.get("acceptance")
            require(isinstance(text, str) and text.strip() and "\0" not in text,
                    "expected production acceptance text")
            # 只有 PM 明确给出的换行作为列表边界；逗号、连词、路径及
            # 其他业务语言都不参与验收项推演。复杂列表使用 acceptance_items。
            current["acceptance_items"] = [line.strip() for line in text.splitlines() if line.strip()]
    validate(current, frozen=False)
    return current


def validate(spec, *, frozen=True):
    version = spec.get("acceptance_version")
    if "acceptance_version" in spec:
        require(type(version) is int and version == VERSION and _production(spec),
                "unsupported acceptance version")
    if "acceptance_items" not in spec:
        require(version != VERSION, "missing frozen acceptance_items")
        return
    items = spec["acceptance_items"]
    require(_production(spec), "acceptance_items require a production Writer")
    require(isinstance(items, list) and items and all(isinstance(item, str) and item.strip() == item and item
            and "\0" not in item for item in items) and len(items) == len(set(items)),
            "acceptance_items must be ordered, nonempty and distinct")
    # 历史已授权 v2 项与当前结构化项都按已冻结原件及摘要核对。
    # 不能在执行或复核阶段依据自然语言重新拆分、替换或遗漏成员项。
    if not frozen:
        require(isinstance(spec.get("acceptance"), str) and spec["acceptance"].strip(),
                "expected production acceptance text")


def scopes(task):
    return [m["scope"] for m in task["members"]] if "members" in task else [task]


def _validated_rows(task, report):
    """Validate the complete ordered checklist before interpreting any verdict."""
    expected = []
    for scope in scopes(task):
        validate(scope)
        expected.extend((scope, item) for item in scope.get("acceptance_items", ()))
    if not expected:
        return []
    rows = report.get("acceptance_results") if isinstance(report, dict) else None
    require(isinstance(rows, list) and len(rows) == len(expected), "missing or extra acceptance results")
    fields = {"task_id", "item", "verdict", "finding", "run_index", "uncovered_reason"}
    commands = task["commands"]
    validated = []
    for (scope, item), row in zip(expected, rows, strict=True):
        require(isinstance(row, dict) and set(row) == fields and row["task_id"] == scope["id"]
                and row["item"] == item, "wrong task, item or acceptance order")
        verdict, finding = row["verdict"], row["finding"]
        index, reason = row["run_index"], row["uncovered_reason"]
        require(verdict in ("PASS", "FAIL", "UNCOVERED") and isinstance(finding, str)
                and isinstance(reason, str), "invalid acceptance verdict or text fields")
        if verdict == "UNCOVERED":
            require(index is None and reason.strip(), "missing uncovered reason or invalid run index")
        else:
            require(finding.strip() and reason == "", "acceptance finding required for PASS or FAIL")
            # 静态检查发现的明确缺陷可以无运行索引；若填写索引，必须属于
            # 本成员的批准命令。PASS 必须提供索引，随后再核对原生执行身份。
            if verdict == "PASS" or index is not None:
                require(type(index) is int and 0 <= index < len(commands)
                        and commands[index] in scope["commands"], "invalid acceptance run index")
        validated.append((scope, row))
    return validated


def verify(task, report, runs):
    """Validate the PASS path against the independent Reviewer's original runs."""
    if not task:
        return report
    rows = _validated_rows(task, report)
    if not rows:
        return report
    require(isinstance(runs, list) and len(runs) == len(task["commands"]),
            "acceptance results need independent Reviewer runs")
    for scope, row in rows:
        require(row["verdict"] == "PASS", "uncovered or failed acceptance item cannot pass")
        index = row["run_index"]
        run = runs[index]
        require(isinstance(run, dict) and task.get("reviewer") and run.get("agent_id") == task["reviewer"]
                and type(run.get("exit_code")) is int and run["exit_code"] == 0
                and run.get("command") == task["commands"][index] and run["command"] in scope["commands"]
                and isinstance(run.get("sha256"), str) and SHA256_RE.fullmatch(run["sha256"]),
                "acceptance result requires this member's verified Reviewer command")
    return {k: v for k, v in report.items() if k != "acceptance_results"}
