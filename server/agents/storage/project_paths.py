"""Where each project's folders are:
- workspace/<user>/projects/<project>: the project's folder (the agents' working copy);
- workspace/<user>/artifacts/<project>: the agents' state for it (assistant_artifact.json,
  architect_artifact.json), outside the project's Git repository.

Older installations had them at workspace/<user>/<project> and workspace/<user>/artifacts/projects/<project>.
At startup, move_project_folders moves them to their places. It also removes the generated compose
files of the old workspace/<user>/artifacts/deployments/ folder (they are in cache/ now, made again
at each start).
"""

import json
import logging
from pathlib import Path

from agents.storage.artifact_paths import user_artifacts_dir


PROJECTS_DIR = "projects"

logger = logging.getLogger(__name__)


def project_working_dir(user_id: str, project_id: str) -> str:
    """The project's folder relative to WORK_ROOT."""
    return f"{user_id}/{PROJECTS_DIR}/{project_id}"


def project_state_dir(work_root: Path, user_id: str, project_id: str) -> Path:
    """The agents' state for the project."""
    return user_artifacts_dir(work_root, user_id) / project_id


def move_project_folders(work_root: Path) -> None:
    """Move each recorded project's folders from their old places to the current ones. Run at
    startup, before any task or deployment uses a folder. A folder that is already moved, missing,
    or a symbolic link is left as it is."""
    for projects_file in sorted(Path(work_root).glob("*/artifacts/projects_artifact.json")):
        user_dir = projects_file.parent.parent
        if user_dir.is_symlink():
            continue
        try:
            project_ids = [project["project_id"] for project in
                           json.loads(projects_file.read_text(encoding="utf-8"))["projects"]]
        except (OSError, ValueError, KeyError, TypeError):
            logger.exception("Cannot read %s, so its project folders were not moved.", projects_file)
            continue
        if PROJECTS_DIR in project_ids:
            # Its folder is workspace/<user>/projects itself: move it by hand, then restart.
            logger.error("Project folders of %s were not moved: a project is named '%s'.",
                         user_dir.name, PROJECTS_DIR)
            continue
        # First, so that a project named "deployments" can have its state folder there.
        remove_old_compose_files(user_dir / "artifacts" / "deployments")
        old_states = user_dir / "artifacts" / PROJECTS_DIR
        for project_id in project_ids:
            # Project IDs are letters and numbers only (validate_project_id); skip anything else.
            if not (isinstance(project_id, str) and project_id.isascii() and project_id.isalnum()):
                continue
            move_folder(user_dir / project_id, user_dir / PROJECTS_DIR / project_id)
            move_folder(old_states / project_id, user_dir / "artifacts" / project_id)
        remove_if_empty(old_states)


def move_folder(old: Path, new: Path) -> None:
    if not old.is_dir() or old.is_symlink():
        return
    if new.exists():
        logger.warning("Did not move %s: %s already exists.", old, new)
        return
    new.parent.mkdir(exist_ok=True)
    old.rename(new)
    logger.info("Moved %s to %s", old, new)


def remove_old_compose_files(folder: Path) -> None:
    """Remove <folder>/<project>/deployment.compose.json, then the folders left empty. Every deployment
    is stopped at startup, so none uses them. Anything else is left as it is."""
    if not folder.is_dir() or folder.is_symlink():
        return
    for project_folder in folder.iterdir():
        if project_folder.is_dir() and not project_folder.is_symlink():
            (project_folder / "deployment.compose.json").unlink(missing_ok=True)
            remove_if_empty(project_folder)
    remove_if_empty(folder)


def remove_if_empty(folder: Path) -> None:
    if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
        folder.rmdir()
