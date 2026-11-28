#!/bin/bash
# Rebuild and restart the dev stack.
set -euo pipefail
cd "$(dirname "$0")"

# Inside the devcontainer, Docker runs on the Mac, so bind-mount paths must be
# Mac paths (see docker-compose.dev.yml). VS Code sets HOST_PROJECT_DIR, but
# only in terminals opened after a window reload; if it's missing, ask Docker
# which Mac folder is mounted at this project's path in this container.
if [ -z "${HOST_PROJECT_DIR:-}" ] && [ -f /.dockerenv ]; then
  HOST_PROJECT_DIR=$(docker inspect "$(hostname)" \
    --format "{{range .Mounts}}{{if eq .Destination \"$PWD\"}}{{.Source}}{{end}}{{end}}" 2>/dev/null || true)
  if [ -z "$HOST_PROJECT_DIR" ]; then
    echo "Can't find the host folder for $PWD. Reload the VS Code window, or set HOST_PROJECT_DIR." >&2
    exit 1
  fi
  export HOST_PROJECT_DIR
  echo "Using host project folder: $HOST_PROJECT_DIR"
fi

# A new install has no .env: start from .env.example. The dashboard then opens the settings page,
# where the user enters an API key. (Compose needs the file to exist: it is the server's env_file,
# and it is mounted for the settings page; Docker would create a missing mount source as a folder.)
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "Created .env from .env.example. Open http://localhost:8080 to enter an API key."
fi

# The time zone for timestamps and schedules: this machine's own zone (macOS and Linux link
# /etc/localtime to .../zoneinfo/<Area>/<City>), or UTC if it can't be told. It is detected, not a
# setting; only a BRAIN_TIMEZONE exported in the shell overrides it (the devcontainer's clock is UTC).
# Always exported, so a BRAIN_TIMEZONE line in .env cannot change it.
if [ -z "${BRAIN_TIMEZONE:-}" ]; then
  localtime=$(readlink /etc/localtime 2>/dev/null || true)
  if [[ "$localtime" == */zoneinfo/* ]]; then
    BRAIN_TIMEZONE="${localtime##*/zoneinfo/}"
  elif [ -s /etc/timezone ]; then
    BRAIN_TIMEZONE="$(head -n 1 /etc/timezone)"
  else
    BRAIN_TIMEZONE=UTC
  fi
fi
export BRAIN_TIMEZONE
echo "Using time zone: $BRAIN_TIMEZONE"

docker compose -f ./docker-compose.dev.yml down
docker compose -f ./docker-compose.dev.yml up --build -d
