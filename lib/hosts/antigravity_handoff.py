"""AGY 交接和清理只使用项目内的受管目录。"""

from pathlib import Path

from lib.hosts.handoff import HandoffPolicy


class AntigravityHandoff(HandoffPolicy):
    workspace_ignore = True

    def current_base(self, root: Path) -> Path:
        return root.absolute() / ".awf" / "agy-requests"


ANTIGRAVITY_HANDOFF = AntigravityHandoff()
