"""The dashboard page, /dashboard: projects, task submission, schedules, deployments and the task list.

The page is templates/dashboard.html; its styles and script are static/dashboard.css and
static/dashboard.js, which main.py serves under /static/."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

import env_settings
from time_settings import TIMEZONE_NAME
from version import REPOSITORY_URL, VERSION


router = APIRouter(tags=["Dashboard"])

DASHBOARD_PAGE = Path(__file__).resolve().parents[1] / "templates" / "dashboard.html"


def needs_setup() -> bool:
    """A required setting is missing (a new install: ./start.sh created .env from .env.example)."""
    try:
        return not env_settings.is_complete()
    except env_settings.SettingsError:
        return True


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard():
    if needs_setup():
        return RedirectResponse("/settings", status_code=303)
    page = DASHBOARD_PAGE.read_text(encoding="utf-8")
    for name, value in {"TIMEZONE": TIMEZONE_NAME, "VERSION": VERSION, "REPOSITORY_URL": REPOSITORY_URL}.items():
        page = page.replace("{{" + name + "}}", value)
    return page
