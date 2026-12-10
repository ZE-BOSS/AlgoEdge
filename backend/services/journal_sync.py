"""
backend/services/journal_sync.py - every bot's closed trades in the Journal (the `trades` table).

The strategies write their own Journal rows (bot_service / position_manager). The other bots did not:

    copy trading   orders on the main MT5 account with the copier's magic (7701 by default)   -> "COPY · <channel>"
    news trading   orders on the NEWS MT5 account, magics 7_700_000..7_799_999               -> "NEWS · <kind>"
    scalping bot   orders on the NEWS MT5 account, magic 7_800_001                          -> "SCALPER"

This reads each account's deal history every couple of minutes and writes one CLOSED Journal row per finished unit,
with one TradePosition per MT5 position under it:

    copy     one row per Telegram signal (its TP legs under it), once none of its legs is open or pending
    news     one row per release, instrument and side, once nothing of that release is open
    scalper  one row per burst: positions on one side that closed within a minute of each other

Rows are only ever written CLOSED, so nothing that manages OPEN trades (position_manager, the profit target, the
investor alerts) ever picks them up, and they carry no balance_before, so the cash ledger's anchor ignores them.
Idempotent: a position whose ticket is already in the Journal is never written again.

`source_of` / `source_filter` give the Journal page its tabs: strategy, copy, news, scalper, manual.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select

from backend.utils.logger import get_logger

logger = get_logger(__name__)
UTC = timezone.utc
EVERY_S = 120
SCALP_GAP_S = 60                 # scalper positions closing this close together are one Journal row
SCALP_SETTLE_S = 120             # ... written once the last of them closed this long ago
EXTERNAL = ("COPY", "NEWS", "SCALPER")
SOURCES = ("strategy", "copy", "news", "scalper", "manual")


def source_of(strategy_id: str | None) -> str:
    sid = (strategy_id or "").upper()
    if sid.startswith("COPY"):
        return "copy"
    if sid.startswith("NEWS"):
        return "news"
    if sid.startswith("SCALPER"):
        return "scalper"
    if sid.startswith("MANUAL"):
        return "manual"
    return "strategy"


def source_filter(col, source: str):
    """SQL condition on Trade.strategy_id for one Journal tab."""
    if source == "copy":
        return col.like("COPY%")
    if source == "news":
        return col.like("NEWS%")
    if source == "scalper":
        return col.like("SCALPER%")
    if source == "manual":
        return col.like("MANUAL%")
    return ~or_(col.like("COPY%"), col.like("NEWS%"), col.like("SCALPER%"), col.like("MANUAL%"))


def not_external(col):
    """Rows the strategies themselves wrote (and MANUAL adoptions): what the older reports always counted."""
    return ~or_(col.like("COPY%"), col.like("NEWS%"), col.like("SCALPER%"))


# ── deals -> closed positions ────────────────────────────────────────────────
def closed_positions(deals, want) -> dict[int, dict]:
    """Fully closed positions among `deals` whose opening deal's magic passes `want(magic)`."""
    by: dict[int, list] = {}
    for d in deals or ():
        pid = int(getattr(d, "position_id", 0) or 0)
        if pid:
            by.setdefault(pid, []).append(d)
    out = {}
    for pid, ds in by.items():
        ins = [d for d in ds if int(d.entry) == 0]
        outs = [d for d in ds if int(d.entry) in (1, 2, 3)]
        if not ins or not outs or not want(int(ins[0].magic)):
            continue
        vin = sum(float(d.volume) for d in ins)
        vout = sum(float(d.volume) for d in outs)
        if vout + 1e-9 < vin:
            continue                                     # partly closed: still open
        first, last = ins[0], max(outs, key=lambda d: int(d.time))
        net = sum(float(d.profit) + float(d.commission) + float(d.swap) + float(getattr(d, "fee", 0) or 0) for d in ds)
        out[pid] = {"ticket": pid, "symbol": first.symbol, "side": "BUY" if int(first.type) == 0 else "SELL",
                    "lots": vin, "open": float(first.price), "close": float(last.price),
                    "open_time": datetime.fromtimestamp(int(first.time), UTC).replace(tzinfo=None),
                    "close_time": datetime.fromtimestamp(int(last.time), UTC).replace(tzinfo=None),
                    "net": round(net, 2), "magic": int(first.magic), "comment": str(getattr(first, "comment", "") or ""),
                    "reason": int(getattr(last, "reason", -1))}
    return out


REASON = {0: "CLIENT", 1: "CLIENT", 2: "CLIENT", 3: "BOT", 4: "SL", 5: "TP", 6: "STOPOUT"}


def _exit_reason(ps: list[dict]) -> str:
    last = max(ps, key=lambda p: p["close_time"])
    r = REASON.get(last["reason"], "CLOSED")
    if r == "SL" and last["net"] > 0:
        return "TRAIL"
    return r


