import unittest
from unittest.mock import patch

from agents.runner.agent_runner import AgentRunner, mark_requirement
from agents.tasks.task_context import TaskContext
from agents.tasks.task_manager import INTERRUPTED_NOTE


class MarkRequirementTests(unittest.TestCase):
    def test_only_the_users_requirement_is_between_the_markers(self):
        requirement = "create a new blog entry from today's top news."
        prompt = INTERRUPTED_NOTE + "\n\n" + requirement
        self.assertEqual(mark_requirement(prompt, requirement),
                         INTERRUPTED_NOTE + "\n\n<requirement>\n" + requirement + "\n</requirement>")

    def test_the_assistant_gets_the_marked_requirement(self):
        context = TaskContext(user_id="alice", project_id="blog", requirement="Add a post",
                              working_dir="alice/projects/blog", type="github")
        runner = AgentRunner.__new__(AgentRunner)
        # No API key needed: the model name is fixed here, as CI has no key.
        with patch.object(AgentRunner, "run") as run, \
                patch.object(AgentRunner, "github_project", return_value={}), \
                patch("agents.runner.agent_runner.agent_model_name", return_value="openai:test"):
            runner.run_assistant(context, "Add a post")
        self.assertEqual(run.call_args.args[4], "<requirement>\nAdd a post\n</requirement>")


if __name__ == "__main__":
    unittest.main()
