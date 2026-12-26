"""Shared fixture constants for C+ session dispatch and packaging tests."""

from pathlib import Path


PACK = Path(__file__).resolve().parents[3]
BUILTIN_ENGINEERING = "platforms/shared/skills/xy-code-standards/references/rules.md"
MINI = "docs/standards/MINI_PROGRAM.md"
ADAPTER = """docs:
  standards: docs/STANDARDS.md
  standards_root: docs/standards/
  project: docs/PROJECT.md
  plans: docs/plans/
"""


def decisions():
    """Minimal task standards decision fixture used by session_protected tests."""
    return {
        "schema_version": 2,
        "request_id": "修复小程序接口",
        "capacity": 1,
        "standards": {
            "required_engineering_rule_ids": ["eng-common-005", "eng-mini-001"],
            "required_design_rule_ids": [],
            "leaves": [
                {"path": BUILTIN_ENGINEERING, "domain": "engineering", "rule_ids": ["eng-common-005"]},
                {"path": MINI, "domain": "engineering", "rule_ids": ["eng-mini-001"]},
            ],
            "protected_paths": [],
        },
        "tasks": [{
            "id": "api", "task_type": "writer", "role": "xy-backend", "surface_kind": "non_ui",
            "gates": ["requirements_approved"], "owned_paths": ["src/api.py"],
            "goal": "修复已确认接口", "input_contracts": ["需求与错误合同由 PM 明示"],
            "output_contracts": ["保留既有接口"], "acceptance_evidence": ["正常与失败边界"],
            "verification_commands": [{"run": "项目已存在的定向构建和运行命令", "expected": "退出 0"}],
            "selected_standards": [BUILTIN_ENGINEERING, MINI],
        }],
    }
