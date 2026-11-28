# Changelog

All notable changes to Brain are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- The dashboard's footer shows Brain's version, with links to the source code and the issues.

### Changed
- A task or schedule for a project that was never created is rejected (404) instead of running
  as a `local` project. Projects are GitHub repositories only.
- Brain no longer starts again by itself after `docker compose ... stop` when Docker restarts
  (the compose file's `restart` is now `unless-stopped`).
- The server starts and stops its task queue, schedules and deployments in a FastAPI `lifespan`
  handler, which replaces the deprecated `on_event` handlers.

## [0.1.0] - 2026-11-28

The first public release.

### Added
- A web dashboard: submit a requirement in plain language and follow each agent step in the task
  list, with the tokens each task used and a **Details** view for blocked and failed tasks.
- A **Retry** button next to each failed task, which puts it back into the queue.
- Three agents linked by handoffs: the assistant records the requirement, the architect plans it,
  and the developer builds, runs, verifies and commits each planned task. The server allows only
  the expected handoffs and stops a request after 60 agent steps.
- Model calls retry for about 40 seconds, and a step that still can't reach the model runs once
  more a minute later, so a short network outage doesn't fail a step.
- Projects in your GitHub repositories, checked for push access when they are created, with an
  editable description.
- Schedules: run a requirement every 10, 15 or 30 minutes, hourly, daily or weekly.
- **Run server:** start a project's Docker Compose stack and open it, for 10 minutes. Two projects
  can build and run at the same time; a second start or stop of the same project waits its turn
  (up to 10 minutes).
- A settings page for the API keys (OpenAI or Anthropic) and the GitHub login.
- Safety: localhost only, a sandbox with a firewall for each agent run, no keys for agents or
  projects, and a compose policy for projects.
- A security policy (`SECURITY.md`), a contributor guide (`CONTRIBUTING.md`), a code of conduct
  (`CODE_OF_CONDUCT.md`), issue forms and a pull request template.
- GitHub Actions runs the tests on every pull request and push to `main`, builds the server image
  and checks the compose file (`.github/workflows/tests.yml`). Dependabot proposes updates to the
  pinned dependencies, the actions and the base images (`.github/dependabot.yml`).

[Unreleased]: https://github.com/zhaoboly/brain/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/zhaoboly/brain/releases/tag/v0.1.0
