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

    async def test_stop_uses_compose_configuration_in_artifacts(self):
        directory = user_artifacts_dir(self.root, "alice")
        generated = directory / "deployments" / "prj003" / "deployment.compose.json"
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
        state = self.root / "alice" / "artifacts" / "projects" / "prj003"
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

    def test_role_prompts_render_explicit_artifact_paths(self):
        for prompt in [prompt_assistant, prompt_architect, prompt_developer]:
            with self.subTest(prompt=prompt[:30]):
                configuration = self.run_agent(prompt)
                rendered = configuration["system_prompt"]
                state = self.root / "alice" / "artifacts" / "projects" / "prj003"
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
