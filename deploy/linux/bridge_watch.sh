#!/usr/bin/env bash
# Restarts any AlgoEdge MT5 bridge whose service is running but whose port is not listening (a bridge left deaf
# after its terminal restarted - 11 Dec 2026). Run every minute by algoedge-bridgewatch.timer; logs to the journal.
set -u
for env in /opt/algoedge/*/instance.env; do
    n="$(basename "$(dirname "$env")")"
    systemctl is-active --quiet "algoedge-bridge@$n" || continue
    port="$(grep -E '^BRIDGE_PORT=' "$env" | cut -d= -f2)"
    [ -n "$port" ] || continue
    since="$(systemctl show -p ActiveEnterTimestampMonotonic --value "algoedge-bridge@$n")"
    now="$(awk '{print int($1*1000000)}' /proc/uptime)"
    # give a fresh bridge 90 s to open its port
    [ $(( (now - since) / 1000000 )) -lt 90 ] && continue
    if ! ss -ltn 2>/dev/null | grep -q "127.0.0.1:$port "; then
        echo "bridge $n is running but not listening on $port - restarting it"
        systemctl restart "algoedge-bridge@$n"
    fi
done
