import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND = pathlib.Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
import cleanup_center


class CleanupCenterTests(unittest.TestCase):
    def test_project_moves_to_trash_only_after_exact_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "projects"
            trash = pathlib.Path(tmp) / "Trash"
            project = root / "project-0099-disposable"
            project.mkdir(parents=True)
            (project / "README.md").write_text("fixture", encoding="utf-8")

            rejected = cleanup_center.move_project_to_trash(
                project.name,
                "wrong-name",
                projects_dir=root,
                trash_dir=trash,
            )
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["reason"], "confirmation_mismatch")
            self.assertTrue(project.is_dir())

            with patch.object(cleanup_center, "_git_dirty_count", return_value=0):
                moved = cleanup_center.move_project_to_trash(
                    project.name,
                    project.name,
                    projects_dir=root,
                    trash_dir=trash,
                )
            self.assertTrue(moved["ok"])
            self.assertFalse(project.exists())
            self.assertTrue((trash / project.name / "README.md").is_file())

    def test_dirty_repository_and_registered_port_block_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "projects"
            project = root / "project-0098-active"
            project.mkdir(parents=True)
            ports = [{"project": project.name, "port": 23456, "host": "book"}]
            with patch.object(cleanup_center, "_git_dirty_count", return_value=2):
                blockers = cleanup_center.project_delete_blockers(
                    project.name,
                    linked_ports=ports,
                    projects_dir=root,
                )
            self.assertEqual(len(blockers), 2)
            self.assertIn("端口台账", blockers[0])
            self.assertIn("未提交改动", blockers[1])

    def test_path_traversal_and_current_project_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "projects"
            root.mkdir()
            outside = pathlib.Path(tmp) / "outside"
            outside.mkdir()
            self.assertEqual(
                cleanup_center.project_delete_blockers("../outside", projects_dir=root),
                ["项目不存在、不是直接子目录或为符号链接"],
            )
            current = root / cleanup_center.CURRENT_PROJECT_NAME
            current.mkdir()
            self.assertIn("当前总控台项目", cleanup_center.project_delete_blockers(current.name, projects_dir=root)[0])


if __name__ == "__main__":
    unittest.main()
