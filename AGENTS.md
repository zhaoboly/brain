# AGENTS.md

This file provides guidance to AI coding agents (Claude Code, Codex and others) when working with code in this repository.

## Project overview

"Brain" is a FastAPI server (`server/`) where you submit tasks through a web page, the dashboard (`/dashboard`: the HTML in `templates/dashboard.html`, its CSS and JavaScript in `static/`, which `main.py` serves at `/static/`); deep agents (`server/agents/`) plan and build each task's project. It has no separate frontend and no database of its own.

## Common commands

### Run the dev stack
```bash
./start.sh   # docker compose -f docker-compose.dev.yml down, then up --build -d
```
`docker-compose.dev.yml` has one service, `server`: FastAPI on port 8080 on the host (8000 in the container), with `server/` bind-mounted at `/app`. It reads API keys from `.env` in the project root (git-ignored; copy it from `.env.example`), passed in with `env_file`. Keep it out of `server/`: that folder is the image build context and is bind-mounted at `/app`, where agents can read it.

End users run `./start.sh` directly on their Mac or Linux machine; the devcontainer is only an option for developing Brain. Inside the devcontainer, Docker runs on the Mac, so bind-mount paths must be host paths: the compose file uses `HOST_PROJECT_DIR`, and `./start.sh` works it out with `docker inspect` when VS Code hasn't set it. Don't remove that logic.

### Backend
- Tests: `docker compose -f docker-compose.dev.yml exec server python -m unittest discover -s tests` (no lint config). The container is `brain-server-1` (the compose file sets `name: brain` and no `container_name`); use the service name `server` with `docker compose`, not a container name.
- The server does not auto-reload, because a reload would stop running agents. After a code change run `docker compose -f docker-compose.dev.yml restart server`. A change to ports or volumes needs `./start.sh` instead (the container must be recreated).
- Tasks persist per user in `workspace/<user_id>/tasks_artifact.json` and continue after a restart. `workspace` is mounted at the same path inside and outside the container (`WORK_ROOT`), so bind mounts in the agents' project containers work.

## Coding guidelines
- Prioritize human readability: clear names, straightforward control flow, and small functions over clever or dense code, even at the cost of a few extra lines.

## Architecture

### Backend (`server/`, FastAPI)
- `agents/` is grouped by purpose; put new modules in the matching folder:
  - `runner/`: running one agent (`agent_runner.py`, its handoff and prompt texts);
  - `tasks/`: the task queue and schedules;
  - `deployments/`: running projects with Docker Compose, and the compose policy;
  - `isolation/`: the sandbox and the environment allowlist;
  - `github/`: push-access checks and the GitHub mirror;
  - `storage/`: per-user files (artifact paths, costs, projects);
  - `harness/`: what agents are given (prompts, skills, tools, the sandbox image).
