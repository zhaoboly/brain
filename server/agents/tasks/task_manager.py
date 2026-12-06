import asyncio
import json
import logging
from datetime import datetime
from itertools import count
from pathlib import Path
from uuid import uuid4

import anthropic
import openai
from langchain_core.exceptions import ModelConnectionError

from agents.storage.cost_manager import CostManager, current_task_id
from agents.runner.handoff import ALLOWED_HANDOFFS, AgentName, Decision
from agents.runner.agent_runner import WORK_ROOT, AgentRunner
from agents.storage.artifact_paths import user_artifacts_dir
from agents.tasks.task_context import TaskContext
from fastapi import HTTPException
from time_settings import TIMEZONE


logger = logging.getLogger(__name__)

# Each agent decision is written as one JSON line under WORK_ROOT/artifacts.
step_logger = logging.getLogger("taskmanager")
LOG_DIR = WORK_ROOT / "artifacts"
ERROR_LENGTH = 2000
LOG_DIR.mkdir(parents=True, exist_ok=True)
step_handler = logging.FileHandler(LOG_DIR / "taskManager.log", encoding="utf-8")
step_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
step_logger.addHandler(step_handler)
step_logger.setLevel(logging.INFO)

WORKER_COUNT = 5

# Each user's tasks are saved in <work_root>/<user_id>/artifacts/tasks_artifact.json,
# so queued and running tasks survive a server restart.
TASKS_FILE_NAME = "tasks_artifact.json"

# A task that was running during this many server stops is marked failed, so it cannot loop forever.
MAX_ATTEMPTS = 3

# The most agent steps one request may take: the first task and its chain of handoffs. A chain that
# reaches it stops as blocked, so agents that keep handing off cannot run up the cost.
MAX_CHAIN_STEPS = 60

# Only the newest finished tasks are kept in the file. Queued and running tasks are always kept.
KEEP_FINISHED_TASKS = 500

# A step whose model call still fails with a lost connection after the SDK's retries
# (models.MODEL_MAX_RETRIES) runs again once, this long after, before it is marked failed.
CONNECTION_RETRIES = 1
CONNECTION_RETRY_DELAY_SECONDS = 60

# Errors that mean the model could not be reached (also timeouts), not that the step went wrong.
CONNECTION_ERRORS = (openai.APIConnectionError, anthropic.APIConnectionError, ModelConnectionError)

# Added before the prompt of a task that runs again after a server restart or a lost connection.
INTERRUPTED_NOTE = (
    "The previous attempt at this step was interrupted (a server restart or a lost connection to the "
    "model). Its uncommitted changes were discarded: start the step over."
)

# The AgentRunner method that runs each agent.
AGENT_METHODS: dict[AgentName, str] = {
    "assistant": "run_assistant",
    "architect": "run_architect",
    "developer": "run_developer",
}


