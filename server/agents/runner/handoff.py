from typing import Literal

from pydantic import BaseModel, Field


AgentName = Literal["architect", "developer", "assistant"]
TaskStatus = Literal["completed", "failed", "blocked"]


class Decision(BaseModel):
    task_status: TaskStatus = Field(
        description="The outcome of the task you just worked on. Match the status you assigned it "
        "in the artifact file (for example the Final status table), if your instructions have one. "
        "Otherwise, use 'completed' if you finished without error."
    )
    next_agent: AgentName | None = Field(
        description="Agent name to hand off to, or null when finished."
    )
    handoff: str = Field(
        description="Instructions and context for the next agent; empty if finished."
    )

# Who may work after each agent. TaskManager.run_task rejects any other handoff, whatever the model
# returns: assistant -> architect -> developer -> developer (the next task), and developer ->
# architect to repair a failed task.
ALLOWED_HANDOFFS: dict[AgentName, tuple[AgentName, ...]] = {
    "assistant": ("architect",),
    "architect": ("developer",),
    "developer": ("developer", "architect"),
}

AGENT_ROLES: dict[AgentName, str] = {
    "assistant": "understands the user's request.",
    "architect": "plans the work.",
    "developer": "implements the work.",
}


def handoff_rules(agent: AgentName) -> str:
    """The rules each agent gets after its task. They name only the agents it may hand off to."""
    choices = "\n".join(f"- {name}: {AGENT_ROLES[name]}" for name in ALLOWED_HANDOFFS[agent])
    return f"""
Report task_status: the status you assigned the task you worked on (completed, failed, or blocked).
When you stop, choose who works next, only from:
{choices}
Return next_agent and handoff when delegating.
Include all necessary context in the handoff.
Return next_agent=null when finished.
Do not claim actions you have not performed.
"""
