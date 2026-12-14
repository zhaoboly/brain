# Brain - an Always-On Agent

Brain is a self-hosted AI development team. You describe what you want in a web dashboard. Its
agents plan the work, write the code in your GitHub repository, build and run it in Docker, check
it, and commit it. You can run the result with one click, and schedule recurring work, for example
"add a new blog post every morning".

Brain runs on your machine, with your API keys.


![The Brain dashboard: the token balance, the project and its settings, the requirement box, and the task list](docs/images/dashboard.png)

## How a task flows

```mermaid
flowchart LR
    you([You: a requirement]) --> assistant
    assistant["Assistant<br/>understands the request"] --> architect
    architect["Architect<br/>plans the tasks"] --> developer
    developer["Developer<br/>builds, runs, verifies, commits"] -->|next task| developer
    developer --> github[(Your GitHub repository)]
```

- Each agent step is one task in a persistent queue. Work continues after a restart.
- The agents record the requirements, the plan and a log for each task. If a task is blocked or
  fails, its **Details** button shows why.
- Each project builds, runs and tests in its own containers, from its own Dockerfile. It can use
  any language or framework.
- **Projects have no internet access when they run** (see [Safety](#safety)). Only the image build
  can download. So Brain builds web applications that work alone, for example a blog, a to-do list
  or a dashboard over their own data. Brain rejects a requirement that needs an outside service at
  runtime, for example a weather or AI API, email, or sign-in with GitHub. The task's **Details**
  give the reason.

## Features

- **Projects** in your GitHub repositories. Brain makes sure that it can push before it creates a
  project. With **review branches**, the agents push to a new branch, and you merge it with a pull
  request.
- **Tasks**: submit a requirement in plain language, and follow each agent step in the task list.
- **Schedules**: run a requirement every 10, 15 or 30 minutes, hourly, daily or weekly.
- **Run server**: start a project and open it in your browser.
- **Settings**: enter your API keys and GitHub login in the browser.
- **Costs**: Brain records the token usage of each agent run.

## Getting started

Brain runs on macOS or Linux.

**You need:**
- **Docker Engine 28 or newer.** On macOS, use Docker Desktop (Settings → About shows the Engine
  version). On Linux, use Docker Engine with the Compose plugin, and add your user to the `docker`
  group.
- **One AI API key:** [OpenAI](https://platform.openai.com/api-keys) or
  [Anthropic](https://console.anthropic.com/). If you set both, the agents use OpenAI. The Settings
  page shows the models.
- **A GitHub token** that can push to the repositories for Brain. A fine-grained token with
  **Contents: Read and write** on those repositories is sufficient.

**Start Brain** in a terminal on your machine, not in the VS Code devcontainer. The devcontainer is
only for developing Brain.
```
git clone https://github.com/zhaoboly/brain.git
cd brain
./start.sh
```

Open http://localhost:8080/. At the first start, the Settings page opens. Enter one API key, your
GitHub username and your token, then click **Save**. Changes apply to the next agent run, without a
restart. On macOS, Docker can ask for access to the Brain folder: allow it.

**Then:**
1. Click **New Project** and enter a GitHub repository URL, for example
   `https://github.com/you/blog.git`.
2. Write a requirement, for example "A personal blog with a home page listing posts", and click
   **Submit Task**.
3. Follow the agents in the task list. When the developer finishes, click **Run server** and
   **Open webpage**.

**Stop and restart:**
- Stop: `./stop.sh`. Otherwise Brain keeps running, and starts again with Docker, so its
  schedules keep running agents.
- Start again: `./start.sh`. Your tasks, projects and schedules are in `workspace/` and continue.

## Safety

Brain's agents run shell commands and Docker. Brain contains them:

- **Localhost only:** Brain has no login. It listens only on `127.0.0.1` and rejects other host
  names and cross-site requests.
- **Sandboxes:** each agent run works in its own container, with only its project folder. It has
  no API keys and no Docker access.
- **Sandbox firewall:** a sandbox can reach the internet, but no private address: not Brain, not
  your machine, not other containers. So an agent that follows instructions hidden in a web page
  cannot use Brain's API.
- **Keys stay with the server:** agents and projects never get the API keys or the GitHub token.
  The server pushes to GitHub for them. The Settings page never sends saved keys to the browser.
- **Compose policy:** Brain does not run a project whose compose file reaches outside the project
  folder, for example with host mounts, privileged mode or host namespaces.
- **Isolated projects:** running projects have no route to Brain, your machine or the internet. A
  relay owned by Brain publishes the preview on localhost.

Limits:
- The Brain server controls your Docker (it mounts `/var/run/docker.sock`). Run Brain only on a
  machine where this is acceptable.
- Image builds can use the network to download dependencies. Review untrusted Dockerfiles before
  you build them.

To report a security problem, see [SECURITY.md](SECURITY.md). Do not open a public issue.

## Developing Brain

See [CONTRIBUTING.md](CONTRIBUTING.md) to set up, test and submit a change, and
[CHANGELOG.md](CHANGELOG.md) for the changes in each version.

## License

Copyright (C) 2026 Bo Zhao

Brain is free software under the GNU Affero General Public License version 3 (AGPL-3.0). It has no
warranty. If you change Brain and share it, or run a changed version as a network service for
others, you must publish your full source code under the same license. See [LICENSE](LICENSE).
