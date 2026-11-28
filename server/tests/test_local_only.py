import unittest
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from main import app


class LocalOnlyTests(unittest.IsolatedAsyncioTestCase):
    """Brain has no login, so main.py answers only to this machine."""

    def client(self, base_url="http://localhost:8080"):
        return AsyncClient(transport=ASGITransport(app=app), base_url=base_url)

    async def test_local_hosts_are_served(self):
        for base_url in ["http://localhost:8080", "http://127.0.0.1:8080"]:
            async with self.client(base_url) as client:
                with self.subTest(base_url=base_url):
                    self.assertEqual((await client.get("/health")).status_code, 200)
                    self.assertEqual((await client.get("/api/user")).json(), {"user_id": "admin"})

    async def test_other_hosts_are_rejected(self):
        # A DNS-rebinding page reaches Brain under its own host name.
        async with self.client("http://attacker.example") as client:
            self.assertEqual((await client.get("/health")).status_code, 400)

    async def test_cross_site_writes_are_rejected(self):
        async with self.client() as client:
            response = await client.post("/tasks", json={}, headers={"origin": "http://attacker.example"})
            self.assertEqual(response.status_code, 403)
            # The dashboard's own requests come from the same origin and pass the check
            # (this empty body then fails validation).
            response = await client.post("/tasks", json={}, headers={"origin": "http://localhost:8080"})
            self.assertEqual(response.status_code, 422)

    async def test_running_projects_cannot_write_to_brain(self):
        # Each project's page is its own origin, http://localhost:<port>, so its scripts cannot
        # make the dashboard's requests.
        async with self.client() as client:
            response = await client.post("/tasks", json={}, headers={"origin": "http://localhost:9001"})
            self.assertEqual(response.status_code, 403)
            response = await client.post("/deployments/start", json={"project_id": "prj003"},
                                         headers={"origin": "http://localhost:9001"})
            self.assertEqual(response.status_code, 403)

    async def test_the_dashboard_and_its_static_files_are_served(self):
        async with self.client() as client:
            with patch("controller.dashboard_controller.needs_setup", return_value=False):
                page = await client.get("/dashboard")
            self.assertIn('<meta name="brain-timezone" content="', page.text)
            self.assertNotIn("{{TIMEZONE}}", page.text)
            for path, content_type in [("/static/dashboard.css", "text/css"), ("/static/dashboard.js", "javascript")]:
                with self.subTest(path=path):
                    response = await client.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(content_type, response.headers["content-type"])
                    self.assertEqual(response.headers["cache-control"], "no-cache")
