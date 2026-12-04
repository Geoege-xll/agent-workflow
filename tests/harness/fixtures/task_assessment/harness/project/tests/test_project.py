from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from engine.project import discover


class ProjectDiscovery(TestCase):
    def test_detects_only_declared_modules(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "orders").mkdir()
            (root / "orders/module.toml").touch()
            (root / "notes").mkdir()
            self.assertEqual(["orders"], discover(root))
