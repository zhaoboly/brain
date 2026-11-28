"""The server's time zone, for timestamps, schedules and local process time.

BRAIN_TIMEZONE is an IANA name such as "Europe/Berlin". ./start.sh detects it from the machine; the
settings page only shows it. Without it, the server uses UTC.
"""

import os
import time
from zoneinfo import ZoneInfo


TIMEZONE_NAME = os.getenv("BRAIN_TIMEZONE") or "UTC"
TIMEZONE = ZoneInfo(TIMEZONE_NAME)


def configure_timezone():
    """Use TIMEZONE for this process's local time too (log lines, and the agents' shells)."""
    os.environ["TZ"] = TIMEZONE_NAME
    if hasattr(time, "tzset"):
        time.tzset()
