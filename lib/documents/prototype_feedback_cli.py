#!/usr/bin/env python3
"""原型反馈 CLI 的旧脚本和模块入口。"""

from pathlib import Path
import sys

# 直接运行旧脚本时，先固定其物理包根，避免从调用项目加载同名模块。
sys.dont_write_bytecode = True
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from lib.prototype import feedback_cli

if __name__ == "__main__":
    raise SystemExit(feedback_cli.main())

sys.modules[__name__] = feedback_cli
