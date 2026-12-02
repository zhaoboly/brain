import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agents.github.git_mirror import (GitMirrorError, branch_exists, current_branch, github_url, mirror_path,
                                      pull_from_github, push_branch, push_to_github, valid_branch_name)
from agents.github.github_access import GitHubAccessError


def git(*arguments, cwd=None) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "init.defaultBranch=main"]
    return subprocess.run(["git", *identity, *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout


class GitMirrorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        # A local bare repository stands in for GitHub.
        self.github = self.root / "github.git"
        git("init", "--bare", str(self.github))
        seed = self.root / "seed"
        git("clone", str(self.github), str(seed))
        (seed / "README.md").write_text("hello\n")
        git("add", ".", cwd=seed)
        git("commit", "-m", "first", cwd=seed)
        git("push", "origin", "main", cwd=seed)
        self.seed = seed
        self.mirror = mirror_path(self.root, "alice", "prj001")
        self.project = self.root / "alice" / "prj001"
        patcher = patch("agents.github.git_mirror.github_url", side_effect=lambda url: url)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = str(self.github)

    def clone_as_agent(self):
        pull_from_github(self.url, self.mirror)
        git("clone", str(self.mirror), str(self.project))

    def commit_as_agent(self, name, cwd=None):
        cwd = cwd or self.project
        (cwd / name).write_text(name)
        git("add", name, cwd=cwd)
        git("commit", "-m", name, cwd=cwd)

    def github_log(self):
        return git("--git-dir", str(self.github), "log", "--format=%s", "main").split()

    def test_the_mirror_is_server_owned_and_outside_the_project(self):
        self.assertEqual(self.mirror, self.root / "alice" / "artifacts" / "git" / "prj001.git")

    def test_pull_then_push_reaches_github(self):
        self.clone_as_agent()
        self.assertTrue((self.project / "README.md").is_file())
        self.commit_as_agent("feature.txt")
        push_to_github(self.project, self.url, self.mirror)
        self.assertEqual(self.github_log(), ["feature.txt", "first"])

    def test_a_push_never_overwrites_commits_on_github(self):
        self.clone_as_agent()
        # Someone else pushes to GitHub meanwhile.
        self.commit_as_agent("theirs.txt", cwd=self.seed)
        git("push", "origin", "main", cwd=self.seed)
        self.commit_as_agent("ours.txt")
        with self.assertRaisesRegex(GitMirrorError, "does not build on GitHub's main"):
            push_to_github(self.project, self.url, self.mirror)
        self.assertEqual(self.github_log(), ["theirs.txt", "first"])

    def test_the_agents_hooks_and_config_never_run_in_the_server(self):
        self.clone_as_agent()
        marker = self.root / "ran"
        hook = self.project / ".git" / "hooks" / "pre-push"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        git("config", "core.fsmonitor", f"touch {marker}", cwd=self.project)
        git("config", "core.hooksPath", str(hook.parent), cwd=self.project)
        self.commit_as_agent("feature.txt")
        marker.unlink(missing_ok=True)
        push_to_github(self.project, self.url, self.mirror)
        self.assertFalse(marker.exists())
        self.assertEqual(self.github_log(), ["feature.txt", "first"])

    def test_a_branch_can_be_pushed_under_another_name(self):
        self.clone_as_agent()
        self.commit_as_agent("feature.txt")
        pull_from_github(self.url, self.mirror)
        self.assertFalse(branch_exists(self.mirror, "agent-add-feature"))
        push_branch(self.project, self.url, self.mirror, "main", "agent-add-feature")
        branch_log = git("--git-dir", str(self.github), "log", "--format=%s", "agent-add-feature").split()
        self.assertEqual(branch_log, ["feature.txt", "first"])
        self.assertEqual(self.github_log(), ["first"])
        self.assertTrue(branch_exists(self.mirror, "agent-add-feature"))

    def test_branch_names(self):
        for name in ["main", "agent/work", "feature-1.2_x"]:
            self.assertTrue(valid_branch_name(name), name)
        for name in ["", "-x", "a..b", "a//b", "a/", "a.", "a.lock", "a b", "a~1", "a:b", "@{1}", "x" * 101]:
            self.assertFalse(valid_branch_name(name), name)

    def test_detached_or_missing_repositories_are_reported(self):
        self.project.mkdir(parents=True)
        with self.assertRaisesRegex(GitMirrorError, "no git repository"):
            current_branch(self.project)
        (self.project / ".git").symlink_to(self.github)
        with self.assertRaisesRegex(GitMirrorError, "no git repository"):
            current_branch(self.project)
        (self.project / ".git").unlink()
        git("clone", str(self.github), str(self.root / "detached"))
        git("checkout", "--detach", cwd=self.root / "detached")
        with self.assertRaisesRegex(GitMirrorError, "detached"):
            current_branch(self.root / "detached")


class GitHubUrlTests(unittest.TestCase):
    def test_only_github_repositories_are_used(self):
        self.assertEqual(github_url("https://github.com/org/repo"), "https://github.com/org/repo.git")
        for url in ["https://evil.example/org/repo.git", "/tmp/repo.git", "file:///tmp/repo.git"]:
            with self.subTest(url=url), self.assertRaises(GitHubAccessError):
                github_url(url)
