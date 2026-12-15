"""Both skills must work when installed without the launcher or each other."""

import unittest

from skills.build import HERE, render


class SkillTests(unittest.TestCase):
    def test_published_skills_match_schedules(self):
        for schedule in ("daily", "weekly"):
            with self.subTest(schedule=schedule):
                name = f"repo-sweep-{schedule}"
                skill = (HERE / name / "SKILL.md").read_text(encoding="utf-8")
                self.assertEqual(skill, render(schedule), "Run python3 skills/build.py")
                self.assertIn(f"\nname: {name}\n", skill)
                for dependency in ("inventory.json", "changes.json", "omitted.json", "schema.json", "guidance/OWNER"):
                    self.assertNotIn(dependency, skill)
