"""Tools that let an agent in the sandbox run its project with Docker Compose and use GitHub.

The sandbox has no Docker and no GitHub token, so the server does this work for the agent, limited to
the agent's own project:
- compose_*: DeploymentManager runs the project's compose file, after compose_policy has checked it,
  under the project's own Compose name. The agent cannot name or touch any other container.
- git_pull / git_push: agents/github/git_mirror.py, through the project's mirror, never forcing.

Agents run in worker threads, while DeploymentManager belongs to the server's event loop, so the
compose tools hand their work to that loop.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from langchain_core.tools import BaseTool, tool

from agents.github.git_mirror import GitMirrorError, pull_from_github, push_to_github
from agents.isolation.sandbox import Sandbox, SandboxError

if TYPE_CHECKING:
    from agents.deployments.deployment_manager import DeploymentManager
    from agents.github.review_branches import ReviewBranches


# A first `docker compose up --build` can download and build for many minutes.
COMPOSE_TIMEOUT_SECONDS = 30 * 60
MAX_OUTPUT_CHARACTERS = 20_000


@dataclass
class ProjectTarget:
    """The one project an agent run may work on, and the services that do the work."""
    user_id: str
    project_id: str
    project_dir: Path
    sandbox: Sandbox
    deployments: DeploymentManager | None = None
    event_loop: asyncio.AbstractEventLoop | None = None
    github_url: str | None = None
    git_mirror: Path | None = None
    # For a project with review branches, git_push pushes only to its current one.
    review_branches: ReviewBranches | None = None


def shorten(text: str) -> str:
    text = text.strip() or "(no output)"
    if len(text) > MAX_OUTPUT_CHARACTERS:
        return "... (earlier output cut)\n" + text[-MAX_OUTPUT_CHARACTERS:]
    return text


def project_tools(target: ProjectTarget) -> list[BaseTool]:
    tools = compose_tools(target) if target.deployments and target.event_loop else []
    if target.github_url and target.git_mirror:
        tools += git_tools(target)
    return tools


def compose_tools(target: ProjectTarget) -> list[BaseTool]:
    # Imported here: deployment_manager imports agent_runner, which imports this module.
    from agents.deployments.deployment_manager import DEPLOYMENT_LIFETIME_SECONDS, DeploymentError

    manager = target.deployments

    def run(work, timeout=COMPOSE_TIMEOUT_SECONDS):
        return asyncio.run_coroutine_threadsafe(work, target.event_loop).result(timeout)

    def running_entry() -> dict:
        entry = manager.status(target.user_id, target.project_id)
        if entry.get("status") != "running":
            raise DeploymentError("The project is not running: call compose_up first.")
        return entry

    async def compose(*arguments: str) -> str:
        return await manager.docker(*manager.compose_command(running_entry()), *arguments)

    @tool
    def compose_up() -> str:
        """Build and start the project with its Docker Compose file (`docker compose up --build -d`).

        Call it again after changing code to rebuild. The compose file must have exactly one web service
        with `ports` or `expose`. Afterwards, shell commands reach every service by its service name, for
        example `curl http://<service>:<port>/health`. The project stops automatically after a while.
        """
        try:
            # A running project keeps serving while the new version builds.
            entry = run(manager.start(target.user_id, target.project_id, rebuild=True))
            target.sandbox.join_project_networks(entry["compose_project"])
        except DeploymentError as error:
            logs = f"\n\nContainer logs:\n{error.logs}" if error.logs else ""
            return shorten(f"compose_up failed: {error}{logs}")
        except SandboxError as error:
            return f"The project started, but the shell cannot reach it: {error}"
        minutes = DEPLOYMENT_LIFETIME_SECONDS // 60
        return (f"Running. The web service `{entry['service']}` listens on port {entry['container_port']}: "
                f"reach it with `curl http://{entry['service']}:{entry['container_port']}/`. "
                f"It stops automatically after {minutes} minutes; call compose_up again to restart it. "
                "The user opens it from the dashboard.")

    @tool
    def compose_ps() -> str:
        """Show the project's containers and their state (`docker compose ps`)."""
        try:
            return shorten(run(compose("ps", "--all")))
        except DeploymentError as error:
            return f"compose_ps failed: {error}"

    @tool
    def compose_logs(service: str = "", tail: int = 200) -> str:
        """Show the last `tail` log lines of one service, or of all services when `service` is empty."""
        arguments = ["logs", "--no-color", "--tail", str(max(1, min(tail, 2000)))]
        try:
            return shorten(run(compose(*arguments, *([service] if service else []))))
        except DeploymentError as error:
            return f"compose_logs failed: {error}"

    @tool
    def compose_exec(service: str, command: str) -> str:
        """Run a shell command in a running service's container (`docker compose exec <service> sh -c <command>`).

        For example a database client in the database service, or a migration in the web service.
        """
        try:
            return shorten(run(compose("exec", "-T", service, "sh", "-c", command)))
        except DeploymentError as error:
            return shorten(f"compose_exec failed: {error}")

    @tool
    def compose_down() -> str:
        """Stop the project's containers. Their data (volumes) is kept."""
        try:
            run(manager.stop(target.user_id, target.project_id, reason="agent"))
            return "Stopped."
        except DeploymentError as error:
            return f"compose_down failed: {error}"

    return [compose_up, compose_ps, compose_logs, compose_exec, compose_down]


def git_tools(target: ProjectTarget) -> list[BaseTool]:
    @tool
    def git_pull() -> str:
        """Update the project's read-only GitHub mirror with GitHub's latest commits.

        Then clone from the mirror, or pull from it, in the shell as the commit-project skill says.
        """
        try:
            return shorten(pull_from_github(target.github_url, target.git_mirror))
        except GitMirrorError as error:
            return shorten(f"git_pull failed: {error}")

    @tool
    def git_push() -> str:
        """Push the current branch's commits to GitHub. It never force-pushes: if GitHub has commits
        that the branch does not include, it fails and says so."""
        try:
            if target.review_branches:
                pushed = target.review_branches.push(target.project_dir)
            else:
                pushed = push_to_github(target.project_dir, target.github_url, target.git_mirror)
            return shorten(pushed or "Pushed.")
        except GitMirrorError as error:
            return shorten(f"git_push failed: {error}")

    return [git_pull, git_push]
