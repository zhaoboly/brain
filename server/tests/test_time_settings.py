import importlib
import os
import time
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from agents.storage.cost_manager import CostManager
import time_settings
from time_settings import TIMEZONE, TIMEZONE_NAME, configure_timezone


class TimeSettingsTests(unittest.TestCase):
    def test_local_process_time_uses_the_server_timezone(self):
        previous = os.environ.get("TZ")
        try:
            configure_timezone()
            self.assertEqual(os.environ["TZ"], TIMEZONE_NAME)
            for date in [datetime(2026, 1, 1, 12, tzinfo=TIMEZONE), datetime(2026, 7, 1, 12, tzinfo=TIMEZONE)]:
                local = time.localtime(date.timestamp())
                self.assertEqual(local.tm_gmtoff, date.utcoffset().total_seconds())
        finally:
            if previous is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous
            time.tzset()

    def test_timezone_comes_from_the_environment_or_utc(self):
        try:
            with patch.dict(os.environ, {"BRAIN_TIMEZONE": ""}):
                self.assertEqual(importlib.reload(time_settings).TIMEZONE_NAME, "UTC")
            with patch.dict(os.environ, {"BRAIN_TIMEZONE": "Europe/Berlin"}):
                reloaded = importlib.reload(time_settings)
                self.assertEqual(reloaded.TIMEZONE_NAME, "Europe/Berlin")
                self.assertEqual(datetime(2026, 7, 1, 12, tzinfo=reloaded.TIMEZONE).utcoffset().total_seconds(), 7200)
        finally:
            importlib.reload(time_settings)

    def test_cost_entries_have_timezone_offsets(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = CostManager("test-user", work_root=Path(directory))
            with patch.object(manager, "add_cost_entry") as save:
                manager.record_cost("assistant", "completed", 1, {})
        stamp = datetime.fromisoformat(save.call_args.args[0]["timestamp"])
        self.assertEqual(stamp.utcoffset(), stamp.astimezone(TIMEZONE).utcoffset())
