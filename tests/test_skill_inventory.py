import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
from skill_inventory import collect_installed_skills, merge_skill_catalog, installed_skill_fingerprint


class SkillInventoryTests(unittest.TestCase):
    def test_manifest_fingerprint_detects_change_without_reading_content(self):
        with tempfile.TemporaryDirectory() as temp:
            home = pathlib.Path(temp)
            root = home / ".codex/skills/item"
            root.mkdir(parents=True)
            manifest = root / "SKILL.md"
            manifest.write_text("first", encoding="utf-8")
            initial = installed_skill_fingerprint(home)
            manifest.write_text("second value", encoding="utf-8")
            changed = installed_skill_fingerprint(home)
            self.assertNotEqual(initial, changed)
            self.assertNotIn("second value", str(changed))
            manifest.unlink()
            self.assertEqual(installed_skill_fingerprint(home), ())
    def test_empty_magpie_catalog_keeps_installed_skills_with_shared_provenance(self):
        with tempfile.TemporaryDirectory() as temp:
            home = pathlib.Path(temp)
            skill = home / ".codex/skills/research"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: research\ndescription: >-\n  查询公开文档\n  并整理结果\n---\nPRIVATE BODY\n", encoding="utf-8")
            alias = home / ".dsh/skills/research"
            alias.parent.mkdir(parents=True)
            alias.symlink_to(skill, target_is_directory=True)
            category = home / ".hermes/skills/group/notes"
            category.mkdir(parents=True)
            (category / "SKILL.md").write_text(
                "---\nname: notes\ndescription: token=secretfixture keep /Users/example/private/path\n---\n", encoding="utf-8")
            inventory = collect_installed_skills(home)
            rows = merge_skill_catalog(inventory, [])
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]["sources"], ["codex", "dsh"])
            self.assertEqual(rows[1]["description"], "查询公开文档 并整理结果")
            self.assertEqual(inventory["sources"], {"codex": 1, "dsh": 1, "hermes": 1})
            self.assertNotIn("secretfixture", str(rows))
            self.assertNotIn("/Users/example", str(rows))
            self.assertNotIn("PRIVATE BODY", str(rows))

            merged = merge_skill_catalog(inventory, [{"id": "research"}, {"name": "catalogue-only"}])
            self.assertEqual(len(merged), 3)
            self.assertTrue(next(row for row in merged if row["name"] == "research")["in_library"])
            self.assertEqual(next(row for row in merged if row["name"] == "catalogue-only")["sources"], [])

    def test_external_manifest_symlink_and_missing_directory_are_ignored(self):
        with tempfile.TemporaryDirectory() as home_dir, tempfile.TemporaryDirectory() as outside_dir:
            home = pathlib.Path(home_dir)
            root = home / ".agents/skills"
            root.mkdir(parents=True)
            outside = pathlib.Path(outside_dir)
            (outside / "SKILL.md").write_text("---\nname: hidden\n---\n", encoding="utf-8")
            (root / "external").symlink_to(outside, target_is_directory=True)
            (root / "broken").symlink_to(root / "missing", target_is_directory=True)
            self.assertEqual(collect_installed_skills(home), {"rows": [], "sources": {"shared": 0}})


if __name__ == "__main__":
    unittest.main()
