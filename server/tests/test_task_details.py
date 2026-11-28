import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import openai

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agents.runner.handoff import Decision
from agents.storage.cost_manager import CostManager, current_task_id
from agents.storage.project_problems import project_problems
from agents.tasks.task_context import TaskContext
from agents.tasks.task_manager import TaskManager
from controller.task_controller import router as task_router


class TaskDetailsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work_root = Path(directory.name)
        self.context = TaskContext(user_id="admin", project_id="p1", requirement="Add a post",
                                   working_dir="admin/p1", type="github")
        with patch("agents.tasks.task_manager.AgentRunner"):
            self.manager = TaskManager(self.work_root)
        # run_task logs each step to the real taskManager.log.
        step_log = patch("agents.tasks.task_manager.step_logger")
        step_log.start()
        self.addCleanup(step_log.stop)
        self.project_dir = self.work_root / "admin" / "artifacts" / "projects" / "p1"
        self.project_dir.mkdir(parents=True)

    def write_records(self, file_name, tasks):
        (self.project_dir / file_name).write_text(json.dumps({"tasks": tasks}), encoding="utf-8")

    async def run_step(self, task, outcome):
        self.manager.execute_step = AsyncMock(side_effect=[outcome] if isinstance(outcome, Exception) else None,
                                              return_value=outcome)
        await self.manager.run_task(task["id"])

    async def test_the_agents_report_and_server_errors_are_kept(self):
        blocked = self.manager.submit(self.context)
        await self.run_step(blocked, Decision(task_status="blocked", next_agent=None,
                                              handoff="The repository has no scheduler."))
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(blocked["handoff"], "The repository has no scheduler.")

        crashed = self.manager.submit(self.context)
        await self.run_step(crashed, TimeoutError("model timed out"))
        self.assertEqual((crashed["status"], crashed["error"]), ("failed", "TimeoutError: model timed out"))

    async def test_a_lost_connection_runs_the_step_once_more(self):
        # As in the 07:01 test1 failure: a DNS error, wrapped by langchain_openai.
        def connection_error():
            try:
                raise openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com"))
            except openai.APIConnectionError as cause:
                try:
                    raise RuntimeError("Connection error.") from cause
                except RuntimeError as error:
                    return error

        task = self.manager.submit(self.context)
        self.manager.queue.get_nowait()  # submit queued it; take it as a worker would
        with patch("agents.tasks.task_manager.CONNECTION_RETRY_DELAY_SECONDS", 0):
            await self.run_step(task, connection_error())
            self.assertEqual((task["status"], task["priority"], task.get("error")), ("queued", 0, None))
            await asyncio.sleep(0.05)  # the timer queues it again
            self.assertEqual(self.manager.queue.get_nowait()[2], task["id"])

            # Only once: the next connection error fails the step.
            await self.run_step(task, connection_error())
            self.assertEqual(task["status"], "failed")
            self.assertTrue(task["error"].startswith("RuntimeError: Connection error."))
            self.assertTrue(self.manager.queue.empty())

        # Other errors fail at once.
        other = self.manager.submit(self.context)
        await self.run_step(other, ValueError("bad output"))
        self.assertEqual(other["status"], "failed")

    def test_blocked_and_failed_items_carry_their_last_logs(self):
        logs = [{"timestamp": f"2026-11-24T12:0{i}:00Z", "agent": "architect-agent", "message": f"log {i}"}
                for i in range(5)]
        self.write_records("assistant_artifact.json", [
            {"id": "REQ-001", "description": "Add a post", "status": "completed", "logs": logs},
            {"id": "REQ-002", "description": "Daily questions", "status": "blocked", "logs": logs},
        ])
        self.write_records("architect_artifact.json", [
            {"id": "TASK-003", "title": "Add a scheduler", "status": "failed", "logs": ["plain text"]},
        ])
        (self.project_dir / "broken.json").write_text("{", encoding="utf-8")

        problems = project_problems(self.work_root, "admin", "p1")
        self.assertEqual([(p["kind"], p["id"], p["status"]) for p in problems],
                         [("Requirement", "REQ-002", "blocked"), ("Task", "TASK-003", "failed")])
        self.assertEqual([log["message"] for log in problems[0]["logs"]], ["log 2", "log 3", "log 4"])
        self.assertEqual(problems[0]["title"], "Daily questions")
        self.assertEqual(problems[1]["logs"], [{"timestamp": "", "agent": "", "message": "plain text"}])
        # A project without records, or with a broken file, has no problems to show.
        self.assertEqual(project_problems(self.work_root, "admin", "other"), [])
        self.write_records("architect_artifact.json", [])
        (self.project_dir / "assistant_artifact.json").write_text("{", encoding="utf-8")
        self.assertEqual(project_problems(self.work_root, "admin", "p1"), [])

    async def test_each_finished_run_updates_the_tasks_tokens(self):
        usage = {"model": {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200}}

        def agent_step(context, prompt):
            # What AgentRunner.invoke does after each agent run, in the agent's thread.
            CostManager("admin", work_root=self.work_root).record_cost("assistant", "completed", 1, usage)
            return Decision(task_status="completed", next_agent=None, handoff="")

        self.manager.agent_runner.run_assistant.side_effect = agent_step
        ran = self.manager.submit(self.context)
        waiting = self.manager.submit(self.context)
        await self.manager.run_task(ran["id"])
        await self.manager.run_task(ran["id"])  # a second attempt adds to the same task
        self.assertIsNone(current_task_id.get())
        # A cost entry from before costs named their task.
        CostManager("admin", work_root=self.work_root).record_cost("assistant", "completed", 1, usage)

        self.assertEqual(ran["tokens"], 2400)
        self.assertIsNone(waiting["tokens"])
        # Saved with the task, so it survives a restart.
        saved = json.loads((self.work_root / "admin" / "artifacts" / "tasks_artifact.json").read_text())
        self.assertEqual({task["id"]: task["tokens"] for task in saved["tasks"]}[ran["id"]], 2400)

    async def test_only_the_allowed_handoffs_run(self):
        cases = [("assistant", "developer", False), ("assistant", "architect", True),
                 ("architect", "developer", True), ("architect", "assistant", False),
                 ("developer", "developer", True), ("developer", "architect", True),
                 ("developer", "assistant", False)]
        for agent, next_agent, allowed in cases:
            with self.subTest(agent=agent, next_agent=next_agent):
                task = self.manager.add_task("Work", agent, self.context)
                before = len(self.manager.tasks)
                await self.run_step(task, Decision(task_status="completed", next_agent=next_agent, handoff="Next"))
                self.assertEqual(len(self.manager.tasks) - before, 1 if allowed else 0)
                self.assertEqual(task["status"], "completed" if allowed else "failed")
                if not allowed:
                    self.assertIn("not allowed", task["error"])

    async def test_a_chain_stops_after_the_step_limit(self):
        from agents.tasks.task_manager import MAX_CHAIN_STEPS
        task = self.manager.submit(self.context)
        self.assertEqual(task["step"], 1)
        handoff = Decision(task_status="completed", next_agent="architect", handoff="Plan it")
        await self.run_step(task, handoff)
        second = next(item for item in self.manager.tasks.values() if item["agent"] == "architect")
        self.assertEqual((second["step"], second["prompt"]), (2, "Plan it"))

        last = self.manager.add_task("Next task", "developer", self.context, step=MAX_CHAIN_STEPS)
        before = len(self.manager.tasks)
        await self.run_step(last, Decision(task_status="completed", next_agent="developer", handoff="Next"))
        self.assertEqual(len(self.manager.tasks), before)
        self.assertEqual(last["status"], "blocked")
        self.assertIn(f"{MAX_CHAIN_STEPS} agent steps", last["error"])
        # A task saved before steps were counted counts as the first step.
        old = self.manager.add_task("Next task", "developer", self.context)
        del old["step"]
        await self.run_step(old, Decision(task_status="completed", next_agent="developer", handoff="Next"))
        self.assertEqual(old["status"], "completed")

    def test_each_agent_is_told_only_its_allowed_handoffs(self):
        from agents.runner.handoff import handoff_rules
        self.assertIn("- architect:", handoff_rules("assistant"))
        self.assertNotIn("- developer:", handoff_rules("assistant"))
        self.assertIn("- developer:", handoff_rules("developer"))
        self.assertIn("- architect:", handoff_rules("developer"))

    async def test_details_route(self):
        app = FastAPI()
        app.include_router(task_router)
        app.state.taskManager = self.manager
        task = self.manager.submit(self.context)
        self.write_records("assistant_artifact.json", [
            {"id": "REQ-007", "description": "Daily questions", "status": "blocked",
             "logs": [{"timestamp": "2026-11-24T12:01:34Z", "agent": "architect-agent", "message": "No scheduler."}]},
        ])
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
            response = await client.get(f"/tasks/{task['id']}/details")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["task"]["id"], task["id"])
            self.assertEqual(body["problems"][0]["logs"][0]["message"], "No scheduler.")
            self.assertEqual((await client.get("/tasks/unknown/details")).status_code, 404)


    async def test_retry_queues_a_failed_task_again(self):
        app = FastAPI()
        app.include_router(task_router)
        app.state.taskManager = self.manager
        task = self.manager.add_task("Plan it", "architect", self.context, step=2)
        self.manager.queue.get_nowait()
        await self.run_step(task, ValueError("bad output"))
        self.assertEqual(task["status"], "failed")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
            response = await client.post(f"/tasks/{task['id']}/retry")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "queued")
            # Only a failed task: now it is queued.
            self.assertEqual((await client.post(f"/tasks/{task['id']}/retry")).status_code, 409)
            self.assertEqual((await client.post("/tasks/unknown/retry")).status_code, 404)

        # The same task, still step 2, without the old error, queued before new requests.
        self.assertEqual((task["step"], task["priority"], task.get("error")), (2, 0, None))
        self.assertEqual(self.manager.queue.get_nowait()[2], task["id"])
        saved = json.loads(self.manager.tasks_file("admin").read_text(encoding="utf-8"))
        saved = saved if isinstance(saved, list) else saved.get("tasks", saved)
        self.assertIn(task["id"], json.dumps(saved))

        # The rerun is told the failed run may have changed files.
        self.manager.agent_runner.run_architect.return_value = Decision(
            task_status="completed", next_agent=None, handoff="Done")
        del self.manager.execute_step  # the real one, not run_step's mock
        await self.manager.run_task(task["id"])
        prompt = self.manager.agent_runner.run_architect.call_args.args[1]
        self.assertTrue(prompt.startswith("The previous attempt"))
        self.assertEqual(task["status"], "completed")


if __name__ == "__main__":
    unittest.main()
