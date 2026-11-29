"""The sandbox: a container, one per agent run, where the agent's shell commands run.

Without it, agents' commands would run in the server container, next to the API keys, Brain's own
code, every user's projects and the host's Docker socket. In the sandbox a command sees only:
- its project folder and the project's workflow artifacts, mounted at the same paths as on the host;
- the project's GitHub mirror, read-only (agents/github/git_mirror.py), for GitHub projects;
- its own HOME, a Docker volume per project that keeps caches (npm, Gradle, pip) between runs.
It runs as the owner of the project folder, without Linux capabilities and with CPU, memory and
process limits. It has internet access (for packages) but no Docker: agents run Docker Compose
through the compose_* tools (agents/harness/tools/project_tools.py), which the server checks.

Its firewall (harness/sandbox/firewall.sh) closes every private address, so the agent cannot reach
Brain's API (which has no login), the host, or other containers; only the networks of its own
project's services are opened when it joins them. A helper container with NET_ADMIN sets the
rules from outside; the sandbox cannot change them. If the rules cannot be set, the sandbox does
not start.

File reads and writes (the agent's file tools) still happen in the server, inside the project
folder only (LocalShellBackend's virtual_mode); only `execute` goes into the sandbox.
"""

import hashlib
import logging
import ipaddress
import os
import shlex
import socket
import subprocess
import threading
from pathlib import Path
from uuid import uuid4

from deepagents.backends import LocalShellBackend
from deepagents.backends.protocol import ExecuteResponse

from agents.isolation.safe_environment import safe_environment

PROJECT_NETWORK_LABEL = "brain.project-network"


SANDBOX_IMAGE = "brain-sandbox"
SANDBOX_IMAGE_DIR = Path(__file__).resolve().parents[1] / "harness" / "sandbox"
SANDBOX_LABEL = "brain.sandbox"
HOME = "/home/agent"
LIMITS = ["--memory", "4g", "--cpus", "2", "--pids-limit", "2048"]
# Building the image the first time downloads Java, Node and Gradle.
BUILD_TIMEOUT_SECONDS = 30 * 60

logger = logging.getLogger(__name__)
image_lock = threading.Lock()
image_built = False


class SandboxError(Exception):
    pass


def docker(*arguments: str, timeout: int = 120) -> str:
    """Run the docker CLI (without the server's API keys) and return its output."""
    try:
        result = subprocess.run(
            ["docker", *arguments], env=safe_environment(), capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SandboxError(f"docker {arguments[0]} failed: {error}") from error
    if result.returncode:
        raise SandboxError(f"docker {arguments[0]} failed: {result.stderr.strip()[-2000:]}")
    return result.stdout


def build_image() -> None:
    """Build the sandbox image once per server start (Docker's cache makes later builds quick)."""
    global image_built
    with image_lock:
        if image_built:
            return
        logger.info("Building the sandbox image %s (the first build takes a few minutes)", SANDBOX_IMAGE)
        docker("build", "-t", SANDBOX_IMAGE, str(SANDBOX_IMAGE_DIR), timeout=BUILD_TIMEOUT_SECONDS)
        image_built = True
        logger.info("The sandbox image %s is ready", SANDBOX_IMAGE)


def remove_leftover_sandboxes() -> None:
    """Remove sandboxes of agent runs that a server stop interrupted."""
    ids = docker("ps", "-aq", "--filter", f"label={SANDBOX_LABEL}").split()
    if ids:
        docker("rm", "-f", *ids)
        logger.info("Removed %d leftover sandboxes", len(ids))


def server_addresses() -> set[str]:
    """The IP addresses of the server's own container, which no sandbox may reach (empty when the
    server does not run in a container, as in tests run outside Docker)."""
    try:
        output = docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}",
                        socket.gethostname())
    except SandboxError:
        return set()
    return set(output.split())


def network_subnets(network: str) -> list[str]:
    output = docker("network", "inspect", "-f", "{{range .IPAM.Config}}{{.Subnet}} {{end}}", network)
    return output.split()


