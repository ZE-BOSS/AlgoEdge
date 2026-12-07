#!/usr/bin/env bash
# deploy/linux/add_terminal.sh - an extra MT5 terminal + bridge for an instance, with no API of its own.
#
#   sudo bash add_terminal.sh <name> <bridge_port> <display> <for_instance>
#   sudo bash add_terminal.sh demo-news 18821 95 demo
#   sudo bash add_terminal.sh live-news 18822 96 live
#
# Used for news trading: each instance trades news on its OWN separate MT5 account, never its main one. The
# terminal gets its own Wine prefix, virtual screen and bridge port; the instance named last gets
#   NEWS_MT5_BRIDGE=127.0.0.1:<bridge_port>   NEWS_MT5_BRIDGE_KEY_FILE=/opt/algoedge/<name>/bridge.key
# in its .env (and is restarted when that changes, unless SKIP_PARENT_RESTART=1).
#
# Log the terminal into the news account once: on the app's News Trading page (News MT5 account), or with
#   bash mt5_login.sh <name>
# Its screen is always on localhost:<5820+display> (5915 for demo-news, 5916 for live-news) for a VNC viewer over SSH.
#
# Re-run with the same arguments to update the bridge code; the MT5 login is kept.
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
NAME="${1:?name}"; BRIDGE_PORT="${2:?bridge port}"; DNUM="${3:?display number}"; PARENT="${4:?instance it serves}"
HERE="$(cd "$(dirname "$0")" && pwd)"
BASE="/opt/algoedge/$NAME"
DL="/opt/algoedge/downloads"
WINEPREFIX="$BASE/wine"
DISP=":$DNUM"
PENV="/opt/algoedge/$PARENT/app/.env"
[ -f "$PENV" ] || { echo "no instance '$PARENT' ($PENV missing)"; exit 1; }
as_user() { sudo -u algoedge -H env WINEPREFIX="$WINEPREFIX" WINEARCH=win64 WINEDEBUG=-all DISPLAY="$DISP" WINEDLLOVERRIDES="mscoree=;mshtml=" "$@"; }
cd /opt/algoedge
mkdir -p "$BASE"; chown algoedge:algoedge "$BASE"

install -m644 "$HERE"/units/*.service /etc/systemd/system/
[ -f "$BASE/instance.env" ] || { echo "DISPLAY=$DISP" > "$BASE/instance.env"; chown algoedge:algoedge "$BASE/instance.env"; }
systemctl daemon-reload
systemctl enable --now "algoedge-xvfb@$NAME"
sleep 2

echo "== [$NAME] Wine prefix, Windows Python + MetaTrader5 package, MT5 terminal"
if [ ! -f "$WINEPREFIX/drive_c/windows/system32/kernel32.dll" ]; then
    as_user wineboot -i
    as_user wine reg add 'HKEY_CURRENT_USER\Software\Wine' /v Version /t REG_SZ /d win11 /f
    as_user wine reg delete 'HKLM\Software\Microsoft\Windows NT\CurrentVersion\AeDebug' /v Debugger /f || true
fi
PY="$WINEPREFIX/drive_c/Python311"
if [ ! -f "$PY/python.exe" ]; then
    sudo -u algoedge mkdir -p "$PY"
    sudo -u algoedge unzip -q -o "$DL/python-3.11.9-embed-amd64.zip" -d "$PY"
    sudo -u algoedge sed -i 's/^#import site/import site/' "$PY/python311._pth"
    sudo -u algoedge cp "$DL/get-pip.py" "$PY/get-pip.py"
    as_user wine 'C:\Python311\python.exe' 'C:\Python311\get-pip.py' -q
fi
as_user wine 'C:\Python311\python.exe' -m pip install -q --upgrade MetaTrader5 'numpy==1.26.4'
if [ ! -f "$WINEPREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe" ]; then
    as_user wine "$DL/mt5setup.exe" /auto || true
    for _ in $(seq 1 60); do
        [ -f "$WINEPREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe" ] && break
        sleep 5
    done
fi
[ -f "$WINEPREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe" ] \
    || { echo "MT5 did not install - see README 'If MT5 does not install'"; exit 1; }

echo "== [$NAME] bridge"
sudo -u algoedge mkdir -p "$WINEPREFIX/drive_c/algoedge"
install -o algoedge -g algoedge -m644 "$HERE/mt5_bridge_server.py" "$WINEPREFIX/drive_c/algoedge/"
if [ ! -s "$BASE/bridge.key" ]; then
    head -c 32 /dev/urandom | base64 | tr -d '\n' > "$BASE/bridge.key"
    chown algoedge:algoedge "$BASE/bridge.key"; chmod 600 "$BASE/bridge.key"
fi
install -o algoedge -g algoedge -m600 "$BASE/bridge.key" "$WINEPREFIX/drive_c/algoedge/bridge.key"
cat > "$BASE/instance.env" <<EOF
WINEPREFIX=$WINEPREFIX
DISPLAY=$DISP
BRIDGE_PORT=$BRIDGE_PORT
ALGOEDGE_MT5_BRIDGE=127.0.0.1:$BRIDGE_PORT
ALGOEDGE_MT5_BRIDGE_KEY_FILE=$BASE/bridge.key
TERMINAL_ONLY=1
PARENT_INSTANCE=$PARENT
EOF
chown algoedge:algoedge "$BASE/instance.env"; chmod 640 "$BASE/instance.env"
systemctl daemon-reload
systemctl enable --now "algoedge-mt5@$NAME" "algoedge-bridge@$NAME"
systemctl restart "algoedge-bridge@$NAME"

echo "== [$NAME] broker server list, algo trading on, screen on port $((5820 + DNUM))"
NCFG="$WINEPREFIX/drive_c/Program Files/MetaTrader 5/Config"
PCFG="/opt/algoedge/$PARENT/wine/drive_c/Program Files/MetaTrader 5/Config"
if [ ! -f "$NCFG/accounts.dat" ]; then          # first set-up only: never touch a terminal that has logged in
    # the parent's server list (Deriv's servers), so a login by server name works; NOT its accounts
    [ -f "$PCFG/servers.dat" ] && install -o algoedge -g algoedge -m644 "$PCFG/servers.dat" "$NCFG/servers.dat"
    bash "$HERE/mt5_enable_algo.sh" "$NAME" || echo "   (switch Algo Trading on by hand if orders are refused with 10027)"
fi
systemctl enable --now "algoedge-vncview@$NAME" 2>/dev/null || true

echo "== [$NAME] wire it into $PARENT"
CHANGED=0
set_env() {
    if grep -qE "^$1=" "$PENV"; then
        grep -qxF "$1=$2" "$PENV" || { sed -i "s|^$1=.*|$1=$2|" "$PENV"; CHANGED=1; }
    else
        printf '%s=%s\n' "$1" "$2" >> "$PENV"; CHANGED=1
    fi
}
set_env NEWS_MT5_BRIDGE "127.0.0.1:$BRIDGE_PORT"
set_env NEWS_MT5_BRIDGE_KEY_FILE "$BASE/bridge.key"
if [ "$CHANGED" = 1 ]; then
    if [ "${SKIP_PARENT_RESTART:-0}" = 1 ]; then
        echo "   $PARENT will use $NAME for news trading from its next restart"
    else
        systemctl restart "algoedge-api@$PARENT"
        echo "   $PARENT now uses $NAME for news trading (API restarted - start the bot again from the Dashboard)"
    fi
fi
echo "== [$NAME] ready on bridge port $BRIDGE_PORT. Log it into the NEWS account: bash $HERE/mt5_login.sh $NAME"
