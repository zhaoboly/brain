import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import env_settings
from time_settings import TIMEZONE_NAME
from controller.settings_controller import router as settings_router
from main import app as brain_app


ENV_TEXT = """#provide environment setting

OPENAI_API_KEY=sk-old
ANTHROPIC_API_KEY=

# GitHub
GITHUB_USERNAME=someone
GITHUB_TOKEN="ghp old"
EXTRA_FLAG=on # a comment
# BRAIN_TIMEZONE=America/Toronto
"""


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.env_file = Path(directory.name) / ".env"
        self.env_file.write_text(ENV_TEXT, encoding="utf-8")
        for patcher in [
            patch.object(env_settings, "ENV_FILE", self.env_file),
            patch.dict(os.environ, {}),  # the saves below change os.environ
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.app = FastAPI()
        self.app.include_router(settings_router)
        self.app.state.taskManager = MagicMock()

    def client(self):
        return AsyncClient(transport=ASGITransport(app=self.app), base_url="http://localhost:8080")

    def by_name(self, settings):
        return {setting["name"]: setting for setting in settings}

    async def test_secret_values_never_leave_the_server(self):
        async with self.client() as client:
            response = await client.get("/api/settings")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("sk-old", response.text)
        self.assertNotIn("ghp old", response.text)
        settings = self.by_name(response.json()["settings"])
        self.assertEqual(settings["OPENAI_API_KEY"], {
            "name": "OPENAI_API_KEY", "value": None, "secret": True, "set": True,
            "description": env_settings.KNOWN_SETTINGS["OPENAI_API_KEY"].description, "applies_now": True,
            "read_only": False, "required": True,
        })
        # The fixed models follow their keys, read-only.
        names = [setting["name"] for setting in response.json()["settings"]]
        self.assertEqual(names[:4], ["OPENAI_API_KEY", "OPENAI_MODEL", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"])
        self.assertEqual(settings["OPENAI_MODEL"]["value"], "gpt-6-luna")
        self.assertTrue(settings["ANTHROPIC_MODEL"]["read_only"])
        self.assertFalse(settings["ANTHROPIC_API_KEY"]["set"])
        self.assertEqual(settings["GITHUB_USERNAME"]["value"], "someone")
        self.assertEqual(settings["EXTRA_FLAG"]["value"], "on")
        # Fixed: listed read-only, whatever the file says (here only a comment).
        self.assertEqual(settings["BRAIN_TIMEZONE"]["value"], TIMEZONE_NAME)
        self.assertTrue(settings["BRAIN_TIMEZONE"]["read_only"])

    async def test_save_keeps_comments_and_order_and_applies_keys(self):
        async with self.client() as client:
            response = await client.put("/api/settings", json={"values": {
                "OPENAI_API_KEY": "sk-new", "GITHUB_TOKEN": "ghp-new", "EXTRA_FLAG": "a b",
            }})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["restart_needed"], ["EXTRA_FLAG"])
        self.assertEqual(self.env_file.read_text(encoding="utf-8"), """#provide environment setting

OPENAI_API_KEY=sk-new
ANTHROPIC_API_KEY=

# GitHub
GITHUB_USERNAME=someone
GITHUB_TOKEN=ghp-new
EXTRA_FLAG='a b'
# BRAIN_TIMEZONE=America/Toronto
""")
        self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-new")
        self.assertEqual(os.environ["GITHUB_TOKEN"], "ghp-new")
        self.app.state.taskManager.agent_runner.configure_github_credentials.assert_called_once()

    async def test_new_names_and_bad_values_are_rejected(self):
        cases = {
            "OPENAI_BASE_URL": "https://attacker.example",  # not in .env: would send the keys away
            "EXTRA_FLAG": "one\nOPENAI_BASE_URL=https://attacker.example",
            "BRAIN_TIMEZONE": "Europe/Berlin",  # fixed, like the models
            "OPENAI_MODEL": "gpt-6-astra",  # the models are fixed
        }
        async with self.client() as client:
            for name, value in cases.items():
                with self.subTest(name=name):
                    response = await client.put("/api/settings", json={"values": {name: value}})
                    self.assertEqual(response.status_code, 422)
        self.assertEqual(self.env_file.read_text(encoding="utf-8"), ENV_TEXT)

    async def test_required_settings_cannot_be_left_empty(self):
        cases = [
            ({"GITHUB_TOKEN": ""}, "Required: GITHUB_TOKEN."),
            ({"GITHUB_USERNAME": " "}, "Required: GITHUB_USERNAME."),
            # The only API key: the other one is empty in ENV_TEXT.
            ({"OPENAI_API_KEY": ""}, "Required: OPENAI_API_KEY or ANTHROPIC_API_KEY."),
        ]
        async with self.client() as client:
            for values, detail in cases:
                with self.subTest(values=values):
                    response = await client.put("/api/settings", json={"values": values})
                    self.assertEqual((response.status_code, response.json()["detail"]), (422, detail))
            self.assertEqual(self.env_file.read_text(encoding="utf-8"), ENV_TEXT)
            # Either API key is enough: switching from OpenAI to Anthropic is allowed.
            response = await client.put("/api/settings", json={"values": {
                "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "sk-ant"}})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["complete"])
            listed = self.by_name(response.json()["settings"])
            self.assertTrue(listed["GITHUB_TOKEN"]["required"])
            self.assertFalse(listed["EXTRA_FLAG"]["required"])

    async def test_missing_file_explains_how_to_mount_it(self):
        self.env_file.unlink()
        async with self.client() as client:
            response = await client.get("/api/settings")
        self.assertEqual(response.status_code, 409)
        self.assertIn("./start.sh", response.json()["detail"])

    async def test_dashboard_opens_settings_until_an_api_key_is_set(self):
        from controller.dashboard_controller import router as dashboard_router
        self.app.include_router(dashboard_router)
        github = "GITHUB_USERNAME=someone\nGITHUB_TOKEN=ghp\n"
        self.env_file.write_text("OPENAI_API_KEY=\nANTHROPIC_API_KEY=\n" + github, encoding="utf-8")
        async with self.client() as client:
            response = await client.get("/dashboard", follow_redirects=False)
            self.assertEqual((response.status_code, response.headers["location"]), (303, "/settings"))
            self.env_file.unlink()  # no settings file at all
            response = await client.get("/dashboard", follow_redirects=False)
            self.assertEqual(response.headers["location"], "/settings")
            self.env_file.write_text("ANTHROPIC_API_KEY=sk-ant\n", encoding="utf-8")  # no GitHub login
            response = await client.get("/dashboard", follow_redirects=False)
            self.assertEqual(response.headers["location"], "/settings")
            self.env_file.write_text("ANTHROPIC_API_KEY=sk-ant\n" + github, encoding="utf-8")
            self.assertEqual((await client.get("/dashboard", follow_redirects=False)).status_code, 200)

    def test_values_round_trip_through_the_file(self):
        values = ["plain-value_1.2:3", "with space", "it's", "a$b", 'say "hi" #now']
        for value in values:
            with self.subTest(value=value):
                line = env_settings.format_value(value)
                self.assertEqual(env_settings.parse_value(line), value)
        with self.assertRaises(env_settings.SettingsError):
            env_settings.format_value("it's $HOME")

    async def test_settings_writes_from_other_sites_are_rejected(self):
        async with AsyncClient(transport=ASGITransport(app=brain_app), base_url="http://localhost:8080") as client:
            response = await client.put("/api/settings", json={"values": {}},
                                        headers={"origin": "http://attacker.example"})
            self.assertEqual(response.status_code, 403)
            self.assertEqual((await client.get("/settings")).status_code, 200)


if __name__ == "__main__":
    unittest.main()
