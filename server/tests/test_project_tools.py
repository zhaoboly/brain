import asyncio
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agents.deployments.deployment_manager import DeploymentError
from agents.harness.tools.project_tools import ProjectTarget, project_tools


class FakeDeployments:
    """Stands in for DeploymentManager: records calls, and keeps one project's status."""

    def __init__(self):
        self.calls = []
        self.state = {"status": "stopped"}
        self.start_error = None

    def status(self, user_id, project_id):
        return self.state

    def compose_command(self, entry):
        return ["compose", "-p", entry["compose_project"], "-f", "deployment.compose.json"]

    async def start(self, user_id, project_id, *, rebuild=False):
        self.calls.append(("start", user_id, project_id, rebuild))
        if self.start_error:
            raise self.start_error
        self.state = {"status": "running", "compose_project": "brain-abc", "service": "web", "container_port": 8080}
        return self.state

    async def stop(self, user_id, project_id, *, reason="manual"):
        self.calls.append(("stop", reason))
        self.state = {**self.state, "status": "stopped"}
        return self.state

    async def docker(self, *arguments):
        self.calls.append(("docker", *arguments))
        return "output"


class ProjectToolsTests(unittest.TestCase):
    def setUp(self):
        # Like the server: the DeploymentManager's loop runs in one thread, the agent in another.
        self.loop = asyncio.new_event_loop()
        thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.loop.call_soon_threadsafe(self.loop.stop), thread.join(), self.loop.close()))
        self.deployments = FakeDeployments()
        self.sandbox = Mock()

    def tools(self, **overrides):
        target = ProjectTarget(user_id="alice", project_id="prj001", project_dir=Path("/work/alice/prj001"),
                               sandbox=self.sandbox, deployments=self.deployments, event_loop=self.loop,
                               **overrides)
        return {tool.name: tool for tool in project_tools(target)}

    def test_local_projects_get_compose_tools_and_no_git_tools(self):
        self.assertEqual(sorted(self.tools()),
                         ["compose_down", "compose_exec", "compose_logs", "compose_ps", "compose_up"])
        with_github = self.tools(github_url="https://github.com/org/repo.git", git_mirror=Path("/m.git"))
        self.assertIn("git_push", with_github)
        self.assertIn("git_pull", with_github)

    def test_without_the_server_there_are_no_compose_tools(self):
        target = ProjectTarget(user_id="alice", project_id="prj001", project_dir=Path("/p"), sandbox=self.sandbox)
        self.assertEqual(project_tools(target), [])

    def test_compose_up_starts_the_project_and_lets_the_shell_reach_it(self):
        result = self.tools()["compose_up"].invoke({})
        self.assertEqual(self.deployments.calls, [("start", "alice", "prj001", True)])
        self.sandbox.join_project_networks.assert_called_once_with("brain-abc")
        self.assertIn("curl http://web:8080/", result)

    def test_compose_up_rebuilds_a_running_project_without_stopping_it(self):
        self.deployments.state = {"status": "running", "compose_project": "brain-abc"}
        self.tools()["compose_up"].invoke({})
        self.assertEqual(self.deployments.calls, [("start", "alice", "prj001", True)])

    def test_a_failed_start_shows_the_error_and_the_container_logs(self):
        self.deployments.start_error = DeploymentError("did not become healthy", logs="web | boom")
        result = self.tools()["compose_up"].invoke({})
        self.assertIn("did not become healthy", result)
        self.assertIn("web | boom", result)
        self.sandbox.join_project_networks.assert_not_called()

    def test_logs_and_exec_work_only_on_this_project(self):
        tools = self.tools()
        self.assertIn("not running", tools["compose_logs"].invoke({}))
        self.deployments.state = {"status": "running", "compose_project": "brain-abc"}
        tools["compose_exec"].invoke({"service": "db", "command": "psql -c 'select 1'"})
        tools["compose_logs"].invoke({"service": "web", "tail": 50})
        compose = ("docker", "compose", "-p", "brain-abc", "-f", "deployment.compose.json")
        self.assertEqual(self.deployments.calls, [
            (*compose, "exec", "-T", "db", "sh", "-c", "psql -c 'select 1'"),
            (*compose, "logs", "--no-color", "--tail", "50", "web"),
        ])

    def test_git_push_of_a_project_with_review_branches_goes_through_them(self):
        review_branches = Mock()
        review_branches.push.return_value = "Pushed to agent-add-post."
        tools = self.tools(github_url="https://github.com/org/repo.git", git_mirror=Path("/m.git"),
                           review_branches=review_branches)
        with patch("agents.harness.tools.project_tools.push_to_github") as push:
            self.assertEqual(tools["git_push"].invoke({}), "Pushed to agent-add-post.")
        review_branches.push.assert_called_once_with(Path("/work/alice/prj001"))
        push.assert_not_called()

    def test_git_push_reports_a_refused_push(self):
        from agents.github.git_mirror import GitMirrorError
        tools = self.tools(github_url="https://github.com/org/repo.git", git_mirror=Path("/m.git"))
        with patch("agents.harness.tools.project_tools.push_to_github",
                   side_effect=GitMirrorError("does not build on GitHub's main")):
            self.assertIn("git_push failed: does not build", tools["git_push"].invoke({}))
