"""Bring a GitHub project's folder up to date before each agent step, so every agent (the assistant
and the architect too, not only the developer) sees the latest code.

The server first pulls GitHub into the project's mirror (git_mirror.py). Then SYNC_SCRIPT runs in the
agent's sandbox, against that read-only mirror, never in the server: the agent controls the
repository's config and hooks, which must not run next to the keys. The script:
- clones the mirror into an empty project folder (a new project);
- on a project with review branches, checks out the current one at GitHub's latest commits of it,
  or as a new branch from the default branch when GitHub doesn't have it yet;
- otherwise resets the checked-out branch to GitHub's.
A task is completed only after its commits are pushed, so work that GitHub doesn't have belongs to
a step that was interrupted or blocked before it finished: uncommitted changes and unpushed commits
are discarded, so every step starts from GitHub's code. The agent's prompt starts with the result.
"""

import shlex

from agents.isolation.sandbox import Sandbox


SYNC_TIMEOUT_SECONDS = 300
RESULT_PREFIX = "Brain sync: "

# Run with M (the mirror) and B (the review branch, or empty). Each outcome prints one line that
# starts with R (RESULT_PREFIX), so it can be told apart from git's own messages.
SYNC_SCRIPT = r"""
set -e
if [ ! -d .git ]; then
  if [ -n "$(ls -A)" ]; then
    echo "${R}The project folder has files but no git repository, so it was not updated from GitHub."
    exit 3
  fi
  git clone -q "$M" .
fi
if ! git ls-remote --exit-code "$M" HEAD > /dev/null 2>&1; then
  # Nothing was pushed yet: the folder starts empty too.
  if git rev-parse -q --verify HEAD > /dev/null; then
    echo "${R}Commits that were not pushed to GitHub were discarded ($(git rev-list --count HEAD))."
    git update-ref -d HEAD
  fi
  if [ -n "$(git status --porcelain)" ]; then
    git read-tree --empty
    git clean -fdq
    echo "${R}Uncommitted changes left by an interrupted step were discarded."
  fi
  echo "${R}The GitHub repository is empty: this is a new project."
  exit 0
fi
if [ -n "$(git status --porcelain)" ]; then
  git reset -q --hard
  git clean -fdq
  echo "${R}Uncommitted changes left by an interrupted step were discarded."
fi
if [ -n "$B" ]; then
  if git ls-remote --exit-code --heads "$M" "$B" > /dev/null 2>&1; then
    git fetch -q "$M" "$B"
  else
    # GitHub doesn't have it yet: it starts from the default branch.
    git fetch -q "$M" HEAD
  fi
  if git show-ref --verify --quiet "refs/heads/$B"; then
    unpushed=$(git rev-list --count "FETCH_HEAD..refs/heads/$B")
  else
    unpushed=0
  fi
  git checkout -q -B "$B" FETCH_HEAD
else
  current=$(git branch --show-current)
  unpushed=0
  if [ -n "$current" ] && git ls-remote --exit-code --heads "$M" "$current" > /dev/null 2>&1; then
    git fetch -q "$M" "$current"
    unpushed=$(git rev-list --count FETCH_HEAD..HEAD)
    git reset -q --hard FETCH_HEAD
  fi
fi
if [ "$unpushed" -gt 0 ]; then
  echo "${R}Commits that were not pushed to GitHub were discarded ($unpushed)."
fi
echo "${R}The project folder is up to date with GitHub: branch $(git branch --show-current), commit $(git log -1 --format='%h %s')."
"""


class ProjectSyncError(Exception):
    """The project's code could not be fetched at all: the agent would see an empty folder."""


def sync_project(sandbox: Sandbox, mirror, branch: str | None, pull_problem: str | None = None) -> str:
    """Update the project folder from the mirror, in the sandbox. Returns the note that starts the
    agent's prompt. Raises ProjectSyncError if the folder has no repository afterwards."""
    variables = f"M={shlex.quote(str(mirror))} B={shlex.quote(branch or '')} R={shlex.quote(RESULT_PREFIX)}"
    result = sandbox.shell().execute(f"{variables} sh -c {shlex.quote(SYNC_SCRIPT)}", timeout=SYNC_TIMEOUT_SECONDS)
    outcomes = [line.removeprefix(RESULT_PREFIX) for line in result.output.splitlines()
                if line.startswith(RESULT_PREFIX)]
    # Without a result line, git failed: its last message says why.
    outcome = " ".join(outcomes) if outcomes else f"The update from GitHub failed: {result.output.strip()[-500:]}"
    if not (sandbox.project_dir / ".git").is_dir():
        problem = pull_problem or outcome
        raise ProjectSyncError(f"Could not get the project's code from GitHub: {problem}")
    if pull_problem:
        return (f"Brain could not reach GitHub before this step ({pull_problem}), so the project folder "
                f"may not have GitHub's latest commits.")
    return outcome
