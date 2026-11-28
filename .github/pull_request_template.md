## What changes

<!-- What this pull request does, in a few sentences. Link the issue: "Fixes #123". -->

## Why

<!-- The problem it solves. -->

## How I tested it

<!-- The tests you ran or added, and what you checked by hand (for example in the dashboard).
     For a prompt change: what the agents did with the old and the new prompt. -->

## Checklist

- [ ] The tests pass: `docker compose -f docker-compose.dev.yml exec server python -m unittest discover -s tests`
- [ ] Tests are added or changed for the new behavior
- [ ] The docs are updated (`README.md`, `AGENTS.md`, `server/README.md`), if behavior or setup changed
- [ ] `CHANGELOG.md` has a line under **Unreleased**
- [ ] The safety rules in `CONTRIBUTING.md` still hold
- [ ] No keys, tokens or personal data in the code, tests or logs
