import asyncio
import fcntl
import json
import logging
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from croniter import croniter
from pydantic import AwareDatetime, BaseModel, Field, ValidationError, field_validator

from agents.tasks.task_manager import TaskManager
from agents.tasks.task_context import TaskContext
from agents.runner.handoff import AgentName
from agents.runner.agent_runner import WORK_ROOT
from agents.storage.artifact_paths import user_artifacts_dir
from time_settings import TIMEZONE, TIMEZONE_NAME


CHECK_INTERVAL_SECONDS = 30

DAY_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


class Schedule(BaseModel):
    id: str = Field(min_length=1)
    name: str
    enabled: bool = True
    cron: str
    # The cron in words, for example "Every 10 minutes". Only for reading: the scheduler uses cron.
    cron_text: str | None = None
    # The IANA time zone of cron. New schedules get the server's (time_settings.py); an existing
    # schedule keeps the zone it was created in.
    timezone: str = TIMEZONE_NAME
    context: TaskContext
    agent: AgentName = "assistant"
    next_run_at: AwareDatetime | None = None

    @field_validator("cron")
    @classmethod
    def validate_cron(cls, value: str) -> str:
        if len(value.split()) != 5 or not croniter.is_valid(value):
            raise ValueError("Use a valid five-field cron expression (minute precision).")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value

    def describe(self) -> str:
        """The cron in words, for example "Every 5 minutes" or "Every day at 09:00"."""
        minute, hour, day_of_month, month, day_of_week = self.cron.split()
        if minute.startswith("*/") and minute[2:].isdigit() and hour == day_of_month == month == day_of_week == "*":
            count = int(minute[2:])
            return "Every minute" if count == 1 else f"Every {count} minutes"
        if minute == "0" and hour == day_of_month == month == day_of_week == "*":
            return "Every hour"
        if minute.isdigit() and hour.isdigit() and day_of_month == month == "*":
            time = f"{int(hour):02}:{int(minute):02}"
            if day_of_week == "*":
                return f"Every day at {time}"
            if day_of_week.isdigit() and int(day_of_week) <= 7:
                return f"Every {DAY_NAMES[int(day_of_week) % 7]} at {time}"
        return f"On schedule {self.cron}"

    def next_occurrence(self, now: datetime) -> datetime:
        local_now = now.astimezone(ZoneInfo(self.timezone))
        return croniter(self.cron, local_now).get_next(datetime)


