import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deepagents.backends import LocalShellBackend

from agents.github.git_mirror import mirror_path, pull_from_github
from agents.github.project_sync import ProjectSyncError, sync_project


IDENTITY = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "init.defaultBranch=main"]


def git(*arguments, cwd=None) -> str:
    return subprocess.run(["git", *IDENTITY, *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout


class LocalSandbox:
    """Stands in for Sandbox: the same shell backend, with commands run here instead of in a container."""

    def __init__(self, project_dir: Path):
        self.project_dir = project_dir

    def shell(self):
        return LocalShellBackend(root_dir=self.project_dir, virtual_mode=True, inherit_env=True)


class ProjectSyncTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        # A local bare repository stands in for GitHub; "seed" is the user's own clone.
        self.github = self.root / "github.git"
        git("init", "--bare", str(self.github))
        self.seed = self.root / "seed"
        git("clone", str(self.github), str(self.seed))
        patcher = patch("agents.github.git_mirror.github_url", side_effect=lambda url: url)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mirror = mirror_path(self.root, "alice", "blog")
        self.project = self.root / "alice" / "blog"
        self.project.mkdir(parents=True)
        self.sandbox = LocalSandbox(self.project)

    def push_from_seed(self, name, branch="main"):
        (self.seed / name).write_text(name)
        git("add", name, cwd=self.seed)
        git("commit", "-m", name, cwd=self.seed)
        git("push", "origin", f"HEAD:{branch}", cwd=self.seed)

    def sync(self, branch=None):
        pull_from_github(str(self.github), self.mirror)
        return sync_project(self.sandbox, self.mirror, branch)

    def log(self):
        return git("log", "--format=%s", cwd=self.project).split()

    def checked_out(self):
        return git("branch", "--show-current", cwd=self.project).strip()

    def test_a_new_project_from_an_existing_repository_is_cloned_for_every_agent(self):
        self.push_from_seed("README.md")
        note = self.sync()
        self.assertTrue((self.project / "README.md").is_file())
        self.assertRegex(note, r"^The project folder is up to date with GitHub: branch main, commit \w+ README.md\.$")

    def test_an_empty_repository_is_a_new_project(self):
        self.assertEqual(self.sync(), "The GitHub repository is empty: this is a new project.")
        self.assertTrue((self.project / ".git").is_dir())

    def test_the_branch_is_fast_forwarded_to_githubs(self):
        self.push_from_seed("README.md")
        self.sync()
        self.push_from_seed("theirs.md")
        self.assertIn("theirs.md", self.sync())
        self.assertEqual(self.log(), ["theirs.md", "README.md"])

    def test_an_interrupted_steps_uncommitted_changes_are_discarded(self):
        self.push_from_seed("README.md")
        self.sync()
        (self.project / "README.md").write_text("changed")
        (self.project / "draft.md").write_text("draft")
        self.push_from_seed("theirs.md")
        note = self.sync()
        self.assertIn("were discarded", note)
        self.assertIn("up to date with GitHub", note)
        self.assertEqual((self.project / "README.md").read_text(), "README.md")
        self.assertFalse((self.project / "draft.md").exists())
        self.assertEqual(self.log(), ["theirs.md", "README.md"])

    def test_commits_and_diverged_branches_are_never_discarded(self):
        self.push_from_seed("README.md")
        self.sync()
        (self.project / "draft.md").write_text("draft")
        git("add", "draft.md", cwd=self.project)
        git("commit", "-m", "draft.md", cwd=self.project)
        # A commit that GitHub doesn't have yet is kept, and the folder still counts as up to date.
        self.assertIn("up to date", self.sync())
        self.push_from_seed("theirs.md")
        self.assertIn("diverged", self.sync())
        self.assertEqual(self.log(), ["draft.md", "README.md"])

    def test_a_review_branch_starts_from_the_default_branch_and_keeps_its_commits(self):
        self.push_from_seed("README.md")
        self.assertIn("branch agent-add-post", self.sync("agent-add-post"))
        self.assertEqual(self.checked_out(), "agent-add-post")
        git("commit", "--allow-empty", "-m", "post", cwd=self.project)
        # Not pushed yet: the next step keeps its commit instead of starting it again.
        self.sync("agent-add-post")
        self.assertEqual(self.log(), ["post", "README.md"])

    def test_a_review_branch_on_github_is_checked_out_with_its_latest_commits(self):
        self.push_from_seed("README.md")
        self.sync()
        self.push_from_seed("post.md", branch="agent-add-post")
        self.sync("agent-add-post")
        self.assertEqual((self.checked_out(), self.log()), ("agent-add-post", ["post.md", "README.md"]))
        self.push_from_seed("fix.md", branch="agent-add-post")
        self.sync("agent-add-post")
        self.assertEqual(self.log(), ["fix.md", "post.md", "README.md"])

    def test_without_the_code_the_step_fails_instead_of_running_on_an_empty_folder(self):
        # GitHub could not be reached the first time: the mirror was never cloned.
        self.mirror.mkdir(parents=True)
        with self.assertRaisesRegex(ProjectSyncError, "Could not get the project's code from GitHub: offline"):
            sync_project(self.sandbox, self.mirror, None, pull_problem="offline")

    def test_a_github_outage_is_reported_but_the_existing_code_is_used(self):
        self.push_from_seed("README.md")
        self.sync()
        note = sync_project(self.sandbox, self.mirror, None, pull_problem="Could not resolve host")
        self.assertIn("could not reach GitHub before this step (Could not resolve host)", note)
