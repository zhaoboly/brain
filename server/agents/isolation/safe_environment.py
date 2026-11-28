"""The environment for commands that agents or their projects control.

The server's own environment holds the API keys from .env (ANTHROPIC_API_KEY, OPENAI_API_KEY,
GITHUB_TOKEN, ...). Agents' shell commands and `docker compose` for their projects get only the
variables below, so neither a command an agent types, a package's install script, nor a
`${ANTHROPIC_API_KEY}` in a compose file can read those keys.
"""

import os


SAFE_VARIABLES = (
    # Finding programs, the home folder (git and Docker read their config there), and the locale.
    "PATH", "HOME", "USER", "LANG", "LC_ALL", "TERM", "TZ",
    # Where projects live.
    "WORK_ROOT",
    # Reaching Docker.
    "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH",
    # Networks that need a proxy or their own certificates.
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR",
)


def safe_environment() -> dict[str, str]:
    """The server's environment, limited to SAFE_VARIABLES."""
    return {name: os.environ[name] for name in SAFE_VARIABLES if name in os.environ}
