"""Freeze new production criteria and bind them to the native Reviewer evidence."""

import re

from lib.harness.task_graph import records

from lib.harness.task_graph.fields import SHA256_RE
from lib.harness.task_graph.model import TaskGraphError, require


VERSION = 2


def rejection(task, runtime):
    """A native objection can stop a retry suggestion, never establish acceptance."""
    text = (runtime or {}).get("finding")
    if not isinstance(text, str) or not text:
        return None
    if text.startswith("SKILL_EVIDENCE "):
        try:
            report = records.decode(text.removeprefix("SKILL_EVIDENCE "))
        except (ValueError, RecursionError, TaskGraphError):
            return "review_rejected"
        rows = report.get("acceptance_results") if isinstance(report, dict) else None
        expected = [(s["id"], item) for s in scopes(task) for item in s.get("acceptance_items", ())]
        if (expected and isinstance(rows, list) and len(rows) == len(expected)
                and all(isinstance(row, dict) and (row.get("task_id"), row.get("item")) == key
                        and row.get("verdict") in ("PASS", "UNCOVERED")
                        for row, key in zip(rows, expected))
                and any(row["verdict"] == "UNCOVERED" for row in rows)):
            return "evidence_gap"
    return "review_rejected"


_INCOMPLETE = (
    "the complete ordered acceptance_items list must match the acceptance text "
    "(omit acceptance_items to auto-derive from acceptance, or join acceptance_items with newlines as acceptance)"
)

# Protect literal syntax before interpreting operators as list separators. A
# slash between two ordinary requirements (including A/B) is still a delimiter.
_BASE_LITERAL = (
    r"(?:https?|file)://[a-zA-Z0-9%_./?&=+#:~@-]+"
    r"|(?:Objective-)?C\+\+(?:\d+|/CLI)?|CI/CD|UI/UX|TCP/IP|HTTP/\d(?:\.\d)?|I/O|AT&T|R&D"
    r"|(?<![a-zA-Z0-9._-])(?:(?:[A-Za-z]:|\.\.?|~)?/[a-zA-Z0-9_.-]{2,}(?:/[\w.-]+)*"
    r"|(?:src|lib|app|docs|tests|api|bin|assets|config|dist)/[\w.-]+(?:/[\w.-]+)*"
    r"|(?:[a-zA-Z0-9_.-]+/)+[\w.-]+\.[a-zA-Z0-9]+"
    r"|[a-zA-Z0-9_.-]{2,}(?:/[a-zA-Z0-9_.-]+){2,})"
)
# A UNC path needs both a host and a share. Keep Chinese prose adjoining a
# literal from absorbing a following list such as "和A/B" into the path.
_UNC_JOIN = r"(?:以及|并且|同时|且|和(?!谐|平)|(?<!涉)及(?!时|格)|(?<!合)并(?!发|行|列|存|入|不|非))"
_UNC_SUFFIX = rf"{_UNC_JOIN}(?=[ \t]*\w)"
_UNC_SEGMENT = rf"[\w.-](?:(?!{_UNC_SUFFIX})[\w.-])*"
_LITERAL = re.compile(
    rf"(?P<before>(?<=\w)[ \t]*{_UNC_JOIN}[ \t]*)?"
    r"(?P<unc>(?<![a-zA-Z0-9./_-])//[a-zA-Z0-9_][a-zA-Z0-9_.-]*/(?!\.\.?(?![\w.-]))"
    rf"{_UNC_SEGMENT}(?:/{_UNC_SEGMENT})*)(?P<after>[ \t]*{_UNC_SUFFIX})?|"
    + _BASE_LITERAL
)
_SEPARATORS = re.compile(r"[+＋&＆/／；;|｜•、。]+|\s+(?:and|AND)\s+")


def _production(spec):
    return (not spec.get("solution_consultation") and not spec.get("reverify")
            and spec.get("ui") not in {"prototype_only", "prototype_first"}
            and spec.get("design_mode") != "standards_only" and spec.get("paths") and spec.get("commands"))


def _line_criteria(text):
    require(isinstance(text, str), "acceptance must describe the production criteria")
    text = re.sub(r"^\s*(?:验收(?:标准|要求|条件|点|项)?|acceptance(?: criteria)?)\s*[:：]\s*",
                  "", text, flags=re.I)
    # Remove ordered markers before splitting commas and sentence separators.
    text = re.sub(r"(?<![a-zA-Z0-9.])(?:[（(](?:\d+|[一二三四五六七八九十]+)[）)]|"
                  r"(?:\d+|[一二三四五六七八九十]+)[、）)]|\d+\.(?!\d)|[①-⑳])\s*", "\n", text)
    # A complete line may contain punctuation, conjunctions or words like 并发.
    # Respect those explicit boundaries before looking for inline enumeration.
    lines = [re.sub(r"^(?:[-+*]\s+)?(?:\[[ xX]\]\s*)?", "", line.strip()).strip()
             for line in text.splitlines()]
    lines = [line for line in lines if line]
    if len(lines) != 1:
        return lines
    conjunctions = (r"\band\b|以及|并且|且|(?<=\w)(?<!合)并(?!发|行|列|存|入|不|非)(?=\w)"
                    r"|同时|(?<=\w)(?:和(?!谐|平)|(?<!涉)及(?!时|格))(?=\w)")
    for separators in (r"[；;。！？!?|•]+|\.(?=\s|$)", r"[，,、]+|\s+[+&/]\s+", conjunctions):
        parts = [p.strip() for p in re.split(separators, lines[0], flags=re.I) if p.strip()]
        if len(parts) > 1:
            return parts
    return lines


