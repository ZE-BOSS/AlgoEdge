"""scripts/deals_today.py [SYMBOL] [hours] - MT5 deals in the last N hours (fills, prices, profit, comment)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backend  # noqa: F401,E402
import MetaTrader5 as mt5  # noqa: E402

sym = sys.argv[1] if len(sys.argv) > 1 else ""
hours = float(sys.argv[2]) if len(sys.argv) > 2 else 24
mt5.initialize()
now = datetime.now(timezone.utc) + timedelta(hours=12)        # server time may run ahead of UTC
deals = mt5.history_deals_get(now - timedelta(hours=hours + 12), now) or []
for d in deals:
    if sym and d.symbol != sym:
        continue
    print(f"{datetime.fromtimestamp(d.time, timezone.utc):%m-%d %H:%M:%S} {d.symbol} {'BUY' if d.type == 0 else 'SELL' if d.type == 1 else d.type} "
          f"{'IN' if d.entry == 0 else 'OUT' if d.entry == 1 else d.entry} vol {d.volume} price {d.price} profit {d.profit} "
          f"swap {d.swap} comm {d.commission} pos {d.position_id} magic {d.magic} reason {d.reason} '{d.comment}'")
i = mt5.symbol_info(sym) if sym else None
if i:
    print(f"{sym}: contract {i.trade_contract_size} tick_value {i.trade_tick_value} tick_size {i.trade_tick_size}")
