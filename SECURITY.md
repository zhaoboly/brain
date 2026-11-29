# Security policy

Brain runs AI agents that execute shell commands, and its server controls your machine's Docker.
A security problem in Brain can therefore affect the machine it runs on, so reports are welcome
and taken seriously.

## Reporting a vulnerability

**Do not open a public issue, pull request or discussion for a security problem.**

Report it privately: on the repository's **Security** tab, choose **Report a vulnerability**
(GitHub's private vulnerability reporting). Only the maintainers can see the report.

Please include:

- what an attacker can do, and what they need first (for example "a web page an agent reads",
  "a project's compose file", "another program on the same machine");
- the steps to reproduce it, with the Brain version or commit;
- your operating system and Docker version, if they matter;
- a suggested fix, if you have one.

Leave out real API keys, tokens and personal data, also from logs you attach.

## What happens next

Brain is maintained by volunteers, so replies are best effort. The aim is to:

1. acknowledge your report within 7 days;
2. confirm whether it is a vulnerability, and agree on a fix and a date to publish it;
3. release the fix, and publish a GitHub security advisory that credits you (unless you prefer
   not to be named).

Please keep the problem private until the fix is released.

## Supported versions

Brain is young and has no long-term support versions. Fixes go into the newest release and
`main` only. Update to the newest release before reporting.

| Version | Supported |
| ------- | --------- |
| newest release, `main` | yes |
| older releases | no |

## Security model

Brain is designed for **one person, on their own machine**. It has no login. Its protections
(described in the [README's Safety section](README.md#safety) and in `AGENTS.md`) are:

- **Localhost only:** the server is published on `127.0.0.1` and rejects other host names and
  cross-site requests.
- **A sandbox for each agent run:** only the project's folder, no API keys, no Docker socket, no
  capabilities, and a firewall that blocks every private address (Brain's API, the host, other
  containers).
- **Keys stay with the server:** agents and projects never get the API keys or the GitHub token,
  and the settings API never returns secret values.
- **Compose policy:** a project's compose file is rejected before it runs if it reaches outside
  the project folder.
- **Project runtime networks:** project services are on isolated Docker bridges. A Brain-owned
  relay publishes the web preview on localhost. Image builds still use Docker's build network
  for dependency downloads.

### In scope

A break of one of these protections is a vulnerability, for example:

- an agent, or text an agent reads (a web page, a file, a repository), escaping the sandbox,
  reaching Brain's API, the host or another container, or getting a key or token;
- a compose file that passes the compose policy but mounts host files, gains privileges or
  reaches outside the project folder;
- a web page in your browser that can make Brain act (a bypass of the host or origin checks);
- the settings page or API revealing a saved secret, or writing a setting it should refuse;
- a key or token written to a log, a task, or a file an agent can read.

### Out of scope

- **Exposing Brain to a network.** Publishing its port beyond `127.0.0.1`, or putting it behind a
  proxy, a tunnel or a shared host, is not supported: anyone who can reach it can run agents and
  use your Docker. Real accounts are not built yet.
- **Build-time networking:** runtime isolation starts when project services run. Review untrusted
  Dockerfiles before building them because build steps can make network requests.
- **What agents write inside the project.** An agent can be misled (for example by instructions
  hidden in a web page) into writing wrong or harmful code in its own project and repository.
  Review agents' commits as you would review anyone's. It is a vulnerability only when it breaks
  one of the protections above.
- **The server's Docker access.** The server mounts `/var/run/docker.sock`, which is equivalent
  to root on the host. This is by design; run Brain only on a machine where that is acceptable.
- Problems in the AI providers, GitHub, Docker or other projects Brain uses. Report those to them
  (but do tell us if Brain uses them unsafely).

## Running Brain safely

- Run it on your own computer, not on a shared or public server, and keep its port on
  `127.0.0.1`.
- Use an API key with a spending limit, and a GitHub fine-grained token with access only to the
  repositories you give Brain.
- Review what agents commit, and look at a project before you click **Run server**.
- Update to the newest release to get security fixes.
