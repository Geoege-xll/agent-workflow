"""Silent, bounded PM check. Settlement and reporting belong to explicit operations."""

from pathlib import Path
import sys


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from plugins.source_pack import run_hook
        run_hook("result_closeout.py")
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        # 包或活动指针损坏留给真实操作诊断，不能因为检查失败唤醒模型。
        raise SystemExit(0)
elif __name__ == "__runtime_hook__":
    from lib.harness.dispatch.session_flow import check_pm_stop
    check_pm_stop("codex")
