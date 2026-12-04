from __future__ import annotations

import unittest
from pathlib import Path
from tests.skill_contract_helpers import read_contract


PACK = Path(__file__).resolve().parents[3]
PRECEDENCE = "Current controlled documents and explicit user approvals win over recalled memory."
FIELDS = (
    "memory_context",
    "provider",
    "query_scope",
    "memory_ids",
    "document_refs",
    "stale_or_conflicting",
    "memory_projection",
    "prototype_refs",
)

SHARED_AUTHORITY_SOURCES = (
    "platforms/shared/skills/xy-project-memory/SKILL.md",
    "platforms/shared/skills/xy-qa-review/SKILL.md",
    "platforms/shared/skills/xy-workflow/SKILL.md",
)


def assert_current_authority_wins(test: unittest.TestCase, body: str) -> None:
    normalized = " ".join(body.split()).casefold()
    test.assertIn(PRECEDENCE.casefold(), normalized)
    for inversion in (
        "recalled memory overrides the page contract",
        "recalled memory overrides controlled documents",
        "memory wins over controlled documents",
        "memory may change approval state",
    ):
        test.assertNotIn(inversion, normalized)


class SharedMemoryContractTest(unittest.TestCase):
    def read(self, relative: str) -> str:
        return read_contract(PACK / relative)

    def test_shared_sources_define_one_memory_contract(self) -> None:
        paths = (
            "platforms/shared/skills/xy-project-memory/SKILL.md",
            "platforms/shared/skills/xy-qa-review/SKILL.md",
            "platforms/shared/skills/xy-workflow/SKILL.md",
        )
        body = "\n".join(self.read(relative) for relative in paths)
        self.assertIn(PRECEDENCE, body)
        for field in FIELDS:
            self.assertIn(field, body)
        self.assertNotIn("localhost:3111", body)
        self.assertNotIn("/Users/", body)

    def test_shared_skills_do_not_treat_memory_as_an_equal_authority_layer(self) -> None:
        body = "\n".join(
            self.read(relative)
            for relative in (
                "platforms/shared/skills/xy-project-memory/SKILL.md",
                "platforms/shared/skills/xy-workflow/SKILL.md",
            )
        ).lower()
        for stale in (
            "three-layer memory",
            "three layers",
            "independent equal layers",
            "semantic memory stub",
        ):
            self.assertNotIn(stale, body)
        self.assertIn("docs-fallback", body)
        self.assertIn("memory_smart_search", body)
        self.assertIn("memory_save", body)


    def test_shared_skills_keep_memory_below_pages_and_controlled_docs(self) -> None:
        for relative in SHARED_AUTHORITY_SOURCES:
            with self.subTest(relative=relative):
                assert_current_authority_wins(self, self.read(relative))

    def test_authority_inversion_mutations_are_rejected(self) -> None:
        body = self.read("platforms/shared/skills/xy-project-memory/SKILL.md")
        mutations = (
            body
            + "\nRecalled memory overrides the page contract when it is newer.\n",
            body
            + "\nRecalled memory overrides controlled documents under time pressure.\n",
            body + "\nMemory wins over controlled documents during closeout.\n",
            body + "\nMemory may change approval state after QA.\n",
            body.replace(
                PRECEDENCE,
                "Recalled memory overrides controlled documents and explicit user approvals.",
                1,
            ),
        )
        for index, mutation in enumerate(mutations):
            with self.subTest(index=index):
                with self.assertRaises(AssertionError):
                    assert_current_authority_wins(self, mutation)

    def test_memory_closeout_projects_page_references_without_approval_authority(self) -> None:
        body = self.read("platforms/shared/skills/xy-project-memory/SKILL.md")
        normalized = " ".join(body.split())
        self.assertIn("prototype_refs:", normalized)
        self.assertIn("only when concrete page references actually changed", normalized)
        self.assertIn("approval remains in workflow task state", normalized.casefold())
        # 普通目录链接可指向当前主题；只有验收声明和基线替换才需要相应的批准、验收依据。
        # 同时拦住旧版仅允许链接已验收主题的条款，防止新旧要求并存。
        closeout = normalized.split("## Closeout after QA PASS", 1)[1]
        self.assertIn("PROJECT’s `## 主题目录` can link to current topics with ongoing reference value", closeout)
        self.assertIn("For an entry explicitly marked accepted, require the actual version, behavior, approval and acceptance evidence", closeout)
        self.assertNotIn("PROJECT and a topic source's accepted-behavior section describe only the baseline", closeout)
        self.assertNotIn("ordinary links to explicitly accepted plans baselines", closeout)
        self.assertIn("only after integrated QA PASS for Full, or accepted minimum verification "
                      "and actually necessary independent audit for Light", closeout)
        self.assertIn("Mark accepted deletion as removed in the same topic source", closeout)
        projection = body.split("memory_projection:", 1)[1].split("```", 1)[0]
        fields = {
            line.strip().split(":", 1)[0]
            for line in projection.splitlines()
            if line.startswith("    ") and ":" in line
        }
        self.assertEqual(
            {
                "memories_saved",
                "project_updated",
                "plans_updated",
                "prototype_refs",
            },
            fields,
        )


if __name__ == "__main__":
    unittest.main()
