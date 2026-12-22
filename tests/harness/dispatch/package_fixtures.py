"""Package helpers for standalone non-dispatch consumers."""
import importlib.util
from pathlib import Path
import sys


PACK = Path(__file__).resolve().parents[3]


def plugin_fixture(root: Path) -> Path:
    """真实离线构建并解包当前候选；不调用安装器，不生成中央pin或用户配置。"""
    spec = importlib.util.spec_from_file_location("p7_plugin_builder", PACK / "packaging/build_plugin.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    archive = builder.build(PACK, root / "archives", "codex")
    installed = root / "installed-plugin"
    installed.mkdir()
    builder.unpack_archive(archive, installed)
    return installed


def plugin_helper(installed: Path, project: Path, helper: str) -> list[str]:
    return [sys.executable, "-B", "-X", "utf8", str(installed / "plugins/source_pack.py"),
            "helper", "--project", str(project), helper]
