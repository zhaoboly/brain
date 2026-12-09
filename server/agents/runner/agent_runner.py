
from __future__ import annotations

import asyncio
import logging
import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend
from dotenv import load_dotenv
from langchain_core.callbacks import get_usage_metadata_callback
from agents.runner.models import agent_model_name, create_model
from agents.storage.cost_manager import CostManager
from agents.tasks.task_context import TaskContext
from agents.runner.handoff import AgentName, Decision, handoff_rules
from agents.github.git_mirror import GitMirrorError, mirror_path, pull_from_github
from agents.github.project_sync import sync_project
from agents.github.review_branches import ReviewBranches
from agents.storage.project_manager import ProjectManager
from agents.storage.project_paths import project_state_dir, project_working_dir
from agents.harness.tools.project_tools import ProjectTarget, project_tools
from agents.isolation.sandbox import Sandbox
from agents.runner.prompt_texts import ARTIFACT_PATH_INSTRUCTIONS, prompt_architect, prompt_developer, STEP_PROMPT, prompt_assistant, rules_coding

if TYPE_CHECKING:
    # Only for type hints: deployment_manager imports this module.
    from agents.deployments.deployment_manager import DeploymentManager

# .env lives in the project root. In Docker its values come from docker-compose's env_file
# instead (the root is outside the container), so this only matters when running outside Docker.
load_dotenv(Path(__file__).resolve().parents[3] / ".env")


# Every relative work_dir is inside WORK_ROOT, wherever the server is started.
# In Docker, WORK_ROOT is set to the same path as on the host (see docker-compose.dev.yml).
WORK_ROOT = Path(os.getenv("WORK_ROOT", Path(__file__).resolve().parents[3] / "workspace"))


logger = logging.getLogger(__name__)

# The longest part of an agent's last message that the log shows.
LOGGED_MESSAGE_LENGTH = 2000


def mark_requirement(prompt: str, requirement: str) -> str:
    """The assistant's prompt with the user's requirement between <requirement> markers. The assistant's
    task is always the requirement (no agent hands off to it), but Brain adds notes around it: a retry's
    note before it here, then the sync line and the handoff rules in run() and invoke(). The markers let
    the assistant record only the user's words."""
    return prompt.replace(requirement, f"<requirement>\n{requirement}\n</requirement>", 1)


