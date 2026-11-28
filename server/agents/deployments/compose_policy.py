"""Reject compose files that would give a project's containers power over this machine.

Brain runs a project's compose file with the host's Docker, and agents (or a cloned repository)
write that file. Without these checks, `volumes: ["/:/host"]` or `privileged: true` in it would
give the project root access to the machine when someone clicks Run.

A project may use its own folder, named volumes, its own networks, and normal images and builds.
It may not:
- share the host's namespaces or devices, or add privileges (privileged, cap_add, pid: host, ...);
- mount or read anything outside its folder (bind mounts, env_file, secrets, configs, builds);
- reach other containers' volumes, namespaces or networks (volumes_from, container:..., external).

The checks read two forms of `docker compose config --format json`: the normal one, and one made
with --no-interpolate --no-env-resolution, the only form that still names the env_file paths.
"""

from pathlib import Path


# Settings that give a container more power than a normal one.
FORBIDDEN_SERVICE_SETTINGS = (
    "privileged", "cap_add", "devices", "device_cgroup_rules", "security_opt",
    "cgroup_parent", "userns_mode", "volumes_from",
)
# Settings that share a namespace: "host" or "container:<name>" reach outside the project.
NAMESPACE_SETTINGS = ("pid", "ipc", "uts", "cgroup", "network_mode")
FORBIDDEN_BUILD_SETTINGS = ("ssh", "privileged", "entitlements")


class ComposePolicyError(Exception):
    """The compose file is not allowed: the message lists every problem."""


def check_compose(config: dict, raw_config: dict, project_dir: Path) -> None:
    """Raise ComposePolicyError unless the project's compose configuration stays within its folder."""
    project = project_dir.resolve()
    problems = []
    for name, service in (config.get("services") or {}).items():
        problems += [f"service {name}: {problem}" for problem in service_problems(service, project)]
    for name, raw_service in (raw_config.get("services") or {}).items():
        for env_file in raw_service.get("env_file") or []:
            path = env_file["path"] if isinstance(env_file, dict) else env_file
            if "$" in path or not inside(path, project):
                problems.append(f"service {name}: env_file {path} is outside the project folder")
    problems += top_level_problems(config, project)
    if problems:
        raise ComposePolicyError("The compose file is not allowed: " + "; ".join(problems) + ".")


def service_problems(service: dict, project: Path) -> list[str]:
    problems = [f"{setting} is not allowed" for setting in FORBIDDEN_SERVICE_SETTINGS if service.get(setting)]
    for setting in NAMESPACE_SETTINGS:
        value = str(service.get(setting) or "")
        if value == "host" or value.startswith("container:"):
            problems.append(f"{setting}: {value} is not allowed")
    for volume in service.get("volumes") or []:
        if volume.get("type") == "bind" and not inside(volume.get("source", ""), project):
            problems.append(f"bind mount {volume.get('source')} is outside the project folder")
        elif volume.get("type") not in ("bind", "volume", "tmpfs"):
            problems.append(f"a {volume.get('type')} mount is not allowed")
    build = service.get("build") or {}
    problems += [f"build {setting} is not allowed" for setting in FORBIDDEN_BUILD_SETTINGS if build.get(setting)]
    if build.get("network") == "host":
        problems.append("build network: host is not allowed")
    contexts = [build.get("context", "")] + list((build.get("additional_contexts") or {}).values())
    for context in contexts:
        if is_local_path(context) and not inside(context, project):
            problems.append(f"build context {context} is outside the project folder")
    for secret in (build.get("secrets") or []):
        if isinstance(secret, dict) and secret.get("file") and not inside(secret["file"], project):
            problems.append(f"build secret {secret['file']} is outside the project folder")
    return problems


def top_level_problems(config: dict, project: Path) -> list[str]:
    problems = []
    for name, volume in (config.get("volumes") or {}).items():
        volume = volume or {}
        device = (volume.get("driver_opts") or {}).get("device")
        if volume.get("external"):
            problems.append(f"volume {name}: external volumes are not allowed")
        elif device and not inside(device, project):
            problems.append(f"volume {name}: device {device} is outside the project folder")
    for name, network in (config.get("networks") or {}).items():
        if (network or {}).get("external"):
            problems.append(f"network {name}: external networks are not allowed")
    for kind in ("secrets", "configs"):
        for name, item in (config.get(kind) or {}).items():
            path = (item or {}).get("file")
            if path and not inside(path, project):
                problems.append(f"{kind[:-1]} {name}: file {path} is outside the project folder")
    return problems


def is_local_path(context: str) -> bool:
    """Build contexts may also be URLs, images (docker-image://...) or other services (service:...)."""
    return bool(context) and ":" not in context.split("/")[0]


def inside(path: str, project: Path) -> bool:
    """Whether path, after following symbolic links, is the project folder or inside it."""
    resolved = (project / path).resolve()
    return resolved == project or project in resolved.parents
