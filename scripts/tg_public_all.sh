#!/usr/bin/env bash
# scripts/tg_public_all.sh <instance> [days] - public history of every public copy-trading channel (see tg_public_history.py)
D=$(dirname "$(readlink -f "$0")"); I=${1:-demo}; N=${2:-120}
while read -r chat user; do
  "$D/r.sh" "$I" tg_public_history.py --chat "$chat" --user "$user" --days "$N" 2>&1 | grep -E '^@|Error|error' | tail -2
done <<'LIST'
-1001314533292 innercitcleicttrader
-1001936457371 lumitradesz
-1001661508107 FOREX_MARKET_CNP0
-1002624256265 wondersfxblueticks
-1002108856565 goldtradersunny
-1002407826816 mralifxvipsignals532
-1001343234194 freevolatilityfxsignals
-1001631160505 Trader_5233
-1001810943222 brentsnipers
LIST
