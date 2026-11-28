# The sandbox: the container where agents' shell commands run, one per agent run (agents/isolation/sandbox.py).
# It is only a shell for reading and fixing the project: no language toolchains, no API keys, no Docker,
# no other projects. Projects build, run and test in their own containers, from their own Dockerfiles,
# through the compose_* tools.
FROM debian:trixie-slim

# Basic tools: git, curl (to reach the project's services), jq, and python3 for small scripts
# such as checking JSON with `python3 -m json.tool`. No pip: install nothing here.
RUN apt-get update && apt-get install -y --no-install-recommends \
        git curl ca-certificates jq python3 tzdata less procps iptables \
    && rm -rf /var/lib/apt/lists/*

# Commands run as the owner of the project folder, so HOME must be writable by any user.
# Each project keeps its own HOME in a Docker volume.
RUN mkdir -p /home/agent && chmod 1777 /home/agent
ENV HOME=/home/agent
COPY gitconfig /etc/gitconfig

# The firewall: no private addresses, so not Brain's server or the host. A helper container with
# NET_ADMIN runs it for each sandbox; the sandbox's own commands have no capabilities and cannot
# change it (agents/isolation/sandbox.py). iptables is installed for that helper only.
COPY firewall.sh /usr/local/sbin/brain-firewall
RUN chmod 755 /usr/local/sbin/brain-firewall

CMD ["sleep", "infinity"]
