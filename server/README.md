# Brain server

FastAPI server for the dashboard (`/dashboard`: `templates/dashboard.html`, with `static/dashboard.css`
and `static/dashboard.js`, served at `/static/`), the agents (`agents/`) and the project
deployments. See the root `README.md` for setup.

## User

Brain has no login. Open `http://localhost:8080/` (it redirects to `/dashboard`).
Every request acts as one fixed user, `USER_ID` in `auth/auth.py` (`admin`);
`/api/user` returns it. Routes get it through the `current_user` dependency, so
real accounts can be added later by changing only that function. Tasks, projects,
schedules, costs and deployments are still stored and looked up per user.

Because anyone who can reach Brain can run agents with shell and Docker access,
it answers only to this machine: docker-compose publishes it on `127.0.0.1`,
and `main.py` rejects other `Host` names (DNS rebinding) and cross-site
`Origin`s on POST, PUT, PATCH and DELETE.

## Projects and tasks

**New Project** opens a dialog for a GitHub project (a repository URL; the project ID
is taken from the repository name). Before creating it, the server checks that `GITHUB_USERNAME` and
`GITHUB_TOKEN` from `.env` can push to the repository (`agents/github/github_access.py`): it asks GitHub for
the push service's ref list, as `git push` does first, and rejects the project unless GitHub allows
writing. Only `https://github.com/<owner>/<repo>` URLs are accepted, because the agents' git
credentials cover only github.com. Project IDs use only ASCII letters and numbers,
and `artifacts` is reserved. Projects are saved per user in
`<WORK_ROOT>/<user_id>/artifacts/projects_artifact.json`; a project's description is
its first task's requirement.

The dialog asks where the agents push: **The main branch** (the default) or **Review branches**.
Review branches are branches that Brain names after the requirement that starts each one, such as
`agent-add-dark-mode-toggle` (`-2` and so on when GitHub has that name already), so you review and
merge the agents' work with pull requests (`agents/github/review_branches.py`). A project keeps one review branch until it
is gone from GitHub: merged (GitHub deletes the branch of a merged pull request when
"Automatically delete head branches" is on) or deleted. The next developer task then gets a new
one, which starts from the latest default branch. The server picks the branch, and `git_push`
refuses any other. If the branch is merged or deleted while a task works on it, that task's push
goes to the next branch, so no work is lost. Merge while the project is idle, or a squash merge's
commits show up again in the next pull request. The project card shows the current branch with an
**Open pull request** link. The option is set when the project is created and can't be changed.

**Submit Task** queues the requirement for the `assistant` agent. The server sets the
task's `user_id` (from `current_user`) and `working_dir` (`<user_id>/<project_id>` under
WORK_ROOT); values sent by the client are ignored. Agents hand the task on to each other
(assistant, architect, developer), keeping its user and project.

Before each agent step, the server updates the project folder from GitHub
(`agents/github/project_sync.py`), so every agent sees the latest code: it clones a new project,
checks out the current review branch or resets the checked-out branch to GitHub's, and starts the
agent's prompt with the branch and commit. A developer marks a task completed only after its
commits are pushed, so work that GitHub doesn't have belongs to an unfinished step: the update
discards uncommitted changes and unpushed commits, and tells the agent. If GitHub
can't be reached, the agent works on the code from the last update; a step whose folder has no
code at all fails, and its **Retry** button runs it again.

WORK_ROOT is `workspace/` in the project root unless the `WORK_ROOT` environment
variable is set; docker-compose mounts it at the same path inside the container.

Tasks are saved per user in `<WORK_ROOT>/<user_id>/artifacts/tasks_artifact.json`.
Queued tasks continue after a server restart; a task that was running is queued again
with a note that it was interrupted, and is marked failed after 3 interrupted attempts.
The Tasks table on the form refreshes every 20 seconds while the tab is visible; times
are in the server's time zone (see [Time zone](#time-zone)).

## Costs

Each agent run's token usage is recorded in `<WORK_ROOT>/<user_id>/artifacts/cost_artifact.json`
and subtracted from the user's balance, which the form shows next to a top-up button.
A negative balance pauses the user's tasks; a top-up that makes it positive resumes them.

## Scheduled tasks

**Submit Schedule Task** opens a dialog: every 10, 15 or 30 minutes, hourly, daily or
weekly (daily and weekly at a time of day, weekly on a day). It starts at daily at 09:00. It generates a five-field
cron string and sends it to `POST /tasks/schedules` (which defaults to `*/10 * * * *`).
Schedules created this way start with agent `assistant`, like a task submitted from the
dashboard, so each run calls the model and costs money.

ScheduleManager checks every user's `<WORK_ROOT>/<user_id>/artifacts/schedule_artifact.json`
every 30 seconds. Each schedule's cron runs in its `timezone`, which new schedules
set to the server's time zone:

```json
{
  "schedules": [
    {
      "id": "daily-project-review",
      "name": "Daily project review",
      "enabled": true,
      "cron": "0 9 * * *",
      "cron_text": "Every day at 09:00",
      "timezone": "America/Toronto",
      "agent": "assistant",
      "context": {
        "user_id": "admin",
        "project_id": "prj003",
        "requirement": "Review the project and identify the next task.",
        "working_dir": "admin/prj003"
      },
      "next_run_at": null
    }
  ]
}
```

