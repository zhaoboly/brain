"""Which model the agents use: OpenAI or Anthropic, whichever has an API key in .env.

Only one of OPENAI_API_KEY and ANTHROPIC_API_KEY is required. With both, OpenAI is used. The keys
are read at each agent run, so a change on the settings page (env_settings.py) applies to the next
run. The models are fixed here; the settings page shows them but cannot change them.
"""

import os

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel


OPENAI_MODEL = "gpt-6-luna"  # "gpt-6-astra" costs 100 times as much; "gpt-5.6-sol" 40 times
ANTHROPIC_MODEL = "claude-opus-5-5"  # "claude-sonnet-5-5" costs half as much

# Prices relative to an input token, for the balance (agents/storage/cost_manager.py). On both
# models, an output token costs 5 times as much and a cached input token much less: gpt-6-luna
# $0.10 input, $0.01 cached, $0.50 output; claude-opus-5-5 $4, $0.20, $20 per million tokens.
# Update these when a model changes. Another model's cached tokens count as full input tokens.
OUTPUT_WEIGHT = 5
CACHE_READ_WEIGHTS = {OPENAI_MODEL: 0.1, ANTHROPIC_MODEL: 0.05}

# How often the SDK retries a failed model call (a lost connection, a timeout, a rate limit or a server
# error), waiting 0.5 s and then twice as long each time, up to 8 s: about 40 s in all (the default, 2,
# is about 1.5 s). A short network or DNS outage then doesn't fail the agent's step. TaskManager
# requeues a step that still fails with a connection error.
MODEL_MAX_RETRIES = 8


class ModelNotConfigured(RuntimeError):
    pass


def agent_model_name() -> str:
    """The model as "<provider>:<name>", for example "openai:gpt-6-luna"."""
    if os.getenv("OPENAI_API_KEY"):
        return "openai:" + OPENAI_MODEL
    if os.getenv("ANTHROPIC_API_KEY"):
        return "anthropic:" + ANTHROPIC_MODEL
    raise ModelNotConfigured("No API key: set OPENAI_API_KEY or ANTHROPIC_API_KEY on the settings page.")


def create_model(model_name: str) -> BaseChatModel:
    if model_name.startswith("anthropic:"):
        # Claude's default output limit (128K tokens) needs streaming: without it, the Anthropic
        # SDK refuses the request as one that may take longer than 10 minutes.
        return init_chat_model(model_name, streaming=True, max_retries=MODEL_MAX_RETRIES)
    return init_chat_model(model_name, max_retries=MODEL_MAX_RETRIES)
