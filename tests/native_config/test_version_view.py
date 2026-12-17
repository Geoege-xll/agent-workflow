"""真实双构建与隔离数据目录，绝不调用正式安装。"""
import os
import unittest
from unittest.mock import patch

from native_config.version_view import trusted_active, trusted_roots, version_view, version_rollback
from tests.harness.dispatch import test_runtime_routing as routing


class VersionViewTest(unittest.TestCase):
    def setUp(self):
        self.route = routing.RuntimeRoutingTest()
        self.addCleanup(self.route.doCleanups)
        self.route.setUp()

    def test_rollback_is_scoped_verified_and_one_shot(self):
        fixture = self.route.fixture
        for host, plugin in self.route.fixed.items():
            args = host, fixture.project, plugin
            root = fixture.data_root(host)
            key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
            with self.subTest(host=host), patch.dict(os.environ, {key: str(root)}):
                self.assertEqual((plugin, root), trusted_roots(*args))
                self.assertFalse(version_view(*args)["can_rollback"])
                first = self.route.activate(host, self.route.first)
                second = self.route.activate(host, self.route.second)
                self.assertEqual((second / host, root), trusted_active(*args))
                view = version_view(*args)
                self.assertEqual("matched", view["compatibility"])
                self.assertEqual(second.name, view["active"]["sha256"])
                self.assertEqual(first.name, view["previous"]["sha256"])
                pointer = second.parent / "active.json"
                before = pointer.read_bytes()
                preview = version_rollback(*args)
                self.assertEqual("preview", preview["status"])
                self.assertEqual(before, pointer.read_bytes())
                self.assertEqual("blocked", version_rollback(host, None, plugin, confirm=preview["confirm"])["status"])
                self.assertEqual(before, pointer.read_bytes())
                one, two = (version_rollback(*args)["confirm"] for _ in range(2))
                self.assertEqual("rolled_back", version_rollback(*args, confirm=one)["status"])
                self.assertEqual("blocked", version_rollback(*args, confirm=one)["status"])
                self.assertEqual("blocked", version_rollback(*args, confirm=two)["status"])
                self.assertEqual(first.name, version_view(*args)["active"]["sha256"])
                token = version_rollback(*args)["confirm"]
                with patch("native_config.version_view.time.monotonic", return_value=float("inf")):
                    self.assertEqual("blocked", version_rollback(*args, confirm=token)["status"])
                saved = pointer.read_bytes()
                token = version_rollback(*args)["confirm"]
                (second / host / "roles/xy-backend.md").write_bytes(b"damaged")
                self.assertEqual("blocked", version_rollback(*args, confirm=token)["status"])
                self.assertEqual(saved, pointer.read_bytes())
                with patch.dict(os.environ, {key: ""}):
                    self.assertEqual("unavailable", version_view(*args)["status"])
                with patch("native_config.version_view.subprocess.run") as run:
                    self.assertEqual("blocked", version_view(host, plugin.parent, plugin)["status"])
                    self.assertEqual("blocked", version_rollback(host, plugin.parent, plugin)["status"])
                    run.assert_not_called()
