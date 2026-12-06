# Brain - an Always-On Agent

Brain is a self-hosted AI development team. You describe what you want in a web dashboard; its
agents plan the work, write the code in your GitHub repository, build and run it in Docker,
check it, and commit it. You can run the result with one click, and schedule recurring
work, such as "add a new blog post every morning".

Brain runs on your own machine, with your own API keys. It has no database or separate frontend:
one FastAPI server (`server/`) serves the dashboard and runs the agents. The server needs outbound
internet access to call the configured model provider and GitHub; this is separate from the network
restrictions on deployed project services below.

## How a task flows

```mermaid
flowchart LR
    you([You: a requirement]) --> assistant
    assistant["Assistant<br/>understands the request"] --> architect
    architect["Architect<br/>plans the tasks"] --> developer
    developer["Developer<br/>builds, runs, verifies, commits"] -->|next task| developer
    developer --> github[(Your GitHub repository)]
```

- Each agent step is one task in a persistent queue, so work continues after a restart.
- The agents keep their records in the project's artifact files: requirements, the plan, and a
  log for each task. A blocked or failed task's **Details** button on the dashboard shows why it
  stopped.
- Each agent step runs in its own sandbox container. Project images are built and project services
  run in containers defined by the project's Docker Compose file, so the project can use its own
  language and framework.
