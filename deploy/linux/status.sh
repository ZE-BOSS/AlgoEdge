#!/usr/bin/env bash
# One-screen health check of every instance: services, bridge, API (news terminals: MT5 + bridge only).
for d in /opt/algoedge/*/instance.env; do
    n=$(basename "$(dirname "$d")")
    unset API_PORT TERMINAL_ONLY PARENT_INSTANCE
    . "$d"
    if [ "${TERMINAL_ONLY:-0}" = 1 ]; then
        printf '== %s (news terminal of %s)\n' "$n" "${PARENT_INSTANCE:-?}"
        units="algoedge-mt5@$n algoedge-bridge@$n"
    else
        printf '== %s\n' "$n"
        units="algoedge-mt5@$n algoedge-bridge@$n algoedge-api@$n"
    fi
    for u in $units; do
        printf '  %-26s %s\n' "$u" "$(systemctl is-active "$u")"
    done
    [ -n "${API_PORT:-}" ] && printf '  %-26s %s\n' "api /api/health" "$(curl -s -m 5 "http://127.0.0.1:$API_PORT/api/health" | head -c 120)"
done
true
