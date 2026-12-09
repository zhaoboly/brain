"""GitHub pulls and pushes for agents, done by the server so the GitHub token never enters the sandbox.

Each GitHub project has a mirror: a bare repository owned by the server, outside the project folder
(workspace/<user>/cache/<project>.git). The sandbox sees it read-only. It is only a copy of GitHub:
deleting it loses nothing, and the next pull fetches it again.
- git_pull: the server fetches GitHub into the mirror; the agent then clones or pulls from the mirror.
- git_push: the server fetches the agent's branch into the mirror, then pushes the mirror to GitHub.
  A project with review branches pushes only its current review branch
  (agents/github/review_branches.py), so the user merges the agents' work through pull requests.

The server never runs git inside the agent's repository, whose config and hooks the agent controls
(core.fsmonitor, hooks and credential helpers there would run in the server, next to the keys).
It only fetches from it, which runs `git upload-pack`, and upload-pack does not run commands from
the repository's config or hooks. Git commands run with the token only in the mirror.
"""

import re
import subprocess
from pathlib import Path

from agents.storage.artifact_paths import user_cache_dir
from agents.github.github_access import repository_path
from agents.isolation.safe_environment import safe_environment


GIT_TIMEOUT_SECONDS = 300
BRANCH_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")


class GitMirrorError(Exception):
    pass


def valid_branch_name(name: str) -> bool:
    """A plain branch name, such as "main" or "agent/work" (a strict subset of what git allows)."""
    return (len(name) <= 100 and BRANCH_NAME.fullmatch(name) is not None and ".." not in name
            and "//" not in name and not name.endswith(("/", ".", ".lock")))


def mirror_path(work_root: Path, user_id: str, project_id: str) -> Path:
    return user_cache_dir(work_root, user_id) / f"{project_id}.git"


def git(*arguments: str) -> str:
    """Run git with the server's GitHub credential helper (in its global config), never in the agent's repo."""
    environment = {**safe_environment(), "GIT_TERMINAL_PROMPT": "0"}
    try:
        result = subprocess.run(["git", *arguments], env=environment, capture_output=True, text=True,
                                timeout=GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitMirrorError(f"git failed: {error}") from error
    output = (result.stdout + result.stderr).strip()
    if result.returncode:
        raise GitMirrorError(output[-3000:] or f"git exited with {result.returncode}")
    return output


def github_url(url: str) -> str:
    """The canonical https URL of the project's repository (rejects anything but github.com)."""
    return f"https://github.com/{repository_path(url)}.git"


def pull_from_github(url: str, mirror: Path) -> str:
    """Make the mirror match GitHub's branches."""
    url = github_url(url)
    if not (mirror / "HEAD").exists():
        mirror.mkdir(parents=True, exist_ok=True)
        # A bare clone takes GitHub's default branch as the mirror's HEAD.
        return git("clone", "--bare", url, str(mirror)) or "Cloned."
    return git("-C", str(mirror), "fetch", "--prune", url, "+refs/heads/*:refs/heads/*") or "Up to date."


def current_branch(project_dir: Path) -> str:
    """The branch checked out in the agent's repository, read from .git/HEAD without running git there."""
    git_dir = project_dir / ".git"
    head = git_dir / "HEAD"
    if not git_dir.is_dir() or git_dir.is_symlink() or not head.is_file() or head.is_symlink():
        raise GitMirrorError("The project has no git repository: clone it from the mirror first.")
    reference = head.read_text(encoding="utf-8").strip()
    branch = reference.removeprefix("ref: refs/heads/")
    if branch == reference or not valid_branch_name(branch):
        raise GitMirrorError("Check out a branch before pushing (HEAD is detached or unusual).")
    return branch


def branch_exists(mirror: Path, branch: str) -> bool:
    """Whether GitHub had the branch at the mirror's last pull."""
    return bool(git("-C", str(mirror), "for-each-ref", "--format=%(refname)", f"refs/heads/{branch}"))


def push_to_github(project_dir: Path, url: str, mirror: Path) -> str:
    """Push the agent's current branch to GitHub through the mirror. Never forces."""
    branch = current_branch(project_dir)
    pull_from_github(url, mirror)
    return push_branch(project_dir, url, mirror, branch, branch)


def push_branch(project_dir: Path, url: str, mirror: Path, branch: str, github_branch: str) -> str:
    """Push the agent's branch to GitHub's github_branch, through a mirror that was just pulled."""
    try:
        # Without "+", git refuses a branch that does not build on GitHub's: no force-push.
        git("-C", str(mirror), "-c", f"safe.directory={project_dir}", "fetch", "--no-tags",
            str(project_dir), f"refs/heads/{branch}:refs/heads/{github_branch}")
    except GitMirrorError as error:
        raise GitMirrorError(f"Cannot push {branch}: it does not build on GitHub's {github_branch} "
                             f"(pull and merge first, or ask the user).\n{error}") from error
    return git("-C", str(mirror), "push", github_url(url), f"refs/heads/{github_branch}:refs/heads/{github_branch}")
