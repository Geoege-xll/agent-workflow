#!/usr/bin/env python3
"""已发布的 task_graph_cli.py 命令入口。"""

if not __package__:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.harness.task_graph.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