class ScheduleManager:
    """Poll every user's artifacts/schedule_artifact.json and submit due tasks."""

    def __init__(self, task_manager: TaskManager, work_root: Path = WORK_ROOT):
        self.task_manager = task_manager
        self.work_root = Path(work_root)
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.runner = None
        self.logger = logging.Logger("schedulemanager", level=logging.INFO)
        log_dir = self.work_root / "artifacts"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log_handler = logging.FileHandler(
            log_dir / "scheduleManager.log", encoding="utf-8"
        )
        self.log_handler.setFormatter(logging.Formatter("%(message)s"))
        self.logger.addHandler(self.log_handler)

    def log(self, status: str, **details):
        self.logger.info(json.dumps({
            "timestamp": datetime.now(TIMEZONE).isoformat(),
            "status": status,
            **details,
        }))

    def save(self, artifact_path: Path, artifact: dict):
        # Replace atomically so readers never see a partially written artifact.
        descriptor, temporary_path = tempfile.mkstemp(
            dir=artifact_path.parent, prefix=".schedule-", suffix=".json"
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(artifact, output, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_path, artifact_path)
        finally:
            Path(temporary_path).unlink(missing_ok=True)

    def artifact_path(self, user_id: str) -> Path:
        return user_artifacts_dir(self.work_root, user_id) / "schedule_artifact.json"

    def read_artifact(self, artifact_path: Path) -> dict:
        try:
            artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schedules": []}
        if not isinstance(artifact, dict) or not isinstance(artifact.get("schedules"), list):
            raise ValueError("The schedule artifact must contain a schedules array.")
        return artifact

    @contextmanager
    def lock_for_update(self, artifact_path: Path):
        with artifact_path.with_suffix(".lock").open("a", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError("Schedules are being updated. Please try again.") from error
            yield

    def list_schedules(self, user_id: str) -> list[Schedule]:
        artifact = self.read_artifact(self.artifact_path(user_id))
        schedules = []
        for entry in artifact["schedules"]:
            try:
                schedule = Schedule.model_validate(entry)
            except ValidationError:
                continue
            schedule.context.user_id = user_id
            schedules.append(schedule)
        return schedules

    def delete_schedule(self, user_id: str, schedule_id: str) -> bool:
        artifact_path = self.artifact_path(user_id)
        with self.lock_for_update(artifact_path):
            artifact = self.read_artifact(artifact_path)
            entries = artifact["schedules"]
            remaining = [
                entry for entry in entries
                if not isinstance(entry, dict) or entry.get("id") != schedule_id
            ]
            if len(remaining) == len(entries):
                return False
            artifact["schedules"] = remaining
            self.save(artifact_path, artifact)
        return True

    def create_schedule(self, context: TaskContext, cron: str = "*/10 * * * *") -> Schedule:
        if not context.user_id:
            raise ValueError("A valid user ID is required.")
        artifact_path = self.artifact_path(context.user_id)
        schedule = Schedule(
            id=str(uuid4()), name=f"{context.project_id} scheduled task",
            cron=cron, agent="assistant", context=context,
        )
        schedule.cron_text = schedule.describe()
        schedule.next_run_at = schedule.next_occurrence(datetime.now(TIMEZONE))
        with self.lock_for_update(artifact_path):
            artifact = self.read_artifact(artifact_path)
            artifact["schedules"].append(schedule.model_dump(mode="json"))
            self.save(artifact_path, artifact)
        return schedule

    def check_due_schedules(self, now: datetime | None = None):
        now = now or datetime.now(TIMEZONE)
        for artifact_path in sorted(self.work_root.glob("*/artifacts/schedule_artifact.json")):
            if artifact_path.is_symlink() or artifact_path.parent.is_symlink() or artifact_path.parent.parent.is_symlink():
                continue
            try:
                self.check_schedules(artifact_path, now)
            except Exception as error:
                self.log("failed", user_id=artifact_path.parent.parent.name, error=str(error))

    def check_schedules(self, artifact_path: Path, now: datetime):
        user_id = artifact_path.parent.parent.name
        # All scheduler processes lock the same separate file, even when the
        # artifact itself is replaced. No awaits occur while holding this lock.
        with artifact_path.with_suffix(".lock").open("a", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
            entries = artifact["schedules"]
            if not isinstance(entries, list):
                raise ValueError("The schedules field must be an array.")

            valid_entries = []
            for index, entry in enumerate(entries):
                try:
                    schedule = Schedule.model_validate(entry)
                except ValidationError as error:
                    self.log(
                        "failed", user_id=user_id, entry_index=index,
                        schedule_id=entry.get("id") if isinstance(entry, dict) else None,
                        error=str(error),
                    )
                    continue
                valid_entries.append((entry, schedule))

            ids = [schedule.id for _, schedule in valid_entries]
            if len(ids) != len(set(ids)):
                raise ValueError("Schedule IDs must be unique.")

            for entry, schedule in valid_entries:
                schedule.context.user_id = user_id
                try:
                    if not schedule.enabled:
                        continue
                    if schedule.next_run_at is None:
                        entry["next_run_at"] = schedule.next_occurrence(now).isoformat()
                        self.save(artifact_path, artifact)
                        continue
                    if schedule.next_run_at.timestamp() > now.timestamp():
                        continue

                    # Calculate first: an impossible cron must not submit tasks.
                    next_run = schedule.next_occurrence(now)
                    task = self.task_manager.submit(schedule.context, agent=schedule.agent)
                    self.log(
                        "submitted", user_id=user_id, schedule_id=schedule.id,
                        project_id=schedule.context.project_id, task_id=task["id"],
                        agent=schedule.agent,
                    )
                    entry["next_run_at"] = next_run.isoformat()
                except Exception as error:
                    self.log("failed", user_id=user_id,
                             schedule_id=entry.get("id"), error=str(error))
                    continue
                # A write failure must stop the batch, as submission already
                # happened and the persisted occurrence is still due.
                self.save(artifact_path, artifact)

    async def run(self):
        while True:
            try:
                self.check_due_schedules()
            except Exception as error:
                self.log("failed", error=str(error))
            await asyncio.sleep(CHECK_INTERVAL_SECONDS)

    def start(self):
        self.runner = asyncio.create_task(self.run())

    async def close(self):
        if self.runner is not None:
            self.runner.cancel()
            await asyncio.gather(self.runner, return_exceptions=True)
        self.log_handler.close()
