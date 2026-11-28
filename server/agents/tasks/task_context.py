"""What one task chain works on: the user, the project, the requirement and the project's source.

Its own module, so both TaskManager and AgentRunner (which TaskManager imports) can use it.
"""

from pydantic import BaseModel, Field


class TaskContext(BaseModel):
    user_id: str | None = Field(
        default=None, description="The authenticated user or schedule owner."
    )
    project_id: str = Field(
        description="the unique project id for the current project "
    )
    requirement: str = Field(
        min_length=1,
        description="The requirement for the current project "
    )
    working_dir: str = Field(
        description="The current root working directory."
    )
    type: str = Field(
        default="local", description="The project's source: 'local' or 'github'."
    )
    url: str | None = Field(
        default=None, description="The GitHub repository URL, for a 'github' project."
    )
