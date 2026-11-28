import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

from agents.tasks.schedule_manager import Schedule, ScheduleManager


class ScheduleManagerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.artifact_path = self.root / "user-001" / "artifacts" / "schedule_artifact.json"
        self.artifact_path.parent.mkdir(parents=True)
        self.tasks = Mock()
        self.tasks.submit.return_value = {"id": "task-001"}
        self.manager = ScheduleManager(self.tasks, self.root)
        self.addCleanup(self.manager.log_handler.close)
        self.now = datetime.fromisoformat("2026-11-08T09:00:12-05:00")

    def entry(self, **overrides):
        return {
            "id": "daily-review",
            "name": "Daily review",
            "enabled": True,
            "cron": "0 9 * * *",
            "timezone": "America/Toronto",
            "context": {
                "user_id": "user-001", "project_id": "prj003", "requirement": "Review project",
                "working_dir": "user-001/prj003", "type": "github",
            },
            "next_run_at": "2026-11-08T09:00:00-05:00",
            **overrides,
        }

    def write(self, *entries):
        self.artifact_path.write_text(json.dumps({"schedules": entries}))

    def read(self):
        return json.loads(self.artifact_path.read_text())["schedules"]

    def test_submits_once_and_logs_context_and_task_id(self):
        self.write(self.entry())
        self.manager.check_due_schedules(self.now)
        self.manager.check_due_schedules(self.now)
        self.tasks.submit.assert_called_once()
        self.assertEqual(self.tasks.submit.call_args.args[0].project_id, "prj003")
        self.assertEqual(self.tasks.submit.call_args.args[0].user_id, "user-001")
        self.assertEqual(self.read()[0]["next_run_at"], "2026-11-09T09:00:00-05:00")
        record = json.loads((self.root / "artifacts" / "scheduleManager.log").read_text())
        self.assertEqual(record["task_id"], "task-001")
        self.assertEqual(record["schedule_id"], "daily-review")
        self.assertEqual(record["user_id"], "user-001")
        self.assertEqual(record["status"], "submitted")

    def test_multiple_due_schedules_and_disabled_and_future_entries(self):
        self.write(
            self.entry(), self.entry(id="second"),
            self.entry(id="disabled", enabled=False),
            self.entry(id="future", next_run_at="2026-11-09T09:00:00-05:00"),
        )
        self.manager.check_due_schedules(self.now)
        self.assertEqual(self.tasks.submit.call_count, 2)

    def test_missing_next_run_is_initialized_without_submission(self):
        self.write(self.entry(next_run_at=None))
        self.manager.check_due_schedules(self.now)
        self.tasks.submit.assert_not_called()
        self.assertEqual(self.read()[0]["next_run_at"], "2026-11-09T09:00:00-05:00")

    def test_missed_occurrences_submit_once_and_survive_restart(self):
        self.write(self.entry(next_run_at="2026-10-01T09:00:00-04:00"))
        self.manager.check_due_schedules(self.now)
        restarted = ScheduleManager(self.tasks, self.root)
        self.addCleanup(restarted.log_handler.close)
        restarted.check_due_schedules(self.now)
        self.tasks.submit.assert_called_once()

    def test_failed_submission_keeps_occurrence_due_and_logs_error(self):
        self.write(self.entry())
        self.tasks.submit.side_effect = RuntimeError("queue unavailable")
        self.manager.check_due_schedules(self.now)
        self.assertEqual(self.read()[0]["next_run_at"], self.entry()["next_run_at"])
        record = json.loads((self.root / "artifacts" / "scheduleManager.log").read_text())
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["error"], "queue unavailable")

    def test_bad_schedule_does_not_block_valid_schedule(self):
        self.write(self.entry(id="bad", cron="* * * * * *"), self.entry())
        self.manager.check_due_schedules(self.now)
        self.tasks.submit.assert_called_once()

    def test_malformed_entries_do_not_block_valid_schedule(self):
        invalid_entries = [
            {"name": "Missing ID"},
            self.entry(id=["unhashable"]),
            self.entry(id=None),
            None,
            "not a schedule",
            [],
        ]
        self.write(*invalid_entries, self.entry())
        self.manager.check_due_schedules(self.now)
        self.tasks.submit.assert_called_once()
        saved = self.read()
        self.assertEqual(saved[:-1], invalid_entries)
        self.assertEqual(saved[-1]["next_run_at"], "2026-11-09T09:00:00-05:00")
        logs = [json.loads(line) for line in
                (self.root / "artifacts" / "scheduleManager.log").read_text().splitlines()]
        failures = [record for record in logs if record["status"] == "failed"]
        self.assertEqual(len(failures), len(invalid_entries))
        self.assertEqual([record["entry_index"] for record in failures], list(range(len(invalid_entries))))

    def test_duplicate_ids_rejected_before_submission(self):
        self.write(self.entry(), self.entry())
        self.manager.check_due_schedules(self.now)
        record = json.loads((self.root / "artifacts" / "scheduleManager.log").read_text())
        self.assertIn("unique", record["error"])
        self.tasks.submit.assert_not_called()

    def test_missing_artifact_is_skipped(self):
        self.manager.check_due_schedules(self.now)
        self.assertFalse(self.artifact_path.exists())
        self.tasks.submit.assert_not_called()

    def test_each_user_has_their_own_artifact(self):
        self.write(self.entry())
        second_dir = self.root / "user-002" / "artifacts"
        second_dir.mkdir(parents=True)
        second = self.entry()  # The same schedule ID is valid for a different user.
        second["context"]["user_id"] = "user-002"
        (second_dir / "schedule_artifact.json").write_text(json.dumps({"schedules": [second]}))
        self.manager.check_due_schedules(self.now)
        users = [call.args[0].user_id for call in self.tasks.submit.call_args_list]
        self.assertEqual(users, ["user-001", "user-002"])

    def test_schedule_owner_is_the_user_directory(self):
        entry = self.entry()
        entry["context"]["user_id"] = "another-user"
        self.write(entry)
        self.manager.check_due_schedules(self.now)
        self.assertEqual(self.tasks.submit.call_args.args[0].user_id, "user-001")

    def test_toronto_nine_am_survives_daylight_saving_transitions(self):
        schedule = Schedule.model_validate(self.entry())
        for before, expected in [
            ("2026-03-07T09:00:00-05:00", "2026-03-08T09:00:00-04:00"),
            ("2026-10-31T09:00:00-04:00", "2026-11-01T09:00:00-05:00"),
        ]:
            with self.subTest(before=before):
                actual = schedule.next_occurrence(datetime.fromisoformat(before))
                self.assertEqual(actual.isoformat(), expected)

    def test_background_loop_recovers_from_malformed_json_and_closes(self):
        async def exercise():
            self.artifact_path.write_text("{")
            self.manager.start()
            await asyncio.sleep(0)
            self.assertFalse(self.manager.runner.done())
            await self.manager.close()
            self.assertTrue(self.manager.runner.done())

        asyncio.run(exercise())
        record = json.loads((self.root / "artifacts" / "scheduleManager.log").read_text())
        self.assertEqual(record["status"], "failed")



class ScheduleDescribeTests(unittest.TestCase):
    def schedule(self, cron):
        from agents.tasks.schedule_manager import Schedule
        from agents.tasks.task_context import TaskContext
        context = TaskContext(user_id="u", project_id="prj003", requirement="Write a post", working_dir="u/prj003",
                              type="github")
        return Schedule(id="s1", name="s", cron=cron, context=context)

    def test_describe_says_the_frequency_in_words(self):
        self.assertEqual(self.schedule("*/5 * * * *").describe(), "Every 5 minutes")
        self.assertEqual(self.schedule("0 * * * *").describe(), "Every hour")
        self.assertEqual(self.schedule("0 9 * * *").describe(), "Every day at 09:00")
        self.assertEqual(self.schedule("30 8 * * 1").describe(), "Every Monday at 08:30")
        self.assertEqual(self.schedule("0 0 1 * *").describe(), "On schedule 0 0 1 * *")


if __name__ == "__main__":
    unittest.main()
