import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agents.github.git_mirror import GitMirrorError, mirror_path, pull_from_github
from agents.github.review_branches import ReviewBranches, describe
from agents.storage.project_manager import ProjectManager


def git(*arguments, cwd=None) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "init.defaultBranch=main"]
    return subprocess.run(["git", *identity, *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout


def branch_name(number: int) -> str:
    """The names of the review branches for the requirement "Add a blog post about Brain"."""
    return "agent-add-blog-post-about-brain" + ("" if number == 1 else f"-{number}")


class ReviewBranchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        # A local bare repository stands in for GitHub.
        self.github = self.root / "github.git"
        git("init", "--bare", str(self.github))
        self.seed = self.root / "seed"
        git("clone", str(self.github), str(self.seed))
        (self.seed / "README.md").write_text("hello\n")
        git("add", ".", cwd=self.seed)
        git("commit", "-m", "first", cwd=self.seed)
        git("push", "origin", "main", cwd=self.seed)
        patcher = patch("agents.github.git_mirror.github_url", side_effect=lambda url: url)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = str(self.github)
        self.projects = ProjectManager("alice", work_root=self.root)
        self.projects.add_project("blog", "", "github", self.url, review_branches=True)
        self.mirror = mirror_path(self.root, "alice", "blog")
        self.project_dir = self.root / "alice" / "blog"
        self.branches = ReviewBranches(self.projects, "blog", self.url, self.mirror, "Add a blog post about Brain")

    def check_out(self, branch):
        """What the commit-project skill does: clone, then start the branch from the default branch."""
        pull_from_github(self.url, self.mirror)
        if not self.project_dir.exists():
            git("clone", str(self.mirror), str(self.project_dir))
        git("fetch", str(self.mirror), "HEAD", cwd=self.project_dir)
        git("checkout", "-B", branch, "FETCH_HEAD", cwd=self.project_dir)

    def commit(self, name):
        (self.project_dir / name).write_text(name)
        git("add", name, cwd=self.project_dir)
        git("commit", "-m", name, cwd=self.project_dir)

    def github_log(self, branch):
        return git("--git-dir", str(self.github), "log", "--format=%s", branch).split()

    def github_has(self, branch):
        return bool(git("--git-dir", str(self.github), "branch", "--list", branch).strip())

    def record(self):
        return self.projects.find_project("blog")

    def test_a_project_keeps_one_branch_until_it_is_merged(self):
        branch = self.branches.current()
        self.assertEqual(branch, branch_name(1))
        self.assertEqual((self.record()["branch"], self.record()["branch_pushed"]), (branch, False))
        # Not pushed yet: GitHub doesn't have it, and that doesn't start another one.
        self.assertEqual(self.branches.current(), branch)
        self.check_out(branch)
        self.commit("post.md")
        self.assertIn(f"Pushed to {branch}", self.branches.push(self.project_dir))
        self.assertEqual(self.github_log(branch), ["post.md", "first"])
        self.assertEqual(self.github_log("main"), ["first"])
        self.assertTrue(self.record()["branch_pushed"])
        self.assertEqual(self.branches.current(), branch)

        # The user merges the pull request, and GitHub deletes the branch.
        git("pull", "origin", branch, cwd=self.seed)
        git("push", "origin", "main", ":" + branch, cwd=self.seed)
        # The runner pulls the mirror before each step (agent_runner.py), then asks for the branch.
        pull_from_github(self.url, self.mirror)
        second = self.branches.current()
        self.assertEqual(second, branch_name(2))
        self.check_out(second)
        self.assertTrue((self.project_dir / "post.md").is_file())
        self.commit("about.md")
        self.branches.push(self.project_dir)
        self.assertEqual(self.github_log(second), ["about.md", "post.md", "first"])

    def test_only_the_review_branch_is_pushed(self):
        branch = self.branches.current()
        self.check_out("main")
        self.commit("on-main.txt")
        with self.assertRaisesRegex(GitMirrorError, f"only to its review branch {branch}, but main"):
            self.branches.push(self.project_dir)
        self.assertEqual(self.github_log("main"), ["first"])
        self.assertFalse(self.github_has(branch))

    def test_a_branch_deleted_while_the_agent_works_goes_to_a_new_branch(self):
        branch = self.branches.current()
        self.check_out(branch)
        self.commit("post.md")
        self.branches.push(self.project_dir)
        self.commit("draft.md")
        git("push", "origin", ":" + branch, cwd=self.seed)
        result = self.branches.push(self.project_dir)
        self.assertIn(f"git branch -m {branch_name(2)}", result)
        self.assertEqual(self.github_log(branch_name(2)), ["draft.md", "post.md", "first"])
        self.assertEqual(self.record()["branch"], branch_name(2))
        self.assertFalse(self.github_has(branch))

    def test_names_are_never_reused(self):
        # A branch of that name is already on GitHub, from before this project's record.
        git("push", "origin", "main:" + branch_name(1), cwd=self.seed)
        pull_from_github(self.url, self.mirror)
        self.assertEqual(self.branches.current(), branch_name(2))

    def test_branch_names_describe_the_requirement(self):
        self.assertEqual(describe("Please add a dark mode toggle to the header"), "add-dark-mode-toggle-header")
        self.assertEqual(describe("Fix bug #42: login fails on Safari"), "fix-bug-42-login-fails")
        self.assertEqual(describe("A personal blog with a home page listing posts"), "personal-blog-home-page-listing")
        self.assertEqual(describe("给博客加一个暗色模式"), "update")
        self.assertEqual(describe("x" * 60), "x" * 40)

    def test_without_github_the_current_branch_is_kept(self):
        branch = self.branches.current()
        self.check_out(branch)
        self.commit("post.md")
        self.branches.push(self.project_dir)
        # Merged on GitHub, but the pull before this step failed: the mirror still has the branch.
        git("push", "origin", ":" + branch, cwd=self.seed)
        self.assertEqual(self.branches.current(), branch)
        self.assertEqual(self.record()["branch"], branch)