class TaskManager:
    def __init__(self, work_root: Path = WORK_ROOT):
        self.agent_runner = AgentRunner()
        self.queue = asyncio.PriorityQueue()
        self.order = count()
        self.tasks = {}
        self.workers = []
        # The timers that queue a step again after a connection error (requeue with a delay).
        self.retry_timers = set()
        # Only one task runs per (user_id, project_id) at a time, because agents change the project's files.
        self.busy_projects = set()
        # Tasks that wait for their busy project, by (user_id, project_id).
        self.waiting_tasks = {}
        # The user folders, with each user's tasks file and cost file.
        self.work_root = Path(work_root)
        self.load()

    def enqueue(self, task_id: str):
        task = self.tasks[task_id]
        self.queue.put_nowait((task["priority"], task["order"], task_id))

    def tasks_file(self, user_id: str) -> Path:
        return user_artifacts_dir(self.work_root, user_id) / TASKS_FILE_NAME

    def load(self):
        saved = []
        for tasks_file in self.work_root.glob(f"*/artifacts/{TASKS_FILE_NAME}"):
            try:
                user_tasks = json.loads(tasks_file.read_text(encoding="utf-8"))["tasks"]
                for task in user_tasks:
                    task["context"] = TaskContext(**task["context"])
            except (OSError, ValueError, KeyError, TypeError):
                # Keep the broken file for inspection and skip its tasks.
                logger.exception("Cannot read %s. Renamed it to .bad.", tasks_file)
                tasks_file.replace(tasks_file.with_suffix(".bad"))
                continue
            saved += user_tasks

        self.tasks = {task["id"]: task for task in saved}
        self.order = count(max((task["order"] for task in saved), default=-1) + 1)
        for task in saved:
            if task["status"] == "running":
                # The server stopped while the agent ran this task.
                if task["attempts"] >= MAX_ATTEMPTS:
                    task["status"] = "failed"
                    continue
                task["status"] = "queued"
                task["priority"] = 0
            if task["status"] == "paused":
                # The worker pauses it again if the balance is still negative.
                task["status"] = "queued"
            if task["status"] == "queued":
                self.enqueue(task["id"])
        for user_id in {task["context"].user_id for task in saved}:
            self.save(user_id)

    def save(self, user_id: str):
        """Write the user's tasks to the user's tasks file. Old finished tasks are removed first."""
        user_tasks = [task for task in self.tasks.values() if task["context"].user_id == user_id]
        finished = [task for task in user_tasks if task["status"] in ("completed", "failed")]
        for task in finished[:-KEEP_FINISHED_TASKS]:
            del self.tasks[task["id"]]
            user_tasks.remove(task)

        tasks = [{**task, "context": task["context"].model_dump()} for task in user_tasks]
        tasks_file = self.tasks_file(user_id)
        tasks_file.parent.mkdir(parents=True, exist_ok=True)
        tasks_file.write_text(json.dumps({"tasks": tasks}, indent=2), encoding="utf-8")

    def get(self, task_id: str):
        if task_id not in self.tasks:
            raise HTTPException(404, "Task not found")
        return self.tasks[task_id]

    def retry(self, task_id: str) -> dict:
        """Queue a failed task again (the dashboard's Retry button). It runs as the same task, so its
        tokens add up and its chain step stays. Its prompt gets INTERRUPTED_NOTE, because the failed
        run may have changed files."""
        task = self.get(task_id)
        if task["status"] != "failed":
            raise HTTPException(409, "Only a failed task can be retried.")
        # The next run is attempt 2 (it gets the note), and a restart counts toward MAX_ATTEMPTS again.
        task["attempts"] = 1
        task["connection_retries"] = 0
        task.pop("error", None)
        logger.info("Task %s was queued again (Retry)", task_id)
        self.requeue(task)
        return task

    def submit(self, context: TaskContext, agent: AgentName = "assistant"):
        # The prompt is the requirement.
        return self.add_task(context.requirement, agent, context)

    def add_task(self, prompt: str, agent: AgentName, context: TaskContext, *, is_handoff: bool = False,
                 save: bool = True, step: int = 1):
        # Each task is one agent step. A handoff becomes a new task, with the handoff as its prompt.
        task_id = str(uuid4())

        self.tasks[task_id] = {
            "id": task_id,
            "created_at": datetime.now(TIMEZONE).isoformat(),
            "user_id": context.user_id,
            "project_id": context.project_id,
            "prompt": prompt,
            "agent": agent,
            "status": "queued",
            # Handoffs run before waiting new requests. The order keeps the order within each priority.
            "priority": 0 if is_handoff else 1,
            "order": next(self.order),
            # The number of times an agent started this task.
            "attempts": 0,
            # The task's place in its request's chain: 1 for a request, one more for each handoff.
            "step": step,
            # The tokens of the task's runs, set when each run finishes (update_tokens).
            "tokens": None,
            "context": context,
        }

        if save:
            self.save(context.user_id)
        self.enqueue(task_id)
        return self.tasks[task_id]

    def balance(self, user_id: str | None) -> int | None:
        """The user's current balance, or None if the task has no user or the cost file cannot be read."""
        if user_id is None:
            return None
        try:
            return CostManager(user_id, work_root=self.work_root).get_current_balance()
        except Exception:
            logger.exception("Cannot read the balance of %s", user_id)
            return None

    def resume(self, user_id: str) -> int:
        """Queue the user's paused tasks again if the balance is positive. Returns the number of tasks queued."""
        balance = self.balance(user_id)
        if balance is None or balance <= 0:
            return 0
        paused = [task for task in self.tasks.values()
                  if task["status"] == "paused" and task["context"].user_id == user_id]
        for task in paused:
            task["status"] = "queued"
            self.enqueue(task["id"])
        if paused:
            self.save(user_id)
            logger.info("Resumed %d paused tasks of %s", len(paused), user_id)
        return len(paused)

    async def execute_step(self, task_id: str) -> Decision:
        task = self.tasks[task_id]
        run_agent = getattr(self.agent_runner, AGENT_METHODS[task["agent"]])
        prompt = task["prompt"]
        if task["attempts"] > 1:
            prompt = INTERRUPTED_NOTE + "\n\n" + prompt

        # AgentRunner runs the agent synchronously, so run it in a thread to keep the server responsive.
        # The thread inherits current_task_id, so the step's cost entry names this task.
        token = current_task_id.set(task_id)
        try:
            return await asyncio.to_thread(run_agent, task["context"], prompt)
        finally:
            current_task_id.reset(token)

    async def worker(self):
        while True:
            _, _, task_id = await self.queue.get()
            task = self.tasks[task_id]

            # A negative balance pauses the user's tasks. A top-up that makes the balance positive resumes them.
            balance = self.balance(task["context"].user_id)
            if balance is not None and balance < 0:
                task["status"] = "paused"
                self.save(task["context"].user_id)
                continue

            # Another task works on this project now. Wait (still queued) until it finishes.
            project = (task["context"].user_id, task["context"].project_id)
            if project in self.busy_projects:
                self.waiting_tasks.setdefault(project, []).append(task_id)
                continue

            self.busy_projects.add(project)
            try:
                await self.run_task(task_id)
            finally:
                # Free the project and queue its waiting tasks again. They keep their priority and order.
                self.busy_projects.discard(project)
                for waiting_id in self.waiting_tasks.pop(project, []):
                    self.enqueue(waiting_id)

    def update_tokens(self, task: dict) -> None:
        """Set the task's "tokens": the tokens of all its runs so far, from the cost file, whose
        entries name their task (current_task_id). A run that recorded nothing leaves it as it was."""
        try:
            totals = CostManager(task["context"].user_id, work_root=self.work_root).task_totals()
        except Exception:
            logger.exception("Cannot read the tokens of task %s", task["id"])
            return
        if task["id"] in totals:
            task["tokens"] = totals[task["id"]]["total_tokens"]

    async def run_task(self, task_id: str):
        task = self.tasks[task_id]
        task["status"] = "running"
        task["attempts"] += 1
        user_id = task["context"].user_id
        self.save(user_id)

        try:
            decision = await self.execute_step(task_id)
        except Exception as error:
            if self.retry_after_connection_error(task, error):
                return
            logger.exception("Task %s failed", task_id)
            task["status"] = "failed"
            # Shown in the task's details on the dashboard.
            task["error"] = f"{type(error).__name__}: {error}"[:ERROR_LENGTH]
            self.update_tokens(task)
            self.save(user_id)
            return

        task["status"] = decision.task_status
        self.update_tokens(task)
        # The agent's own report: for a blocked or failed task, often why.
        task["handoff"] = decision.handoff
        hands_off = decision.next_agent is not None and self.check_handoff(task, decision.next_agent)

        step_logger.info(json.dumps({
            "task_id": task_id,
            "user_id": task["context"].user_id,
            "project_id": task["context"].project_id,
            "agent": task["agent"],
            "status": task["status"],
            **decision.model_dump(),
        }))

        # Save the completed task and its handoff together, so a restart cannot lose the next step.
        if hands_off:
            self.add_task(decision.handoff, decision.next_agent, task["context"], is_handoff=True, save=False,
                          step=task.get("step", 1) + 1)
        self.save(user_id)

    def retry_after_connection_error(self, task: dict, error: Exception) -> bool:
        """If the model could not be reached and the step has a retry left, queue it again
        (CONNECTION_RETRY_DELAY_SECONDS later) and return True."""
        retries = task.get("connection_retries", 0)
        if not is_connection_error(error) or retries >= CONNECTION_RETRIES:
            return False
        task["connection_retries"] = retries + 1
        self.update_tokens(task)
        logger.warning("Task %s lost the connection to the model (%s: %s). It runs again in %d seconds.",
                       task["id"], type(error).__name__, error, CONNECTION_RETRY_DELAY_SECONDS)
        self.requeue(task, delay_seconds=CONNECTION_RETRY_DELAY_SECONDS)
        return True

    def requeue(self, task: dict, *, delay_seconds: float = 0):
        """Run the task again: queued, saved, and put in the queue now or delay_seconds later (a restart
        before then queues it at once). Like a handoff it continues a request, so it runs before new requests."""
        task["status"] = "queued"
        task["priority"] = 0
        self.save(task["context"].user_id)
        if delay_seconds <= 0:
            self.enqueue(task["id"])
            return

        def enqueue():
            self.retry_timers.discard(timer)
            self.enqueue(task["id"])
        timer = asyncio.get_running_loop().call_later(delay_seconds, enqueue)
        self.retry_timers.add(timer)

    def check_handoff(self, task: dict, next_agent: AgentName) -> bool:
        """Whether the handoff may run. If not, the task stops the chain and its details say why."""
        allowed = ALLOWED_HANDOFFS[task["agent"]]
        if next_agent not in allowed:
            task["status"] = "failed"
            task["error"] = (f"The {task['agent']} agent handed off to the {next_agent} agent, which is not "
                             f"allowed. It may hand off only to: {', '.join(allowed) or 'no agent'}.")
            logger.warning("Task %s: %s", task["id"], task["error"])
            return False
        if task.get("step", 1) >= MAX_CHAIN_STEPS:
            task["status"] = "blocked"
            task["error"] = (f"Stopped after {MAX_CHAIN_STEPS} agent steps for this request, the limit. "
                             f"The {next_agent} agent was not started. Submit the requirement again to continue.")
            logger.warning("Task %s: %s", task["id"], task["error"])
            return False
        return True

    def start(self):
        self.workers = [
            asyncio.create_task(self.worker())
            for _ in range(WORKER_COUNT)
        ]

    async def close(self):
        for timer in self.retry_timers:
            timer.cancel()
        for worker in self.workers:
            worker.cancel()

        await asyncio.gather(*self.workers, return_exceptions=True)


def is_connection_error(error: BaseException) -> bool:
    """Whether the error, or one it was raised from, means the model could not be reached."""
    while error is not None:
        if isinstance(error, CONNECTION_ERRORS):
            return True
        error = error.__cause__
    return False
