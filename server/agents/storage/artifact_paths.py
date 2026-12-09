"""Paths for server-owned artifacts. Existing files are never moved."""

from pathlib import Path


# <WORK_ROOT>/system holds what the server shares across users: its logs and lock files. "artifacts"
# was its old name, which older installations still have. Neither is a user's folder.
SERVER_DIR = "system"
SERVER_DIRS = (SERVER_DIR, "artifacts")


def server_dir(work_root: Path) -> Path:
    directory = Path(work_root) / SERVER_DIR
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def user_artifacts_dir(work_root: Path, user_id: str) -> Path:
    if not user_id or user_id in {".", "..", *SERVER_DIRS} or any(c in user_id for c in "/\\\x00"):
        raise ValueError("A valid user ID is required for artifact storage.")
    user_dir = Path(work_root) / user_id
    directory = user_dir / "artifacts"
    if user_dir.is_symlink() or directory.is_symlink():
        raise ValueError("Artifact directories cannot be symbolic links.")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def user_cache_dir(work_root: Path, user_id: str) -> Path:
    """workspace/<user>/cache: what the server makes from GitHub or a project's files (its GitHub
    mirrors and generated compose files). Next to the user's artifacts, not in them: the artifacts
    are records. The sandbox may mount single entries of it, never the folder itself."""
    return user_artifacts_dir(work_root, user_id).parent / "cache"
