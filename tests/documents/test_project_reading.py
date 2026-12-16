"""Bound project reading, independent exclusions and stable pagination."""
from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest

from lib.documents import project_reading as reading
from lib.harness.task_graph.initialize import _selected_leaf_documents
from lib.harness.task_graph.model import TaskGraphError


class ProjectReadingTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.index = "docs/STANDARDS.md"
        self.path = "docs/standards/WEB.md"
        (self.root / "docs/standards").mkdir(parents=True)
        self.index_text = ("# Rules\n[web](standards/WEB.md)\n[excluded](standards/OTHER.md#scope)\n"
                           "[external](https://example.com/non-project.md)\n")
        self.text = ("# Web\n- Domain: engineering\n> Scope\n## Keyboard\nContext\n"
                     "- [focus] [hard] Keep focus, see [base].\n  Exception for a modal.\n"
                     "- [unused] [hard] Other business process\n"
                     "## Shared\n- [base] [hard] Show status.\n"
                     "## Extra\n- [optional] [advisory] Additional guidance.\n"
                     "```md\n- [fake] [hard] Example only.\n```\n")
        for relative, text in [(self.index, self.index_text), (self.path, self.text)]:
            (self.root / relative).write_text(text)
        leaf = {"path": self.path, "domain": "engineering",
                "content_fingerprint": hashlib.sha256(self.text.encode()).hexdigest(),
                "rule_ids": ["focus", "base", "unused"]}
        selection = [{"path": self.path, "mode": "targeted", "reason": "keyboard", "rule_ids": ["focus"]}]
        self.docs = _selected_leaf_documents(selection, {self.path: leaf}, "writer")
        self.pack = {"task": {"id": "web", "request_id": "r", "task_type": "writer",
                              "agent_ref": {"agent_id": "writer", "host": "codex"},
                              "controlled_document_access": {"documents": self.docs}},
                     "standards_contract": {"index_path": self.index, "root": "docs/standards", "leaves": [leaf],
                        "index_fingerprint": hashlib.sha256(self.index_text.encode()).hexdigest()}}

    def page(self, offset=0, limit=6000, expected=None, known=None):
        return reading.page(self.root, self.pack, self.index, offset=offset,
                            limit=limit, expected=expected, known=known)

    def test_scope_dependencies_and_omissions(self):
        page = self.page()
        self.assertEqual(["docs/standards/OTHER.md"], page["unselected"])
        for fragment in [self.index_text, "Scope", "Context", "Keep focus", "Exception", "Show status"]:
            self.assertEqual(1, page["text"].count(fragment))
        self.assertNotIn("Other business", page["text"])
        self.assertNotIn("Additional guidance", page["text"])
        with self.assertRaises(TaskGraphError):
            reading.verify(self.root, self.pack, {})
        proof = {"sha256": page["sha256"], "excluded": []}
        for groups in [[], [{"paths": page["unselected"], "reason": " "}],
                       [{"paths": page["unselected"] * 2, "reason": "outside scope"}]]:
            with self.assertRaises(TaskGraphError):
                reading.verify(self.root, self.pack, {"project_read": {**proof, "excluded": groups}})
        proof["excluded"] = [{"paths": page["unselected"], "reason": "different module"}]
        reading.verify(self.root, self.pack, {"project_read": proof})
        self.pack["task"]["agent_ref"]["agent_id"] = "another"
        with self.assertRaises(TaskGraphError):
            reading.verify(self.root, self.pack, {"project_read": proof})
        self.assertIn("text", self.page(known=page["sha256"]))

    def test_contiguous_read_revision_and_unchanged(self):
        original = self.page()
        self.assertNotIn("text", self.page(known=original["sha256"]))
        first = self.page(limit=13)
        self.assertNotIn("sha256", first)
        with self.assertRaises(TaskGraphError):
            self.page(14, expected=first["version"])
        rest = self.page(13, expected=first["version"])
        self.assertEqual(original["text"], first["text"] + rest["text"])
        self.assertEqual(original["sha256"], rest["sha256"])
        self.pack["task"]["task_revision"] = 2
        with self.assertRaises(TaskGraphError):
            self.page(13, expected=first["version"])
        self.assertIn("text", self.page(known=original["sha256"]))
        (self.root / self.path).write_text(self.text + "changed")
        with self.assertRaisesRegex(TaskGraphError, "stale"):
            self.page(known=original["sha256"])

    def test_qa_inherits_explicit_full_and_queries_without_sibling_authority(self):
        self.docs[0]["sections_or_queries"].extend(["Extra", "optional"])
        writer = self.pack["task"]
        qa = {"id": "qa", "task_type": "qa", "request_id": "r",
              "agent_ref": {"host": "codex", "agent_id": "independent"}}
        self.pack["task"] = qa
        self.pack["standards_contract"]["leaves"][0]["rule_ids"] = ["focus"]
        self.pack["project_reading"] = reading.review_hints([writer, writer], self.pack["standards_contract"])
        self.assertEqual(1, self.page()["text"].count("Additional guidance"))
        self.assertNotIn("Other business", self.page()["text"])
        full = deepcopy(writer)
        full["controlled_document_access"]["documents"][0]["mode"] = "full"
        self.pack["project_reading"] = reading.review_hints([writer, full, writer], self.pack["standards_contract"])
        self.assertIn(self.text, self.page()["text"])
        self.assertNotIn("owned_paths", qa)

    def test_review_checks_every_selected_rule_and_its_original_severity(self):
        self.pack["task"].update(task_type="qa", id="qa", agent_ref={"host": "codex", "agent_id": "qa"})
        result = self.page()
        details = {"project_read": {"sha256": result["sha256"],
                                    "excluded": [{"paths": result["unselected"], "reason": "other target"}]}}
        checks = [{"rule_id": name, "severity": "hard"} for name in ("focus", "base", "unused")]
        for invalid in (checks[:2], [*checks[:2], {"rule_id": "unused", "severity": "advisory"}]):
            with self.assertRaisesRegex(TaskGraphError, "incorrect QA"):
                reading.verify(self.root, self.pack, details, coverage={"rule_checks": invalid})
        reading.verify(self.root, self.pack, details, coverage={"rule_checks": checks})

    def test_selection_must_resolve_and_source_must_be_safe(self):
        self.assertNotIn("fake", reading.outline(self.text, self.path))
        for selector in ["fake", "absent"]:
            self.docs[0]["sections_or_queries"] = [selector]
            with self.assertRaisesRegex(TaskGraphError, "unresolved"):
                self.page()
        leaf = self.pack["standards_contract"]["leaves"][0]
        with self.assertRaises(TaskGraphError):
            _selected_leaf_documents([{"path": self.path, "rule_ids": ["unknown"], "mode": "targeted",
                                       "reason": "x"}], {self.path: leaf}, "writer")
        with self.assertRaisesRegex(TaskGraphError, "ambiguous"):
            reading.outline(self.text + "- [focus] [hard] Duplicate\n", self.path)
        path = self.root / self.path
        path.rename(self.root / "original")
        path.symlink_to(self.root / "original")
        with self.assertRaises(ValueError):
            self.page()
