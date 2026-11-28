"""Check, before a GitHub project is created, that the agents will be able to push to it.

Agents push with GITHUB_USERNAME and GITHUB_TOKEN from .env (agent_runner.configure_github_credentials).
This asks GitHub the same question `git push` asks first: the push service's ref list,
https://github.com/<owner>/<repo>.git/info/refs?service=git-receive-pack, with those credentials.
GitHub answers 200 only if they can write to the repository, for classic and fine-grained tokens alike.
Nothing is pushed.
"""

import os
import re

import httpx


# The agents' git credentials cover only github.com (configure_github_credentials).
GITHUB_URL = re.compile(r"https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?")
TIMEOUT_SECONDS = 15


class GitHubAccessError(Exception):
    """The project cannot be created: the message says why. status is the HTTP status to answer with."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def repository_path(url: str) -> str:
    """'<owner>/<repo>' of a https://github.com/<owner>/<repo>[.git] URL."""
    match = GITHUB_URL.fullmatch(url.strip())
    if not match:
        raise GitHubAccessError("Use a GitHub repository URL: https://github.com/<owner>/<repo>.git", 422)
    return f"{match[1]}/{match[2]}"


async def check_push_access(url: str) -> None:
    """Raise GitHubAccessError unless GITHUB_USERNAME and GITHUB_TOKEN can push to the repository."""
    repository = repository_path(url)
    username = os.getenv("GITHUB_USERNAME")
    token = os.getenv("GITHUB_TOKEN")
    if not username or not token:
        raise GitHubAccessError(
            "Set GITHUB_USERNAME and GITHUB_TOKEN on the settings page, so agents can push to GitHub.", 422)

    refs_url = f"https://github.com/{repository}.git/info/refs?service=git-receive-pack"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = await client.get(refs_url, auth=(username, token))
    except httpx.HTTPError as error:
        raise GitHubAccessError(f"Could not reach GitHub to check access to {repository}: {error}", 502) from error

    if response.status_code == 200:
        return
    if response.status_code == 401:
        raise GitHubAccessError(
            f"GitHub rejected the GITHUB_USERNAME and GITHUB_TOKEN in .env ({username}): "
            "the token may be wrong or expired.", 403)
    if response.status_code == 403:
        raise GitHubAccessError(
            f"{username} has no write permission to {repository}: the token can read it but not push to it.", 403)
    if response.status_code == 404:
        raise GitHubAccessError(
            f"{repository} was not found, or the token of {username} has no access to it.", 403)
    raise GitHubAccessError(f"GitHub answered {response.status_code} when checking access to {repository}.", 502)
