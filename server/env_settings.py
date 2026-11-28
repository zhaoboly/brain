"""Reading and changing the settings in the project's .env file, for the settings page.

docker-compose.dev.yml mounts .env at /config/.env (BRAIN_ENV_FILE), outside /app, and also passes it
to the server as its environment when the container is created. Saving here edits the file in place,
keeping its comments and order, and applies the keys the server reads when it uses them (the API
keys and the GitHub login) at once. Every other setting takes effect after ./start.sh.

Agents' sandboxes can reach the server's HTTP port (see controller/settings_controller.py), so
secret values never leave this module: the page only learns whether they are set. For the same
reason the page can change only the settings it knows and those already in the file. A new name,
such as a base URL that would send the API keys elsewhere, can be added only by editing .env.
"""

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from agents.runner.models import ANTHROPIC_MODEL, OPENAI_MODEL
from time_settings import TIMEZONE_NAME


ENV_FILE = Path(os.getenv("BRAIN_ENV_FILE", "/config/.env"))

NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
LINE_PATTERN = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
PLAIN_VALUE = re.compile(r"[A-Za-z0-9_./:@+=,%~-]*")
SECRET_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


@dataclass(frozen=True)
class KnownSetting:
    description: str
    applies_now: bool  # the server reads it each time it is used, so a save applies it at once


KNOWN_SETTINGS = {
    "OPENAI_API_KEY": KnownSetting(
        "One of the two API keys is required. With both, the agents use OpenAI.", True),
    "ANTHROPIC_API_KEY": KnownSetting(
        "One of the two API keys is required.", True),
    "GITHUB_USERNAME": KnownSetting("The GitHub user that pushes github projects.", True),
    "GITHUB_TOKEN": KnownSetting(
        "A GitHub token with write access to your github projects' repositories.", True),
}

# Shown on the page after the named setting, read-only: the models are fixed in
# agents/runner/models.py, and ./start.sh detects the time zone (time_settings.py).
FIXED_SETTINGS = {
    "OPENAI_API_KEY": {"name": "OPENAI_MODEL", "value": OPENAI_MODEL,
                       "description": "The OpenAI model the agents use."},
    "ANTHROPIC_API_KEY": {"name": "ANTHROPIC_MODEL", "value": ANTHROPIC_MODEL,
                          "description": "The Claude model the agents use."},
    "GITHUB_TOKEN": {"name": "BRAIN_TIMEZONE", "value": TIMEZONE_NAME,
                     "description": "The time zone for timestamps and schedules, detected from this machine."},
}

write_lock = threading.Lock()


class SettingsError(ValueError):
    pass


def is_secret(name: str) -> bool:
    return any(word in name.upper() for word in SECRET_WORDS)


def parse_value(raw: str) -> str:
    """The value as docker compose reads it: quotes removed, or an unquoted value's ` #` comment."""
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        value = raw[1:-1]
        if raw[0] == '"':
            value = value.replace('\\"', '"').replace("\\\\", "\\")
        return value
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def format_value(value: str) -> str:
    if PLAIN_VALUE.fullmatch(value):
        return value
    if "'" not in value:
        return f"'{value}'"  # single quotes: compose reads the value literally, $ included
    if "$" in value:
        raise SettingsError("A value cannot contain both ' and $.")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def read_values(path: Path | None = None) -> dict[str, str]:
    """The settings in the file, in order; a name set twice keeps its last value, as compose does."""
    values = {}
    for line in read_lines(path):
        match = LINE_PATTERN.match(line)
        if match:
            values[match.group(1)] = parse_value(match.group(2))
    return values


def read_lines(path: Path | None) -> list[str]:
    path = path or ENV_FILE
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        raise SettingsError(
            "The settings file is not available to the server. Run ./start.sh to recreate the server container."
        ) from None


