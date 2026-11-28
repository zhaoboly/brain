import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agents.storage.cost_manager import INITIAL_BALANCE, TOP_UP_AMOUNT, CostManager
from agents.runner.handoff import Decision
from agents.runner.agent_runner import AgentRunner


class CostManagerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.usage = {"test-model": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}}

    def test_user_usage_and_topups_are_isolated(self):
        alice = CostManager("alice", self.root)
        bob = CostManager("bob", self.root)
        alice.record_cost("assistant", "completed", 1, self.usage)
        self.assertEqual(alice.cost_file, self.root / "alice" / "artifacts" / "cost_artifact.json")
        self.assertEqual(alice.get_current_balance(), INITIAL_BALANCE - 20)
        self.assertEqual(bob.get_current_balance(), INITIAL_BALANCE)
        self.assertEqual(bob.add_to_balance(TOP_UP_AMOUNT), INITIAL_BALANCE + TOP_UP_AMOUNT)
        bob.record_cost("developer", "completed", 2, self.usage)
        self.assertEqual(alice.get_current_balance(), INITIAL_BALANCE - 20)
        self.assertEqual(bob.get_current_balance(), INITIAL_BALANCE + TOP_UP_AMOUNT - 20)
        self.assertEqual(alice.read_cost()["entry_logs"][0]["user_id"], "alice")
        self.assertEqual(bob.read_cost()["entry_logs"][0]["user_id"], "bob")
        self.assertFalse((self.root / "cost_artifact.json").exists())

    def test_existing_user_artifact_is_preserved(self):
        manager = CostManager("alice", self.root)
        manager.cost_file.parent.mkdir(parents=True, exist_ok=True)
        manager.cost_file.write_text(json.dumps({
            "current_balance": 100, "entry_logs": [{"existing": True}], "metadata": "keep",
        }))
        manager.record_cost("architect", "completed", 1, self.usage)
        cost = manager.read_cost()
        self.assertEqual(cost["current_balance"], 80)
        self.assertEqual(cost["entry_logs"][0], {"existing": True})
        self.assertEqual(cost["metadata"], "keep")

    def test_legacy_shared_file_is_untouched(self):
        shared = self.root / "cost_artifact.json"
        shared.write_text('{"current_balance": 123, "entry_logs": []}')
        before = shared.read_text()
        CostManager("alice", self.root).record_cost("assistant", "completed", 1, self.usage)
        self.assertEqual(shared.read_text(), before)

    def test_user_id_cannot_escape_user_directory(self):
        for user_id in [None, "", ".", "..", "../other", "/tmp/other", "a\\b"]:
            with self.subTest(user_id=user_id), self.assertRaises(ValueError):
                CostManager(user_id, self.root)

    def test_agent_invocations_charge_the_supplied_user_including_failures(self):
        runner = AgentRunner.__new__(AgentRunner)
        agent = Mock()
        agent.invoke.return_value = {
            "messages": [SimpleNamespace(text="Done")],
            "structured_response": Decision(task_status="completed", next_agent=None, handoff=""),
        }
        with patch("agents.runner.agent_runner.WORK_ROOT", self.root), \
                patch("agents.runner.agent_runner.create_model"), \
                patch("agents.runner.agent_runner.Sandbox"), \
                patch("agents.runner.agent_runner.create_deep_agent", return_value=agent), \
                patch("agents.runner.agent_runner.get_usage_metadata_callback") as callback:
            callback.return_value.__enter__.return_value.usage_metadata = self.usage
            # These paths contain no user ID: cost ownership comes from context,
            # not from parsing the project path. Each user has separate state.
            runner.run("assistant", "unrelated-project-a", "test", "System", "Task", user_id="alice")
            agent.invoke.side_effect = RuntimeError("model failed")
            with self.assertRaisesRegex(RuntimeError, "model failed"):
                runner.run("developer", "unrelated-project-b", "test", "System", "Task", user_id="bob")
        self.assertEqual(CostManager("alice", self.root).read_cost()["entry_logs"][0]["status"], "completed")
        self.assertEqual(CostManager("bob", self.root).read_cost()["entry_logs"][0]["status"], "failed")


    def test_top_up_is_logged(self):
        alice = CostManager("alice", self.root)
        alice.add_to_balance(TOP_UP_AMOUNT)
        entry = alice.read_cost()["entry_logs"][-1]
        self.assertEqual(entry["action"], "top_up")
        self.assertEqual(entry["amount"], TOP_UP_AMOUNT)
        self.assertEqual(entry["balance_before"], INITIAL_BALANCE)
        self.assertEqual(entry["balance_after"], INITIAL_BALANCE + TOP_UP_AMOUNT)
        self.assertEqual(entry["user_id"], "alice")
