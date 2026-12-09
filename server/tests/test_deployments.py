import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from auth.auth import current_user
from controller.deployment_controller import router
from agents.deployments.deployment_manager import (
    DEPLOYMENT_LIFETIME_SECONDS, PREVIEW_PORT, PREVIEW_SERVICE, DeploymentError, DeploymentManager,
)
from time_settings import TIMEZONE


class DeploymentManagerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.manager = DeploymentManager(self.root)
        self.project = self.root / "alice" / "projects" / "prj003"
        self.project.mkdir(parents=True)
        (self.project / "compose.yaml").write_text("services: {}\n")
        self.config = {
            "services": {"web": {"image": "example", "ports": [{"target": 8056, "published": "8056"}],
                                  "container_name": "hardcoded", "networks": {"default": None}}},
            "networks": {"default": {"name": "project-default"}},
        }
        # Timers can run between the test method and async cleanup, so keep
        # Docker mocked for their entire lifetime as well as inside assertions.
        docker_patch = patch.object(self.manager, "docker", self.docker_mock())
        docker_patch.start()
        self.addCleanup(docker_patch.stop)
        self.addAsyncCleanup(self.manager.close)

    def docker_mock(self):
        async def docker(*args, **kwargs):
            if args[0] == "version":
                return "28.0.0"
            if args[0] == "inspect":
                return "sha256:" + "a" * 64
            if "config" in args:
                return json.dumps(self.config)
            if "ps" in args:
                return "container123\n"
            return ""
        return AsyncMock(side_effect=docker)

    async def test_start_publishes_only_the_web_port_on_this_machine(self):
        docker = self.docker_mock()
        with patch.object(self.manager, "docker", docker), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock) as healthy:
            entry = await self.manager.start("alice", "prj003")
        self.assertEqual(entry["status"], "running")
        self.assertEqual(entry["port"], 9001)
        self.assertEqual(entry["container_port"], 8056)
        self.assertEqual(entry["url"], "http://localhost:9001/")
        self.assertEqual(entry["container_id"], "container123")
        healthy.assert_awaited_once_with(f"{entry['compose_project']}_brain-preview-ingress", PREVIEW_SERVICE, PREVIEW_PORT)
        saved = self.manager.status("alice", "prj003")
        self.assertEqual(saved, entry)
        # In cache/, which the sandbox never mounts as a whole: the agent cannot change it.
        self.assertEqual(Path(entry["compose_file"]), self.root / "alice" / "cache" / "prj003.compose.json")
        generated = json.loads(Path(entry["compose_file"]).read_text())
        web = generated["services"]["web"]
        preview = generated["services"][PREVIEW_SERVICE]
        self.assertEqual(preview["ports"], [
            {"target": PREVIEW_PORT, "published": "9001", "host_ip": "127.0.0.1", "protocol": "tcp"},
        ])
        self.assertNotIn("ports", web)
        self.assertIn("NET_RAW", web["cap_drop"])
        for name in web["networks"]:
            network = generated["networks"][name]
            self.assertTrue(network["internal"])
            self.assertEqual(network["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"], "isolated")
        self.assertNotIn("container_name", web)
        self.assertEqual((self.project / "compose.yaml").read_text(), "services: {}\n")
        self.assertTrue(any("up" in call.args for call in docker.await_args_list))

    async def test_a_port_used_by_another_program_is_skipped(self):
        docker = self.docker_mock()
        mocked = docker.side_effect
        published = []

        async def busy_port(*args, **kwargs):
            if "up" in args:
                config = json.loads(Path(args[args.index("-f") + 1]).read_text())
                port = config["services"][PREVIEW_SERVICE]["ports"][0]["published"]
                published.append(port)
                if port == "9001":
                    raise DeploymentError("Bind for 127.0.0.1:9001 failed: port is already allocated")
            return await mocked(*args, **kwargs)
        docker.side_effect = busy_port
        with patch.object(self.manager, "docker", docker), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            entry = await self.manager.start("alice", "prj003")
        self.assertEqual(published, ["9001", "9002"])
        self.assertEqual(entry["url"], "http://localhost:9002/")
        self.assertEqual(self.manager.status("alice", "prj003")["port"], 9002)

    async def test_a_requested_port_used_by_another_program_is_an_error(self):
        docker = self.docker_mock()
        mocked = docker.side_effect

        async def busy_port(*args, **kwargs):
            if "up" in args:
                raise DeploymentError("listen tcp 127.0.0.1:9005: bind: address already in use")
            return await mocked(*args, **kwargs)
        docker.side_effect = busy_port
        with patch.object(self.manager, "docker", docker), \
                self.assertRaisesRegex(DeploymentError, "Port 9005 is already used by another program"):
            await self.manager.start("alice", "prj003", port=9005)

    async def test_the_health_check_runs_on_the_projects_network(self):
        with patch("agents.deployments.deployment_manager.build_image"), \
                patch.object(self.manager, "docker", new_callable=AsyncMock) as docker:
            await self.manager.healthy("project-default", "web", 8056)
            arguments = docker.await_args.args
            self.assertEqual(arguments[:3], ("run", "--rm", "--network"))
            self.assertEqual(arguments[3], "project-default")
            self.assertIn("URL=http://web:8056/", arguments)
            self.assertIn("ALL", arguments)
            docker.side_effect = DeploymentError("exit 1")
            with self.assertRaisesRegex(DeploymentError, "did not become healthy"):
                await self.manager.healthy("project-default", "web", 8056)

    async def test_failure_records_failed_and_cleans_partial_deployment(self):
        docker = self.docker_mock()
        with patch.object(self.manager, "docker", docker), \
                patch.object(self.manager, "healthy", side_effect=DeploymentError("unhealthy")):
            with self.assertRaisesRegex(DeploymentError, "unhealthy"):
                await self.manager.start("alice", "prj003")
        self.assertEqual(self.manager.status("alice", "prj003")["status"], "failed")
        self.assertFalse(self.manager.expiry_tasks)
        self.assertTrue(any("down" in call.args for call in docker.await_args_list))

    async def test_stop_keeps_data_and_other_user_records(self):
        for user in ["alice", "bob"]:
            self.manager.record(user, {"project_id": "prj003", "status": "running",
                                       "compose_project": user, "compose_file": "/tmp/example.json"})
        with patch.object(self.manager, "docker", new_callable=AsyncMock) as docker:
            result = await self.manager.stop("alice", "prj003")
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(docker.await_args.args[-1], "stop")
        self.assertEqual(self.manager.status("bob", "prj003")["status"], "running")

    async def test_missing_project_or_compose_is_actionable(self):
        with self.assertRaisesRegex(DeploymentError, "does not exist"):
            await self.manager.start("alice", "missing")
        (self.project / "compose.yaml").unlink()
        with self.assertRaisesRegex(DeploymentError, "compose.yaml"):
            await self.manager.start("alice", "prj003")

    async def test_a_compose_file_with_power_over_the_host_is_not_run(self):
        self.config["services"]["web"]["volumes"] = [{"type": "bind", "source": "/", "target": "/host"}]
        docker = self.docker_mock()
        with patch.object(self.manager, "docker", docker), \
                self.assertRaisesRegex(DeploymentError, "bind mount / is outside the project folder"):
            await self.manager.start("alice", "prj003")
        self.assertFalse(any("up" in call.args for call in docker.await_args_list))
        # The env_file paths are checked in the uninterpolated form.
        self.assertTrue(any("--no-env-resolution" in call.args for call in docker.await_args_list))

    async def test_docker_runs_without_the_api_keys(self):
        manager = DeploymentManager(self.root)
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "secret", "PATH": "/usr/bin"}), \
                patch("agents.deployments.deployment_manager.asyncio.create_subprocess_exec",
                      side_effect=OSError("stop here")) as create:
            with self.assertRaises(DeploymentError):
                await manager.docker("ps")
        environment = create.call_args.kwargs["env"]
        self.assertNotIn("ANTHROPIC_API_KEY", environment)
        self.assertEqual(environment["PATH"], "/usr/bin")

    async def test_a_failed_build_shows_the_failed_steps_output(self):
        docker = self.docker_mock()
        mocked = docker.side_effect

        async def failing_build(*args, **kwargs):
            if "build" in args:
                self.assertEqual(args[1:3], ("--progress", "plain"))
                self.assertTrue(kwargs["output_in_error"])
                raise DeploymentError("#6 FooTest > bar FAILED\nfailed to solve: exit code: 1")
            return await mocked(*args, **kwargs)
        docker.side_effect = failing_build
        with patch.object(self.manager, "docker", docker), \
                self.assertRaisesRegex(DeploymentError, "FooTest > bar FAILED"):
            await self.manager.start("alice", "prj003")
        self.assertFalse(any("up" in call.args for call in docker.await_args_list))
        self.assertEqual(self.manager.status("alice", "prj003")["status"], "failed")

    async def test_docker_errors_can_include_the_output(self):
        # A build step's output (compiler errors, failing tests) goes to stdout, not stderr.
        manager = DeploymentManager(self.root)
        real_exec = asyncio.create_subprocess_exec

        async def failing_command(*args, **kwargs):
            return await real_exec("sh", "-c", "echo test failed; echo summary >&2; exit 1", **kwargs)
        with patch("agents.deployments.deployment_manager.asyncio.create_subprocess_exec", side_effect=failing_command):
            with self.assertRaisesRegex(DeploymentError, "^summary$"):
                await manager.docker("build")
            with self.assertRaisesRegex(DeploymentError, "test failed\nsummary"):
                await manager.docker("build", output_in_error=True)

    async def test_restart_uses_user_artifact(self):
        self.manager.record("alice", {"project_id": "prj003", "status": "running", "url": "http://localhost:9001/"})
        restarted = DeploymentManager(self.root)
        self.assertEqual(restarted.status("alice", "prj003")["status"], "running")
        self.assertEqual(restarted.status("bob", "prj003")["status"], "stopped")

    async def test_a_restart_removes_every_brain_project_and_records_it_stopped(self):
        for user, status in [("alice", "running"), ("bob", "starting"), ("charlie", "stopped")]:
            self.manager.record(user, {"project_id": "prj003", "status": status, "port": 9001,
                                       "compose_project": "brain-0123456789abcdef"})
        broken = self.root / "000broken" / "artifacts"
        broken.mkdir(parents=True)
        (broken / "deployment_artifact.json").write_text("invalid json")
        listing = [{"Name": "brain"}, {"Name": "brain-0123456789abcdef"}, {"Name": "brain-fedcba9876543210"},
                   {"Name": "test2"}, {"Name": "brain-notaproject"}]

        async def docker(*args, **kwargs):
            return json.dumps(listing) if args[:2] == ("compose", "ls") else ""
        with patch.object(self.manager, "docker", AsyncMock(side_effect=docker)) as mocked, \
                self.assertLogs("agents.deployments.deployment_manager", level="WARNING") as logs:
            await self.manager.remove_leftover_projects()
        removed = [call.args[2] for call in mocked.await_args_list if "down" in call.args]
        # Only Brain's project containers: not Brain's own stack, nor projects started outside Brain.
        self.assertEqual(removed, ["brain-0123456789abcdef", "brain-fedcba9876543210"])
        self.assertFalse(any("-v" in call.args for call in mocked.await_args_list))
        for user in ["alice", "bob"]:
            entry = self.manager.status(user, "prj003")
            self.assertEqual(entry["status"], "stopped")
            self.assertEqual(entry["stop_reason"], "server restart")
            self.assertEqual(entry["port"], 9001)
        self.assertNotIn("stop_reason", self.manager.status("charlie", "prj003"))
        self.assertTrue(any("000broken" in message for message in logs.output))

    async def test_a_rebuild_keeps_the_old_version_serving_until_the_new_one_is_built(self):
        with patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            first = await self.manager.start("alice", "prj003")
        statuses_during_build = []
        docker = self.docker_mock()
        mocked = docker.side_effect

        async def record_status(*args, **kwargs):
            if "build" in args:
                statuses_during_build.append(self.manager.status("alice", "prj003")["status"])
            return await mocked(*args, **kwargs)
        docker.side_effect = record_status
        with patch.object(self.manager, "docker", docker), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            second = await self.manager.start("alice", "prj003", rebuild=True)
        commands = [call.args for call in docker.await_args_list]
        self.assertFalse(any("stop" in args or "down" in args for args in commands))
        self.assertLess(next(i for i, a in enumerate(commands) if "build" in a),
                        next(i for i, a in enumerate(commands) if "up" in a))
        self.assertEqual(statuses_during_build, ["running"])
        self.assertEqual(second["status"], "running")
        self.assertEqual(second["url"], first["url"])
        self.assertNotEqual(second["run_id"], first["run_id"])

    async def test_a_failed_rebuild_leaves_the_old_version_running(self):
        with patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            first = await self.manager.start("alice", "prj003")
        docker = self.docker_mock()
        mocked = docker.side_effect

        async def failing_build(*args, **kwargs):
            if "build" in args:
                raise DeploymentError("compile error")
            return await mocked(*args, **kwargs)
        docker.side_effect = failing_build
        with patch.object(self.manager, "docker", docker), \
                self.assertRaisesRegex(DeploymentError, "compile error[\\s\\S]*previous version is still running"):
            await self.manager.start("alice", "prj003", rebuild=True)
        self.assertFalse(any("down" in call.args or "up" in call.args for call in docker.await_args_list))
        self.assertEqual(self.manager.status("alice", "prj003")["run_id"], first["run_id"])
        self.assertEqual(self.manager.status("alice", "prj003")["status"], "running")

    async def test_the_port_is_kept_after_stop_and_start(self):
        with patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            first = await self.manager.start("alice", "prj003")
            await self.manager.stop("alice", "prj003")
            second = await self.manager.start("alice", "prj003")
        self.assertEqual(first["url"], second["url"])

    async def test_allocation_skips_ports_in_all_users_artifacts(self):
        for index, status in enumerate(["running", "starting", "stopped", "failed"]):
            self.manager.record("bob", {
                "project_id": f"project{index}", "status": status,
                "port": 9001 + index, "container_port": 80,
            })
        with patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            entry = await self.manager.start("alice", "prj003")
        self.assertEqual(entry["port"], 9005)

    async def test_duplicate_requested_port_is_rejected_before_container_start(self):
        self.manager.record("bob", {"project_id": "other", "status": "running",
                                    "port": 9001, "container_port": 80})
        docker = self.docker_mock()
        with patch.object(self.manager, "docker", docker):
            with self.assertRaisesRegex(DeploymentError, "already assigned"):
                await self.manager.start("alice", "prj003", port=9001)
        self.assertFalse(any("up" in call.args for call in docker.await_args_list))
        self.assertEqual(self.manager.status("bob", "other")["port"], 9001)

    async def test_concurrent_starts_reserve_different_ports_before_health_checks(self):
        other_project = self.root / "bob" / "projects" / "prj003"
        other_project.mkdir(parents=True)
        (other_project / "compose.yaml").write_text("services: {}\n")
        first_waiting = asyncio.Event()
        release_first = asyncio.Event()
        count = 0

        async def healthy(*args):
            nonlocal count
            count += 1
            if count == 1:
                first_waiting.set()
                await release_first.wait()

        with patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", side_effect=healthy):
            first_task = asyncio.create_task(self.manager.start("alice", "prj003"))
            try:
                await asyncio.wait_for(first_waiting.wait(), timeout=2)
                self.assertEqual(self.manager.status("alice", "prj003")["status"], "starting")
                second = await self.manager.start("bob", "prj003")
                release_first.set()
                first = await first_task
            finally:
                release_first.set()
                await asyncio.gather(first_task, return_exceptions=True)
        self.assertEqual(first["port"], 9001)
        self.assertEqual(second["port"], 9002)

    async def hold_first_health_check(self):
        """A healthy() mock whose first call waits until released, as a long build would."""
        first_waiting, release_first = asyncio.Event(), asyncio.Event()
        calls = 0

        async def healthy(*args):
            nonlocal calls
            calls += 1
            if calls == 1:
                first_waiting.set()
                await release_first.wait()
        return healthy, first_waiting, release_first

    async def test_two_projects_of_one_user_deploy_at_the_same_time(self):
        # As on 2026-11-28: test2's long build must not refuse test1's compose_up.
        other = self.root / "alice" / "projects" / "prj004"
        other.mkdir(parents=True)
        (other / "compose.yaml").write_text("services: {}\n")
        healthy, first_waiting, release_first = await self.hold_first_health_check()
        with patch.object(self.manager, "healthy", side_effect=healthy):
            first_task = asyncio.create_task(self.manager.start("alice", "prj003"))
            try:
                await asyncio.wait_for(first_waiting.wait(), timeout=2)
                second = await asyncio.wait_for(self.manager.start("alice", "prj004"), timeout=2)
                self.assertEqual(second["status"], "running")
                self.assertEqual(self.manager.status("alice", "prj003")["status"], "starting")
            finally:
                release_first.set()
                await asyncio.gather(first_task, return_exceptions=True)
        statuses = {entry["project_id"]: entry["status"] for entry in self.manager.read("alice")["deployments"]}
        self.assertEqual(statuses, {"prj003": "running", "prj004": "running"})

    async def test_a_second_start_of_the_same_project_waits_its_turn(self):
        healthy, first_waiting, release_first = await self.hold_first_health_check()
        with patch.object(self.manager, "healthy", side_effect=healthy):
            first_task = asyncio.create_task(self.manager.start("alice", "prj003"))
            await asyncio.wait_for(first_waiting.wait(), timeout=2)
            second_task = asyncio.create_task(self.manager.start("alice", "prj003", rebuild=True))
            await asyncio.sleep(0.05)
            self.assertFalse(second_task.done())  # waiting, not refused
            release_first.set()
            first = await first_task
            second = await asyncio.wait_for(second_task, timeout=2)
        self.assertEqual((first["status"], second["status"]), ("running", "running"))
        self.assertNotEqual(first["run_id"], second["run_id"])  # the second one rebuilt it

    async def test_waiting_too_long_for_the_same_project_is_an_error(self):
        healthy, first_waiting, release_first = await self.hold_first_health_check()
        with patch.object(self.manager, "healthy", side_effect=healthy), \
                patch("agents.deployments.deployment_manager.PROJECT_LOCK_WAIT_SECONDS", 0.05):
            first_task = asyncio.create_task(self.manager.start("alice", "prj003"))
            try:
                await asyncio.wait_for(first_waiting.wait(), timeout=2)
                with self.assertRaisesRegex(DeploymentError, "still being started or stopped"):
                    await self.manager.stop("alice", "prj003")
            finally:
                release_first.set()
                await asyncio.gather(first_task, return_exceptions=True)
        self.assertEqual(self.manager.status("alice", "prj003")["status"], "running")

    async def test_five_minute_window_begins_after_health_check(self):
        before = datetime(2026, 11, 7, 12, 0, tzinfo=TIMEZONE)
        ready = before + timedelta(minutes=2)

        async def healthy(*args):
            clock.return_value = ready

        with patch.object(self.manager, "now", return_value=before) as clock, \
                patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", side_effect=healthy):
            entry = await self.manager.start("alice", "prj003")
        started = datetime.fromisoformat(entry["started_at"])
        expires = datetime.fromisoformat(entry["expires_at"])
        self.assertEqual(started, ready)
        self.assertEqual(expires.timestamp() - started.timestamp(), DEPLOYMENT_LIFETIME_SECONDS)
        self.assertIn(("alice", "prj003"), self.manager.expiry_tasks)

    async def test_timer_sleeps_until_deadline_then_stops_project(self):
        now = datetime(2026, 11, 7, 12, 0, tzinfo=TIMEZONE)
        docker = self.docker_mock()
        with patch.object(self.manager, "now", return_value=now), \
                patch.object(self.manager, "docker", docker), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            await self.manager.start("alice", "prj003")
            timer = self.manager.expiry_tasks[("alice", "prj003")]
            with patch("agents.deployments.deployment_manager.asyncio.sleep", new_callable=AsyncMock) as sleep:
                await timer
                sleep.assert_awaited_once_with(DEPLOYMENT_LIFETIME_SECONDS)
        entry = self.manager.status("alice", "prj003")
        self.assertEqual(entry["status"], "stopped")
        self.assertEqual(entry["stop_reason"], "expired")
        self.assertIn("stopped_at", entry)
        self.assertEqual(sum(call.args[-1] == "stop" for call in docker.await_args_list), 1)
        self.assertFalse(self.manager.expiry_tasks)

    async def test_real_async_timer_expires_a_run(self):
        with patch("agents.deployments.deployment_manager.DEPLOYMENT_LIFETIME_SECONDS", 0.02), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            await self.manager.start("alice", "prj003")
            timer = self.manager.expiry_tasks[("alice", "prj003")]
            await asyncio.wait_for(timer, timeout=2)
        self.assertEqual(self.manager.status("alice", "prj003")["status"], "stopped")
        self.assertEqual(self.manager.status("alice", "prj003")["stop_reason"], "expired")

    async def test_manual_stop_cancels_expiry_timer(self):
        with patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            await self.manager.start("alice", "prj003")
            timer = self.manager.expiry_tasks[("alice", "prj003")]
            entry = await self.manager.stop("alice", "prj003")
            await asyncio.gather(timer, return_exceptions=True)
        self.assertTrue(timer.cancelled())
        self.assertEqual(entry["stop_reason"], "manual")
        self.assertFalse(self.manager.expiry_tasks)

    async def test_existing_run_is_not_extended_by_another_start_request(self):
        now = datetime(2026, 11, 7, 12, 0, tzinfo=TIMEZONE)
        with patch.object(self.manager, "now", return_value=now) as clock, \
                patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            first = await self.manager.start("alice", "prj003")
            old_timer = self.manager.expiry_tasks[("alice", "prj003")]
            clock.return_value = now + timedelta(minutes=2)
            repeated = await self.manager.start("alice", "prj003")
            self.assertEqual(repeated["expires_at"], first["expires_at"])
            await asyncio.gather(old_timer, return_exceptions=True)
            self.assertTrue(old_timer.cancelled())

    async def test_old_run_timer_cannot_stop_new_run(self):
        with patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            first = await self.manager.start("alice", "prj003")
            await self.manager.stop("alice", "prj003")
            second = await self.manager.start("alice", "prj003")
        self.assertNotEqual(first["run_id"], second["run_id"])
        with patch.object(self.manager, "docker", new_callable=AsyncMock) as docker:
            result = await self.manager.stop(
                "alice", "prj003", reason="expired", expected_run_id=first["run_id"],
                expected_expires_at=first["expires_at"],
            )
        docker.assert_not_awaited()
        self.assertEqual(result["run_id"], second["run_id"])
        self.assertEqual(result["status"], "running")
        self.assertIn(("alice", "prj003"), self.manager.expiry_tasks)

    async def test_expiry_retries_failed_stop(self):
        now = datetime(2026, 11, 7, 12, 0, tzinfo=TIMEZONE)
        with patch.object(self.manager, "now", return_value=now), \
                patch.object(self.manager, "docker", self.docker_mock()), \
                patch.object(self.manager, "healthy", new_callable=AsyncMock):
            await self.manager.start("alice", "prj003")
            timer = self.manager.expiry_tasks[("alice", "prj003")]
            with patch.object(self.manager, "docker", new_callable=AsyncMock,
                              side_effect=[DeploymentError("Docker unavailable"), ""]) as docker, \
                    patch("agents.deployments.deployment_manager.asyncio.sleep", new_callable=AsyncMock) as sleep, \
                    self.assertLogs("agents.deployments.deployment_manager", level="WARNING"):
                await timer
        self.assertEqual(docker.await_count, 2)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [DEPLOYMENT_LIFETIME_SECONDS, 5])
        self.assertEqual(self.manager.status("alice", "prj003")["stop_reason"], "expired")


class DeploymentApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.manager = DeploymentManager(Path(self.directory.name))
        self.addAsyncCleanup(self.manager.close)
        self.app = FastAPI()
        self.app.include_router(router)
        self.app.state.deploymentManager = self.manager
        self.client = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://testserver")
        self.addAsyncCleanup(self.client.aclose)

    def authenticate(self, user="alice"):
        # Brain has one fixed user; the tests switch it to check that data stays per user.
        self.app.dependency_overrides[current_user] = lambda: user

    def running(self, user="alice", port=9001):
        entry = {"project_id": "prj003", "status": "running", "port": port, "container_port": 8056,
                 "url": f"http://localhost:{port}/"}
        self.manager.record(user, entry)
        return entry

    async def test_project_validation(self):
        self.authenticate()
        with patch.object(self.manager, "start", new_callable=AsyncMock) as start:
            for project in ["../other", "bad-name", "schedule_artifact.json"]:
                response = await self.client.post("/deployments/start", json={"project_id": project})
                self.assertEqual(response.status_code, 422)
            start.assert_not_awaited()

    async def test_api_rejects_ports_at_or_below_9000(self):
        self.authenticate()
        for port in [80, 8080, 9000, 65536]:
            response = await self.client.post("/deployments/start", json={"project_id": "prj003", "port": port})
            self.assertEqual(response.status_code, 422)

    async def test_status_is_per_user_and_start_stop_use_the_current_user(self):
        entry = self.running("alice")
        self.authenticate("bob")
        self.assertEqual((await self.client.get("/deployments/prj003")).json()["status"], "stopped")
        self.authenticate()
        self.assertEqual((await self.client.get("/deployments/prj003")).json()["status"], "running")
        with patch.object(self.manager, "start", new_callable=AsyncMock, return_value=entry) as start:
            response = await self.client.post("/deployments/start", json={"project_id": "prj003", "user_id": "bob"})
            self.assertEqual(response.status_code, 200)
            start.assert_awaited_once_with("alice", "prj003", None)
        with patch.object(self.manager, "stop", new_callable=AsyncMock, return_value=entry) as stop:
            await self.client.post("/deployments/stop", json={"project_id": "prj003"})
            stop.assert_awaited_once_with("alice", "prj003")
