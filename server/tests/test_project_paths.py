import json
import tempfile
import unittest
from pathlib import Path

from agents.runner.agent_runner import AgentRunner
from agents.storage.project_paths import move_project_folders, project_state_dir, project_working_dir
from agents.tasks.task_context import TaskContext


class ProjectPathsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.user = self.root / "alice"
        (self.user / "artifacts").mkdir(parents=True)

    def record_projects(self, *project_ids):
        projects = [{"project_id": project_id, "type": "github"} for project_id in project_ids]
        (self.user / "artifacts" / "projects_artifact.json").write_text(json.dumps({"projects": projects}))

    def test_project_folders_are_in_the_users_projects_folder(self):
        self.assertEqual(project_working_dir("alice", "blog"), "alice/projects/blog")

    def test_old_project_folders_move_once_with_their_files(self):
        self.record_projects("blog", "shop")
        (self.user / "blog" / ".git").mkdir(parents=True)
        (self.user / "blog" / "draft.md").write_text("draft")
        move_project_folders(self.root)
        self.assertFalse((self.user / "blog").exists())
        self.assertEqual((self.user / "projects" / "blog" / "draft.md").read_text(), "draft")
        self.assertTrue((self.user / "projects" / "blog" / ".git").is_dir())
        # A project without a folder yet, and a second start, change nothing.
        move_project_folders(self.root)
        self.assertEqual(sorted(path.name for path in (self.user / "projects").iterdir()), ["blog"])

    def test_the_agents_state_moves_to_the_users_artifacts(self):
        self.record_projects("blog")
        old = self.user / "artifacts" / "projects" / "blog"
        old.mkdir(parents=True)
        (old / "architect_artifact.json").write_text("{}")
        move_project_folders(self.root)
        self.assertEqual((self.user / "artifacts" / "blog" / "architect_artifact.json").read_text(), "{}")
        # The emptied old folder is removed.
        self.assertFalse((self.user / "artifacts" / "projects").exists())
        self.assertEqual(project_state_dir(self.root, "alice", "blog"), self.user / "artifacts" / "blog")

    def test_old_generated_compose_files_are_removed(self):
        self.record_projects("blog")
        old = self.user / "artifacts" / "deployments"
        (old / "blog").mkdir(parents=True)
        (old / "blog" / "deployment.compose.json").write_text("{}")
        (old / "shop").mkdir()
        (old / "shop" / "notes.txt").write_text("kept")
        move_project_folders(self.root)
        self.assertFalse((old / "blog").exists())
        self.assertEqual((old / "shop" / "notes.txt").read_text(), "kept")

    def test_brains_own_folders_and_unknown_folders_stay(self):
        self.record_projects("blog")
        for name in ["artifacts", "cache", "notes"]:
            (self.user / name).mkdir(exist_ok=True)
        move_project_folders(self.root)
        self.assertEqual(sorted(path.name for path in self.user.iterdir()), ["artifacts", "cache", "notes"])

    def test_a_folder_already_in_the_new_place_is_not_overwritten(self):
        self.record_projects("blog")
        (self.user / "blog").mkdir()
        (self.user / "projects" / "blog").mkdir(parents=True)
        (self.user / "projects" / "blog" / "kept.md").write_text("kept")
        with self.assertLogs("agents.storage.project_paths", level="WARNING"):
            move_project_folders(self.root)
        self.assertTrue((self.user / "blog").is_dir())
        self.assertEqual((self.user / "projects" / "blog" / "kept.md").read_text(), "kept")

    def test_a_project_named_projects_stops_the_move_for_its_user(self):
        self.record_projects("blog", "projects")
        (self.user / "blog").mkdir()
        (self.user / "projects").mkdir()
        with self.assertLogs("agents.storage.project_paths", level="ERROR"):
            move_project_folders(self.root)
        self.assertTrue((self.user / "blog").is_dir())

    def test_agents_work_in_the_new_place_even_for_tasks_saved_before(self):
        context = TaskContext(user_id="alice", project_id="blog", requirement="Write", working_dir="alice/blog",
                              type="github")
        self.assertEqual(AgentRunner.work_dir(context), "alice/projects/blog")


if __name__ == "__main__":
    unittest.main()
