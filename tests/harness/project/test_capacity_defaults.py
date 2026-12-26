"""项目适配器只在用户指定时收紧宿主并发名额。"""

import tempfile
import unittest
from pathlib import Path

from lib.delivery.worktree_policy import settings
from lib.project.ensure_project_id import initialize_project_id
from lib.project.validate_project_config import section_lines, validate


ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "templates/project.yaml.example"


class CapacityDefaultsTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name).resolve()
        self.adapter = self.project / ".awf/project.yaml"
        self.adapter.parent.mkdir()
        self.adapter.write_bytes(TEMPLATE.read_bytes())
        self.assertIsNotNone(initialize_project_id(self.adapter, self.project))

    def test_current_and_initialized_adapters_defer_capacity_to_host(self) -> None:
        for root, adapter in ((ROOT, ROOT / "project.yaml"), (self.project, self.adapter)):
            with self.subTest(adapter=adapter):
                self.assertEqual([], validate(adapter, root, ROOT / "roles"))
                lines = adapter.read_text(encoding="utf-8").splitlines()
                policy = "\n".join(section_lines(lines, "orchestration"))
                self.assertNotRegex(policy, r"(?m)^\s*(max_concurrent_subagents|max_parallel_writers):")
                self.assertNotIn("max_writers_per_path", policy)
                self.assertRegex(policy, r"(?m)^  max_depth:\s*1\s*(?:#.*)?$")
                self.assertEqual("confirm", settings(lines)["merge"])

    def test_optional_limits_are_independent_and_validated(self) -> None:
        original = self.adapter.read_text(encoding="utf-8")
        for limits, rejection in (
            ("  max_writers_per_path: 1", None),
            ("  max_writers_per_path: 2", None),
            ("  max_concurrent_subagents: 3", None),
            ("  max_parallel_writers: 2", None),
            ("  max_concurrent_subagents: 3\n  max_parallel_writers: 2", None),
            ("  max_concurrent_subagents: 0", "max_concurrent_subagents must be an integer"),
            ("  max_parallel_writers: 0", "max_parallel_writers must be an integer"),
            ("  max_concurrent_subagents: 1\n  max_parallel_writers: 2", "cannot exceed"),
        ):
            with self.subTest(limits=limits):
                body = original.replace("orchestration:\n", f"orchestration:\n{limits}\n", 1)
                self.adapter.write_text(body, encoding="utf-8")
                errors = validate(self.adapter, self.project, ROOT / "roles")
                if rejection:
                    self.assertIn(rejection, "\n".join(errors))
                else:
                    self.assertEqual([], errors)
