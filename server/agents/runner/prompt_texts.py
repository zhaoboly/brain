from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "harness" / "prompts"

ARTIFACT_PATH_INSTRUCTIONS = """
Filesystem tools use a virtual project root at `/` for source code.
Workflow artifacts use `/artifacts/assistant_artifact.json` and
`/artifacts/architect_artifact.json`. This namespace is routed to the external
directory `{artifact_path}` and is reserved for workflow state.
Shell commands run in `{work_path}` and use physical filesystem paths.
For shell operations on artifacts, use the quoted directory {artifact_shell_dir}.
Do not use virtual `/artifacts/` paths in shell commands, or physical paths with file tools.
Do not commit workflow artifacts to Git.

"""

# The developer's task prompt: each run is one step, after the earlier steps' work.
STEP_PROMPT = """

Your previous work is in the filesystem. Check what exists and keep building.

TASK:
{task}
"""

# The architectural principles, shared by the architect (planning) and the developer (coding).
rules_architecture = (PROMPTS_DIR / "rules_architecture.txt").read_text()
prompt_architect = (PROMPTS_DIR / "prompt_architect.txt").read_text().replace("{rules_architecture}", rules_architecture)
prompt_developer = (PROMPTS_DIR / "prompt_developer.txt").read_text().replace("{rules_architecture}", rules_architecture)
prompt_assistant = (PROMPTS_DIR / "prompt_assistant.txt").read_text()
rules_coding = (PROMPTS_DIR / "rules_coding.txt").read_text()
