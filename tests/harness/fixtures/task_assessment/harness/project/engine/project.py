from pathlib import Path


def discover(root: Path) -> list[str]:
    return sorted(path.name for path in root.iterdir() if (path / "module.toml").is_file())
