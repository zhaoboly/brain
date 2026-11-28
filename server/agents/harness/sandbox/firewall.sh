#!/bin/sh
# The sandbox's firewall (agents/isolation/sandbox.py). It is not run by the sandbox itself, whose
# commands have no Linux capabilities, but by a short helper container that shares the sandbox's
# network and has NET_ADMIN. So the agent cannot change these rules.
#
# Agents may follow instructions hidden in what they read (web pages, repositories), and Brain's API
# has no login. So the sandbox may reach the internet, but no private address: not the host (where
# Brain's port is published, through host.docker.internal), not Brain's server container, not other
# containers. Only the DNS server and the networks of the agent's own project (`allow`) are open.
#
#   brain-firewall init            set the rules (when the sandbox starts)
#   brain-firewall allow <subnet>  open a network the sandbox joined (the project's services)
set -eu

PRIVATE_NETWORKS="0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 224.0.0.0/4 240.0.0.0/4"

init() {
    iptables -N BRAIN_OUT
    iptables -A OUTPUT -j BRAIN_OUT
    iptables -A BRAIN_OUT -o lo -j ACCEPT
    iptables -A BRAIN_OUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
    for server in $(awk '/^nameserver/ { print $2 }' /etc/resolv.conf); do
        case "$server" in
            *:*) ;;  # IPv6 is closed below
            *)
                iptables -A BRAIN_OUT -d "$server" -p udp --dport 53 -j ACCEPT
                iptables -A BRAIN_OUT -d "$server" -p tcp --dport 53 -j ACCEPT
                ;;
        esac
    done
    for network in $PRIVATE_NETWORKS; do
        iptables -A BRAIN_OUT -d "$network" -j REJECT
    done
    # IPv6: only the container itself. Docker's networks are IPv4 unless configured otherwise.
    ip6tables -N BRAIN_OUT
    ip6tables -A OUTPUT -j BRAIN_OUT
    ip6tables -A BRAIN_OUT -o lo -j ACCEPT
    ip6tables -A BRAIN_OUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
    ip6tables -A BRAIN_OUT -j REJECT
}

allow() {
    for subnet in "$@"; do
        case "$subnet" in
            *:*) ip6tables -I BRAIN_OUT 1 -d "$subnet" -j ACCEPT ;;
            *) iptables -I BRAIN_OUT 1 -d "$subnet" -j ACCEPT ;;
        esac
    done
}

case "${1:-}" in
    init) init ;;
    allow) shift; allow "$@" ;;
    *) echo "usage: brain-firewall init | allow <subnet>..." >&2; exit 2 ;;
esac
