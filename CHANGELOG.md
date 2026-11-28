# Changelog

All notable changes to Brain are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Contributor guide (`CONTRIBUTING.md`), issue forms and a pull request template.
- A **Retry** button next to each failed task, which puts it back into the queue.
- A security policy (`SECURITY.md`): how to report a vulnerability privately, and what is in scope.
- GitHub Actions runs the tests on every pull request and push to `main`, builds the server image
  and checks the compose file (`.github/workflows/tests.yml`).

### Changed
- `python-dotenv`, `httpx` and `websockets` are pinned to exact versions, like the other
  dependencies.

### Fixed
- A short network outage no longer fails an agent step: model calls retry for about 40 seconds,
  and a step that still can't reach the model runs once more a minute later.
- Two projects can be deployed at the same time: one project's long build no longer refuses another
  project's **Run server** or `compose_up` ("Another deployment is in progress"). A second start or
  stop of the same project waits its turn (up to 10 minutes) instead of failing.

## [0.1.0]

The first public release.

### Added
- A web dashboard: submit a requirement in plain language and follow each agent step in the task
  list, with the tokens each task used and a **Details** view for blocked and failed tasks.
- Three agents linked by handoffs: the assistant records the requirement, the architect plans it,
  and the developer builds, runs, verifies and commits each planned task. The server allows only
  the expected handoffs and stops a request after 60 agent steps.
- Projects in your GitHub repositories, checked for push access when they are created, with an
  editable description.
- Schedules: run a requirement every 10, 15 or 30 minutes, hourly, daily or weekly.
- **Run server:** start a project's Docker Compose stack and open it, for 10 minutes.
- A settings page for the API keys (OpenAI or Anthropic) and the GitHub login.
- Safety: localhost only, a sandbox with a firewall for each agent run, no keys for agents or
  projects, and a compose policy for projects.