- **Agent sandboxes can reach the public internet**, for example to download dependencies, but their
  firewall blocks private addresses such as Brain, the host and unrelated containers. **Deployed
  project services have no internet access while they run**; their image builds can download
  dependencies. See [Safety](#safety). Brain can therefore build self-contained web applications,
  such as a blog, a to-do list or a dashboard over their own data, but not a project that needs an
  outside service at runtime, such as a weather or AI API, sending email, or signing in with GitHub.
  The task's **Details** say why when an agent cannot fulfill such a requirement.

## Features

- **Projects** in your GitHub repositories. Brain checks it can push before it creates one.
  With **review branches**, the agents push to a new branch for you to merge with a pull request,
  not to your default branch.
- **Tasks**: submit a requirement in plain language and follow each agent step in the task list.
- **Schedules**: run a requirement every 10, 15 or 30 minutes, hourly, daily or weekly. Each run
  starts with the assistant agent and uses model tokens; missed runs while Brain is stopped are
  combined into one task when it starts again.
- **Run server**: start a project's Docker Compose stack and open it at `http://localhost:<port>/`.
- **Settings**: enter your API keys and GitHub login in the browser.
- **Costs**: each agent run's token usage is recorded per user.

## Getting started

Brain runs on macOS or Linux.

**You need:**
- **Docker** with Docker Engine 28 or newer: Docker Desktop on macOS (Settings → About shows its
  Engine version), or on Linux, Docker Engine with the Compose plugin, with your user in the `docker` group (otherwise every Docker command needs `sudo`).
- **One AI API key:** [OpenAI](https://platform.openai.com/api-keys) or
  [Anthropic](https://console.anthropic.com/). If you set both, the agents use OpenAI.
  The models are `gpt-6-luna` and `claude-opus-5-5` (`server/agents/runner/models.py`).
- **A GitHub account and token** that can push to the repositories you want Brain to work on.
  A fine-grained token with **Contents: Read and write** on those repositories is enough.

**Start Brain:**
```
git clone https://github.com/zhaoboly/brain.git
cd brain
./start.sh
```

Then open http://localhost:8080/. On the first start, the dashboard opens the **Settings** page:
enter one API key, your GitHub username and your token, and click **Save**. You can change them
there at any time; the new values apply to the next agent run, without a restart.

**Then:**
1. Click **New Project** and enter a GitHub repository URL, such as `https://github.com/you/blog.git`.
2. Write a requirement, for example "A personal blog with a home page listing posts", and click
   **Submit Task**.
3. Follow the agents in the task list. When the developer is done, click **Run server** and
   **Open webpage**.

`./start.sh` creates `.env` from `.env.example` if it doesn't exist; the settings page edits that
file. It also detects your machine's time zone for timestamps and schedules. It never uses `sudo`.
On macOS, the first start may ask you to let Docker access the folder Brain is in: allow it.

To stop Brain: `docker compose -f docker-compose.dev.yml stop`. Run `./start.sh` again to rebuild
and restart it. Your tasks, projects and schedules are kept in `workspace/` and continue after a
restart. Server log: `docker compose -f docker-compose.dev.yml logs --tail 100 server`.

## Safety

Brain's agents run shell commands and Docker, so it is built to contain them:

- **Localhost only:** Brain has no login. It is published on `127.0.0.1` only, and rejects other
  host names and cross-site requests (`server/main.py`).
- **Sandboxes:** each agent run's shell works in its own container, with the project's folder and
  workflow artifacts (and a read-only GitHub mirror for GitHub projects). It has no API keys or
  Docker socket; Compose operations are mediated by Brain (`server/agents/isolation/`).
- **Sandbox firewall:** a sandbox can reach the public internet, but its firewall blocks private
  addresses: not Brain's server, your machine, or unrelated containers. It can reach its own
  project's services when needed. This prevents an agent following instructions hidden in a web
  page from using Brain's API (`server/agents/harness/sandbox/firewall.sh`).
- **Project runtime network:** deployed project services run on isolated networks with no route to
  the host or internet. Brain's preview relay exposes the web service on localhost, and image builds
  retain network access for downloading dependencies (`server/agents/deployments/`). This runtime
  restriction does not apply to Brain's server integrations or to the separate agent sandbox.
- **Keys stay with the server:** agents and projects never get the API keys or the GitHub token.
  The server pushes to GitHub for them, through a mirror they can only read
  (`server/agents/github/git_mirror.py`). The settings page never sends saved keys to the browser.
- **Compose policy:** before a project runs, its compose file is checked for privileges, devices,
  host or container namespace sharing, external networks or volumes, host-network builds, and mounts,
  build contexts or files outside the project folder (`server/agents/deployments/compose_policy.py`).

The Brain server itself controls your Docker (it mounts `/var/run/docker.sock`) to run the
sandboxes and projects. Run Brain only on a machine where that is acceptable.

Running project services can communicate on their project's isolated Docker networks. They have
no route to Brain, the host, or the internet. A Brain-owned relay publishes the preview on
localhost. Docker image builds retain networking for dependency downloads, so review untrusted
Dockerfiles before building them.

To report a security problem, see [SECURITY.md](SECURITY.md); don't open a public issue.

## Developing Brain

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) for how to set up, test and
submit a change, and [CHANGELOG.md](CHANGELOG.md) for what changed in each version.

- `server/README.md` describes the server: tasks, schedules, costs, deployments and storage.
- `AGENTS.md` describes the architecture, for people and for AI coding agents.

The server does not reload by itself, because a reload would stop running agents. After a code
change:
```
docker compose -f docker-compose.dev.yml restart server
```

Tests:
```
docker compose -f docker-compose.dev.yml exec server python -m unittest discover -s tests
```

You can also work on Brain in the VS Code devcontainer (`.devcontainer/`, with the Dev Containers
extension) and run `./start.sh` from its terminal; Docker still runs on the host, and `./start.sh`
finds the host path of the project folder by itself. The devcontainer's clock is UTC, so start
Brain there with your time zone, for example `BRAIN_TIMEZONE=America/Toronto ./start.sh`.

## License

Copyright (C) 2026 Bo Zhao

Brain is free software: you can redistribute it and/or modify it under the terms of the
GNU Affero General Public License version 3 (AGPL-3.0), as published by the Free Software
Foundation. It comes with no warranty. If you change Brain and share it, or run a changed
version as a network service for others, you must publish your full source code under the
same license. See [LICENSE](LICENSE).