def _criteria(text):
    """Read structural delimiters on every line, including in mixed lists."""
    require(isinstance(text, str) and "\0" not in text, "expected production acceptance text")
    literals = []

    def mask(match):
        fields = match.groupdict()
        literals.append(fields.get("unc") or match[0])
        token = "\0" + str(len(literals) - 1) + "\0"
        return ("；" if fields.get("before") else "") + token + ("；" if fields.get("after") else "")

    # Markdown quoting does not turn a list into one criterion.
    masked = _LITERAL.sub(mask, text.replace("`", ""))
    parts = []
    for line in _line_criteria(masked):
        for part in _SEPARATORS.split(line):
            if part.strip():
                parts.append(re.sub(r"\0(\d+)\0", lambda m: literals[int(m[1])], part.strip()))
    # Singleton approvals freeze the original text, including technical Markdown.
    return [text.strip()] if len(parts) == 1 else parts


def admit(spec):
    """Only invoked on raw proposals after rejecting unknown caller fields."""
    require("acceptance_version" not in spec, "acceptance version is assigned at intake")
    current = spec
    if _production(spec):
        current = dict(spec, acceptance_version=VERSION)
        if "acceptance_items" not in current:
            current["acceptance_items"] = _criteria(spec.get("acceptance"))
    validate(current, frozen=False)
    return current


def validate(spec, *, frozen=True):
    criteria = []
    version = spec.get("acceptance_version")
    if "acceptance_version" in spec:
        require(type(version) is int and version == VERSION and _production(spec),
                "unsupported acceptance version")
        criteria = _criteria(spec.get("acceptance"))
        require(criteria, "empty acceptance criteria")
    if "acceptance_items" not in spec:
        require(version != VERSION and len(criteria) <= 1, _INCOMPLETE)
        return
    items = spec["acceptance_items"]
    require(_production(spec), "acceptance_items require a production Writer")
    require(isinstance(items, list) and items and all(isinstance(item, str) and item.strip() == item and item
            for item in items) and len(items) == len(set(items)),
            "acceptance_items must be ordered, nonempty and distinct")
    def wording(entries):
        return [re.sub(r"(?<!\.)\.$", "", s.rstrip("；;。！？!?").rstrip()).rstrip() for s in entries]

    if version == VERSION:
        canonical = wording(items)
        require(all(canonical) and len(canonical) == len(set(canonical)), "empty or duplicate acceptance item")
        require(all("\0" not in item and len([part for part in _SEPARATORS.split(
                _LITERAL.sub("X", item.replace("`", ""))) if part.strip()]) == 1 for item in items), _INCOMPLETE)
        require(canonical == wording(criteria), _INCOMPLETE)
    elif len(criteria) > 1:
        require(wording(items) == wording(criteria), _INCOMPLETE)


def scopes(task):
    return [m["scope"] for m in task["members"]] if "members" in task else [task]


def verify(task, report, runs):
    """Only called on the PASS path, after native observation and before saving a verdict.

    The submitted run order is fixed by the existing independent execution checks.
    Never reassign an item to a different member's command in a merged review.
    Keep the original report intact for review/receipt digests.
    """
    if not task:
        return report
    expected = []
    for scope in scopes(task):
        validate(scope)
        expected.extend((scope, item) for item in scope.get("acceptance_items", ()))
    if not expected:
        return report
    rows = report.get("acceptance_results") if isinstance(report, dict) else None
    require(isinstance(rows, list) and len(rows) == len(expected), "missing or extra acceptance results")
    require(isinstance(runs, list) and len(runs) == len(task["commands"]),
            "acceptance results need independent Reviewer runs")
    fields = {"task_id", "item", "verdict", "finding", "run_index", "uncovered_reason"}
    for (scope, item), row in zip(expected, rows, strict=True):
        require(isinstance(row, dict) and set(row) == fields and row["task_id"] == scope["id"]
                and row["item"] == item, "wrong task, item or acceptance order")
        if row["verdict"] == "UNCOVERED":
            require(row["run_index"] is None and isinstance(row["uncovered_reason"], str)
                    and row["uncovered_reason"].strip(), "missing uncovered reason")
            raise TaskGraphError("uncovered acceptance item cannot pass")
        require(row["verdict"] == "PASS" and row["uncovered_reason"] == "" and
                isinstance(row["finding"], str) and row["finding"].strip(), "acceptance finding required for PASS")
        index = row["run_index"]
        require(type(index) is int and 0 <= index < len(runs), "invalid acceptance run index")
        run = runs[index]
        require(isinstance(run, dict) and task.get("reviewer") and run.get("agent_id") == task["reviewer"]
                and type(run.get("exit_code")) is int and run["exit_code"] == 0
                and run.get("command") == task["commands"][index] and run["command"] in scope["commands"]
                and isinstance(run.get("sha256"), str) and SHA256_RE.fullmatch(run["sha256"]),
                "acceptance result requires this member's verified Reviewer command")
    return {k: v for k, v in report.items() if k != "acceptance_results"}
