#!/usr/bin/env python3
"""已发布的 validate_project_docs.py 命令入口。"""

if not __package__:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.documents.validate_project_docs import main


if __name__ == "__main__":
    raise SystemExit(main())
