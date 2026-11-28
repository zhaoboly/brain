---
name: commit-project
description: Sync a GitHub-type project with its remote before a task, and commit/push or discard after it.
---

# Commit project

This project's GitHub remote is `{project_url}`. If that value is empty, this project has no
GitHub remote: skip this entire skill and do not run any git command, now or later in this task.

Your shell cannot reach GitHub. The server reaches it for you through the project's mirror, a
read-only repository at `{git_mirror}`:
- The `git_pull` tool updates the mirror from GitHub.
- The `git_push` tool pushes your current branch to GitHub.
In git commands, use the mirror's path, not `{project_url}`.

## Before you change any file

- Call `git_pull`.
- If the project root has no `.git` folder yet, run `git clone {git_mirror} .` so you start from the
  remote's current state. A clone of an empty repository produces an empty working tree; that
  is expected for a brand-new project.
- If `.git` already exists, run `git pull --ff-only {git_mirror} "$(git branch --show-current)"` so you
  build on the latest pushed commit. If the mirror has no commits yet (a new repository), skip this.
  If this is not a fast-forward, stop and report it as a blocker instead of merging, rebasing, or
  force-pulling.

## When you finish the task, by its final status

- If the task status is `completed`:
  - Stage all eligible changes under the project root, including source code, tests, and documentation.
  - Exclude secrets, `.env` files, ignored files, build output, and dependency folders.
    Preserve these changes and their staging state.
  - Review the staged diff before committing; do not blindly stage the entire workspace.
  - If no eligible changes exist, skip the commit and the push.
  - Commit with two `-m` flags: `git commit -m "<task ID>: <task title>" -m "<short summary>"`.
  - Push with the `git_push` tool, which also pushes earlier unpushed commits. Do not push if the commit failed.
  - If `git_push` reports that GitHub has commits that the branch does not include, do not try to
    get around it: report the push error instead, so the user can resolve it manually.
  - Do not amend commits, rewrite history, force-push, or skip commit hooks.
- If the task status is `failed` or `blocked`, discard all uncommitted changes under the project root:
  run `git reset --hard`, then `git clean -fd`. Do not preserve partial implementation work.
- Report the resulting commit hash (if any), the push result, and whether changes were discarded.
