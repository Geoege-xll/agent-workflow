"""仅在已核验的本端包内查询指定物理项目。控制台不持有 PM 身份或派发权限。"""

from __future__ import annotations

import json
from pathlib import Path
import sys


def _result(host, status, message):
    return dict(host=host, status=status, message=message, tasks=[], qa=[], blockers=[], pending=0)


def _project(host, root):
    from lib.harness.dispatch import private_storage, write_guard

    root = private_storage._project_directory(str(root))
    count = len(write_guard.view(root))
    if count:
        return _result(host, "ok", f"当前有 {count} 项资源保护，进度和独立 QA 请在各自会话查看")
    return _result(host, "empty", "当前无资源保护，进度和独立 QA 请在各自会话查看")


if __name__ == "__main__":
    _, platform, project_root = sys.argv
    package_root = str(Path(__file__).resolve().parents[1])
    sys.path.insert(0, package_root)
    from lib.hosts.factory import packaged_host

    if packaged_host() != platform or platform not in ("codex", "claude"):
        raise SystemExit(2)
    print(json.dumps(_project(platform, Path(project_root))))
