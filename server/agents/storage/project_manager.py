import json
import os
import threading
from pathlib import Path
from agents.storage.artifact_paths import user_artifacts_dir


# The longest description that the project card shows.
DESCRIPTION_LENGTH = 160


class ProjectManager:
    """Keep one user's project list in WORK_ROOT/user_id/artifacts/."""

    # One lock for all ProjectManager objects, because requests use different objects but write the same file.
    lock = threading.Lock()

    def __init__(self, user_id: str, work_root: Path | None = None):
        if not user_id or user_id in {".", ".."} or "/" in user_id or "\\" in user_id:
            raise ValueError("A valid user ID is required for the project list.")
        root = Path(work_root) if work_root is not None else Path(
            os.getenv("WORK_ROOT", Path(__file__).resolve().parents[3] / "workspace")
        )
        self.user_dir = root / user_id
        if self.user_dir.is_symlink():
            raise ValueError("The user directory cannot be a symbolic link.")
        self.projects_file = user_artifacts_dir(root, user_id) / "projects_artifact.json"

    def list_projects(self) -> list[dict]:
        """The user's projects, as recorded by add_project."""
        with self.lock:
            return self.read_projects()["projects"]

    def add_project(self, project_id: str, description: str, type: str, url: str | None,
                    review_branches: bool = False) -> None:
        """Add a new project, or backfill an existing one's description once its first task runs.
        A known project keeps its existing description (once set), type, url and review_branches.
        With review_branches, its agents push to review branches that Brain names
        (agents/github/review_branches.py), not to the repository's default branch."""
        with self.lock:
            artifact = self.read_projects()
            existing = next((project for project in artifact["projects"]
                              if project["project_id"] == project_id), None)
            if existing is not None:
                if not existing.get("description") and description:
                    existing["description"] = shorten(description)
                    self.write_projects(artifact)
                return
            project = {"project_id": project_id, "description": shorten(description), "type": type, "url": url}
            if review_branches:
                project["review_branches"] = True
            artifact["projects"].append(project)
            artifact["projects"].sort(key=lambda project: project["project_id"])
            self.write_projects(artifact)

    def find_project(self, project_id: str) -> dict | None:
        with self.lock:
            return next((project for project in self.read_projects()["projects"]
                         if project["project_id"] == project_id), None)

    def update_project(self, project_id: str, **fields) -> dict:
        """Set fields of a project's record and return it. Raises KeyError if there is no such project."""
        with self.lock:
            artifact = self.read_projects()
            project = next((project for project in artifact["projects"]
                            if project["project_id"] == project_id), None)
            if project is None:
                raise KeyError(project_id)
            project.update(fields)
            self.write_projects(artifact)
            return project

    def set_description(self, project_id: str, description: str) -> dict:
        """Change a project's description (from the dashboard) and return the project.
        Raises KeyError if there is no such project."""
        with self.lock:
            artifact = self.read_projects()
            project = next((project for project in artifact["projects"]
                            if project["project_id"] == project_id), None)
            if project is None:
                raise KeyError(project_id)
            project["description"] = shorten(description)
            self.write_projects(artifact)
            return project

    def read_projects(self) -> dict:
        if self.projects_file.exists():
            artifact = json.loads(self.projects_file.read_text(encoding="utf-8"))
        else:
            artifact = {"projects": []}
        artifact.setdefault("projects", [])
        return artifact

    def write_projects(self, artifact: dict) -> None:
        # Write a temporary file first, so a crash never leaves a half-written file.
        self.user_dir.mkdir(parents=True, exist_ok=True)
        temp_file = self.projects_file.with_suffix(".tmp")
        temp_file.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
        temp_file.replace(self.projects_file)


def shorten(text: str) -> str:
    """The first line of text, cut to DESCRIPTION_LENGTH characters."""
    first_line = text.strip().splitlines()[0] if text.strip() else ""
    if len(first_line) <= DESCRIPTION_LENGTH:
        return first_line
    return first_line[:DESCRIPTION_LENGTH - 1].rstrip() + "…"
