import os
import unittest
from unittest.mock import patch

from agents.runner.models import MODEL_MAX_RETRIES, ModelNotConfigured, agent_model_name, create_model


class ModelTests(unittest.TestCase):
    def model_name(self, **environment):
        with patch.dict(os.environ, environment, clear=True):
            return agent_model_name()

    def test_either_api_key_is_enough(self):
        self.assertEqual(self.model_name(OPENAI_API_KEY="sk"), "openai:gpt-6-luna")
        self.assertEqual(self.model_name(ANTHROPIC_API_KEY="sk"), "anthropic:claude-opus-5-5")
        # With both keys, OpenAI.
        self.assertEqual(self.model_name(OPENAI_API_KEY="a", ANTHROPIC_API_KEY="b"), "openai:gpt-6-luna")

    def test_models_are_fixed(self):
        # A model setting in the environment does not change the model.
        self.assertEqual(self.model_name(OPENAI_API_KEY="sk", OPENAI_MODEL="gpt-6-astra"), "openai:gpt-6-luna")

    def test_no_api_key_says_where_to_set_one(self):
        with self.assertRaisesRegex(ModelNotConfigured, "settings page"):
            self.model_name(OPENAI_MODEL="gpt-6-luna")

    def test_claude_streams_and_both_retry_longer(self):
        with patch("agents.runner.models.init_chat_model") as init:
            create_model("anthropic:claude-opus-5-5")
            init.assert_called_once_with("anthropic:claude-opus-5-5", streaming=True, max_retries=MODEL_MAX_RETRIES)
            init.reset_mock()
            create_model("openai:gpt-6-luna")
            init.assert_called_once_with("openai:gpt-6-luna", max_retries=MODEL_MAX_RETRIES)
        self.assertGreater(MODEL_MAX_RETRIES, 2)  # more than the SDKs' default


if __name__ == "__main__":
    unittest.main()
