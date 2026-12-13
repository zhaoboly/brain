import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from agents.isolation.sandbox import SANDBOX_IMAGE, Sandbox, SandboxError, SandboxShell, server_addresses


def docker_and_image_available() -> bool:
    if not shutil.which("docker") or not os.getenv("WORK_ROOT"):
        return False
    result = subprocess.run(["docker", "image", "inspect", SANDBOX_IMAGE], capture_output=True)
    return result.returncode == 0


class SandboxSettingsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "alice" / "prj001"
        self.artifacts = self.root / "alice" / "artifacts" / "prj001"
        self.mirror = self.root / "alice" / "cache" / "prj001.git"
        for path in [self.project, self.artifacts, self.mirror]:
            path.mkdir(parents=True)

    def test_the_container_gets_only_the_project_and_no_privileges(self):
        arguments = Sandbox("alice", self.project, self.artifacts, self.mirror).run_arguments()
        text = " ".join(arguments)
        self.assertIn(f"-v {self.project}:{self.project}", text)
        self.assertIn(f"-v {self.artifacts}:{self.artifacts}", text)
        self.assertIn(f"-v {self.mirror}:{self.mirror}:ro", text)
        self.assertIn("--cap-drop ALL", text)
        self.assertIn("--security-opt no-new-privileges", text)
        self.assertIn("--memory", arguments)
        owner = self.project.stat()
        self.assertIn(f"--user {owner.st_uid}:{owner.st_gid}", text)
        self.assertNotIn("docker.sock", text)
        self.assertNotIn("--privileged", text)
        self.assertNotIn("--env-file", text)

    def test_each_project_has_its_own_home_volume(self):
        other = self.root / "bob" / "prj001"
        other.mkdir(parents=True)
        self.assertNotEqual(Sandbox("alice", self.project, self.artifacts).home_volume(),
                            Sandbox("bob", other, self.artifacts).home_volume())

    def test_commands_run_in_the_container_without_the_api_keys(self):
        shell = SandboxShell("brain-sandbox-test", self.project)
        completed = subprocess.CompletedProcess([], 0, stdout="hi\n", stderr="")
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "secret"}), \
                patch("deepagents.backends.local_shell.subprocess.run", return_value=completed) as run:
            result = shell.execute("echo 'hi'", timeout=30)
        command = run.call_args.args[0]
        self.assertTrue(command.startswith(f"docker exec -w {self.project} brain-sandbox-test timeout -s KILL 30 sh -c "))
        self.assertIn("echo", command)
        self.assertNotIn("ANTHROPIC_API_KEY", run.call_args.kwargs["env"])
        self.assertEqual(result.output, "hi\n")
        # File tools stay in the server, inside the project folder.
        self.assertIsNone(shell.write("/main.py", "print(1)").error)
        self.assertTrue((self.project / "main.py").is_file())