- Handoffs: each agent step is one task, and an agent's `next_agent` becomes the next task. Only the links in `agents/runner/handoff.py`'s `ALLOWED_HANDOFFS` run (assistant → architect → developer → developer, developer → architect for a repair); each agent is told only its own (`handoff_rules`). Another handoff fails the task, and a request's chain stops as blocked after `MAX_CHAIN_STEPS` (60) steps (`TaskManager.check_handoff`). Keep both checks in the server, not only in the prompts.
- `main.py` wires up the task and deployment routers and, on startup, starts `TaskManager` (task queue and workers running `agents/runner/agent_runner.py`), `ScheduleManager` (cron-style scheduled tasks) and `DeploymentManager` (project containers, started through the host's Docker socket).
- No login: `auth/auth.py`'s `current_user` dependency returns the fixed `USER_ID` (`admin`). Routes still take `user_id` from it and data stays per user (`workspace/<user_id>/`), so real accounts can be added later by changing only `current_user`. Because there is no login and agents have shell and Docker access, Brain answers only to this machine: the compose file publishes it on `127.0.0.1`, and `main.py` rejects other `Host` names and cross-site `Origin`s on writes (`tests/test_local_only.py`). Keep these checks when changing `main.py` or the port.
- Agents use OpenAI or Claude, whichever has an API key (OpenAI when both do): `agents/runner/models.py`, whose models are fixed (the settings page shows them read-only); the keys are read at each run. Claude models stream, as their 128K-token default output limit requires.
- The settings page (`/settings`, from the account menu; `controller/settings_controller.py`, `env_settings.py`) edits `.env`, which the compose file mounts at `/config/.env`. Saving applies the API keys and the GitHub login at once; other settings apply after `./start.sh`. Agents' sandboxes can reach the server's port, and the server sees them at the same address as the browser, so the API never returns secret values and can change only known settings and names already in `.env` (no new names such as a base URL that would send the keys elsewhere). Keep both rules.
- Agents and their projects never get the API keys: the sandbox and `docker` for projects run with `agents/isolation/safe_environment.py`'s allowlist, not the server's environment. Before Run starts a project, `agents/deployments/compose_policy.py` rejects compose files that reach outside the project folder (host mounts, `privileged`, host namespaces, outside `env_file`/secrets/build contexts). Keep both when changing `agent_runner.py` or `deployment_manager.py`.
- `agents/harness/` holds what the agents are given to work with: `prompts/` (the architect and developer prompts), `skills/` (the skill added to the developer prompt, `commit-project`), `tools/` (`project_tools.py`) and `sandbox/` (the sandbox image's Dockerfile); MCP configs will go there too.
- Agents' shell commands run in a sandbox, not in `server`: one `brain-sandbox` container per agent run (`agents/isolation/sandbox.py`), with only the project folder, its artifacts and a per-project HOME volume, no API keys and no Docker. It is a thin shell (git, curl, jq, python3), with no language toolchains: projects build, run and are tested in their own containers from their own Dockerfiles, so each project picks its own Java, Node or Python version. `DeploymentManager` builds with `--progress plain` and returns the end of the build output, so a failed compile or test reaches the agent. Its start and stop lock one project, not the user (`project_lock`): two projects build at the same time, and a second start of the same project waits instead of failing. The server builds the image at startup and removes leftover sandboxes. Agents run Docker Compose through the `compose_*` tools (`DeploymentManager`, checked by `compose_policy.py`) and reach GitHub through the `git_pull`/`git_push` tools (`agents/github/git_mirror.py`: a server-owned bare mirror per project, read-only in the sandbox; the server never runs git inside the agent's repository). The sandbox's firewall (`agents/harness/sandbox/firewall.sh`) rejects every private address, so agents can't reach Brain's API (which has no login), the host or other containers; `join_project_networks` opens only the project's own networks and refuses one that contains the server. A helper container with `NET_ADMIN` sets the rules from outside, and a sandbox whose firewall can't be set doesn't start. Don't give the sandbox the Docker socket, the keys, the server's git config, or any capability.
- A running project has no internet and no route to Brain or the host: `DeploymentManager.isolate_project` rewrites every network in the project's compose file as an internal bridge (Docker's `gateway_mode_ipv4: isolated`, so Docker Engine 28 or newer), labeled `brain.project-network` (`PROJECT_NETWORK_LABEL` in `agents/isolation/sandbox.py`); `join_project_networks` joins only networks with that label. It also drops the services' `ports` and `NET_RAW`. The browser reaches the web service through the `brain-preview` service, a relay (`agents/deployments/preview_relay.py`) run from Brain's own image with no capabilities and a read-only filesystem: it is the only service published, on `127.0.0.1`, and it connects to the web service only through its interface on the internal preview network. Image builds keep Docker's normal build network, so Dockerfiles can download dependencies; the agents' prompts tell them to download everything in the build. Keep these when changing `deployment_manager.py`.

### Project types
Projects are `github` projects (a repo URL, committed with `agents/harness/skills/commit-project`); the dashboard's New Project dialog asks only for the URL. A task for a project with no stored record is rejected with 404 (`find_project` in `controller/task_controller.py`). Creating a `github` project first checks push access with `.env`'s `GITHUB_USERNAME`/`GITHUB_TOKEN` (`agents/github/github_access.py`, a `GET` of `info/refs?service=git-receive-pack`, which GitHub answers 200 only with write access) and rejects it with 403 otherwise.
