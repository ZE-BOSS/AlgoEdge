"""
scripts/pos_risk.py - every open position on this instance's MT5 account: who opened it and what it risks.

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/pos_risk.py [symbol filter]

For each position: ticket, time, symbol, side, volume, entry, SL, magic + comment (bot slot / copy-trade
AE_CT_* / manual = magic 0), the money lost if the SL is hit (MT5's own order_calc_profit), that as % of
the balance now, and the symbol's min lot / step / contract size. Then the closed deals of the last 3 days
for the same symbols, with the balance right before each entry.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    import backend  # noqa: F401  (installs the MT5 bridge on Linux)
    import MetaTrader5 as mt5

    mt5.initialize()
    flt = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    ai = mt5.account_info()
    print(f"account {ai.login} {ai.server} balance {ai.balance:,.2f} equity {ai.equity:,.2f} {ai.currency}")
    for p in mt5.positions_get() or ():
        if flt and flt not in p.symbol.lower():
            continue
        si = mt5.symbol_info(p.symbol)
        buy = p.type == mt5.POSITION_TYPE_BUY
        loss = None
        if p.sl:
            loss = mt5.order_calc_profit(mt5.ORDER_TYPE_BUY if buy else mt5.ORDER_TYPE_SELL, p.symbol, p.volume,
                                         p.price_open, p.sl)
        t = datetime.fromtimestamp(p.time, timezone.utc)
        print(f"  #{p.ticket} {t:%m-%d %H:%M} {p.symbol} {'BUY' if buy else 'SELL'} {p.volume} @ {p.price_open} "
              f"SL {p.sl} TP {p.tp} | magic {p.magic} comment '{p.comment}' | "
              f"loss at SL {loss if loss is None else round(loss, 2)} = "
              f"{(abs(loss) / ai.balance * 100) if loss else 0:.1f}% of balance now | "
              f"min lot {si.volume_min} step {si.volume_step} contract {si.trade_contract_size} "
              f"tick value {si.trade_tick_value} tick size {si.trade_tick_size}")
    since = datetime.now(timezone.utc) - timedelta(days=4)
    deals = mt5.history_deals_get(since, datetime.now(timezone.utc) + timedelta(hours=3)) or ()
    print("\n  deals, last 4 days" + (f" ({flt})" if flt else ""))
    for d in deals:
        if flt and flt not in d.symbol.lower():
            continue
        if not d.symbol:
            continue
        t = datetime.fromtimestamp(d.time, timezone.utc)
        print(f"    {t:%m-%d %H:%M} pos {d.position_id} {d.symbol} entry={d.entry} type={d.type} vol {d.volume} "
              f"@ {d.price} profit {d.profit:+.2f} magic {d.magic} comment '{d.comment}' reason {d.reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
