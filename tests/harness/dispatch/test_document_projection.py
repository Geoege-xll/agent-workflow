import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.dispatch import document_projection as projection
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.task_graph.test_task_graph_init import ADAPTER


INDEX = "docs/navigation/HOME.md"
TOPIC = "docs/records/功能.md"
ARCH = "docs/navigation/ARCHITECTURE.md"
ADAPT = ".awf/project.yaml"


def decision(*names, index=False):
    return {"project_docs_update": "required" if names else "not_required",
            "change_type": "updated" if names or index else "none",
            "affected_features": list(names), "project_index_update": "required" if index else "not_required",
            "reason": "核对当前维护事实"}


class DocumentProjectionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.write(ADAPT, ADAPTER.replace("docs/PROJECT.md", INDEX).replace("docs/plans", "docs/records"))
        for name in (TOPIC, INDEX, ARCH):
            self.write(name, "before")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_decisions_and_recorded_updates(self):
        for n, (value, expected) in enumerate([
            (decision(), set()), (decision(TOPIC), {TOPIC}), (decision(index=True), {INDEX}),
            (decision(TOPIC, ARCH, index=True), {TOPIC, ARCH, INDEX}),
        ]):
            with self.subTest(value=value):
                args = self.root, ADAPT, value
                self.assertEqual(expected, projection.paths(*args))
                before = projection.capture(*args)
                self.assertEqual(expected, before.keys())
                for name in sorted(expected):
                    with self.assertRaisesRegex(TaskGraphError, "not updated"):
                        projection.verify(*args, before)
                    self.write(name, str(n))
                after = projection.verify(*args, before)
                self.assertEqual(dict.fromkeys(expected, hashlib.sha256(str(n).encode()).hexdigest()), after)
                self.assertEqual(after, projection.verify(*args, before, after))
                if expected:
                    self.write(sorted(expected)[0], "tampered")
                    with self.assertRaisesRegex(TaskGraphError, "no longer matches"):
                        projection.verify(*args, before, after)

    def test_unchanged_requires_no_documents(self):
        (self.root / ADAPT).unlink()
        self.assertEqual({}, projection.verify(self.root, None, decision(), {}, {}))

    def test_index_inside_plans_still_requires_its_own_decision(self):
        adapter = "project.yaml"
        index = "docs/plans/PROJECT.md"
        self.write(adapter, ADAPTER.replace("docs/PROJECT.md", index))
        self.write(index, "current")
        self.assertEqual({index}, projection.paths(self.root, adapter, decision(index=True)))
        for name in (index, index.lower()):
            with self.assertRaises(TaskGraphError):
                projection.capture(self.root, adapter, decision(name))

    def test_five_fields_and_consistency(self):
        value = decision(TOPIC)
        invalid = [{k: v for k, v in value.items() if k != field} for field in value]
        invalid += [None, [], {**value, "extra": 1}, {**value, "change_type": []}, {**value, "reason": " "},
                    {**value, "project_index_update": True}, {**value, "project_docs_update": "not_required"},
                    {**value, "affected_features": []}, {**value, "change_type": "none"},
                    {**decision(), "change_type": "updated"}, decision(TOPIC, TOPIC), decision(False)]
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(TaskGraphError):
                projection.validate(item)

    def test_reject_before_any_document_read(self):
        with patch("lib.harness.qa.foundation._scoped_content") as read:
            for name in (INDEX, "docs/plans/a.md", "docs/records/../HOME.md", "/tmp/a.md",
                         "./" + TOPIC, TOPIC + "/", "docs/records/.hidden.md", "docs/records/raw.json",
                         "docs/records/a\0.md", "docs/STANDARDS.md", "docs/other/ARCHITECTURE.md"):
                with self.subTest(name=name), self.assertRaises(TaskGraphError):
                    projection.capture(self.root, ADAPT, decision(TOPIC, name))
            with self.assertRaises(TaskGraphError):
                projection.capture(self.root, "docs/other.yaml", decision(TOPIC))
            read.assert_not_called()

    def test_links_missing_executable_and_stale_baseline(self):
        path = self.root / TOPIC
        args = self.root, ADAPT, decision(TOPIC)
        for before in ({}, {INDEX: "a" * 64}, {TOPIC: "x" * 64}, {TOPIC: False}):
            with self.assertRaises(TaskGraphError):
                projection.verify(*args, before)
        path.chmod(0o755)
        with self.assertRaises(TaskGraphError):
            projection.capture(*args)
        path.unlink()
        with self.assertRaises(TaskGraphError):
            projection.capture(*args)
        path.symlink_to(self.root / INDEX)
        with self.assertRaises(TaskGraphError):
            projection.capture(*args)
        path.unlink()
        path.hardlink_to(self.root / INDEX)
        with self.assertRaises(TaskGraphError):
            projection.capture(*args)
