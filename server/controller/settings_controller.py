"""The settings page, /settings, and its API: the settings in the project's .env file (env_settings.py).

Agents' sandboxes can reach this port with a forged Host header, as the server sees their requests
from the same address as the browser's. So GET never returns secret values, and PUT changes only
known settings and those already in .env (env_settings.py).
"""

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import env_settings
from env_settings import SettingsError


router = APIRouter(tags=["Settings"])

SETTINGS_PAGE = Path(__file__).resolve().parents[1] / "templates" / "settings.html"
GITHUB_SETTINGS = {"GITHUB_USERNAME", "GITHUB_TOKEN"}


class SettingsChange(BaseModel):
    # Name → new value; an empty value clears the setting. Settings left out stay as they are.
    values: dict[str, str]


@router.get("/settings", response_class=HTMLResponse)
async def settings_page():
    return SETTINGS_PAGE.read_text(encoding="utf-8")


@router.get("/api/settings")
async def get_settings():
    try:
        return {"settings": env_settings.list_settings(), "complete": env_settings.is_complete()}
    except SettingsError as error:
        raise HTTPException(409, str(error)) from error


@router.put("/api/settings")
async def save_settings(body: SettingsChange, request: Request):
    try:
        restart_needed = await asyncio.to_thread(env_settings.save_settings, body.values)
    except SettingsError as error:
        raise HTTPException(422, str(error)) from error
    if GITHUB_SETTINGS & body.values.keys():
        await asyncio.to_thread(request.app.state.taskManager.agent_runner.configure_github_credentials)
    return {
        "settings": env_settings.list_settings(),
        "complete": env_settings.is_complete(),
        "restart_needed": restart_needed,
    }
