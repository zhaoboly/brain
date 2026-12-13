import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
import shlex
from unittest.mock import AsyncMock, Mock, patch
from deepagents.backends import CompositeBackend

from agents.storage.artifact_paths import user_artifacts_dir
from agents.runner.handoff import Decision
from agents.runner.agent_runner import AgentRunner
from agents.runner.prompt_texts import prompt_assistant, prompt_architect, prompt_developer
from agents.deployments.deployment_manager import DeploymentManager
from agents.storage.project_manager import ProjectManager
from agents.tasks.schedule_manager import ScheduleManager
from agents.tasks.task_manager import TaskManager
from agents.tasks.task_context import TaskContext


class ArtifactPathTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_legacy_user_files_are_not_moved_or_overwritten(self):
        user = self.root / "alice"
        user.mkdir()
        legacy = user / "cost_artifact.json"
        legacy.write_text('{"current_balance": 100}')
        lock = user / "deployment_artifact.lock"
        lock.touch()
        target = user_artifacts_dir(self.root, "alice")
        (target / "cost_artifact.json").write_text('{"current_balance": 200}')
        self.assertEqual(user_artifacts_dir(self.root, "alice"), target)
        self.assertEqual(json.loads(legacy.read_text())["current_balance"], 100)
        self.assertEqual(json.loads((target / "cost_artifact.json").read_text())["current_balance"], 200)
        self.assertTrue(lock.exists())
        self.assertFalse((target / "deployment_artifact.lock").exists())
        self.assertFalse((target / ".migration.lock").exists())

    def test_shared_legacy_schedules_are_ignored(self):
        legacy = self.root / "schedule_artifact.json"
        original = '{"schedules": [{"id": "old", "context": {"user_id": "alice"}}]}'
        legacy.write_text(original)
        manager = ScheduleManager(Mock(), self.root)
        self.addCleanup(manager.log_handler.close)
        manager.check_due_schedules()
        manager.task_manager.submit.assert_not_called()
        self.assertEqual(legacy.read_text(), original)
        self.assertFalse((self.root / "artifacts" / "legacy").exists())

    async def test_stop_uses_the_recorded_compose_configuration(self):
        generated = self.root / "alice" / "cache" / "prj003.compose.json"
        generated.parent.mkdir(parents=True)
        generated.write_text('{"services": {}}')
        manager = DeploymentManager(self.root)
        manager.record("alice", {
            "project_id": "prj003", "status": "running", "compose_project": "test-project",
            "compose_file": str(generated),
        })
        with patch.object(manager, "docker", new_callable=AsyncMock) as docker:
            result = await manager.stop("alice", "prj003")
        self.assertEqual(docker.await_args.args, ("compose", "-p", "test-project", "-f", str(generated), "stop"))
        self.assertEqual(result["status"], "stopped")

    async def test_tasks_are_loaded_only_from_artifacts(self):
        with patch("agents.tasks.task_manager.AgentRunner"):
            manager = TaskManager(self.root)
            task = manager.submit(TaskContext(user_id="alice", project_id="prj003",
                                               requirement="Test", working_dir="alice/prj003", type="github"))
            target = manager.tasks_file("alice")
            legacy = self.root / "alice" / "tasks_artifact.json"
            target.rename(legacy)
            restored = TaskManager(self.root)
        self.assertNotIn(task["id"], restored.tasks)
        self.assertTrue(legacy.exists())
        self.assertFalse(target.exists())

    def test_a_project_folder_alone_is_not_listed_as_a_project(self):
        # Only add_project (explicit creation) records a project; a folder on disk is not enough.
        user = self.root / "alice"
        (user / "prj003").mkdir(parents=True)
        manager = ProjectManager("alice", self.root)
        self.assertEqual(manager.list_projects(), [])
        self.assertEqual(manager.projects_file, user / "artifacts" / "projects_artifact.json")

    def test_schedule_lock_and_file_are_created_in_user_artifacts(self):
        manager = ScheduleManager(Mock(), self.root)
        self.addCleanup(manager.log_handler.close)
        manager.create_schedule(TaskContext(user_id="alice", project_id="prj003",
                                            requirement="Test", working_dir="alice/prj003", type="github"))
        directory = self.root / "alice" / "artifacts"
        self.assertTrue((directory / "schedule_artifact.json").is_file())
        self.assertTrue((directory / "schedule_artifact.lock").is_file())
        self.assertFalse((self.root / "schedule_artifact.json").exists())

    def run_agent(self, system_prompt="Test"):
        agent = Mock()
        agent.invoke.return_value = {
            "messages": [SimpleNamespace(text="Done")],
            "structured_response": Decision(task_status="completed", next_agent=None, handoff=""),
        }
        runner = AgentRunner.__new__(AgentRunner)
        with patch("agents.runner.agent_runner.WORK_ROOT", self.root), \
                patch("agents.runner.agent_runner.create_model"), \
                patch("agents.runner.agent_runner.create_deep_agent", return_value=agent) as create, \
                patch("agents.isolation.sandbox.Sandbox.start"), patch("agents.isolation.sandbox.Sandbox.stop"), \
                patch("agents.runner.agent_runner.get_usage_metadata_callback") as callback:
            callback.return_value.__enter__.return_value.usage_metadata = {}
            runner.run("assistant", "alice/prj003", "test", system_prompt, "Task", user_id="alice")
        return create.call_args.kwargs

    def test_composite_backend_routes_artifacts_without_a_symlink(self):
        configuration = self.run_agent()
        project = self.root / "alice" / "prj003"
        state = self.root / "alice" / "artifacts" / "prj003"
        self.assertFalse((project / ".brain").exists())
        self.assertTrue(state.is_dir())
        backend = configuration["backend"]
        self.assertIsInstance(backend, CompositeBackend)
        path = state / "architect_artifact.json"
        result = backend.write("/artifacts/architect_artifact.json", '{"tasks": []}')
        self.assertIsNone(result.error)
        self.assertEqual(json.loads(path.read_text()), {"tasks": []})
        self.assertIsNone(backend.read("/artifacts/architect_artifact.json").error)
        self.assertIsNone(backend.write("/main.py", "print('Hello')").error)
        self.assertTrue((project / "main.py").is_file())
        self.assertFalse((project / "artifacts").exists())
        self.assertIn(str(state), configuration["system_prompt"])

    def test_existing_project_state_is_ignored_without_blocking_an_agent(self):
        project = self.root / "alice" / "prj003"
        brain = project / ".brain"
        brain.mkdir(parents=True)
        original = brain / "assistant_artifact.json"
        original.write_text('{"keep": true}')
        self.run_agent()
        self.assertFalse(brain.is_symlink())
        self.assertEqual(original.read_text(), '{"keep": true}')

    def run_github_agents(self, project_id, review_branches):
        """Run the assistant, the architect and the developer of a GitHub project, with GitHub and the
        sandbox replaced. Returns each agent's create_deep_agent arguments and first message."""
        url = "https://github.com/org/blog.git"
        ProjectManager("alice", work_root=self.root).add_project(project_id, "", "github", url,
                                                                 review_branches=review_branches)
        context = TaskContext(user_id="alice", project_id=project_id, requirement="Add a post",
                              working_dir=f"alice/{project_id}", type="github", url=url)
        runner = AgentRunner.__new__(AgentRunner)
        runner.script_dir = Path(__file__).resolve().parents[1] / "agents"
        runner.deployments = runner.event_loop = None
        agent = Mock()
        agent.invoke.return_value = {
            "messages": [SimpleNamespace(text="Done")],
            "structured_response": Decision(task_status="completed", next_agent=None, handoff=""),
        }
        runs = {}
        note = "The project folder is up to date with GitHub: branch main, commit abc1234 first."
        # No API key needed: the model name is fixed here, as CI has no key.
        with patch("agents.runner.agent_runner.WORK_ROOT", self.root), \
                patch("agents.runner.agent_runner.agent_model_name", return_value="openai:test"), \
                patch("agents.runner.agent_runner.create_model"), \
                patch("agents.runner.agent_runner.create_deep_agent", return_value=agent) as create, \
                patch("agents.isolation.sandbox.Sandbox.start"), patch("agents.isolation.sandbox.Sandbox.stop"), \
                patch("agents.runner.agent_runner.get_usage_metadata_callback") as callback, \
                patch("agents.runner.agent_runner.pull_from_github") as pull, \
                patch("agents.runner.agent_runner.sync_project", return_value=note) as sync:
            callback.return_value.__enter__.return_value.usage_metadata = {}
            for name, step in [("assistant", lambda: runner.run_assistant(context, "Record it")),
                               ("architect", lambda: runner.run_architect(context, "Plan it")),
                               ("developer", lambda: runner.run_developer(context))]:
                step()
                runs[name] = {
                    "configuration": create.call_args.kwargs,
                    "message": agent.invoke.call_args.args[0]["messages"][0]["content"],
                    "branch": sync.call_args.args[2],
                }
        self.assertEqual(pull.call_count, 3)
        return runs, note

    def test_every_agent_of_a_github_project_starts_from_githubs_latest_code(self):
        runs, note = self.run_github_agents("prj003", review_branches=False)
        for name, run in runs.items():
            with self.subTest(agent=name):
                self.assertTrue(run["message"].startswith(note + "\n\n"))
                self.assertEqual(run["branch"], "")
                tools = {tool.name for tool in run["configuration"]["tools"]}
                # Only the developer pulls and pushes itself.
                self.assertEqual("git_push" in tools, name == "developer")
        self.assertIn("This project's review branch is ``.", runs["developer"]["configuration"]["system_prompt"])

    def test_every_agent_of_a_review_branch_project_sees_the_review_branch(self):
        runs, _ = self.run_github_agents("prj004", review_branches=True)
        branch = ProjectManager("alice", work_root=self.root).find_project("prj004")["branch"]
        self.assertEqual(branch, "agent-add-post")
        self.assertEqual({run["branch"] for run in runs.values()}, {branch})
        system_prompt = runs["developer"]["configuration"]["system_prompt"]
        self.assertIn(f"This project's review branch is `{branch}`.", system_prompt)
        self.assertNotIn("{project_branch}", system_prompt)

    def test_role_prompts_render_explicit_artifact_paths(self):
        for prompt in [prompt_assistant, prompt_architect, prompt_developer]:
            with self.subTest(prompt=prompt[:30]):
                configuration = self.run_agent(prompt)
                rendered = configuration["system_prompt"]
                state = self.root / "alice" / "artifacts" / "prj003"
                self.assertIn("/artifacts/architect_artifact.json", rendered)
                self.assertIn(str(state), rendered)
                self.assertNotIn("{artifact_path}", rendered)
                self.assertNotIn("{artifact_shell_dir}", rendered)
                self.assertNotIn(".brain/", rendered)
                self.assertNotIn("{rules_architecture}", rendered)
                if prompt == prompt_developer:
                    self.assertIn("python3 -m json.tool " + shlex.quote(str(state)) + "/architect_artifact.json", rendered)
        # The architect plans with the principles, and the developer codes with them.
        for prompt in [prompt_architect, prompt_developer]:
            self.assertIn("### Architectural principles", prompt)
            self.assertIn("What counts as an architecture change", prompt)
