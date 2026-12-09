import asyncio
import fcntl
import hashlib
import json
import logging
import os
import re
import socket
import tempfile
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from agents.runner.agent_runner import WORK_ROOT
from agents.storage.artifact_paths import SERVER_DIRS, server_dir, user_artifacts_dir, user_cache_dir
from agents.storage.project_paths import PROJECTS_DIR
from agents.deployments.compose_policy import ComposePolicyError, check_compose
from agents.isolation.safe_environment import safe_environment
from agents.isolation.sandbox import PROJECT_NETWORK_LABEL, SANDBOX_IMAGE, SANDBOX_LABEL, SandboxError, build_image
from time_settings import TIMEZONE


COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
# Each project's web service is published on this machine (127.0.0.1) at its own port, 9001 or above.
FIRST_DEPLOYMENT_PORT = 9001
# How many ports to try when another program on this machine already uses one.
PORT_ATTEMPTS = 20
# The Compose project names Brain gives projects: "brain-" and 16 hex digits (Brain's own stack is "brain").
BRAIN_COMPOSE_PROJECT = re.compile(r"brain-[0-9a-f]{16}")
PREVIEW_SERVICE = "brain-preview"
PREVIEW_INGRESS = "brain-preview-ingress"
PREVIEW_INTERNAL = "brain-preview-internal"
PREVIEW_PORT = 8080


def isolated_bridge(**settings) -> dict:
    """A new internal bridge network with no route to the host, for one network of one deployment.
    A new dict each time, so changing one network's settings never changes another's."""
    return {
        "driver": "bridge", "internal": True, "enable_ipv4": True, "enable_ipv6": False,
        "driver_opts": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"},
        **settings,
    }


PREVIEW_SCRIPT = Path(__file__).with_name("preview_relay.py")
PORT_IN_USE = re.compile(r"port is already allocated|address already in use|ports are not available", re.I)
DEPLOYMENT_LIFETIME_SECONDS = 10 * 60
# How much of a failed build's output the error keeps: enough for a compiler error or test report.
BUILD_ERROR_SIZE = 8000
# Builds download toolchains and dependencies and run the tests, so they get longer than other commands.
BUILD_TIMEOUT_SECONDS = 30 * 60
# The health check waits this long for the web service to answer.
HEALTH_CHECK_SECONDS = 30
# A start or stop waits this long for another start or stop of the same project (an agent's
# compose_up while the dashboard's Run server builds it) before it gives up.
PROJECT_LOCK_WAIT_SECONDS = 10 * 60


class DeploymentError(Exception):
    def __init__(self, message: str, logs: str = ""):
        super().__init__(message)
        # The containers' last log lines when a start failed (they are removed afterwards).
        self.logs = logs


