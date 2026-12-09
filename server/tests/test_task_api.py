import unittest
import asyncio
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from controller.dashboard_controller import router as dashboard_router
from controller.task_controller import router as task_router
from agents.tasks.task_manager import TaskManager
from agents.tasks.task_context import TaskContext
from agents.runner.handoff import Decision
from agents.tasks.schedule_manager import ScheduleManager
from agents.storage.cost_manager import INITIAL_BALANCE, TOP_UP_AMOUNT, CostManager
from agents.storage.project_manager import ProjectManager
from agents.runner.agent_runner import AgentRunner
from time_settings import TIMEZONE
from version import VERSION


class TaskApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(dashboard_router)
        app.include_router(task_router)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        # Files that the routes write (projects, cost) must go to the temporary folder, not to workspace.
        work_root = patch.dict(os.environ, {"WORK_ROOT": self.directory.name})
        work_root.start()
        self.addCleanup(work_root.stop)
        with patch("agents.tasks.task_manager.AgentRunner"):
            app.state.taskManager = TaskManager(Path(self.directory.name))
        self.manager = app.state.taskManager
        app.state.scheduleManager = ScheduleManager(self.manager, Path(self.directory.name))
        self.addCleanup(app.state.scheduleManager.log_handler.close)
        self.app = app
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
        self.addAsyncCleanup(self.client.aclose)


    async def test_the_dashboard_and_api_need_no_login(self):
        with patch("controller.dashboard_controller.needs_setup", return_value=False):
            response = await self.client.get("/dashboard", follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("{{", response.text)
        self.assertIn("Brain v" + VERSION, response.text)
        # The old address is free for a separate task form page.
        self.assertEqual((await self.client.get("/tasks/form")).status_code, 404)
        self.assertEqual((await self.client.get("/tasks")).status_code, 200)

    def context(self, **overrides):
        return {"project_id": "p1", "requirement": "Review project",
                "working_dir": "admin/p1", "type": "github", **overrides}

    def record_projects(self, *project_ids):
        """Record the projects as the New Project dialog does: tasks run only for recorded projects."""
        for project_id in project_ids:
            ProjectManager("admin").add_project(project_id, "", "github", f"https://github.com/org/{project_id}.git")





    async def test_an_empty_requirement_is_not_submitted(self):
        for requirement in ["", "   \n\t "]:
            for path, extra in [("/tasks", {}), ("/tasks/schedules", {"cron": "0 7 * * *"})]:
                with self.subTest(path=path, requirement=requirement):
                    response = await self.client.post(path, json={
                        "project_id": "p1", "requirement": requirement, **extra})
                    self.assertEqual(response.status_code, 422)
        self.assertEqual(self.manager.tasks, {})

    async def test_user_id_is_authoritative_and_tasks_are_scoped(self):
        self.record_projects("p1")
        response = await self.client.post("/tasks", json=self.context(user_id="other"))
        self.assertEqual(response.status_code, 202)
        task = response.json()
        created = datetime.fromisoformat(task["created_at"])
        self.assertIsNotNone(created.utcoffset())
        self.assertEqual(created.utcoffset(), created.astimezone(TIMEZONE).utcoffset())
        self.assertEqual(task["context"]["user_id"], "admin")
        self.assertEqual(task["user_id"], "admin")
        other = self.manager.submit(TaskContext(**self.context(user_id="other")))
        self.assertEqual([t["id"] for t in (await self.client.get("/tasks")).json()], [task["id"]])
        self.assertEqual((await self.client.get("/tasks/" + other["id"])).status_code, 404)
        self.assertEqual((await self.client.get("/tasks/" + task["id"])).status_code, 200)

    async def test_handoff_keeps_user_context(self):
        context = TaskContext(**self.context(user_id="admin"))
        first = self.manager.submit(context)
        handoff = self.manager.add_task("Implement plan", "developer", first["context"], is_handoff=True)
        self.assertEqual(handoff["context"].user_id, "admin")





    async def test_schedule_button_endpoint_saves_and_dispatches_assistant(self):
        self.record_projects("p1")
        first = await self.client.post("/tasks/schedules", json=self.context(user_id="other"))
        self.assertEqual(first.status_code, 201)
        schedule = first.json()
        self.assertEqual(schedule["cron"], "*/10 * * * *")
        self.assertEqual(schedule["agent"], "assistant")
        self.assertEqual(schedule["context"]["user_id"], "admin")
        self.assertFalse(self.manager.tasks)
        second = await self.client.post("/tasks/schedules", json=self.context())
        self.assertEqual(second.status_code, 201)
        path = Path(self.directory.name) / "admin" / "artifacts" / "schedule_artifact.json"
        entries = json.loads(path.read_text())["schedules"]
        self.assertEqual(len(entries), 2)
        self.assertNotEqual(entries[0]["id"], entries[1]["id"])
        self.assertFalse((Path(self.directory.name) / "other").exists())
        due = max(datetime.fromisoformat(entry["next_run_at"]) for entry in entries)
        self.app.state.scheduleManager.check_due_schedules(due)
        self.assertEqual(len(self.manager.tasks), 2)
        for task in self.manager.tasks.values():
            self.assertEqual(task["agent"], "assistant")
            self.assertEqual(task["prompt"], self.context()["requirement"])
            self.assertEqual(task["context"].user_id, "admin")

    async def test_list_and_delete_schedules_are_scoped_and_preserve_existing_runs(self):
        self.record_projects("p1")
        endpoint = "/tasks/schedules"
        self.assertEqual((await self.client.get(endpoint)).json(), [])
        response = await self.client.post(endpoint, json=self.context())
        self.assertEqual(response.status_code, 201)
        schedule = response.json()
        manager = self.app.state.scheduleManager
        other = manager.create_schedule(TaskContext(**self.context(user_id="other")))
        self.assertEqual((await self.client.get(endpoint)).json(), [schedule])
        self.assertEqual((await self.client.delete(f"{endpoint}/{other.id}")).status_code, 404)

        due = datetime.fromisoformat(schedule["next_run_at"])
        artifact = manager.artifact_path("admin")
        manager.check_schedules(artifact, due)
        task_ids = list(self.manager.tasks)
        self.assertEqual(len(task_ids), 1)
        next_due = manager.list_schedules("admin")[0].next_run_at

        url = endpoint + "/" + schedule["id"]
        self.assertEqual((await self.client.delete(url)).status_code, 204)
        self.assertEqual((await self.client.delete(url)).status_code, 404)
        self.assertEqual((await self.client.get(endpoint)).json(), [])
        self.assertEqual([item.id for item in manager.list_schedules("other")], [other.id])
        manager.check_schedules(artifact, next_due)
        self.assertEqual(list(self.manager.tasks), task_ids)

    async def test_schedule_creation_preserves_broken_artifact(self):
        self.record_projects("p1")
        artifact = Path(self.directory.name) / "admin" / "artifacts" / "schedule_artifact.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("invalid json")
        response = await self.client.post("/tasks/schedules", json=self.context())
        self.assertEqual(response.status_code, 409)
        self.assertEqual(artifact.read_text(), "invalid json")

    async def test_submission_calculates_working_directory(self):
        self.record_projects("prj007")
        for endpoint in ["/tasks", "/tasks/schedules"]:
            for extra in [{}, {"working_dir": "/tmp/other", "user_id": "other"}]:
                with self.subTest(endpoint=endpoint, extra=extra):
                    response = await self.client.post(endpoint, json={
                        "project_id": "prj007", "requirement": "Review project", **extra,
                    })
                    self.assertIn(response.status_code, [201, 202])
                    context = response.json()["context"]
                    self.assertEqual(context["working_dir"], "admin/projects/prj007")
                    self.assertEqual(context["user_id"], "admin")

    async def test_project_id_cannot_escape_user_directory(self):
        for endpoint in ["/tasks", "/tasks/schedules"]:
            for project in ["", " ", ".", "..", "../other", "/tmp/project", "a\\b",
                            "project-name", "project_name", "prj 003", " prj003 ",
                            "schedule_artifact.json", "cost_artifact.json", "artifacts", "ARTIFACTS", "cache", "Cache", "projects", "项目1", "é123"]:
                with self.subTest(endpoint=endpoint, project=project):
                    response = await self.client.post(endpoint, json={
                        "project_id": project, "requirement": "Review project",
                    })
                    self.assertEqual(response.status_code, 422)

    async def test_project_id_accepts_ascii_letters_and_numbers(self):
        self.record_projects("prj003", "ABC123", "123", "abc", "A")
        for endpoint in ["/tasks", "/tasks/schedules"]:
            for project in ["prj003", "ABC123", "123", "abc", "A"]:
                with self.subTest(endpoint=endpoint, project=project):
                    response = await self.client.post(endpoint, json={
                        "project_id": project, "requirement": "Review project",
                    })
                    self.assertIn(response.status_code, [201, 202])





    async def test_projects_are_github_repositories(self):
        url = "https://github.com/org/repo.git"
        with patch("controller.task_controller.check_push_access", new_callable=AsyncMock) as check:
            response = await self.client.post("/tasks/projects", json={"project_id": "repo", "type": "github", "url": url})
        self.assertEqual(response.status_code, 201)
        check.assert_awaited_once_with(url)
        self.assertEqual((await self.client.get("/tasks/projects")).json(),
                         [{"project_id": "repo", "description": "", "type": "github", "url": url}])
        with patch.object(self.manager, "submit", return_value={"id": "t1"}) as submit:
            await self.client.post("/tasks", json={"project_id": "repo", "requirement": "Add a README"})
        self.assertEqual(submit.call_args.args[0].url, url)
        # Static and local projects were removed.
        for project_type in ["static", "local"]:
            response = await self.client.post("/tasks/projects", json={
                "project_id": "todo", "type": project_type, "url": "https://github.com/org/todo.git"})
            self.assertEqual(response.status_code, 422)

    async def test_a_project_can_use_review_branches(self):
        url = "https://github.com/org/brain.git"
        with patch("controller.task_controller.check_push_access", new_callable=AsyncMock):
            response = await self.client.post("/tasks/projects", json={
                "project_id": "brain", "type": "github", "url": url, "review_branches": True})
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json(), {"project_id": "brain", "description": "", "type": "github",
                                               "url": url, "review_branches": True})
            # Without the option, the agents push the default branch, as before.
            other = await self.client.post("/tasks/projects", json={
                "project_id": "blog", "type": "github", "url": "https://github.com/org/blog.git"})
            self.assertNotIn("review_branches", other.json())
        # A description edit keeps the branch state.
        ProjectManager("admin").update_project("brain", branch="agent-add-test", branch_pushed=True)
        await self.client.patch("/tasks/projects/brain", json={"description": "Brain"})
        project = (await self.client.get("/tasks/projects")).json()[1]
        self.assertEqual((project["branch"], project["branch_pushed"], project["description"]),
                         ("agent-add-test", True, "Brain"))

    async def test_a_project_needs_a_repository_url(self):
        with patch("controller.task_controller.check_push_access", new_callable=AsyncMock) as check:
            response = await self.client.post("/tasks/projects", json={"project_id": "repo", "type": "github"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["body", "url"])
        check.assert_not_awaited()
        self.assertEqual((await self.client.get("/tasks/projects")).json(), [])

    async def test_a_task_for_a_project_that_was_never_created_is_rejected(self):
        for endpoint in ["/tasks", "/tasks/schedules"]:
            with self.subTest(endpoint=endpoint):
                response = await self.client.post(endpoint, json=self.context())
                self.assertEqual(response.status_code, 404)
                self.assertIn("create it with New Project", response.json()["detail"])
        self.assertEqual(self.manager.tasks, {})
        self.assertEqual(self.app.state.scheduleManager.list_schedules("admin"), [])
        self.assertEqual((await self.client.get("/tasks/projects")).json(), [])

    async def test_a_projects_description_can_be_changed(self):
        url = "https://github.com/org/repo.git"
        with patch("controller.task_controller.check_push_access", new_callable=AsyncMock):
            await self.client.post("/tasks/projects", json={"project_id": "repo", "type": "github", "url": url})
        response = await self.client.patch("/tasks/projects/repo", json={"description": "  A blog\n"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["description"], "A blog")
        self.assertEqual((await self.client.get("/tasks/projects")).json()[0]["description"], "A blog")
        # A task does not replace a description that is set.
        with patch.object(self.manager, "submit", return_value={"id": "t1"}):
            await self.client.post("/tasks", json={"project_id": "repo", "requirement": "Add a README"})
        self.assertEqual((await self.client.get("/tasks/projects")).json()[0]["description"], "A blog")
        self.assertEqual((await self.client.patch("/tasks/projects/other", json={"description": "x"})).status_code, 404)
        too_long = await self.client.patch("/tasks/projects/repo", json={"description": "x" * 161})
        self.assertEqual(too_long.status_code, 422)

    async def test_github_project_without_write_permission_is_not_created(self):
        from agents.github.github_access import GitHubAccessError
        denied = GitHubAccessError("octocat has no write permission to org/repo", 403)
        with patch("controller.task_controller.check_push_access", new_callable=AsyncMock, side_effect=denied):
            response = await self.client.post("/tasks/projects", json={
                "project_id": "repo", "type": "github", "url": "https://github.com/org/repo.git"})
        self.assertEqual(response.status_code, 403)
        self.assertIn("no write permission", response.json()["detail"])
        self.assertEqual((await self.client.get("/tasks/projects")).json(), [])

    async def test_schedule_endpoint_saves_selected_frequency(self):
        self.record_projects("p1")
        for cron in ["*/5 * * * *", "0 * * * *", "30 9 * * *", "15 14 * * 1"]:
            with self.subTest(cron=cron):
                response = await self.client.post("/tasks/schedules", json={**self.context(), "cron": cron})
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()["cron"], cron)
                self.assertEqual(response.json()["agent"], "assistant")
                next_run = datetime.fromisoformat(response.json()["next_run_at"])
                self.assertIsNotNone(next_run.utcoffset())
                self.assertGreater(next_run.timestamp(), datetime.now(TIMEZONE).timestamp())
        path = Path(self.directory.name) / "admin" / "artifacts" / "schedule_artifact.json"
        entries = json.loads(path.read_text())["schedules"]
        self.assertEqual([entry["cron"] for entry in entries],
                         ["*/5 * * * *", "0 * * * *", "30 9 * * *", "15 14 * * 1"])

    async def test_invalid_schedule_cron_is_rejected_without_writing(self):
        for cron in ["", "bad cron", "* * * * * *", "61 * * * *", "*/0 * * * *"]:
            with self.subTest(cron=cron):
                response = await self.client.post("/tasks/schedules", json={**self.context(), "cron": cron})
                self.assertEqual(response.status_code, 422)
        path = Path(self.directory.name) / "admin" / "artifacts" / "schedule_artifact.json"
        self.assertFalse(path.exists())

    async def test_scheduled_task_status_is_visible_in_task_list(self):
        self.record_projects("p1")
        response = await self.client.post("/tasks/schedules", json=self.context())
        due = datetime.fromisoformat(response.json()["next_run_at"])
        self.app.state.scheduleManager.check_due_schedules(due)
        tasks = (await self.client.get("/tasks")).json()
        self.assertEqual(len(tasks), 1)
        task_id = tasks[0]["id"]
        self.assertEqual(tasks[0]["agent"], "assistant")
        self.assertEqual(tasks[0]["status"], "queued")

        # Exercise the real worker; the assistant finishes without calling a model.
        self.manager.agent_runner = AgentRunner.__new__(AgentRunner)
        finished = Decision(task_status="completed", next_agent=None, handoff="")

        async def inline_thread(function, *args, **kwargs):
            return function(*args, **kwargs)

        with patch("agents.tasks.task_manager.asyncio.to_thread", new=AsyncMock(side_effect=inline_thread)), \
                patch.object(self.manager.agent_runner, "run_assistant", return_value=finished) as assistant, \
                self.assertLogs("taskmanager", level="INFO") as logs:
            worker = asyncio.create_task(self.manager.worker())
            try:
                for _ in range(10):
                    await asyncio.sleep(0)
                    if self.manager.get(task_id)["status"] == "completed":
                        break
                self.assertEqual(self.manager.get(task_id)["status"], "completed")
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            assistant.assert_called_once()

        completed = (await self.client.get("/tasks")).json()
        self.assertEqual(completed[0]["status"], "completed")
        self.assertEqual(completed[0]["context"]["user_id"], "admin")
        records = [json.loads(record.getMessage()) for record in logs.records]
        self.assertTrue(any(record.get("task_id") == task_id
                            and record["status"] == "completed" for record in records))
        self.assertEqual(len(self.manager.tasks), 1)

    async def test_balance_and_topups_use_the_current_user(self):
        with patch.dict(os.environ, {"WORK_ROOT": self.directory.name}):
            CostManager("other").add_to_balance(123)
            self.assertEqual((await self.client.get("/tasks/balance")).json(),
                             {"current_balance": INITIAL_BALANCE})
            response = await self.client.post("/tasks/balance/top-up")
            self.assertEqual(response.json(), {"current_balance": INITIAL_BALANCE + TOP_UP_AMOUNT})
            path = Path(self.directory.name) / "admin" / "artifacts" / "cost_artifact.json"
            self.assertEqual(json.loads(path.read_text())["current_balance"], INITIAL_BALANCE + TOP_UP_AMOUNT)
            self.assertEqual(CostManager("other").get_current_balance(), INITIAL_BALANCE + 123)
            self.assertFalse((Path(self.directory.name) / "cost_artifact.json").exists())
