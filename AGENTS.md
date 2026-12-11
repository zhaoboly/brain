# AGENTS.md

Brain is a FastAPI server (`server/`) with a dashboard. Its agents plan and build user projects in sandboxes. Read the code for how it works; this file has only commands and rules.

## Commands

- Start or recreate the dev stack: `./start.sh`. Use it after a change to ports or volumes.
- Apply a code change: `docker compose -f docker-compose.dev.yml restart server`. The server does not reload automatically, because a reload stops running agents.
- Run tests: `docker compose -f docker-compose.dev.yml exec server python -m unittest discover -s tests`. There is no lint config.

## Rules

### Code
- Make code easy to read: clear names, simple control flow, small functions.
- Put new modules in the matching folder of `server/agents/`.

### Configuration
- Keep `.env` in the project root, not in `server/`. Agents can read `server/` (it is mounted at `/app`).
- Do not remove the `HOST_PROJECT_DIR` logic in `./start.sh`. In the devcontainer, bind mounts need host paths.
- Keep `workspace` at the same path inside and outside the container (`WORK_ROOT`). Project containers' bind mounts need it.

### Security
Brain has no login, and agents have shell and Docker access. Keep each of these checks in the server, not only in prompts or skills:
- Accept only this machine: publish on `127.0.0.1`, and reject other `Host` names and cross-site `Origin`s on writes (`main.py`).
- The settings API never returns secret values and changes only known settings and names that are already in `.env`.
- Agents and projects never get the API keys: use the allowlist in `agents/isolation/safe_environment.py`.
- Reject compose files that reach outside the project folder (`agents/deployments/compose_policy.py`).
- Never give the sandbox the Docker socket, the keys, the server's git config, or any capability. If its firewall cannot be set, the sandbox does not start.
- Agents must not reach Brain, the host or other containers. Running projects have no internet, and only the `brain-preview` relay is published.
- The sandbox never sees `workspace/<user_id>/cache/`.
- Only the handoffs in `ALLOWED_HANDOFFS` run, and a chain stops after `MAX_CHAIN_STEPS`.
- With review branches, `git_push` pushes only to the current review branch.
