---
name: commit-project
description: Work on the branch Brain checked out for a GitHub project, and commit/push or discard after the task.
---

# Commit project

This project's GitHub remote is `{project_url}`. If that value is empty, this project has no
GitHub remote: skip this entire skill and do not run any git command, now or later in this task.

Your shell cannot reach GitHub. The server reaches it for you through the project's mirror, a
read-only repository at `{git_mirror}`:
- The `git_pull` tool updates the mirror from GitHub.
- The `git_push` tool pushes your current branch to GitHub.
In git commands, use the mirror's path, not `{project_url}`.

This project's review branch is `{project_branch}`. If that value is empty, work on the branch
that the clone checks out (the repository's default branch). Otherwise Brain chose that branch for
this task: do all work on it. `git_push` pushes only to it and refuses any other branch. Do not
create, commit to or push another branch. The user merges the review branch with a pull request.

## Before you change any file

Brain has already updated the project folder from GitHub for this task, and checked out the branch
to work on: the first line of your task says the branch and commit, or why it could not update the
folder. Do not clone, pull, or switch branches yourself.
- If that line says Brain could not reach GitHub, you may continue: the folder has the commits that
  Brain fetched before.
- If you need GitHub's latest commits again during the task, call `git_pull`, then run
  `git merge --ff-only` with the branch fetched from `{git_mirror}`. If this is not a fast-forward,
  report it as a blocker instead of merging, rebasing, or force-pulling.

## When you finish the task, by its final status

A task is `completed` only when GitHub has its work: Brain discards commits that were not pushed
before the next step.

- If the implementation is complete and all required checks passed:
  - Stage all eligible changes under the project root, including source code, tests, and documentation.
  - Exclude secrets, `.env` files, ignored files, build output, and dependency folders.
    Preserve these changes and their staging state.
  - Review the staged diff before committing; do not blindly stage the entire workspace.
  - If no eligible changes exist, skip the commit and the push.
  - Commit with two `-m` flags: `git commit -m "<task ID>: <task title>" -m "<short summary>"`.
  - Push with the `git_push` tool. Do not push if the commit failed.
  - Set the task to `completed` only after `git_push` succeeded (or when there was nothing to
    commit). If the commit or the push failed, set the task to `blocked` and record the error: the
    user must resolve it. Do not try to get around a push error.
  - Do not amend commits, rewrite history, force-push, or skip commit hooks.
- If the task status is `failed` or `blocked`, discard all uncommitted changes under the project root:
  run `git reset --hard`, then `git clean -fd`. Do not preserve partial implementation work.
- Report the resulting commit hash (if any), the push result, and whether changes were discarded.
