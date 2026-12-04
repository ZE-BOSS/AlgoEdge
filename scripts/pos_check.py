"""scripts/pos_check.py - read-only: open MT5 positions vs the bot's Trade rows (entry, stop, strategy)."""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def main_async(sym: str) -> int:
    from sqlalchemy import select

    import MetaTrader5 as mt5
    from backend.data.database import async_session
    from backend.data.models import Trade, TradePosition

    pos = [p for p in (mt5.positions_get() or []) if sym.lower() in p.symbol.lower()]
    print("@@B")
    for p in pos:
        print(f"MT5 ticket {p.ticket} {p.symbol} type {p.type} vol {p.volume} open {p.price_open} sl {p.sl} tp {p.tp} "
              f"magic {p.magic} comment {p.comment!r} time {p.time}")
    async with async_session() as s:
        for p in pos:
            for lp in (await s.execute(select(TradePosition).where(TradePosition.mt5_ticket == p.ticket))).scalars():
                t = await s.get(Trade, lp.parent_trade_id)
                print(f"LEG ticket {lp.mt5_ticket} lvl {lp.tp_level} leg_sl {lp.stop_loss} leg_tp {lp.take_profit} be {lp.be_applied}")
                if t:
                    print(f"  TRADE {t.id} {t.strategy_id} {t.direction} entry {t.entry_price} sl {t.stop_loss} "
                          f"tp {t.take_profit} entry_time {t.entry_time}")
    print("@@E")
    return 0


if __name__ == "__main__":
    import backend  # noqa: F401  (installs the MT5 bridge client as MetaTrader5)
    import MetaTrader5 as mt5
    mt5.initialize()
    raise SystemExit(asyncio.run(main_async(sys.argv[1] if len(sys.argv) > 1 else "Volatility 90")))
