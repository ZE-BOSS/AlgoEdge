#!/usr/bin/env bash
# deploy/linux/update.sh - update the VPS from GitHub, run ON the server.
#
# For when the PC cannot reach the server over SSH (some ISPs cannot route to
# the VPS at all): paste this into the Hostinger browser terminal -
#
#   curl -fsSL https://raw.githubusercontent.com/ZE-BOSS/AlgoEdge/dev/deploy/linux/update.sh | bash
#
# It fetches the branch (default dev), then re-runs add_instance.sh for demo
# and live - which keeps each instance's .env, database and MT5 login and
# restarts only its API - and rebuilds the admin site, the investor app and the landing page.
# Usage with another branch:  ... | bash -s -- <branch>
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
BRANCH="${1:-dev}"
REPO="https://github.com/ZE-BOSS/AlgoEdge.git"
GIT=/opt/algoedge/git
SRC=/opt/algoedge/src
API_URL="${API_URL:-https://api.alphavantiqcapital.com}"

command -v git >/dev/null && command -v rsync >/dev/null || apt-get install -y -q git rsync

echo "== fetching $BRANCH"
if [ -d "$GIT/.git" ]; then
    git -C "$GIT" fetch -q --depth 1 origin "$BRANCH"
    git -C "$GIT" checkout -q -f FETCH_HEAD
else
    git clone -q --depth 1 -b "$BRANCH" "$REPO" "$GIT"
fi
echo "   at $(git -C "$GIT" log -1 --format='%h %s')"

# The code the instances are built from. --delete so files removed in git
# (a retired strategy) do not linger; local-only state never lives in src.
rsync -a --delete --exclude .git --exclude node_modules --exclude '.env' "$GIT/" "$SRC/"

# The systemd units (setup_server.sh installed them once; changes to them now ship with every update).
# daemon-reload only: running terminals are not restarted by this.
echo "== systemd units"
install -m644 "$SRC"/deploy/linux/units/*.service "$SRC"/deploy/linux/units/*.timer /etc/systemd/system/ 2>/dev/null || true
systemctl daemon-reload
systemctl enable --now algoedge-bridgewatch.timer 2>/dev/null || true

echo "== demo"
bash "$SRC/deploy/linux/add_instance.sh" demo 8001 18811 1
echo "== live"
bash "$SRC/deploy/linux/add_instance.sh" live 8002 18812 2
NAMES="demo live"
# The news trading terminals (deploy/linux/add_terminal.sh): MT5 + bridge only, no API. New bridge code, then
# their bridge restarts with the others below.
for d in /opt/algoedge/*-news; do
    [ -f "$d/instance.env" ] || continue
    n="$(basename "$d")"
    install -o algoedge -g algoedge -m644 "$SRC/deploy/linux/mt5_bridge_server.py" "$d/wine/drive_c/algoedge/" || true
    TERMINALS="${TERMINALS:-} $n"
done
# VVIP client instances (deploy/linux/add_client.sh): every /opt/algoedge/client*
# with an API service enabled, rebuilt with its own ports.
for d in /opt/algoedge/client*; do
    [ -f "$d/instance.env" ] || continue
    n="$(basename "$d")"
    systemctl is-enabled --quiet "algoedge-api@$n" 2>/dev/null || continue
    ap="$(grep -E '^API_PORT=' "$d/instance.env" | cut -d= -f2)"
    bp="$(grep -E '^BRIDGE_PORT=' "$d/instance.env" | cut -d= -f2)"
    rd="$(grep -oE '/[0-9]+$' "$d/app/.env" | tr -d /)"
    echo "== $n"
    bash "$SRC/deploy/linux/add_instance.sh" "$n" "$ap" "$bp" "${rd:-4}" || echo "!! $n update failed"
    NAMES="$NAMES $n"
done

# add_instance.sh copies the new bridge code into each Wine prefix but does not
# restart the bridge. Restart it, then the API AFTER it, so the API attaches to
# the fresh bridge at startup.
# The API must not start before its bridge listens: if it does, it comes up in
# mock mode (seen on live, 9 Nov). Wait up to 2 minutes for the port.
bridge_port() { case "$1" in demo) echo 18811;; live) echo 18812;;
    *) grep -E '^BRIDGE_PORT=' "/opt/algoedge/$1/instance.env" | cut -d= -f2;; esac; }
# news terminals first: their API (demo / live) restarts below, after them
for n in ${TERMINALS:-}; do
    systemctl restart "algoedge-bridge@$n" || true
done
for n in $NAMES; do
    systemctl restart "algoedge-bridge@$n"
    port=$(bridge_port "$n")
    for _ in $(seq 1 60); do
        ss -ltn 2>/dev/null | grep -q ":$port " && break
        sleep 2
    done
    ss -ltn 2>/dev/null | grep -q ":$port " || echo "   WARNING: bridge $n not listening on $port yet"
    sleep 3
    systemctl restart "algoedge-api@$n"
done

echo "== websites"
if ! command -v npm >/dev/null; then
    apt-get install -y -q nodejs npm
fi
mkdir -p /var/www/admin /var/www/landing
rsync -a --delete "$SRC/landing/" /var/www/landing/
# Vite 8 needs Node 20.19+; an older distro Node would fail the build after
# both instances were already updated, so check first and say so.
NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
if [ "$NODE_MAJOR" -ge 20 ]; then
    (
        cd "$SRC/frontend"
        npm ci --no-audit --no-fund --loglevel=error
        VITE_DEFAULT_BACKEND_URL="$API_URL" npm run build --silent
    )
    rsync -a --delete "$SRC/frontend/dist/" /var/www/admin/
    # the investor app (app.alphavantiqcapital.com), same API
    if [ -d "$SRC/investor-web" ]; then
        (
            cd "$SRC/investor-web"
            npm ci --no-audit --no-fund --loglevel=error
            VITE_API_URL="$API_URL" npm run build --silent
        ) && mkdir -p /var/www/app && rsync -a --delete "$SRC/investor-web/dist/" /var/www/app/ \
          || echo "!! investor app build failed - app.alphavantiqcapital.com left as it was"
    fi
else
    echo "!! Node $(node -v 2>/dev/null || echo missing) is too old for the admin site build (needs 20+)."
    echo "   The APIs and the landing page are updated; the admin site was left as it was."
fi
systemctl reload caddy || true

echo
bash "$SRC/deploy/linux/status.sh" || true
echo "== done: $(git -C "$GIT" log -1 --format='%h %s')"
