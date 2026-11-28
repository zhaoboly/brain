from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from auth.auth import current_user
from controller.task_controller import validate_project_id
from agents.deployments.deployment_manager import DeploymentError


router = APIRouter(tags=["Deployments"])


class DeploymentRequest(BaseModel):
    project_id: str
    port: int | None = Field(
        default=None, ge=9001, le=65535,
        description="The port on this machine (http://localhost:<port>/); allocated automatically when omitted.",
    )

    @field_validator("project_id")
    @classmethod
    def check_project_id(cls, value: str) -> str:
        return validate_project_id(value)


@router.get("/deployments/{project_id}")
async def deployment_status(project_id: str, request: Request, user_id: str = Depends(current_user)):
    try:
        return request.app.state.deploymentManager.status(user_id, project_id)
    except DeploymentError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/deployments/start")
async def start_deployment(body: DeploymentRequest, request: Request, user_id: str = Depends(current_user)):
    try:
        return await request.app.state.deploymentManager.start(user_id, body.project_id, body.port)
    except DeploymentError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/deployments/stop")
async def stop_deployment(body: DeploymentRequest, request: Request, user_id: str = Depends(current_user)):
    try:
        return await request.app.state.deploymentManager.stop(user_id, body.project_id)
    except DeploymentError as error:
        raise HTTPException(409, str(error)) from error
