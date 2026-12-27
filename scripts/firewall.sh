#!/usr/bin/env bash
# Limits what the containers may reach from a server (ADR-047). Needs root and iptables.
#   sudo scripts/firewall.sh install   now, and at every start of the server (systemd)
#   sudo scripts/firewall.sh apply     now only
# The egress proxy may use TCP 443 and 8443 on public addresses, and DNS on two servers.
# Grafana may not open connections. Neither may reach the server itself, not even at its public
# address. Rules go by the names that docker-compose.production.yml gives the networks.
set -euo pipefail

PREFIX="${WG_BRIDGE_PREFIX:-wg}"
# The same as "dns" of the egress proxy in docker-compose.production.yml.
DNS_SERVERS="1.1.1.1,9.9.9.9"
# As Smokescreen itself and infrastructure/egress/smokescreen.yaml.
NOT_PUBLIC="0.0.0.0/8,10.0.0.0/8,100.64.0.0/10,127.0.0.0/8,168.63.129.16,169.254.0.0/16,172.16.0.0/12"
NOT_PUBLIC+=",192.0.0.0/24,192.0.2.0/24,192.88.99.0/24,192.168.0.0/16,198.18.0.0/15,198.51.100.0/24"
NOT_PUBLIC+=",203.0.113.0/24,224.0.0.0/4,240.0.0.0/4"
INSTALLED=/usr/local/sbin/webhookguard-firewall
UNIT=/etc/systemd/system/webhookguard-firewall.service

ipt() { iptables --wait 10 "$@"; }
jump() { # chain, interface, our chain
  ipt -C "$1" -i "$2" -j "$3" 2>/dev/null || ipt -I "$1" 1 -i "$2" -j "$3"
}

apply() {
  # Replaces our chains in one step, without a moment in which nothing is limited.
  iptables-restore --wait 10 --noflush <<RULES
*filter
:WG-EGRESS - [0:0]
:WG-OPERATORS - [0:0]
:WG-HOST - [0:0]
-A WG-EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
-A WG-EGRESS -d $DNS_SERVERS -p udp --dport 53 -j RETURN
-A WG-EGRESS -d $DNS_SERVERS -p tcp --dport 53 -j RETURN
-A WG-EGRESS -d $NOT_PUBLIC -j DROP
-A WG-EGRESS -p tcp -m multiport --dports 443,8443 -j RETURN
-A WG-EGRESS -j DROP
-A WG-OPERATORS -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
-A WG-OPERATORS -j DROP
-A WG-HOST -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
-A WG-HOST -j DROP
COMMIT
RULES
  jump DOCKER-USER "$PREFIX-egress" WG-EGRESS
  jump DOCKER-USER "$PREFIX-operators" WG-OPERATORS
  # Every network of the two: also from an internal one, the server can be reached.
  for network in egress delivery operators dashboards; do
    jump INPUT "$PREFIX-$network" WG-HOST
  done
}
# Docker makes this chain, never empties it, and asks it before its own rules.
need_docker() {
  ipt -n -L DOCKER-USER >/dev/null || { echo "Docker does not run, or does not use iptables" >&2; exit 1; }
}

case "${1:-}" in
  apply) need_docker; apply ;;
  # By systemd, before Docker starts the containers. The networks need not exist yet.
  boot)
    ipt -n -L DOCKER-USER >/dev/null 2>&1 || ipt -N DOCKER-USER
    apply
    ;;
  install)
    need_docker
    apply
    # A copy that only root can change, because root runs it.
    install -o root -g root -m 755 "$0" "$INSTALLED"
    cat > "$UNIT" <<SERVICE
[Unit]
Description=Limits outgoing connections of WebhookGuard's containers
Before=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
Restart=on-failure
RestartSec=2
Environment=WG_BRIDGE_PREFIX=$PREFIX
ExecStart=$INSTALLED boot

[Install]
WantedBy=multi-user.target
SERVICE
    systemctl daemon-reload
    systemctl enable webhookguard-firewall.service
    systemctl restart webhookguard-firewall.service
    ;;
  *)
    echo "Usage: sudo $0 install | apply" >&2
    exit 2
    ;;
esac
