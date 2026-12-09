from time_settings import configure_timezone

configure_timezone()

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from auth.auth import current_user
from controller.dashboard_controller import router as dashboard_router
from controller.task_controller import router as task_router
from agents.tasks.task_manager import TaskManager
from agents.tasks.schedule_manager import ScheduleManager
from agents.deployments.deployment_manager import DeploymentError, DeploymentManager
from agents.isolation.sandbox import SandboxError, build_image, remove_leftover_sandboxes
from agents.runner.agent_runner import WORK_ROOT
from agents.storage.project_paths import move_project_folders
from controller.deployment_controller import router as deployment_router
from controller.settings_controller import router as settings_router
import logging
from uvicorn.logging import AccessFormatter
from version import VERSION


def add_access_log_timestamp():
    # Uvicorn's request log ("GET /tasks HTTP/1.1" 200 OK) has no time. Add it at the start of each line.
    formatter = AccessFormatter('%(asctime)s %(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s')
    for handler in logging.getLogger("uvicorn.access").handlers:
        handler.setFormatter(formatter)


async def start_managers(app: FastAPI):
    app.state.taskManager = TaskManager()
    app.state.deploymentManager = DeploymentManager()
    # Agents run their projects through the DeploymentManager (the compose_* tools), on this event loop.
    app.state.taskManager.agent_runner.connect_deployments(app.state.deploymentManager, asyncio.get_running_loop())
    await prepare_sandboxes(app)
    # Before any task starts: no project keeps running across a restart.
    try:
        await app.state.deploymentManager.remove_leftover_projects()
    except (DeploymentError, ValueError) as error:
        logging.getLogger(__name__).warning("Cannot remove leftover projects: %s", error)
    # After the projects' containers are removed and before any task starts: no folder is in use.
    try:
        move_project_folders(WORK_ROOT)
    except OSError as error:
        logging.getLogger(__name__).warning("Cannot move project folders: %s", error)
    app.state.taskManager.start()
    app.state.scheduleManager = ScheduleManager(app.state.taskManager)
    app.state.scheduleManager.start()


async def prepare_sandboxes(app: FastAPI):
    """Remove sandboxes a server stop left behind (before any task starts a new one), and build the
    sandbox image in the background (the first agent run waits for it)."""
    try:
        await asyncio.to_thread(remove_leftover_sandboxes)
    except SandboxError as error:
        logging.getLogger(__name__).warning("Cannot remove leftover sandboxes: %s", error)

    async def build():
        try:
            await asyncio.to_thread(build_image)
        except SandboxError as error:
            logging.getLogger(__name__).error("Cannot build the sandbox image: %s", error)
    app.state.sandboxImageBuild = asyncio.create_task(build())


async def close_managers(app: FastAPI):
    await app.state.deploymentManager.close()
    await app.state.scheduleManager.close()
    await app.state.taskManager.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the task queue, schedules and deployments when the server starts, and stop them when it stops."""
    add_access_log_timestamp()
    await start_managers(app)
    yield
    await close_managers(app)


# The API docs are at /docs.
app = FastAPI(
    title="Brain",
    version=VERSION,
    description="Submit tasks through a web form; AI agents plan and build each task's project.",
    redoc_url=None,  # Only the Swagger UI at /docs
    lifespan=lifespan,
)

# Brain has no login (auth/auth.py) and the server controls the host's Docker.
# Compose publishes it on 127.0.0.1 only. The
# Host check stops other sites from reaching it through DNS rebinding, and the Origin check stops
# a web page on another site from submitting requests to it.
LOCAL_HOSTS = ["localhost", "127.0.0.1"]
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@app.middleware("http")
async def reject_cross_site_requests(request: Request, call_next):
    origin = request.headers.get("origin")
    expected_origin = f"{request.url.scheme}://{request.headers.get('host')}"
    if request.method not in SAFE_METHODS and origin is not None and origin != expected_origin:
        return PlainTextResponse("Cross-site requests are not allowed.", status_code=403)
    return await call_next(request)


app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)


@app.middleware("http")
async def revalidate_static_files(request: Request, call_next):
    # The browser must check for a newer static/ file on every load (a cheap 304 when unchanged),
    # so an edited dashboard.js or dashboard.css shows up at the next reload.
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


# Brain's own log messages (the loggers under agents/, such as an agent run's start and end), in the
# server log with a time, like uvicorn's. Without a handler only warnings would show.
agents_log_handler = logging.StreamHandler()
agents_log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s:     %(message)s"))
agents_logger = logging.getLogger("agents")
agents_logger.setLevel(logging.INFO)
agents_logger.addHandler(agents_log_handler)
agents_logger.propagate = False


@app.get("/")
def root():
    return RedirectResponse("/dashboard", status_code=303)


@app.get("/api/user")
def user(user_id: str = Depends(current_user)):
    return {"user_id": user_id}

@app.get("/health")
def health():
    return {"status": "healthy"}


# Include routers
app.include_router(dashboard_router)
# The pages' CSS and JavaScript (templates/ holds the HTML).
app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")), name="static")
app.include_router(task_router)
app.include_router(deployment_router)
app.include_router(settings_router)
