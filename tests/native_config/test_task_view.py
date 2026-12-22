"""The console may display guard counts but cannot inspect a private session."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from native_config.task_view import task_view
from plugins.task_view import _project


class ProjectViewTest(unittest.TestCase):
    def test_explicit_scope_and_redaction(self):
        for host in ("codex", "claude", "antigravity"):
            self.assertEqual("unavailable", task_view(host, None, None)["status"])

    def test_only_counts_visible_guards(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for host in ("codex", "claude"):
            with patch("lib.harness.dispatch.write_guard.view", return_value=[dict(owner="private-owner")]) as read:
                result = _project(host, project)
                read.assert_called_once_with(project)
                self.assertEqual("ok", result["status"])
                self.assertNotIn("private-owner", json.dumps(result))
                self.assertEqual([], result["tasks"])
                self.assertEqual([], result["qa"])
            with patch("lib.harness.dispatch.write_guard.view", return_value=[]):
                self.assertEqual("empty", _project(host, project)["status"])