class AgentRunner:
    """Runs one agent step: the agent's prompt, its sandbox and tools, one model run, its cost,
    and the handoff it returns. TaskManager calls it once for each task."""

    # Set by connect_deployments when the server starts; without them agents get no compose_* tools.
    deployments: DeploymentManager | None = None
    event_loop: asyncio.AbstractEventLoop | None = None

    def __init__(self) -> None:
        # agents/: the harness folder is next to runner/.
        self.script_dir = Path(__file__).resolve().parents[1]
        self.configure_github_credentials()

    def connect_deployments(self, deployments: DeploymentManager, event_loop: asyncio.AbstractEventLoop) -> None:
        """Let agents run their projects through the server's DeploymentManager (the compose_* tools)."""
        self.deployments = deployments
        self.event_loop = event_loop

    def configure_github_credentials(self) -> None:
        """Let the server's git commands to github.com authenticate (agents/github/git_mirror.py).

        This is the server's own git config: agents' commands run in the sandbox, which has
        neither this config nor the token. The settings page calls this again after a change."""
        username = os.getenv("GITHUB_USERNAME")
        token = os.getenv("GITHUB_TOKEN")
        if not username or not token:
            # Exit code 5: there was no helper to remove.
            subprocess.run(
                ["git", "config", "--global", "--unset-all", "credential.https://github.com.helper"],
                check=False,
            )
            return
        helper = f"!f() {{ printf 'username=%s\\npassword=%s\\n' {shlex.quote(username)} {shlex.quote(token)}; }}; f"
        subprocess.run(
            ["git", "config", "--global", "credential.https://github.com.helper", helper],
            check=True,
        )

    def run(
        self,
        agentName: AgentName,
        work_dir: str,
        model_name: str,
        system_prompt,
        user_prompt,
        *,
        user_id: str,
        github_url: str | None = None,
        review_branches: ReviewBranches | None = None,
        git_tools: bool = False,
    ) -> Decision:
        """Run the agent in work_dir. Returns its handoff decision.
        For a GitHub project (github_url), the folder is first brought up to date with GitHub, for every
        agent; only with git_tools (the developer) can the agent pull and push itself."""
        # Each invocation has its own user; AgentRunner is shared by worker threads.
        cost_manager = CostManager(user_id, work_root=WORK_ROOT)
        # A local variable, not self.work_path: several threads may share this object.
        work_path = (WORK_ROOT / work_dir).resolve()
        work_path.mkdir(parents=True, exist_ok=True)
        state_path = project_state_dir(WORK_ROOT, user_id, work_path.name)
        state_path.mkdir(parents=True, exist_ok=True)
        system_prompt = (
            (ARTIFACT_PATH_INSTRUCTIONS + system_prompt)
            .replace("{work_path}", str(work_path))
            .replace("{artifact_path}", str(state_path))
            .replace("{artifact_shell_dir}", shlex.quote(str(state_path)))
        )

        # The GitHub mirror is the only way the sandbox reaches GitHub (agents/github/git_mirror.py).
        git_mirror = mirror_path(WORK_ROOT, user_id, work_path.name) if github_url else None
        pull_problem = self.pull_mirror(github_url, git_mirror) if github_url else None
        # Chosen after the pull, which shows whether the last review branch was merged.
        branch = review_branches.current() if review_branches else ""
        system_prompt = (
            system_prompt
            .replace("{git_mirror}", str(git_mirror or ""))
            .replace("{project_branch}", branch)
        )

        # The agent's shell commands run in a sandbox container (agents/isolation/sandbox.py).
        with Sandbox(user_id, work_path, state_path, git_mirror) as sandbox:
            if github_url:
                # The agent's prompt starts with the result, such as the branch and commit it sees.
                user_prompt = sync_project(sandbox, git_mirror, branch, pull_problem) + "\n\n" + user_prompt
            target = ProjectTarget(
                user_id=user_id, project_id=work_path.name, project_dir=work_path, sandbox=sandbox,
                deployments=self.deployments, event_loop=self.event_loop,
                github_url=github_url if git_tools else None, git_mirror=git_mirror if git_tools else None,
                review_branches=review_branches if git_tools else None,
            )
            deep_agent = create_deep_agent(
                model=create_model(model_name),
                backend=CompositeBackend(
                    default=sandbox.shell(),
                    routes={"/artifacts/": FilesystemBackend(root_dir=state_path, virtual_mode=True)},
                ),
                tools=project_tools(target),
                system_prompt=system_prompt,
                response_format=Decision,
            )
            return self.invoke(deep_agent, agentName, cost_manager, user_prompt, work_path)

    @staticmethod
    def pull_mirror(github_url: str, git_mirror: Path) -> str | None:
        """Update the project's mirror from GitHub. Returns the problem if GitHub can't be reached."""
        try:
            pull_from_github(github_url, git_mirror)
            return None
        except GitMirrorError as error:
            logger.warning("Could not update the mirror of %s from GitHub: %s", git_mirror.name, error)
            return str(error).splitlines()[-1] if str(error) else "git failed"

    def invoke(self, deep_agent, agentName: AgentName, cost_manager: CostManager,
               user_prompt: str, work_path: Path) -> Decision:
        """Run the agent once on its task and record the cost. Returns its handoff decision."""
        user_prompt = user_prompt + "\n" + handoff_rules(agentName)
        logger.info("The %s agent starts in %s", agentName, work_path)

        started = time.monotonic()
        status = "failed"
        # The callback counts the tokens of every model call in this invoke, subagents included.
        with get_usage_metadata_callback() as usage:
            try:
                response = deep_agent.invoke({"messages": [{"role": "user", "content": user_prompt}]})
                status = "completed"
            finally:
                cost_manager.record_cost(agentName, status, time.monotonic() - started, usage.usage_metadata)

        logger.info("The %s agent finished: %s", agentName,
                    response["messages"][-1].text[:LOGGED_MESSAGE_LENGTH])
        return response["structured_response"]

    def load_skill(self, name: str) -> str:
        """The instructions of agents/harness/skills/<name>/SKILL.md, without its front matter."""
        skill = (self.script_dir / "harness" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        return skill.split("---", 2)[2].strip()

    def run_architect(self, context: TaskContext, prompt: str) -> Decision:
        return self.run(
            "architect", self.work_dir(context), agent_model_name(), prompt_architect, prompt, user_id=context.user_id,
            **self.github_project(context),
        )

    def run_developer(self, context: TaskContext, prompt: str | None = None) -> Decision:
        system_prompt = (
            prompt_developer
            .replace("{commit_project_skill}", self.load_skill("commit-project"))
            .replace("{project_url}", context.url or "")
            .replace("{rules_coding}", rules_coding)
        )
        return self.run(
            "developer",
            self.work_dir(context),
            agent_model_name(),
            system_prompt,
            STEP_PROMPT.format(
                task=prompt or "Select and complete the single most important eligible task from the architect artifact at the path supplied in the system prompt, following prompt_developer's rules.",
            ),
            user_id=context.user_id,
            git_tools=True,
            **self.github_project(context),
        )

    @staticmethod
    def work_dir(context: TaskContext) -> str:
        """The project's folder, relative to WORK_ROOT. Not context.working_dir: tasks and schedules
        saved before project folders moved to workspace/<user>/projects/ still name the old place."""
        return project_working_dir(context.user_id, context.project_id)

    def github_project(self, context: TaskContext) -> dict:
        """run()'s arguments for a GitHub project: its URL and its review branches, if any."""
        if context.type != "github" or not context.url:
            return {}
        return {"github_url": context.url, "review_branches": self.review_branches(context)}

    def review_branches(self, context: TaskContext) -> ReviewBranches | None:
        """The project's review branches, if it was created with them (agents/github/review_branches.py)."""
        if context.type != "github" or not context.url:
            return None
        projects = ProjectManager(context.user_id, work_root=WORK_ROOT)
        project = projects.find_project(context.project_id)
        if not project or not project.get("review_branches"):
            return None
        mirror = mirror_path(WORK_ROOT, context.user_id, context.project_id)
        return ReviewBranches(projects, context.project_id, context.url, mirror, context.requirement)

    def run_assistant(self, context: TaskContext, prompt: str) -> Decision:
        return self.run(
            "assistant",
            self.work_dir(context),
            agent_model_name(),
            prompt_assistant,
            mark_requirement(prompt, context.requirement),
            user_id=context.user_id,
            **self.github_project(context),
        )
