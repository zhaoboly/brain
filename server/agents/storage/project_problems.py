"""The blocked and failed items in a project's records, to explain a blocked or failed task.

Agents keep the project's requirements in assistant_artifact.json and the planned tasks in
architect_artifact.json (<work_root>/<user_id>/artifacts/projects/<project_id>/). An item that is
blocked or failed carries the reason in its log messages, written by the agent that stopped.
"""

import json
from pathlib import Path

from agents.storage.artifact_paths import user_artifacts_dir


RECORD_FILES = {
    "assistant_artifact.json": "Requirement",
    "architect_artifact.json": "Task",
}
PROBLEM_STATUSES = ("blocked", "failed")
LAST_LOGS = 3
MESSAGE_LENGTH = 4000


def project_problems(work_root: Path, user_id: str, project_id: str) -> list[dict]:
    """Each blocked or failed item, with its title and last log messages, newest log last."""
    project_dir = user_artifacts_dir(work_root, user_id) / "projects" / project_id
    problems = []
    for file_name, kind in RECORD_FILES.items():
        for item in read_items(project_dir / file_name):
            if item.get("status") not in PROBLEM_STATUSES:
                continue
            problems.append({
                "kind": kind,
                "id": str(item.get("id", "")),
                "title": str(item.get("title") or item.get("description") or ""),
                "status": item["status"],
                "logs": [log_entry(log) for log in (item.get("logs") or [])[-LAST_LOGS:]],
            })
    return problems


def read_items(path: Path) -> list[dict]:
    # Agents write these files; one that is missing or broken has no items to show.
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = records.get("tasks") if isinstance(records, dict) else None
    return [item for item in items or [] if isinstance(item, dict)]


def log_entry(log) -> dict:
    if not isinstance(log, dict):
        return {"timestamp": "", "agent": "", "message": str(log)[:MESSAGE_LENGTH]}
    return {
        "timestamp": str(log.get("timestamp", "")),
        "agent": str(log.get("agent", "")),
        "message": str(log.get("message", ""))[:MESSAGE_LENGTH],
    }