async def _known(session, tickets: list[int]) -> set[int]:
    from backend.data.models import Trade, TradePosition

    if not tickets:
        return set()
    got = set()
    for i in range(0, len(tickets), 500):
        chunk = tickets[i:i + 500]
        got |= {int(t) for (t,) in (await session.execute(
            select(TradePosition.mt5_ticket).where(TradePosition.mt5_ticket.in_(chunk)))).all() if t}
        got |= {int(t) for (t,) in (await session.execute(
            select(Trade.mt5_ticket).where(Trade.mt5_ticket.in_(chunk)))).all() if t}
    return got


def _write(session, user_id: str, account: int | None, strategy_id: str, ps: list[dict]) -> None:
    from backend.data.models import Trade, TradePosition

    ps = sorted(ps, key=lambda p: p["open_time"])
    lots = sum(p["lots"] for p in ps) or 1.0
    t = Trade(user_id=user_id, mt5_account=account, strategy_id=strategy_id[:50], symbol=str(ps[0]["symbol"])[:20],
              direction=ps[0]["side"], entry_price=round(sum(p["open"] * p["lots"] for p in ps) / lots, 5),
              exit_price=round(sum(p["close"] * p["lots"] for p in ps) / lots, 5), stop_loss=0.0, take_profit=0.0,
              volume=round(sum(p["lots"] for p in ps), 2), entry_time=ps[0]["open_time"],
              exit_time=max(p["close_time"] for p in ps), pnl=round(sum(p["net"] for p in ps), 2), status="CLOSED",
              exit_reason=_exit_reason(ps), mt5_ticket=ps[0]["ticket"])
    t.positions = [TradePosition(user_id=user_id, tp_level=i + 1, mt5_ticket=p["ticket"], volume=p["lots"],
                                 entry_price=p["open"], stop_loss=0.0, take_profit=0.0, status="CLOSED", pnl=p["net"],
                                 exit_price=p["close"], exit_time=p["close_time"],
                                 exit_reason=REASON.get(p["reason"], "CLOSED") if not (p["reason"] == 4 and p["net"] > 0) else "TRAIL")
                   for i, p in enumerate(ps)]
    session.add(t)


# ── copy trading (main account) ──────────────────────────────────────────────
async def sync_copy(days: int = 7) -> int:
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
    except ImportError:
        return 0
    from backend.copytrade import rules as CR
    from backend.copytrade.models import CopyTradeChannel, CopyTradeOrder, CopyTradeSettings
    from backend.data.database import async_session

    async with async_session() as s:
        settings = (await s.execute(select(CopyTradeSettings))).scalars().all()
        chans = (await s.execute(select(CopyTradeChannel))).scalars().all()
    if not settings:
        return 0
    magics = {int(CR.merge_rules(x.rules).get("magic") or 7701) for x in settings}
    for c in chans:
        m = (c.rules or {}).get("magic")
        if m:
            magics.add(int(m))
    now = datetime.now(UTC)
    deals = await run_mt5(mt5.history_deals_get, now - timedelta(days=days), now + timedelta(hours=1))
    if deals is None:
        return 0
    closed = closed_positions(deals, lambda m: m in magics)
    if not closed:
        return 0
    acc = await run_mt5(mt5.account_info)
    login = int(acc.login) if acc else None
    titles = {c.id: (c.title or c.username or str(c.chat_id)) for c in chans}
    n = 0
    async with async_session() as s:
        known = await _known(s, list(closed))
        fresh = {k: v for k, v in closed.items() if k not in known}
        if not fresh:
            return 0
        orders = (await s.execute(select(CopyTradeOrder).where(CopyTradeOrder.ticket.in_(list(fresh))))).scalars().all()
        by_ticket = {int(o.ticket): o for o in orders if o.ticket}
        sig_ids = {o.signal_id for o in orders}
        legs = (await s.execute(select(CopyTradeOrder).where(CopyTradeOrder.signal_id.in_(list(sig_ids) or [0])))).scalars().all()
        busy = {o.signal_id for o in legs if o.status in ("OPEN", "PENDING")}
        groups: dict[Any, list[dict]] = {}
        meta: dict[Any, tuple[str, str]] = {}
        for tk, p in fresh.items():
            o = by_ticket.get(tk)
            key = ("sig", o.signal_id) if o else ("pos", tk)
            if o and o.signal_id in busy:
                continue                                  # a leg of this signal is still working
            groups.setdefault(key, []).append(p)
            meta[key] = (o.user_id if o else settings[0].user_id,
                         f"COPY · {titles.get(o.channel_id, 'removed channel') if o else 'unknown signal'}")
        for key, ps in groups.items():
            uid, sid = meta[key]
            _write(s, uid, login, sid, ps)
            n += 1
        await s.commit()
    if n:
        logger.info(f"[JOURNAL] copy trading: {n} signal(s) written to the Journal")
    return n