class SandboxFirewallTests(unittest.TestCase):
    """The firewall is set from a helper container, before any agent command runs."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name) / "prj001"
        self.sandbox = Sandbox("alice", self.project, Path(directory.name) / "artifacts")
        build = patch("agents.isolation.sandbox.build_image")
        build.start()
        self.addCleanup(build.stop)

    def test_the_firewall_is_set_by_a_helper_with_net_admin(self):
        with patch("agents.isolation.sandbox.docker", return_value="") as docker:
            self.sandbox.start()
        calls = [call.args for call in docker.call_args_list]
        self.assertEqual(calls[0][0], "run")  # the sandbox
        helper = " ".join(calls[1])
        self.assertIn(f"--network container:{self.sandbox.name}", helper)
        self.assertIn("--cap-add NET_ADMIN", helper)
        self.assertTrue(helper.endswith("brain-sandbox init"))
        # The sandbox itself keeps no capabilities.
        self.assertIn("--cap-drop ALL", " ".join(calls[0]))
        self.assertNotIn("NET_ADMIN", " ".join(calls[0]))

    def test_no_firewall_no_sandbox(self):
        def docker(*arguments, **options):
            if "/usr/local/sbin/brain-firewall" in arguments:
                raise SandboxError("iptables: not supported")
            return ""
        with patch("agents.isolation.sandbox.docker", side_effect=docker) as mocked:
            with self.assertRaises(SandboxError):
                self.sandbox.start()
        self.assertEqual(mocked.call_args.args, ("rm", "-f", self.sandbox.name))

    def test_joining_a_project_network_opens_only_its_subnet(self):
        outputs = {"ls": "net1\n", "inspect": "172.19.0.0/16 "}
        with patch("agents.isolation.sandbox.docker", side_effect=lambda *a, **k: outputs.get(a[1], "")) as docker, \
                patch("agents.isolation.sandbox.server_addresses", return_value={"172.18.0.2"}):
            self.sandbox.join_project_networks("alice-prj001")
            self.sandbox.join_project_networks("alice-prj001")  # already joined: nothing more
        calls = [call.args for call in docker.call_args_list]
        self.assertIn(("network", "connect", "net1", self.sandbox.name), calls)
        self.assertEqual(calls[-2][-3:], ("brain-sandbox", "allow", "172.19.0.0/16"))
        self.assertEqual(len(calls), 5)

    def test_a_network_with_the_server_in_it_is_refused(self):
        outputs = {"ls": "net1\n", "inspect": "172.18.0.0/16 "}
        with patch("agents.isolation.sandbox.docker", side_effect=lambda *a, **k: outputs.get(a[1], "")) as docker, \
                patch("agents.isolation.sandbox.server_addresses", return_value={"172.18.0.2"}):
            with self.assertRaisesRegex(SandboxError, "Brain's server"):
                self.sandbox.join_project_networks("brain")
        self.assertNotIn("connect", [call.args[1] for call in docker.call_args_list])


@unittest.skipUnless(docker_and_image_available(), "needs Docker and the brain-sandbox image")
class RealSandboxTests(unittest.TestCase):
    def test_a_command_sees_the_project_but_no_keys_docker_or_server_files(self):
        # Under WORK_ROOT: bind mounts need the same path on the host.
        base = Path(os.environ["WORK_ROOT"]) / f".sandbox-test-{uuid4().hex[:8]}"
        self.addCleanup(shutil.rmtree, base, True)
        project, artifacts = base / "prj001", base / "artifacts"
        sandbox = Sandbox("sandbox-test", project, artifacts)
        self.addCleanup(subprocess.run, ["docker", "volume", "rm", "-f", sandbox.home_volume()], capture_output=True)
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "secret"}), sandbox:
            shell = sandbox.shell()
            result = shell.execute(
                "echo made > made.txt; env; ls /var/run/docker.sock /app 2>&1; command -v docker || echo no-docker")
        self.assertEqual((project / "made.txt").read_text(), "made\n")
        self.assertNotIn("ANTHROPIC_API_KEY", result.output)
        self.assertNotIn("secret", result.output)
        self.assertIn("no-docker", result.output)
        self.assertIn("No such file", result.output)
        # The container is gone afterwards.
        listed = subprocess.run(["docker", "ps", "-aq", "--filter", f"name={sandbox.name}"],
                                capture_output=True, text=True).stdout
        self.assertEqual(listed.strip(), "")

    def test_the_firewall_blocks_brain_and_the_host_but_not_project_services(self):
        base = Path(os.environ["WORK_ROOT"]) / f".sandbox-test-{uuid4().hex[:8]}"
        self.addCleanup(shutil.rmtree, base, True)
        sandbox = Sandbox("sandbox-test", base / "prj001", base / "artifacts")
        self.addCleanup(subprocess.run, ["docker", "volume", "rm", "-f", sandbox.home_volume()], capture_output=True)
        # A project service on its own network, like a compose project's.
        project = f"brain-fw-test-{uuid4().hex[:8]}"
        subprocess.run(["docker", "network", "create", "--label", f"com.docker.compose.project={project}",
                        "--label", "brain.project-network=true", project],
                       check=True, capture_output=True)
        self.addCleanup(subprocess.run, ["docker", "network", "rm", project], capture_output=True)
        subprocess.run(["docker", "run", "-d", "--rm", "--name", project, "--network", project,
                        "--network-alias", "web", SANDBOX_IMAGE, "python3", "-m", "http.server", "8000"],
                       check=True, capture_output=True)
        self.addCleanup(subprocess.run, ["docker", "rm", "-f", project], capture_output=True)

        def reach(shell, url):
            result = shell.execute(f"curl -s -m 5 -o /dev/null -w '%{{http_code}}' -H 'Host: localhost:8080' {url}"
                                   " || echo blocked")
            return result.output.strip()

        with sandbox:
            shell = sandbox.shell()
            for address in server_addresses():
                self.assertTrue(reach(shell, f"http://{address}:8000/health").endswith("blocked"))
            self.assertTrue(reach(shell, "http://host.docker.internal:8080/health").endswith("blocked"))
            # DNS still works (the firewall opens the nameserver, usually a private address), and the
            # agent cannot remove the rules. A public name: host.docker.internal exists only on
            # Docker Desktop, not on Linux (CI).
            self.assertNotIn("blocked", shell.execute("getent hosts github.com || echo blocked").output)
            self.assertIn("Permission denied", shell.execute("iptables -F 2>&1").output)
            sandbox.join_project_networks(project)
            self.assertEqual(reach(shell, "http://web:8000/"), "200")
