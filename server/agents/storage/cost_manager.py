import json
import logging
import os
import threading
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from time_settings import TIMEZONE
from agents.runner.models import CACHE_READ_WEIGHTS, OUTPUT_WEIGHT
from agents.storage.artifact_paths import user_artifacts_dir


logger = logging.getLogger(__name__)

# The balance that a new cost file starts with.
INITIAL_BALANCE = 10000000

# The amount that one click on the top-up button on the dashboard adds.
TOP_UP_AMOUNT = 10000000


# The task whose agent step is running. TaskManager sets it around each step, and the agent's
# thread inherits it (asyncio.to_thread copies context variables), so each cost entry names its
# task and the dashboard can show a task's tokens.
current_task_id: ContextVar[str | None] = ContextVar("current_task_id", default=None)


def input_based_total(usage_by_model: dict) -> int:
    """The cost of one agent run in input tokens: what the balance subtracts. Each model's cached
    input tokens (part of its input tokens) and its output tokens count at their price weights."""
    total = 0
    for model, usage in usage_by_model.items():
        cache_reads = usage.get("input_token_details", {}).get("cache_read", 0)
        cache_weight = CACHE_READ_WEIGHTS.get(model, 1)
        total += (usage["input_tokens"] - cache_reads + cache_reads * cache_weight
                  + usage["output_tokens"] * OUTPUT_WEIGHT)
    return round(total)


class CostManager:
    """Track usage and balance in WORK_ROOT/user_id/artifacts/cost_artifact.json."""

    # One lock for all CostManager objects: the agents and the dashboard use different objects
    # but write the same file, and worker threads may write it at the same time.
    lock = threading.Lock()

    def __init__(self, user_id: str, work_root: Path | None = None):
        if not user_id or user_id in {".", ".."} or "/" in user_id or "\\" in user_id:
            raise ValueError("A valid user ID is required for cost tracking.")
        root = Path(work_root) if work_root is not None else Path(
            os.getenv("WORK_ROOT", Path(__file__).resolve().parents[3] / "workspace")
        )
        self.user_id = user_id
        user_dir = root / user_id
        if user_dir.is_symlink():
            raise ValueError("The user directory cannot be a symbolic link.")
        self.cost_file = user_artifacts_dir(root, user_id) / "cost_artifact.json"

    def record_cost(self, agent: str, status: str, seconds: float, usage_by_model: dict) -> None:
        """Collect the usage of one invoke into an entry and add it to the cost file."""
        input_tokens = sum(usage["input_tokens"] for usage in usage_by_model.values())
        output_tokens = sum(usage["output_tokens"] for usage in usage_by_model.values())
        entry = {
            "user_id": self.user_id,
            "task_id": current_task_id.get(),
            "timestamp": datetime.now(TIMEZONE).isoformat(timespec="seconds"),
            "agent": agent,
            "status": status,
            "duration_seconds": round(seconds, 2),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": sum(usage["total_tokens"] for usage in usage_by_model.values()),
            "input_based_total": input_based_total(usage_by_model),
            "models": usage_by_model,
        }
        # A broken cost file must not fail the agent's work.
        try:
            self.add_cost_entry(entry)
        except Exception:
            logger.exception("Could not write %s", self.cost_file)

    def task_totals(self) -> dict[str, dict]:
        """Each task's tokens, summed over its agent runs: {task_id: {"input_tokens", "output_tokens",
        "total_tokens"}}. Entries from before tasks were recorded have no task_id and are left out."""
        totals: dict[str, dict] = {}
        for entry in self.read_cost()["entry_logs"]:
            task_id = entry.get("task_id")
            if not task_id or "total_tokens" not in entry:
                continue
            total = totals.setdefault(task_id, {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})
            for key in total:
                total[key] += entry.get(key, 0)
        return totals

    def get_current_balance(self) -> int:
        """The current_balance in the cost file, or INITIAL_BALANCE if there is no file or no balance yet."""
        # add_cost_entry replaces the file in one step, so a read never sees a half-written file.
        return self.read_cost()["current_balance"]

    def add_cost_entry(self, entry: dict) -> None:
        """Append entry to "entry_logs" and subtract its input_based_total from current_balance."""
        with self.lock:
            cost = self.read_cost()
            cost["entry_logs"].append(entry)
            cost["current_balance"] -= entry["input_based_total"]
            self.write_cost(cost)

    def add_to_balance(self, amount: int) -> int:
        """Add amount to current_balance and log it in "entry_logs". Returns the new balance."""
        with self.lock:
            cost = self.read_cost()
            balance_before = cost["current_balance"]
            cost["current_balance"] += amount
            cost["entry_logs"].append({
                "user_id": self.user_id,
                "timestamp": datetime.now(TIMEZONE).isoformat(timespec="seconds"),
                "action": "top_up",
                "amount": amount,
                "balance_before": balance_before,
                "balance_after": cost["current_balance"],
            })
            self.write_cost(cost)
            return cost["current_balance"]

    def read_cost(self) -> dict:
        """The cost file's content, or a new cost file's content if there is no file yet."""
        if self.cost_file.exists():
            cost = json.loads(self.cost_file.read_text(encoding="utf-8"))
        else:
            cost = {"current_balance": INITIAL_BALANCE, "entry_logs": []}
        # A cost file from before current_balance existed gets the initial balance.
        cost.setdefault("current_balance", INITIAL_BALANCE)
        cost.setdefault("entry_logs", [])
        return cost

    def write_cost(self, cost: dict) -> None:
        # Write a temporary file first, so a crash never leaves a half-written cost file.
        self.cost_file.parent.mkdir(parents=True, exist_ok=True)
        temp_file = self.cost_file.with_suffix(".tmp")
        temp_file.write_text(json.dumps(cost, indent=2), encoding="utf-8")
        temp_file.replace(self.cost_file)
