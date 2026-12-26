"""通过正式读取器校验 Skill 及显式引用的完整契约。"""

from pathlib import Path

from lib.skills.business_confirmation_policy import read_instruction_contract


def read_contract(path: Path) -> str:
    return read_instruction_contract(path.parent, path.name)
