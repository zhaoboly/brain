# Contributing to Brain

Thank you for helping. Bug reports, ideas and pull requests are all welcome. Everyone who takes
part follows the [code of conduct](CODE_OF_CONDUCT.md).

## Before you start

- **Bugs and ideas:** open an issue with the bug report or feature request form.
- **Security problems:** do not open an issue. Use the repository's **Security** tab,
  **Report a vulnerability**, so the report stays private until it is fixed. See
  [SECURITY.md](SECURITY.md) for what to include and what counts as a vulnerability.
- **Larger changes** (a new agent, a new project type, a change to the sandbox or the task queue):
  open an issue first, so we can agree on the design before you write the code.

## Set up

You need Docker, as for running Brain (see the README). Run `./start.sh` and `./stop.sh` in a
terminal on your machine, not in the VS Code devcontainer.

```
git clone <your fork's URL> brain
cd brain
./start.sh
```

Open http://localhost:8080/ and enter one API key and your GitHub login on the settings page. You
need a key only to run agents: the tests never call a model.

You can edit the code in the VS Code devcontainer (`.devcontainer/`), but start and stop Brain on
your machine. The commands below to restart the server and run the tests work in both.

## Change, restart, test

The server does not reload by itself, because a reload would stop running agents. After a change:

```
docker compose -f docker-compose.dev.yml restart server
```

A change to ports, volumes or the Dockerfile needs `./start.sh` instead, on your machine.

Run the tests in the container:

```
docker compose -f docker-compose.dev.yml exec server python -m unittest discover -s tests
```

A few tests are skipped when Node.js or the sandbox image is missing. All tests must pass before a
pull request is merged.

GitHub Actions (`.github/workflows/tests.yml`) runs them on every pull request, with Node.js and
the sandbox image, so none are skipped there. It also builds the server image and checks the
compose file. A pull request whose checks fail is not merged.

## How the code is organized

`server/README.md` describes tasks, schedules, costs, deployments and storage. `AGENTS.md` lists the
commands and the rules for changing the code, for people and for AI coding agents.

## Guidelines

- **Readability first:** clear names, straightforward control flow and small functions, even at the
  cost of a few extra lines.
- **Keep the change focused.** Don't reformat or refactor code your change doesn't need.
- **Add or change tests** for the behavior you change.
- **Update the docs** (`README.md`, `AGENTS.md`, `server/README.md`) when you change how Brain
  behaves or how it's run, and add a line to `CHANGELOG.md` under **Unreleased**.
- **Keep the safety rules.** Brain runs AI agents with shell access and controls Docker, so these
  are not optional (`AGENTS.md` lists all of them):
  - Brain answers only to this machine: localhost only, with host and origin checks
    (`server/main.py`).
  - Agents and projects never get the API keys or the GitHub token
    (`agents/isolation/safe_environment.py`).
  - Agents' commands run in the sandbox, with its firewall, no Docker socket and no capabilities
    (`agents/isolation/sandbox.py`, `agents/harness/sandbox/firewall.sh`).
  - Projects' compose files are checked before they run (`agents/deployments/compose_policy.py`).
  - The settings API never returns secret values.
- **No secrets in commits, issues or logs.** Check what you paste: logs can contain keys.

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Make the change, with its tests and docs.
3. Run the tests.
4. Open a pull request and fill in the template: what changes, why, and how you tested it.

Small pull requests are reviewed faster. If yours changes the agents' prompts, say what you
observed with the old and the new prompt, because prompt changes can't be fully tested.

## Releases

Versions follow [Semantic Versioning](https://semver.org/). For a release, the maintainer moves the
**Unreleased** entries in `CHANGELOG.md` under the new version, sets the version in
`server/version.py`, and tags the commit `vX.Y.Z`.

## License

Brain is licensed under the GNU Affero General Public License version 3 (see `LICENSE`). By
submitting a contribution, you agree that it is licensed under the same license.