class SandboxShell(LocalShellBackend):
    """LocalShellBackend whose commands run in the sandbox container instead of the server."""

    def __init__(self, container: str, project_dir: Path):
        super().__init__(root_dir=project_dir, virtual_mode=True, env=safe_environment())
        self.container = container

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        if not command or not isinstance(command, str):
            return super().execute(command)
        seconds = timeout if timeout is not None else self._default_timeout
        # `timeout` inside the container ends the command itself, not just the docker client.
        in_sandbox = ["docker", "exec", "-w", str(self.cwd), self.container,
                      "timeout", "-s", "KILL", str(seconds), "sh", "-c", command]
        return super().execute(shlex.join(in_sandbox), timeout=seconds + 15)


class Sandbox:
    """One sandbox container: `with Sandbox(...) as sandbox:` starts it and removes it afterwards."""

    def __init__(self, user_id: str, project_dir: Path, artifact_dir: Path, git_mirror: Path | None = None):
        self.user_id = user_id
        self.project_dir = project_dir
        self.artifact_dir = artifact_dir
        self.git_mirror = git_mirror
        self.name = f"brain-sandbox-{uuid4().hex[:12]}"
        self.joined_networks: set[str] = set()

    def __enter__(self) -> "Sandbox":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.stop()

    def home_volume(self) -> str:
        project = f"{self.user_id}/{self.project_dir.name}"
        return "brain-home-" + hashlib.sha256(project.encode()).hexdigest()[:16]

    def run_arguments(self) -> list[str]:
        owner = self.project_dir.stat()
        mounts = ["-v", f"{self.project_dir}:{self.project_dir}",
                  "-v", f"{self.artifact_dir}:{self.artifact_dir}",
                  "-v", f"{self.home_volume()}:{HOME}"]
        if self.git_mirror:
            mounts += ["-v", f"{self.git_mirror}:{self.git_mirror}:ro"]
        return [
            "run", "-d", "--rm", "--init", "--name", self.name,
            "--label", f"{SANDBOX_LABEL}={self.user_id}",
            "--user", f"{owner.st_uid}:{owner.st_gid}",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", *LIMITS,
            "-e", f"HOME={HOME}", "-e", f"TZ={os.getenv('TZ', 'UTC')}",
            *mounts, "-w", str(self.project_dir), SANDBOX_IMAGE,
        ]

    def start(self) -> None:
        build_image()
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        if self.git_mirror:
            self.git_mirror.mkdir(parents=True, exist_ok=True)
        docker(*self.run_arguments())
        try:
            self.firewall("init")
        except SandboxError:
            self.stop()  # fail closed: no agent command runs without the firewall
            raise

    def firewall(self, *arguments: str) -> None:
        """Run harness/sandbox/firewall.sh in a helper that shares the sandbox's network."""
        docker("run", "--rm", "--network", f"container:{self.name}",
               "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", "--cap-add", "NET_RAW",
               "--user", "0:0", "--entrypoint", "/usr/local/sbin/brain-firewall",
               SANDBOX_IMAGE, *arguments)

    def stop(self) -> None:
        try:
            docker("rm", "-f", self.name)
        except SandboxError as error:
            logger.warning("Cannot remove sandbox %s: %s", self.name, error)

    def shell(self) -> SandboxShell:
        return SandboxShell(self.name, self.project_dir)

    def join_project_networks(self, compose_project: str) -> None:
        """Connect to the networks of the project's containers, so commands reach them by service name."""
        networks = docker("network", "ls", "-q", "--filter", f"label=com.docker.compose.project={compose_project}",
                          "--filter", f"label={PROJECT_NETWORK_LABEL}=true")
        for network in networks.split():
            if network in self.joined_networks:
                continue
            subnets = network_subnets(network)
            protected = server_addresses()
            for subnet in subnets:
                if any(ipaddress.ip_address(address) in ipaddress.ip_network(subnet, strict=False)
                       for address in protected):
                    raise SandboxError(f"Network {network} includes Brain's server; the sandbox cannot join it.")
            docker("network", "connect", network, self.name)
            if subnets:
                self.firewall("allow", *subnets)
            self.joined_networks.add(network)
