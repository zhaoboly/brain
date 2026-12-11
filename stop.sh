#!/bin/bash
# Stop Brain, and the agents' sandboxes and the projects it started. Brain otherwise keeps running
# (restart: unless-stopped), and the server removes these containers only at its next start.
# Tasks, projects, schedules and project volumes are kept; ./start.sh continues them.
set -euo pipefail
cd "$(dirname "$0")"

# The server first, so it starts no new sandboxes or projects.
docker compose -f ./docker-compose.dev.yml stop

# The same containers that the server removes at startup (remove_leftover_sandboxes in
# agents/isolation/sandbox.py, remove_leftover_projects in agents/deployments/deployment_manager.py).
for sandbox in $(docker ps -aq --filter label=brain.sandbox); do
  docker rm -f "$sandbox" > /dev/null
done
for project in $(docker compose ls --all --quiet | grep -E '^brain-[0-9a-f]{16}$' || true); do
  docker compose -p "$project" down
done

echo "Brain is stopped. Run ./start.sh to start it again."
