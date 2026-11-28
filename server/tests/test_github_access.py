import os
import unittest
from unittest.mock import patch

import httpx

from agents.github.github_access import GitHubAccessError, check_push_access, repository_path


CREDENTIALS = {"GITHUB_USERNAME": "octocat", "GITHUB_TOKEN": "ghp_test"}


class GitHubAccessTests(unittest.IsolatedAsyncioTestCase):
    async def check(self, status, url="https://github.com/org/repo.git", environment=CREDENTIALS):
        """Run check_push_access against a fake GitHub that answers status; returns its requests."""
        requests = []

        def github(request):
            requests.append(request)
            if isinstance(status, Exception):
                raise status
            return httpx.Response(status)

        real_client = httpx.AsyncClient
        with patch.dict(os.environ, environment, clear=False), \
                patch("agents.github.github_access.httpx.AsyncClient",
                      side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(github), **kwargs)):
            await check_push_access(url)
        return requests

    async def test_write_access_passes_and_asks_like_git_push(self):
        requests = await self.check(200)
        self.assertEqual(str(requests[0].url), "https://github.com/org/repo.git/info/refs?service=git-receive-pack")
        # Basic auth with the username and token, as git sends them.
        self.assertEqual(requests[0].headers["authorization"], httpx.BasicAuth("octocat", "ghp_test")._auth_header)

    async def test_no_write_permission_or_no_access_is_rejected(self):
        for status, words in [(403, "no write permission"), (404, "not found"), (401, "rejected")]:
            with self.subTest(status=status), self.assertRaisesRegex(GitHubAccessError, words) as caught:
                await self.check(status)
            self.assertEqual(caught.exception.status, 403)

    async def test_missing_credentials_are_reported_without_asking_github(self):
        with patch.dict(os.environ, {"GITHUB_USERNAME": "", "GITHUB_TOKEN": ""}):
            with self.assertRaisesRegex(GitHubAccessError, "GITHUB_TOKEN") as caught:
                await check_push_access("https://github.com/org/repo.git")
        self.assertEqual(caught.exception.status, 422)

    async def test_github_unreachable(self):
        with self.assertRaisesRegex(GitHubAccessError, "Could not reach GitHub") as caught:
            await self.check(httpx.ConnectError("no network"))
        self.assertEqual(caught.exception.status, 502)

    def test_only_github_https_urls_are_accepted(self):
        for url in ["https://github.com/org/repo.git", "https://github.com/org/repo", "https://github.com/org/my.repo/"]:
            with self.subTest(url=url):
                self.assertIn(repository_path(url), ["org/repo", "org/my.repo"])
        for url in ["git@github.com:org/repo.git", "https://gitlab.com/org/repo.git", "https://github.com/org",
                    "https://github.com/org/repo/tree/main"]:
            with self.subTest(url=url), self.assertRaises(GitHubAccessError):
                repository_path(url)
