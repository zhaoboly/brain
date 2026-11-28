import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from agents.storage.cost_manager import CostManager
from agents.runner.handoff import Decision
from agents.tasks.task_manager import INTERRUPTED_NOTE, MAX_ATTEMPTS, TaskManager
from agents.tasks.task_context import TaskContext


class TaskManagerRestartTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def inline_agent(function, *args, **kwargs):
            return function(*args, **kwargs)

        # These persistence tests mock the agent already; keep its dispatch in
        # the test loop rather than creating real executor threads.
        thread_patch = patch("agents.tasks.task_manager.asyncio.to_thread", new=AsyncMock(side_effect=inline_agent))
        thread_patch.start()
        self.addCleanup(thread_patch.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work_root = Path(directory.name)
        self.tasks_file = self.work_root / "admin" / "artifacts" / "tasks_artifact.json"
        self.context = TaskContext(user_id="admin", project_id="prj003",
                                   requirement="Add a post", working_dir="admin/prj003", type="github")

    def new_manager(self):
        with patch("agents.tasks.task_manager.AgentRunner"):
            return TaskManager(self.work_root)

    async def test_queued_and_running_tasks_survive_restart(self):
        manager = self.new_manager()
        first = manager.submit(self.context)
        second = manager.submit(self.context)
        handoff = manager.add_task("Implement", "developer", self.context, is_handoff=True)
        # The server stops while the agent runs the first task.
        first["status"] = "running"
        first["attempts"] = 1
        manager.save("admin")

        restarted = self.new_manager()
        self.assertEqual(restarted.get(first["id"])["status"], "queued")
        self.assertIsInstance(restarted.get(first["id"])["context"], TaskContext)
        order = [restarted.queue.get_nowait()[2] for _ in range(restarted.queue.qsize())]
        # Handoffs and interrupted tasks run first, then the waiting requests in their order.
        self.assertEqual(order, [first["id"], handoff["id"], second["id"]])
        self.assertGreater(restarted.add_task("x", "assistant", self.context)["order"], handoff["order"])

    async def test_retried_task_gets_interrupted_note(self):
        manager = self.new_manager()
        task = manager.submit(self.context)
        task["attempts"] = 2
        await manager.execute_step(task["id"])
        prompt = manager.agent_runner.run_assistant.call_args.args[1]
        self.assertTrue(prompt.startswith(INTERRUPTED_NOTE))

    async def test_task_interrupted_too_often_fails(self):
        manager = self.new_manager()
        task = manager.submit(self.context)
        task["status"] = "running"
        task["attempts"] = MAX_ATTEMPTS
        manager.save("admin")

        restarted = self.new_manager()
        self.assertEqual(restarted.get(task["id"])["status"], "failed")
        self.assertTrue(restarted.queue.empty())

    async def test_broken_file_is_kept_and_server_starts_empty(self):
        self.tasks_file.parent.mkdir(parents=True)
        self.tasks_file.write_text("{broken", encoding="utf-8")
        with self.assertLogs("agents.tasks.task_manager", level="ERROR"):
            manager = self.new_manager()
        self.assertEqual(manager.tasks, {})
        self.assertTrue(self.tasks_file.with_suffix(".bad").exists())

    async def test_saved_file_is_plain_json(self):
        manager = self.new_manager()
        task = manager.submit(self.context)
        saved = json.loads(self.tasks_file.read_text(encoding="utf-8"))["tasks"]
        self.assertEqual(saved[0]["id"], task["id"])
        self.assertEqual(saved[0]["context"]["project_id"], "prj003")

    async def test_each_user_has_own_tasks_file(self):
        manager = self.new_manager()
        mine = manager.submit(self.context)
        other = manager.submit(self.context.model_copy(update={"user_id": "alice", "working_dir": "alice/prj003"}))
        alice_file = self.work_root / "alice" / "artifacts" / "tasks_artifact.json"
        mine_saved = json.loads(self.tasks_file.read_text(encoding="utf-8"))["tasks"]
        alice_saved = json.loads(alice_file.read_text(encoding="utf-8"))["tasks"]
        self.assertEqual([task["id"] for task in mine_saved], [mine["id"]])
        self.assertEqual([task["id"] for task in alice_saved], [other["id"]])
        self.assertEqual(set(self.new_manager().tasks), {mine["id"], other["id"]})

    def set_balance(self, balance):
        cost = CostManager("admin", work_root=self.work_root)
        cost.write_cost({"current_balance": balance, "entry_logs": []})

    async def run_worker_once(self, manager):
        worker = asyncio.create_task(manager.worker())
        for _ in range(10):
            await asyncio.sleep(0)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    async def test_negative_balance_pauses_and_top_up_resumes(self):
        manager = self.new_manager()
        self.set_balance(-5)
        task = manager.submit(self.context)
        await self.run_worker_once(manager)
        self.assertEqual(task["status"], "paused")
        manager.agent_runner.run_assistant.assert_not_called()
        self.assertTrue(manager.queue.empty())

        # Still not positive: nothing resumes.
        self.set_balance(0)
        self.assertEqual(manager.resume("admin"), 0)
        self.assertEqual(task["status"], "paused")

        self.set_balance(100)
        self.assertEqual(manager.resume("admin"), 1)
        self.assertEqual(task["status"], "queued")
        self.assertEqual(manager.queue.qsize(), 1)

    async def test_paused_task_survives_restart(self):
        manager = self.new_manager()
        self.set_balance(-5)
        task = manager.submit(self.context)
        await self.run_worker_once(manager)
        restarted = self.new_manager()
        # Queued again on startup; the worker pauses it again while the balance is negative.
        self.assertEqual(restarted.get(task["id"])["status"], "queued")
        self.assertEqual(restarted.queue.qsize(), 1)


    async def test_one_task_per_project_at_a_time(self):
        manager = self.new_manager()
        other_project = self.context.model_copy(update={"project_id": "prj004", "working_dir": "admin/prj004"})
        started = []
        release = asyncio.Event()

        async def slow_step(task_id):
            started.append(task_id)
            await release.wait()
            return Decision(task_status="completed", next_agent=None, handoff="")

        manager.execute_step = slow_step
        first = manager.submit(self.context)
        second = manager.submit(self.context)
        other = manager.submit(other_project)
        workers = [asyncio.create_task(manager.worker()) for _ in range(3)]
        try:
            for _ in range(20):
                await asyncio.sleep(0)
            # The second prj003 task waits; prj004 runs at the same time as the first.
            self.assertEqual(started, [first["id"], other["id"]])
            self.assertEqual(second["status"], "queued")

            release.set()
            for _ in range(20):
                await asyncio.sleep(0)
            self.assertEqual(started, [first["id"], other["id"], second["id"]])
            self.assertEqual(second["status"], "completed")
            self.assertEqual(manager.busy_projects, set())
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
