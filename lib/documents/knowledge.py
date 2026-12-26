"""项目文档与长期记忆共用执行材料判定。筛选只产生供 PM 复核的候选，不访问记忆服务。"""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__" and str(Path(__file__).resolve().parents[2]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from lib.documents.markdown_headings import atx_section_bounds, visible_markdown_lines
from lib.documents.plan_documents import SECTIONS, parse_plan
from lib.documents.safe_documents import digest, normalized_relative, snapshot
from lib.documents.standard_paths import canonical_standard_path
from lib.documents.validate_project_docs import STANDARD_RULE_RE
from lib.project.validate_project_config import (
    MEMORY_KEYS, PROJECT_ID_RE, section_lines, strip_inline_comment, validate_explicit_docs,
)


# 文件名和自然语言都不能证明授权。结构/权限检查在调用方完成，这里补查正文中
# 具有执行语义的行，覆盖标题、列表、表格、内嵌输出及结构化回执，允许简短事实与依据链接。
_EXECUTION = re.compile(
    r"(?ix)"
    r"(?:第\s*[零〇一二三四五六七八九十百千\d]+\s*[轮批次]|\b(?:round|batch|iteration|attempt)[\s_#-]*\d+\b)"
    r"(?:.{0,40}(?:验证|验收|回归|测试|执行|QA|结果|报告|PASS|FAIL|test|run|report|log)|\s*$)"
    r"|(?:逐轮|本轮|回归|测试|执行|验收|验证|QA)\s*(?:记录|明细|日志|报告|流水|输出|截图)\s*(?:[:：|]|$)"
    r"|(?:^|[\s|])(?:PASS|FAIL|OK|FAILED)\s*(?:[:：|]|$)"
    r"|(?:^|[\s|{\"'])(?:exit[\s_-]*code|stdout|stderr|run_evidence|writer_verification|"
    r"verification_runs|agent_ref|task_pack_sha256|命令|退出码|执行命令|原始日志)[`'\"\s]*[:：=|]"
    r"|(?:^|[\s|])(?:QA|test|run|execution|verification|regression)\s+(?:report|log|results?)\b"
    r"|^\s*(?:\$\s+|\#!\s*/|Traceback\s+\(|Ran\s+\d+\s+tests?\b|\#\#\s*Build-verify\b)"
    r"|(?:^|\s)(?:/private/tmp/|/tmp/|/var/folders/|/Users/|/home/|[A-Z]:\\Users\\)"
    r"|(?:data:image/[^;]+;base64,|\\?\x1b\[\d+m)"
)


def execution_lines(body: str) -> Counter:
    """只保存命中过滤条件的行摘要及次数，不把旧日志正文复制进基线。"""
    return Counter(digest(line.encode()) for line in body.splitlines() if _EXECUTION.search(line))


def adapter_layout(root: Path) -> tuple[str | None, dict, str]:
    """只从项目的两个正式位置选择唯一适配器，无配置时仍保护 docs/。"""
    present = [p for p in ("project.yaml", ".awf/project.yaml") if (root / p).exists() or (root / p).is_symlink()]
    if not present:
        return None, {}, ""
    if len(present) != 1:
        raise ValueError("document policy requires one project adapter")
    text = snapshot(root / present[0])[0].decode()
    errors = []
    docs = validate_explicit_docs(text, root, errors)
    if errors:
        raise ValueError("invalid document policy adapter: " + "; ".join(errors))
    return present[0], docs, text


def _isolated_project(text: str) -> str:
    lines = text.splitlines()
    if sum(bool(re.match(r"^memory\s*:", line)) for line in lines) != 1:
        raise ValueError("memory screening requires one strict project configuration")
    memory = {}
    for line in section_lines(lines, "memory"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.fullmatch(r"  (\w+):\s*(.+)", line)
        if not item or item[1] in memory or item[1] not in MEMORY_KEYS:
            raise ValueError("invalid memory configuration")
        memory[item[1]] = strip_inline_comment(item[2]).strip().strip("\"'")
    project = memory.get("project_id", "")
    if (memory.get("isolation") != "strict" or memory.get("provider") != "agentmemory"
            or not PROJECT_ID_RE.fullmatch(project) or project == "replace-with-unique-project-id"):
        raise ValueError("memory screening requires strict project isolation and a unique project ID")
    return project


def screen_memory(root: Path, selection: dict) -> dict:
    """从可核实的已验收行为或规范中选一行，不接受外部正文、历史执行明细或写入选项。"""
    if selection == {}:
        return {"status": "skipped", "write": False}
    if not isinstance(selection, dict) or set(selection) != {"project_id", "source", "line"}:
        raise ValueError("select only project_id, source and line")
    adapter, docs, text = adapter_layout(root)
    if selection["project_id"] != _isolated_project(text):
        raise ValueError("memory source belongs to another project")
    source, line = selection["source"], selection["line"]
    if (not isinstance(source, dict) or set(source) != {"path", "sha256"} or not isinstance(source["path"], str)
            or type(line) is not int or line < 1):
        raise ValueError("memory requires a document path, SHA-256 and positive line")
    path = normalized_relative(source["path"])
    standard = canonical_standard_path(source["path"], docs["standards_root"])
    if (path.suffix != ".md" or any(part.startswith(".") for part in path.parts)
            or not (standard or path.is_relative_to(docs["plans"]))):
        raise ValueError("only a project rule or accepted topic can supply a reusable fact")
    raw, _ = snapshot(root / path)
    if digest(raw) != source["sha256"]:
        raise ValueError("memory source fingerprint changed")
    body = raw.decode()
    rows = body.splitlines(keepends=True)
    if line > len(rows):
        raise ValueError("memory source line missing")
    fact = rows[line - 1].strip()
    if fact != list(visible_markdown_lines(body))[line - 1].strip():
        raise ValueError("memory source must be visible Markdown")
    if standard:
        if not re.fullmatch(r"- `" + STANDARD_RULE_RE.pattern + r"` .+", fact):
            raise ValueError("memory requires a project rule with ID and severity")
    else:
        plan = parse_plan(body, path.as_posix(), selected=True)
        start, end = atx_section_bounds(body, SECTIONS[4])
        if not plan.has_current_baseline or not start < sum(map(len, rows[:line - 1])) < end:
            raise ValueError("memory requires an accepted delivery fact")
    if (not 8 <= len(fact) <= 320 or execution_lines(fact)
            or re.search(r"(?i)^#|[<>|{}]|://|@|\b[\da-f]{32,}\b|\d{9,}|密码|令牌|密钥|凭据|审批|验收证据|批准依据|"
                         r"本次|本轮|本批|今天|昨日|临时|\b(?:pass|fail|token|secret|password|bearer|api[_-]?key)\b", fact)):
        raise ValueError("execution detail or sensitive material cannot become memory")
    if adapter_layout(root) != (adapter, docs, text) or snapshot(root / path)[0] != raw:
        raise ValueError("memory authority changed during screening")
    return {"status": "candidate", "write": False, **selection, "fact": fact}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Screen a single reusable project fact before memory_save.")
    sub = parser.add_subparsers(dest="command", required=True)
    screen = sub.add_parser("memory-screen")
    screen.add_argument("--root", type=Path, required=True)
    screen.add_argument("--input", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        if args.input is not None:
            raw = snapshot(args.input)[0].decode("utf-8")
            selection = json.loads(raw)
        elif not sys.stdin.isatty():
            raw = sys.stdin.read().strip()
            selection = json.loads(raw) if raw else {}
        else:
            selection = {}
        result = screen_memory(args.root, selection)
    except (ValueError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
