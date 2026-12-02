"""Review branches: the agents push a project's work to a branch that Brain names after the
requirement that starts it, such as agent-dark-mode-toggle, and the user merges it into the default
branch with a pull request.

A project keeps one review branch until it disappears from GitHub: it was merged (GitHub deletes a
merged pull request's branch, with "Automatically delete head branches") or deleted. The next
developer run then gets a new branch, which the commit-project skill starts from the latest default
branch. The project's record (agents/storage/project_manager.py) keeps:
- "branch": the current review branch;
- "branch_pushed": whether it was pushed, so a new branch that GitHub doesn't have yet is not
  mistaken for one that was merged.
A name that GitHub already has, or that the previous branch had, gets a number: agent-dark-mode-2.

The server, not the prompt, chooses the branch, and git_push pushes only to it.
"""

import logging
import re
from pathlib import Path

from agents.github.git_mirror import GitMirrorError, branch_exists, current_branch, pull_from_github, push_branch
from agents.storage.project_manager import ProjectManager


BRANCH_PREFIX = "agent-"
# The description is the requirement's first meaningful words, up to this many and this length.
DESCRIPTION_WORDS = 5
DESCRIPTION_LENGTH = 40
# The words a requirement often starts with that say nothing about the change.
FILLER_WORDS = {
    "a", "an", "the", "to", "of", "for", "and", "or", "with", "in", "on", "at", "by", "from", "into",
    "please", "i", "we", "you", "want", "would", "like", "need", "should", "can", "could", "make",
    "sure", "that", "this", "it", "its", "is", "are", "be", "so", "some", "my", "our",
}

logger = logging.getLogger(__name__)


class ReviewBranches:
    """One project's review branches."""

    def __init__(self, projects: ProjectManager, project_id: str, url: str, mirror: Path, requirement: str):
        self.projects = projects
        self.project_id = project_id
        self.url = url
        self.mirror = mirror
        # The requirement of this task chain, which names a branch that starts in it.
        self.requirement = requirement

    def current(self) -> str:
        """The branch for this agent step: the current one, or a new one if it was merged or deleted.
        The caller pulls the mirror first (agent_runner.py). If that failed, the mirror is older and
        still has the branch, so the current one is kept (the push checks it again)."""
        project = self.project()
        if not project.get("branch") or self.is_gone(project):
            return self.start_new_branch(project)
        return project["branch"]

    def push(self, project_dir: Path) -> str:
        """Push the agent's commits to the project's review branch, and only there."""
        project = self.project()
        branch = project.get("branch") or self.start_new_branch(project)
        checked_out = current_branch(project_dir)
        if checked_out != branch:
            raise GitMirrorError(f"This project pushes only to its review branch {branch}, but {checked_out} "
                                 f"is checked out. Check out {branch} as the commit-project skill says.")
        pull_from_github(self.url, self.mirror)
        note = ""
        if self.is_gone(self.project()):
            # Merged or deleted while this task ran: the commits go to a new branch, so no work is lost.
            branch = self.start_new_branch(self.project())
            note = (f"\n{checked_out} was merged or deleted on GitHub while you worked, so your commits "
                    f"were pushed to the new review branch {branch}. Run `git branch -m {branch}` "
                    f"before you commit again.")
        output = push_branch(project_dir, self.url, self.mirror, checked_out, branch)
        self.projects.update_project(self.project_id, branch_pushed=True)
        return f"Pushed to {branch}.\n{output}".strip() + note

    def project(self) -> dict:
        project = self.projects.find_project(self.project_id)
        if project is None:
            raise GitMirrorError(f"Project '{self.project_id}' does not exist.")
        return project

    def is_gone(self, project: dict) -> bool:
        """Whether the branch was pushed and GitHub no longer has it (at the mirror's last pull)."""
        return bool(project.get("branch_pushed")) and not branch_exists(self.mirror, project["branch"])

    def start_new_branch(self, project: dict) -> str:
        """Name the project's next review branch and record it. It is created on GitHub at its first push."""
        base = BRANCH_PREFIX + describe(self.requirement)
        name, number = base, 1
        while name == project.get("branch") or self.on_github(name):
            number += 1
            name = f"{base}-{number}"
        self.projects.update_project(self.project_id, branch=name, branch_pushed=False)
        logger.info("Project %s: the agents' work goes to the new review branch %s", self.project_id, name)
        return name

    def on_github(self, branch: str) -> bool:
        """Whether GitHub already has a branch of that name (one made before this record, for example)."""
        return (self.mirror / "HEAD").exists() and branch_exists(self.mirror, branch)


def describe(requirement: str) -> str:
    """A short description for a branch name, from the requirement's first meaningful words:
    "Please add a dark mode toggle to the header" gives "add-dark-mode-toggle-header". A requirement
    with no such words, such as one written in another script, gives "update"."""
    words = [word for word in re.findall(r"[a-z0-9]+", requirement.lower()) if word not in FILLER_WORDS]
    description = ""
    for word in words[:DESCRIPTION_WORDS]:
        longer = f"{description}-{word}" if description else word
        if len(longer) > DESCRIPTION_LENGTH:
            break
        description = longer
    if not description and words:
        description = words[0][:DESCRIPTION_LENGTH]
    return description or "update"