# ── news trading and the scalper (news account) ──────────────────────────────
async def sync_news_account(days: int = 7) -> dict:
    from backend.news import terminal as T
    from backend.news.engine import MAGIC_BASE, is_news_magic, news_engine
    from backend.scalper.broker import MAGIC as SCALP

    if not T.configured() or news_engine.active:
        return {"news": 0, "scalper": 0}           # never compete with a release for the news terminal
    now = datetime.now(UTC)

    def go(mt5):
        deals = mt5.history_deals_get(now - timedelta(days=days), now + timedelta(hours=1))
        if deals is None:
            return None
        open_magics = {int(p.magic) for p in (mt5.positions_get() or ())}
        acc = mt5.account_info()
        return deals, open_magics, (int(acc.login) if acc else None)
    got = await T.run(go)
    if not got:
        return {"news": 0, "scalper": 0}
    deals, open_magics, login = got
    closed = closed_positions(deals, lambda m: is_news_magic(m) or m == SCALP)
    if not closed:
        return {"news": 0, "scalper": 0}

    from backend.data.database import async_session
    from backend.news.models import NewsRun, NewsSettings
    from backend.scalper.models import ScalperSettings

    active_magics = {a.get("magic") for a in news_engine.active.values()}
    n_news = n_scalp = 0
    async with async_session() as s:
        known = await _known(s, list(closed))
        fresh = [p for k, p in closed.items() if k not in known]
        if not fresh:
            return {"news": 0, "scalper": 0}
        news_user = (await s.execute(select(NewsSettings.user_id))).scalars().first()
        scalp_user = (await s.execute(select(ScalperSettings.user_id))).scalars().first()
        runs = (await s.execute(select(NewsRun).where(
            NewsRun.release_time >= now - timedelta(days=days + 1)))).scalars().all()
        run_by_magic = {MAGIC_BASE + int(r.id) % 100_000: r for r in runs}
        # news: one row per release, instrument and side, once nothing of that release is open
        news: dict[tuple, list[dict]] = {}
        for p in fresh:
            if is_news_magic(p["magic"]) and p["magic"] not in open_magics and p["magic"] not in active_magics:
                news.setdefault((p["magic"], p["symbol"], p["side"]), []).append(p)
        for (magic, _sym, _side), ps in news.items():
            run = run_by_magic.get(magic)
            kind = run.kind if run else next((c.split()[-1] for c in (x["comment"] for x in ps)
                                              if c.startswith("AE_NEWS") and "REARM" not in c and "flat" not in c), "")
            uid = (run.user_id if run else None) or news_user or scalp_user
            if not uid:
                continue
            _write(s, uid, login, f"NEWS · {kind}".strip(" ·") or "NEWS", ps)
            n_news += 1
        # scalper: positions on one side closing within a minute of each other, settled for two minutes
        uid = scalp_user or news_user
        if uid:
            for side in ("BUY", "SELL"):
                ps = sorted((p for p in fresh if p["magic"] == SCALP and p["side"] == side), key=lambda p: p["close_time"])
                burst: list[dict] = []
                for p in ps + [None]:
                    if p is not None and (not burst or (p["close_time"] - burst[-1]["close_time"]).total_seconds() <= SCALP_GAP_S):
                        burst.append(p)
                        continue
                    if burst and (now.replace(tzinfo=None) - burst[-1]["close_time"]).total_seconds() >= SCALP_SETTLE_S:
                        _write(s, uid, login, "SCALPER", burst)
                        n_scalp += 1
                    burst = [p] if p is not None else []
        await s.commit()
    if n_news or n_scalp:
        logger.info(f"[JOURNAL] news account: {n_news} news and {n_scalp} scalper row(s) written to the Journal")
    return {"news": n_news, "scalper": n_scalp}


# ── the loop ─────────────────────────────────────────────────────────────────
async def sync_once(days: int = 7) -> dict:
    out: dict[str, Any] = {}
    for name, fn in (("copy", sync_copy), ("news_account", sync_news_account)):
        try:
            out[name] = await fn(days)
        except Exception as e:  # noqa: BLE001 - one source failing must not stop the others
            logger.warning(f"[JOURNAL] {name} sync failed: {type(e).__name__}: {e}")
            out[name] = f"error: {e}"
    return out


async def loop() -> None:
    await asyncio.sleep(60)
    first = True
    while True:
        await sync_once(30 if first else 3)              # the first pass after a start back-fills a month
        first = False
        await asyncio.sleep(EVERY_S)
