"""Budget and frontmatter checks for Slice 4 active skills."""

from __future__ import annotations

from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_ACTIVE = REPO_ROOT / "skills" / "active"
SKILL_TOKEN_BUDGET = 250


class TestActiveSkills(unittest.TestCase):
    def test_required_slice4_skills_exist(self) -> None:
        names = {p.parent.name for p in SKILLS_ACTIVE.glob("*/SKILL.md")}
        for expected in ("handoff", "glossary", "det-map", "pattern-mine", "model-router"):
            self.assertIn(expected, names)

    def test_frontmatter_and_token_budget(self) -> None:
        skill_files = sorted(SKILLS_ACTIVE.glob("*/SKILL.md"))
        self.assertTrue(skill_files)
        for sf in skill_files:
            text = sf.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), f"{sf} missing YAML frontmatter")
            self.assertIn("\nname:", text, f"{sf} missing name")
            self.assertIn("\ndescription:", text, f"{sf} missing description")
            est_tokens = (len(text) + 3) // 4
            self.assertLessEqual(est_tokens, SKILL_TOKEN_BUDGET, f"{sf} exceeds {SKILL_TOKEN_BUDGET} est_tokens ({est_tokens})")


if __name__ == "__main__":
    unittest.main()
