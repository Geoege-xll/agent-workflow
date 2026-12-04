"""Antigravity's native PreToolUse entry for managed lifecycle checks."""

import json
import os
from pathlib import Path
import sys

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN))

from lib.hosts.factory import packaged_host
from lib.hosts.dispatch_contract import agy_handoff_placeholder
from lib.runtime.plugin_resources import PLUGIN_ENV


def main() -> int:
    output = {"decision": "allow"}
    event = None
    try:
        limit = 4 * 1024 * 1024
        body = sys.stdin.buffer.read(limit + 1)
        if len(body) > limit:
            raise ValueError("Antigravity hook input exceeds the read limit")
        event = json.loads(body)
        if isinstance(event, dict) and event.get("hookEventName") == "PreToolUse":
            packaged_host(PLUGIN, expected="antigravity", resources=(
                "hooks.json", "hooks/native_dispatch.py", "lib/hosts/antigravity_native_hook.py",
                "lib/hosts/antigravity_dispatch.py", "lib/hosts/antigravity_pool.py", "lib/hosts/antigravity_handoff.py",
                "lib/hosts/antigravity_progress.py", "lib/hosts/dispatch_contract.py",
            ))
            from lib.hosts.antigravity_native_hook import handle

            os.environ[PLUGIN_ENV] = str(PLUGIN)
            output = handle(event, plugin=PLUGIN)
    except (ValueError, OSError, RecursionError):
        # Non-workflow native calls stay subject solely to ordinary host policy, even if the plugin is unavailable.
        if agy_handoff_placeholder(event):
            output = {"decision": "deny", "reason": "The installed workflow could not verify this native handoff."}
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