- `agent` defaults to `assistant`. `cron_text` is only for reading.
- A null `next_run_at` is set to the next occurrence; reset it to null after editing `cron`.
- A due schedule submits one task and moves to its next occurrence. Occurrences missed
  while the server was down produce one task, not one per missed run.
- The folder decides the owner: `context.user_id` is replaced with the folder's user ID.
- Invalid schedules are logged and skipped; duplicate IDs skip that user's file.
- Stop the server before editing the file by hand: the scheduler rewrites it.
- Submission and the file update are not one transaction, so a crash between them can
  submit a task twice.

Submissions and errors are logged as JSON lines in `<WORK_ROOT>/system/scheduleManager.log`;
agent steps in `<WORK_ROOT>/system/taskManager.log`.

## Time zone

`time_settings.py` holds the server's time zone, `TIMEZONE`, from the `BRAIN_TIMEZONE` environment
variable (an IANA name such as `Europe/Berlin`), or UTC without it. `./start.sh` detects it from the
machine (`/etc/localtime`, on macOS and Linux); only a `BRAIN_TIMEZONE` exported in the shell overrides
it, not `.env` or the settings page, which shows it read-only. docker-compose passes it to the server
and sets the container's `TZ` to it. The devcontainer is UTC, so export it there.

All saved timestamps carry its offset, the dashboard shows times in it, and new schedules run in it
(daylight saving included); an existing schedule keeps the `timezone` it was created with. Run
`./start.sh` after changing it.

## Run a project server

Select a project; its **Project Settings** card (open by default) shows the project
description and **Run server**. While the project runs, the button becomes **Stop server**,
an **Open webpage ↗** link appears (it reuses one browser tab per project), and the status
reads **Automatically stops after 10 minutes**.

The project directory, `<WORK_ROOT>/<user_id>/<project_id>`, must contain a `compose.yaml`,
`compose.yml`, `docker-compose.yaml` or `docker-compose.yml` with exactly one web service that
declares its application port with `ports` or `expose`:

```yaml
services:
  web:
    build: .
    expose:
      - "8056"
```

The app must listen on `0.0.0.0` on that port. Brain starts it with Docker Compose through
the host's Docker socket, using a generated copy of the Compose file under
`<WORK_ROOT>/<user_id>/artifacts/deployments/<project_id>/` (the original file is not changed).
The copy drops every service's own `ports` and publishes only the web service's port, on
`127.0.0.1` at a port Brain chooses.

- **URL:** `http://localhost:<port>/`, with `port` from 9001, unique across users and kept
  across stop/start. If another program on this machine already uses a port, Brain tries the
  next one. The app is served at `/`, so it needs no path prefix.
- **Start:** Brain waits for an HTTP response below 500 before recording `running` (checked from
  a short-lived `brain-sandbox` container on the project's own network); a failed
  start records the error and removes the partial containers (not their volumes).
- **Stop:** **Stop server** stops the project's services without deleting containers,
  volumes or data.
- **Auto-stop:** each run stops 10 minutes after it started. A failed stop is retried every
  five seconds. Starting an already running project does not extend it.
- **Server restart:** at startup, before any task runs, Brain removes the containers of every
  project it started (Compose projects named `brain-<16 hex digits>`, running or not; their
  volumes and data are kept) and records those runs as stopped. Nothing keeps running across a
  restart.
- **Status** comes from `<WORK_ROOT>/<user_id>/artifacts/deployment_artifact.json`; a
  container stopped outside Brain still shows as running until it is stopped or started here.

Deployment API:

- `GET /deployments/{project_id}`: deployment status.
- `POST /deployments/start`: body `{"project_id": "prj003"}`, optionally with a `port`
  from 9001 to 65535 (it must be free on this machine).
- `POST /deployments/stop`: body `{"project_id": "prj003"}`.

## Storage

```text
<WORK_ROOT>/
├── system/                            # shared by all users
│   ├── .deployment_ports.lock
│   ├── scheduleManager.log
│   └── taskManager.log
└── <user_id>/
    ├── artifacts/
    │   ├── cost_artifact.json
    │   ├── projects_artifact.json
    │   ├── tasks_artifact.json
    │   ├── schedule_artifact.json (+ .lock)
    │   ├── deployment_artifact.json (+ .lock)
    │   └── <project_id>/                # the agents' state
    │       ├── assistant_artifact.json
    │       └── architect_artifact.json
    ├── cache/
    │   ├── <project_id>.git             # GitHub mirror: a copy of GitHub, can be deleted
    │   └── <project_id>.compose.json    # generated at each start; used until the project stops
    └── projects/<project_id>/           # source code and Git checkout
```

Agents see the project's files at `/` and their state at `/artifacts/`
(`<WORK_ROOT>/<user_id>/artifacts/<project_id>/`), through deepagents'
`CompositeBackend`, so the state stays out of the project's Git repository.

## Tests

The tests use mocks and temporary folders: no model calls, database or running server.
Run them in the server container, from the project root:

```bash
docker compose -f docker-compose.dev.yml exec server python -m unittest discover -s tests -v
# one file:
docker compose -f docker-compose.dev.yml exec server python -m unittest discover -s tests -p 'test_deployments.py' -v
```

`test_dashboard.py` checks the page's script (`static/dashboard.js`) with Node.js, so it is skipped in the container;
run it where Node.js is installed (e.g. the devcontainer): `python3 -m unittest tests.test_dashboard`.
