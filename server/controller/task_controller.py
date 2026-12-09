from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from auth.auth import current_user

from agents.storage.cost_manager import TOP_UP_AMOUNT, CostManager
from agents.github.github_access import GitHubAccessError, check_push_access
from agents.storage.project_manager import DESCRIPTION_LENGTH, ProjectManager
from agents.storage.project_paths import project_working_dir
from agents.storage.project_problems import project_problems
from agents.tasks.task_context import TaskContext
from agents.tasks.schedule_manager import Schedule

router = APIRouter(prefix="/tasks", tags=["Tasks"])



def validate_project_id(value: str) -> str:
    # Folder names in workspace/<user>/: Brain's own, and the folder of the projects.
    if value.casefold() in ("artifacts", "cache", "projects"):
        raise ValueError(f"Project ID '{value}' is reserved for Brain's own files.")
    if not value.isascii() or not value.isalnum():
        raise ValueError("Project ID must contain only letters (A-Z, a-z) and numbers (0-9).")
    return value


# Projects are GitHub repositories, created through the dashboard's New Project dialog.
PROJECT_TYPES = ("github",)


def validate_project_type(value: str) -> str:
    if value not in PROJECT_TYPES:
        raise ValueError("Project type must be 'github'.")
    return value


def find_project(user_id: str, project_id: str) -> dict:
    """The project's stored record. Raises 404 for a project that was never created."""
    projects = ProjectManager(user_id).list_projects()
    project = next((item for item in projects if item["project_id"] == project_id), None)
    if project is None:
        raise HTTPException(404, f"Project '{project_id}' does not exist: create it with New Project first.")
    return project


class NewProjectRequest(BaseModel):
    project_id: str = Field(min_length=1)
    type: str
    url: str
    # The agents push to review branches that Brain names, and the user merges them with pull
    # requests (agents/github/review_branches.py). False: they push the default branch.
    review_branches: bool = False

    @field_validator("project_id")
    @classmethod
    def check_project_id(cls, value: str) -> str:
        return validate_project_id(value)

    @field_validator("type")
    @classmethod
    def check_type(cls, value: str) -> str:
        return validate_project_type(value)


class TaskRequest(BaseModel):
    project_id: str = Field(min_length=1)
    requirement: str = Field(min_length=1)

    @field_validator("project_id")
    @classmethod
    def check_project_id(cls, value: str) -> str:
        return validate_project_id(value)

    @field_validator("requirement")
    @classmethod
    def check_requirement(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Nothing to submit: write a requirement first.")
        return value

    def to_context(self, user_id: str, project: dict) -> TaskContext:
        return TaskContext(
            user_id=user_id, project_id=self.project_id, requirement=self.requirement,
            working_dir=project_working_dir(user_id, self.project_id), type=project["type"], url=project["url"],
        )


class ProjectDescriptionRequest(BaseModel):
    # One line, as the project card shows it. Empty clears it.
    description: str = Field(max_length=DESCRIPTION_LENGTH)


class ScheduleTaskRequest(TaskRequest):
    cron: str = "*/10 * * * *"

    @field_validator("cron")
    @classmethod
    def validate_cron(cls, value: str) -> str:
        return Schedule.validate_cron(value)


@router.post("/projects", status_code=201)
async def create_project(body: NewProjectRequest, user_id: str = Depends(current_user)):
    projects = ProjectManager(user_id)
    if any(project["project_id"] == body.project_id for project in projects.list_projects()):
        raise HTTPException(409, f"Project '{body.project_id}' already exists.")
    if body.type == "github":
        # Agents commit and push every completed task, so reject a repository they cannot push to.
        try:
            await check_push_access(body.url)
        except GitHubAccessError as error:
            raise HTTPException(error.status, str(error)) from error
    projects.add_project(body.project_id, "", body.type, body.url, body.review_branches)
    return find_project(user_id, body.project_id)


@router.post("", status_code=202)
async def create_task(body: TaskRequest, request: Request, user_id: str = Depends(current_user)):
    project = find_project(user_id, body.project_id)
    ProjectManager(user_id).add_project(body.project_id, body.requirement, project["type"], project["url"])
    return request.app.state.taskManager.submit(body.to_context(user_id, project))


@router.get("")
async def list_tasks(request: Request, user_id: str = Depends(current_user)):
    return [task for task in request.app.state.taskManager.tasks.values()
            if task["context"].user_id == user_id]


# These routes must come before "/{task_id}", or "projects", "balance" and "form" are read as task IDs.
@router.get("/projects")
async def list_projects(user_id: str = Depends(current_user)):
    return ProjectManager(user_id).list_projects()


@router.patch("/projects/{project_id}")
async def update_project_description(project_id: str, body: ProjectDescriptionRequest,
                                     user_id: str = Depends(current_user)):
    try:
        return ProjectManager(user_id).set_description(project_id, body.description)
    except KeyError:
        raise HTTPException(404, f"Project '{project_id}' not found.") from None


@router.get("/balance")
async def get_balance(user_id: str = Depends(current_user)):
    return {"current_balance": CostManager(user_id).get_current_balance()}


@router.post("/balance/top-up")
async def top_up_balance(request: Request, user_id: str = Depends(current_user)):
    balance = CostManager(user_id).add_to_balance(TOP_UP_AMOUNT)
    # A positive balance resumes the tasks that were paused by a negative balance.
    request.app.state.taskManager.resume(user_id)
    return {"current_balance": balance}


@router.post("/schedules", status_code=201)
async def create_schedule(body: ScheduleTaskRequest, request: Request, user_id: str = Depends(current_user)):
    project = find_project(user_id, body.project_id)
    context = body.to_context(user_id, project)
    try:
        schedule = request.app.state.scheduleManager.create_schedule(context, cron=body.cron)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    ProjectManager(user_id).add_project(body.project_id, body.requirement, project["type"], project["url"])
    return schedule


@router.get("/schedules")
async def list_schedules(request: Request, user_id: str = Depends(current_user)):
    return request.app.state.scheduleManager.list_schedules(user_id)


@router.delete("/schedules/{schedule_id}", status_code=204)
async def delete_schedule(schedule_id: str, request: Request, user_id: str = Depends(current_user)):
    try:
        deleted = request.app.state.scheduleManager.delete_schedule(user_id, schedule_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if not deleted:
        raise HTTPException(404, "Schedule not found.")
    return Response(status_code=204)


@router.get("/{task_id}")
async def get_task(task_id: str, request: Request, user_id: str = Depends(current_user)):
    task = request.app.state.taskManager.get(task_id)
    if task["context"].user_id != user_id:
        raise HTTPException(404, "Task not found")
    return task


@router.post("/{task_id}/retry")
async def retry_task(task_id: str, request: Request, user_id: str = Depends(current_user)):
    """Queue a failed task again. 409 if it isn't failed."""
    await get_task(task_id, request, user_id)
    return request.app.state.taskManager.retry(task_id)


@router.get("/{task_id}/details")
async def task_details(task_id: str, request: Request, user_id: str = Depends(current_user)):
    """The task, and the project's blocked and failed items with their log messages: the reason a
    blocked or failed task stopped is usually in them."""
    manager = request.app.state.taskManager
    task = await get_task(task_id, request, user_id)
    return {
        "task": task,
        "problems": project_problems(manager.work_root, user_id, task["context"].project_id),
    }