class DeploymentManager:
    def __init__(self, work_root: Path = WORK_ROOT):
        self.work_root = Path(work_root).resolve()
        self.expiry_tasks: dict[tuple[str, str], asyncio.Task] = {}
        # One lock per (user_id, project_id): see project_lock.
        self.project_locks: dict[tuple[str, str], asyncio.Lock] = {}

    def now(self) -> datetime:
        return datetime.now(TIMEZONE)

    def ensure_expiry_fields(self, entry: dict) -> bool:
        """Give legacy runs a deadline, preserving any existing valid expiry."""
        original = dict(entry)
        now = self.now()
        if not entry.get("run_id"):
            entry["run_id"] = str(uuid4())
        entry.setdefault("started_at", now.isoformat())
        if not entry.get("expires_at"):
            try:
                started = datetime.fromisoformat(entry["started_at"])
                if started.tzinfo is None:
                    raise ValueError("Start time must include its timezone.")
            except (TypeError, ValueError):
                started = now
                entry["started_at"] = now.isoformat()
            entry["expires_at"] = datetime.fromtimestamp(
                started.timestamp() + DEPLOYMENT_LIFETIME_SECONDS, TIMEZONE
            ).isoformat()
        try:
            expires = datetime.fromisoformat(entry["expires_at"])
            if expires.tzinfo is None:
                raise ValueError("Expiry must include its timezone.")
        except (TypeError, ValueError):
            # An invalid deadline must not leave a running container unbounded.
            entry["expires_at"] = now.isoformat()
        return entry != original

    def cancel_expiry(self, user_id: str, project_id: str):
        task = self.expiry_tasks.pop((user_id, project_id), None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def schedule_expiry(self, user_id: str, entry: dict):
        project_id = entry["project_id"]
        self.cancel_expiry(user_id, project_id)
        self.expiry_tasks[(user_id, project_id)] = asyncio.create_task(
            self.expire_run(user_id, project_id, entry["run_id"], entry["expires_at"]),
            name=f"deployment-expiry-{user_id}-{project_id}",
        )

    async def expire_run(self, user_id: str, project_id: str, run_id: str, expires_at: str):
        key = (user_id, project_id)
        try:
            delay = max(0, datetime.fromisoformat(expires_at).timestamp() - self.now().timestamp())
            await asyncio.sleep(delay)
            while True:
                try:
                    await self.stop(
                        user_id, project_id, reason="expired",
                        expected_run_id=run_id, expected_expires_at=expires_at,
                    )
                    return
                except (DeploymentError, OSError, ValueError, asyncio.TimeoutError) as error:
                    logging.getLogger(__name__).warning(
                        "Could not expire %s/%s; retrying: %s", user_id, project_id, error
                    )
                    # Retry only this expired deployment; no periodic file scan.
                    await asyncio.sleep(5)
        finally:
            if self.expiry_tasks.get(key) is asyncio.current_task():
                self.expiry_tasks.pop(key, None)

    async def remove_leftover_projects(self):
        """At startup, before any task runs: remove the containers of every project Brain started
        (running or not; volumes and data are kept), and record those runs as stopped. No project
        keeps running across a server restart."""
        listing = json.loads(await self.docker("compose", "ls", "--all", "--format", "json") or "[]")
        for project in listing:
            name = project.get("Name", "")
            if BRAIN_COMPOSE_PROJECT.fullmatch(name):
                try:
                    await self.docker("compose", "-p", name, "down")
                except DeploymentError as error:
                    logging.getLogger(__name__).warning("Cannot remove project %s: %s", name, error)
        for user_id in self.user_ids():
            try:
                with self.locked(user_id):
                    artifact = self.read(user_id)
                    stopped = [entry for entry in artifact["deployments"]
                               if isinstance(entry, dict) and entry.get("status") in {"running", "starting"}]
                    for entry in stopped:
                        entry["status"] = "stopped"
                        entry["stopped_at"] = self.now().isoformat()
                        entry["stop_reason"] = "server restart"
                    if stopped:
                        self.save(user_id, artifact)
            except (DeploymentError, OSError) as error:
                logging.getLogger(__name__).warning("Cannot update deployments of %s: %s", user_id, error)

    def user_ids(self) -> list[str]:
        """Users with a deployment artifact."""
        if not self.work_root.exists():
            return []
        return [directory.name for directory in sorted(self.work_root.iterdir())
                if directory.is_dir() and not directory.is_symlink() and directory.name not in SERVER_DIRS
                and (directory / "artifacts" / "deployment_artifact.json").is_file()]

    async def close(self):
        tasks = list(self.expiry_tasks.values())
        self.expiry_tasks.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def user_dir(self, user_id: str) -> Path:
        if not user_id or user_id in {".", ".."} or any(c in user_id for c in "/\\\x00"):
            raise DeploymentError("Invalid user ID.")
        path = self.work_root / user_id
        if path.is_symlink():
            raise DeploymentError("The user directory cannot be a symbolic link.")
        return path

    def read(self, user_id: str) -> dict:
        path = user_artifacts_dir(self.work_root, user_id) / "deployment_artifact.json"
        if not path.exists():
            return {"deployments": []}
        try:
            artifact = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(artifact, dict) or not isinstance(artifact.get("deployments"), list):
                raise ValueError("Expected a deployments array.")
            return artifact
        except (ValueError, OSError) as error:
            raise DeploymentError(f"Cannot read deployment artifact: {error}") from error

    def status(self, user_id: str, project_id: str) -> dict:
        return next((entry for entry in self.read(user_id)["deployments"]
                     if isinstance(entry, dict) and entry.get("project_id") == project_id),
                    {"project_id": project_id, "status": "stopped", "url": None})

    @contextmanager
    def port_allocation_lock(self):
        self.work_root.mkdir(parents=True, exist_ok=True)
        with (server_dir(self.work_root) / ".deployment_ports.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise DeploymentError("Ports are being allocated. Please try again shortly.") from error
            yield

    def allocate_port(self, user_id: str, project_id: str, requested: int | None = None,
                      preferred: int | None = None, skip: set[int] = frozenset()) -> int:
        """Caller holds port_allocation_lock until the allocation is recorded. Each project keeps its
        port while it is recorded; skip holds ports another program on this machine turned out to use."""
        used = set(skip)
        for directory in self.work_root.iterdir():
            if not directory.is_dir() or directory.is_symlink() or directory.name in SERVER_DIRS:
                continue
            for entry in self.read(directory.name)["deployments"]:
                if not isinstance(entry, dict):
                    continue
                if directory.name == user_id and entry.get("project_id") == project_id:
                    continue
                port = entry.get("port")
                if isinstance(port, int):
                    used.add(port)
        if requested is not None:
            if not FIRST_DEPLOYMENT_PORT <= requested <= 65535:
                raise DeploymentError("Deployment port must be between 9001 and 65535.")
            if requested in used:
                raise DeploymentError(f"Port {requested} is already assigned to another deployment.")
            return requested
        if preferred is not None and FIRST_DEPLOYMENT_PORT <= preferred <= 65535 and preferred not in used:
            return preferred
        for port in range(FIRST_DEPLOYMENT_PORT, 65536):
            if port not in used:
                return port
        raise DeploymentError("No deployment ports are available.")

    def save(self, user_id: str, artifact: dict):
        directory = user_artifacts_dir(self.work_root, user_id)
        directory.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".deployment-", suffix=".json")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(artifact, output, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, directory / "deployment_artifact.json")
        finally:
            Path(temporary).unlink(missing_ok=True)

    @contextmanager
    def locked(self, user_id: str):
        directory = user_artifacts_dir(self.work_root, user_id)
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "deployment_artifact.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise DeploymentError("Another deployment is in progress. Try again shortly.") from error
            yield

    @asynccontextmanager
    async def project_lock(self, user_id: str, project_id: str):
        """Only one start or stop of a project at a time; the next one waits its turn (up to
        PROJECT_LOCK_WAIT_SECONDS). Different projects never wait for each other, even of the same
        user: a build can take minutes. Their records share the user's deployment file, but each
        change of it (record) reads and writes it with no await in between, so they don't mix."""
        lock = self.project_locks.setdefault((user_id, project_id), asyncio.Lock())
        try:
            await asyncio.wait_for(lock.acquire(), PROJECT_LOCK_WAIT_SECONDS)
        except asyncio.TimeoutError as error:
            minutes = PROJECT_LOCK_WAIT_SECONDS // 60
            raise DeploymentError(f"This project is still being started or stopped after {minutes} minutes "
                                  "of waiting. Try again later.") from error
        try:
            yield
        finally:
            lock.release()

    def record(self, user_id: str, entry: dict):
        artifact = self.read(user_id)
        artifact["deployments"] = [old for old in artifact["deployments"]
                                   if not isinstance(old, dict) or old.get("project_id") != entry["project_id"]]
        entry["updated_at"] = datetime.now(TIMEZONE).isoformat()
        artifact["deployments"].append(entry)
        self.save(user_id, artifact)

    async def docker(self, *arguments: str, cwd: Path | None = None, error_size: int = 3000,
                     output_in_error: bool = False, timeout: int = 300) -> str:
        """Run docker; a failure raises DeploymentError with the end of stderr (and stdout, with output_in_error)."""
        try:
            process = await asyncio.create_subprocess_exec(
                "docker", *arguments, cwd=cwd,
                # Without the server's API keys: compose fills ${...} in a project's file from this.
                env=safe_environment(),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT if output_in_error else asyncio.subprocess.PIPE,
            )
        except OSError as error:
            raise DeploymentError(f"Cannot start Docker: {error}") from error
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if process.returncode is None:
                process.kill()
            await process.communicate()
            raise
        if process.returncode:
            message = (stdout if output_in_error else stderr).decode(errors="replace")
            raise DeploymentError(message[-error_size:] or "Docker command failed.")
        return stdout.decode()

    def compose_command(self, entry: dict) -> list[str]:
        return ["compose", "-p", entry["compose_project"], "-f", entry["compose_file"]]

    async def build(self, entry: dict, project_dir: Path):
        """Build the project's images. A failure shows the end of the build output, where the failed
        step's own output is (a compiler error or a failing test), not just "did not complete successfully"."""
        command = self.compose_command(entry)
        try:
            await self.docker(command[0], "--progress", "plain", *command[1:], "build",
                              cwd=project_dir, error_size=BUILD_ERROR_SIZE, output_in_error=True,
                              timeout=BUILD_TIMEOUT_SECONDS)
        except asyncio.TimeoutError as error:
            minutes = BUILD_TIMEOUT_SECONDS // 60
            raise DeploymentError(f"The build did not finish within {minutes} minutes.") from error

    async def healthy(self, network: str, service: str, port: int):
        """Wait until the preview relay serves the web application, using a short-lived curl container."""
        script = (
            f'for i in $(seq {HEALTH_CHECK_SECONDS}); do '
            'code=$(curl --silent --noproxy "*" --max-time 3 --output /dev/null --write-out "%{http_code}" "$URL"); '
            'case "$code" in [1-4][0-9][0-9]) exit 0;; esac; sleep 1; done; exit 1'
        )
        try:
            await asyncio.to_thread(build_image)
            await self.docker(
                "run", "--rm", "--network", network, "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--label", f"{SANDBOX_LABEL}=health-check",
                "--env", f"URL=http://{service}:{port}/", SANDBOX_IMAGE, "sh", "-c", script,
                timeout=HEALTH_CHECK_SECONDS * 5,
            )
        except (DeploymentError, SandboxError, asyncio.TimeoutError) as error:
            raise DeploymentError("The web application did not become healthy. Check its container logs.") from error

    async def preview_image(self) -> str:
        version = (await self.docker("version", "--format", "{{.Server.Version}}")).strip()
        major = re.match(r"\d+", version)
        if major is None or int(major[0]) < 28:
            raise DeploymentError("Isolated project previews require Docker Engine 28 or newer.")
        image = (await self.docker("inspect", "--format", "{{.Image}}", socket.gethostname())).strip()
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise DeploymentError("Cannot identify Brain's image for the isolated preview.")
        return image

    def isolate_project(self, config: dict, key: str, web: dict, port: int, image: str) -> dict:
        services = config["services"]
        networks = config.setdefault("networks", {})
        if PREVIEW_SERVICE in services or {PREVIEW_INGRESS, PREVIEW_INTERNAL} & networks.keys():
            raise DeploymentError("The brain-preview service and its preview network names are reserved.")
        for service in services.values():
            if service.get("network_mode") or service.get("external_links") or service.get("provider"):
                raise DeploymentError("Project services must use Brain-managed Compose networks.")
            service.pop("ports", None)
            service.pop("container_name", None)
            service["cap_drop"] = sorted(set(service.get("cap_drop") or []) | {"NET_RAW"})
            if not service.get("networks"):
                service["networks"] = {"default": None}
                networks.setdefault("default", {})
        for name in networks:
            networks[name] = isolated_bridge(
                name=f"{key}_isolated_{name}", labels={PROJECT_NETWORK_LABEL: "true"},
            )
        networks[PREVIEW_INTERNAL] = isolated_bridge()
        networks[PREVIEW_INGRESS] = {"driver": "bridge"}
        web["networks"][PREVIEW_INTERNAL] = {"aliases": ["brain-preview-target"]}
        preview = {
            "image": image, "pull_policy": "never", "user": "65534:65534",
            "entrypoint": ["python", "-I", "-c", PREVIEW_SCRIPT.read_text(encoding="utf-8"), str(port)],
            "cap_drop": ["ALL"], "read_only": True,
            "security_opt": ["no-new-privileges:true"],
            "sysctls": {"net.ipv4.ip_forward": "0", "net.ipv6.conf.all.forwarding": "0"},
            "networks": {
                PREVIEW_INTERNAL: {"interface_name": "project0"},
                PREVIEW_INGRESS: {"gw_priority": 1},
            },
        }
        services[PREVIEW_SERVICE] = preview
        return preview

    def reserve_port(self, user_id: str, project_id: str, entry: dict, config: dict, preview: dict,
                     generated: Path, requested: int | None, skip: set[int]) -> dict:
        """Choose the web service's port on this machine, write the compose file that publishes it
        (on 127.0.0.1 only), and record it before Docker work, so concurrent starts choose others."""
        with self.port_allocation_lock():
            port = self.allocate_port(user_id, project_id, requested=requested,
                                      preferred=entry.get("port"), skip=skip)
            preview["ports"] = [{"target": PREVIEW_PORT, "published": str(port),
                             "host_ip": "127.0.0.1", "protocol": "tcp"}]
            generated.write_text(json.dumps(config, indent=2), encoding="utf-8")
            entry = {**entry, "port": port, "url": f"http://localhost:{port}/"}
            self.record(user_id, entry)
            return entry

    async def up(self, user_id: str, project_id: str, entry: dict, config: dict, preview: dict,
                 generated: Path, project_dir: Path, requested: int | None) -> dict:
        """`docker compose up`; when another program uses the port, try the next free one."""
        skipped = set()
        while True:
            try:
                await self.docker(*self.compose_command(entry), "up", "-d", "--no-build", "--remove-orphans",
                                  cwd=project_dir)
                return entry
            except DeploymentError as error:
                if not PORT_IN_USE.search(str(error)):
                    raise
                if requested is not None:
                    raise DeploymentError(f"Port {requested} is already used by another program on this machine.") from error
                skipped.add(entry["port"])
                if len(skipped) >= PORT_ATTEMPTS:
                    raise DeploymentError("Could not find a free port on this machine.") from error
                entry = self.reserve_port(user_id, project_id, entry, config, preview, generated, requested, skipped)

    async def start(self, user_id: str, project_id: str, port: int | None = None, *,
                    rebuild: bool = False) -> dict:
        """Build and start the project. If it is running, return it as it is, or with rebuild=True
        build the new version while the old one keeps serving, then replace only the containers
        whose image or configuration changed (a gap of seconds, on the same port)."""
        async with self.project_lock(user_id, project_id):
            current = self.status(user_id, project_id)
            rebuilding = rebuild and current["status"] == "running"
            if current["status"] == "running" and not rebuilding:
                if port is not None and port != current.get("port"):
                    raise DeploymentError("Stop the server before changing its deployment port.")
                if self.ensure_expiry_fields(current):
                    self.record(user_id, current)
                self.schedule_expiry(user_id, current)
                return current
            project_dir = self.user_dir(user_id) / PROJECTS_DIR / project_id
            if not project_dir.is_dir() or project_dir.is_symlink():
                raise DeploymentError("The project directory does not exist or is a symbolic link.")
            compose = next((project_dir / name for name in COMPOSE_FILES if (project_dir / name).is_file()), None)
            if compose is None:
                raise DeploymentError("Add a compose.yaml with a web service and ports or expose before running this project.")
            key = "brain-" + hashlib.sha256(f"{user_id}/{project_id}".encode()).hexdigest()[:16]
            config = json.loads(await self.docker(
                "compose", "-p", key, "-f", str(compose), "config", "--format", "json", cwd=project_dir,
            ))
            # Only this form still names the env_file paths (the one above has read them already).
            raw_config = json.loads(await self.docker(
                "compose", "-p", key, "-f", str(compose), "config", "--format", "json",
                "--no-interpolate", "--no-env-resolution", cwd=project_dir,
            ))
            try:
                check_compose(config, raw_config, project_dir)
            except ComposePolicyError as error:
                raise DeploymentError(str(error)) from error
            services = config.get("services", {})
            candidates = [name for name, service in services.items() if service.get("ports") or service.get("expose")]
            if len(candidates) != 1:
                raise DeploymentError("The Compose file must have exactly one web service with ports or expose.")
            service_name = candidates[0]
            web = services[service_name]
            targets = [int(item["target"]) for item in web.get("ports", []) if item.get("protocol", "tcp") == "tcp"]
            targets += [int(str(value).split("/")[0]) for value in web.get("expose", []) if not str(value).endswith("/udp")]
            if len(set(targets)) != 1:
                raise DeploymentError("The web service must expose exactly one application port.")
            container_port = targets[0]
            if not 1 <= container_port <= 65535:
                raise DeploymentError("Application port must be between 1 and 65535.")
            preview = self.isolate_project(config, key, web, container_port, await self.preview_image())
            # Outside the project's folder and its Docker build context, and outside every folder
            # the sandbox mounts: the agent must not change it after compose_policy has checked it.
            cache_dir = user_cache_dir(self.work_root, user_id)
            cache_dir.mkdir(exist_ok=True)
            generated = cache_dir / f"{project_id}.compose.json"
            entry = {
                "user_id": user_id, "project_id": project_id, "port": current.get("port"),
                "container_port": container_port, "service": service_name, "compose_project": key,
                "compose_file": str(generated),
                # While rebuilding, the old version keeps serving, so the run stays "running".
                "status": "running" if rebuilding else "starting",
            }
            if rebuilding:
                entry = {**current, **entry}
            entry = self.reserve_port(user_id, project_id, entry, config, preview, generated, port, set())
            built = False
            try:
                await self.build(entry, project_dir)
                built = True
                entry = await self.up(user_id, project_id, entry, config, preview, generated, project_dir, port)
                ids = (await self.docker(*self.compose_command(entry), "ps", "-q", service_name)).splitlines()
                if len(ids) != 1:
                    raise DeploymentError("The web service did not create exactly one container.")
                entry["container_id"] = ids[0]
                await self.healthy(f"{key}_{PREVIEW_INGRESS}", PREVIEW_SERVICE, PREVIEW_PORT)
                entry["status"] = "running"
                started = self.now()
                entry["run_id"] = str(uuid4())
                entry["started_at"] = started.isoformat()
                entry["expires_at"] = datetime.fromtimestamp(
                    started.timestamp() + DEPLOYMENT_LIFETIME_SECONDS, TIMEZONE
                ).isoformat()
                entry.pop("error", None)
                self.record(user_id, entry)
                self.schedule_expiry(user_id, entry)
                return entry
            except (Exception, asyncio.CancelledError) as error:
                if rebuilding and not built:
                    # The new version did not build: the old one is still running, untouched.
                    self.record(user_id, current)
                    if isinstance(error, asyncio.CancelledError):
                        raise
                    message = str(error) or type(error).__name__
                    raise DeploymentError(f"{message}\n\nThe previous version is still running.") from error
                logs = ""
                try:
                    logs = await self.docker(*self.compose_command(entry), "logs", "--no-color", "--tail", "100")
                except Exception:
                    pass
                # Remove partial deployments so a failed health check does not
                # leave a web application running without an accessible link.
                try:
                    await self.docker(*self.compose_command(entry), "down")
                except Exception:
                    pass
                entry["status"] = "failed"
                entry["error"] = str(error) or type(error).__name__
                self.record(user_id, entry)
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise DeploymentError(entry["error"], logs) from error

    async def stop(self, user_id: str, project_id: str, *, reason: str = "manual",
                   expected_run_id: str | None = None, expected_expires_at: str | None = None) -> dict:
        async with self.project_lock(user_id, project_id):
            entry = self.status(user_id, project_id)
            if expected_run_id is not None and (
                entry.get("status") != "running" or entry.get("run_id") != expected_run_id
                or entry.get("expires_at") != expected_expires_at
            ):
                # A timer from a previous run must never stop a newer run.
                return entry
            if "compose_file" not in entry:
                if entry.get("status") == "running":
                    raise DeploymentError("The running deployment has no Compose configuration.")
                self.cancel_expiry(user_id, project_id)
                return entry
            # `stop` keeps containers and data so stopping never deletes volumes.
            await self.docker(*self.compose_command(entry), "stop")
            entry["status"] = "stopped"
            entry["stopped_at"] = self.now().isoformat()
            entry["stop_reason"] = reason
            entry.pop("error", None)
            self.record(user_id, entry)
            self.cancel_expiry(user_id, project_id)
            return entry
