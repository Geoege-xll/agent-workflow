"""Antigravity's invocation-time progress observation entry."""

import json
import os
from pathlib import Path
import sys

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN))

from lib.hosts.factory import packaged_host
from lib.runtime.plugin_resources import PLUGIN_ENV


def main() -> int:
    output = {}
    try:
        limit = 4 * 1024 * 1024
        body = sys.stdin.buffer.read(limit + 1)
        if len(body) > limit:
            raise ValueError("Antigravity hook input exceeds the read limit")
        event = json.loads(body)
        packaged_host(PLUGIN, expected="antigravity", resources=(
            "hooks.json", "hooks/native_progress.py", "lib/hosts/antigravity_progress.py", "lib/hosts/antigravity_dispatch.py",
        ))
        from lib.hosts.antigravity_progress import handle

        os.environ[PLUGIN_ENV] = str(PLUGIN)
        output = handle(event)
    except (ValueError, OSError, RecursionError):
        pass  # A progress observation cannot stand in for a native result or interrupt the host.
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