def list_settings(path: Path | None = None) -> list[dict]:
    """Every known setting and every setting in the file, and the fixed models. Secret values are
    left out."""
    values = read_values(path)
    fixed_names = {fixed["name"] for fixed in FIXED_SETTINGS.values()}
    names = list(KNOWN_SETTINGS) + [
        name for name in values if name not in KNOWN_SETTINGS and name not in fixed_names
    ]
    settings = []
    for name in names:
        known = KNOWN_SETTINGS.get(name)
        value = values.get(name, "")
        secret = is_secret(name)
        settings.append({
            "name": name,
            "value": None if secret else value,
            "secret": secret,
            "set": value != "",
            "description": known.description if known else "",
            "applies_now": bool(known and known.applies_now),
            "read_only": False,
            "required": any(name in group for group in REQUIRED_GROUPS),
        })
        if name in FIXED_SETTINGS:
            settings.append({
                **FIXED_SETTINGS[name], "secret": False, "set": True,
                "applies_now": True, "read_only": True, "required": False,
            })
    return settings


# Brain needs a model and GitHub: one of the API keys, and the GitHub login. Each group lists
# the settings of which at least one must be set.
REQUIRED_GROUPS = [
    ["OPENAI_API_KEY", "ANTHROPIC_API_KEY"],
    ["GITHUB_USERNAME"],
    ["GITHUB_TOKEN"],
]


def missing_required(values: dict[str, str]) -> list[str]:
    """The required groups with no value, as "A or B"."""
    return [" or ".join(group) for group in REQUIRED_GROUPS
            if not any(values.get(name, "").strip() for name in group)]


def is_complete(path: Path | None = None) -> bool:
    """Whether every required setting is set, so Brain can run."""
    return not missing_required(read_values(path))


def check_change(name: str, value: str, editable: set[str]) -> None:
    if name in {fixed["name"] for fixed in FIXED_SETTINGS.values()}:
        raise SettingsError(f"{name} is fixed and cannot be changed.")
    if not NAME_PATTERN.fullmatch(name):
        raise SettingsError(f"'{name}' is not a valid setting name.")
    if name not in editable:
        raise SettingsError(f"{name} is not a setting that can be changed here.")
    if "\n" in value or "\r" in value or "\0" in value:
        raise SettingsError(f"{name}: a value must be one line.")


def save_settings(changes: dict[str, str], path: Path | None = None) -> list[str]:
    """Write the changed values to the file, then apply the ones the server reads on use.

    An empty value clears a setting (the line stays, as `NAME=`). Returns the names that take
    effect only after ./start.sh."""
    with write_lock:
        lines = read_lines(path)
        editable = set(KNOWN_SETTINGS) | set(read_values(path))
        for name, value in changes.items():
            check_change(name, value, editable)
        missing = missing_required(read_values(path) | changes)
        if missing:
            raise SettingsError("Required: " + ", ".join(missing) + ".")
        formatted = {name: f"{name}={format_value(value.strip())}" for name, value in changes.items()}

        written = set()
        for index, line in enumerate(lines):
            match = LINE_PATTERN.match(line)
            if match and match.group(1) in formatted:
                lines[index] = formatted[match.group(1)]
                written.add(match.group(1))
        lines += [formatted[name] for name in formatted if name not in written]
        write_in_place(path or ENV_FILE, "\n".join(lines) + "\n")

    for name, value in changes.items():
        apply_now(name, value.strip())
    return [name for name in changes if not KNOWN_SETTINGS.get(name, KnownSetting("", False)).applies_now]


def write_in_place(path: Path, text: str) -> None:
    # The file is a bind mount of one file, which a rename cannot replace, so rewrite its content.
    with path.open("r+", encoding="utf-8") as file:
        file.seek(0)
        file.write(text)
        file.truncate()
        file.flush()
        os.fsync(file.fileno())


def apply_now(name: str, value: str) -> None:
    known = KNOWN_SETTINGS.get(name)
    if not known or not known.applies_now:
        return
    if value:
        os.environ[name] = value
    else:
        os.environ.pop(name, None)
