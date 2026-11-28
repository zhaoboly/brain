"""Paths for server-owned artifacts. Existing files are never moved."""

from pathlib import Path


def user_artifacts_dir(work_root: Path, user_id: str) -> Path:
    if not user_id or user_id in {".", "..", "artifacts"} or any(c in user_id for c in "/\\\x00"):
        raise ValueError("A valid user ID is required for artifact storage.")
    user_dir = Path(work_root) / user_id
    directory = user_dir / "artifacts"
    if user_dir.is_symlink() or directory.is_symlink():
        raise ValueError("Artifact directories cannot be symbolic links.")
    directory.mkdir(parents=True, exist_ok=True)
    return directory
