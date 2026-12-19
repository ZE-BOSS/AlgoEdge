"""
backend/wickwall/tickets.py - tap-to-trade: take an alerted setup with one tap, at your own lots.

Every alerted WICKWALL setup gets a ticket (a short random token). The site bell, the phone notification and the
Telegram card carry it; tapping "Trade" with a lot size fires the order through the same path as the Manual Trading
order panel (today's rules, stop, targets, journal), once, and only while the setup is still fresh:

    not expired        TICKET_MINUTES after the signal (default 30)
    stop not crossed   price has not already traded through the setup's stop
    not chased         price is no more than CHASE_R x the risk past the signal's entry in the trade's direction

Exit modes (chosen per order, default per market from the Dec 2026 research, research/r2612 and wickwall_fx):
    plan   the page's take-profits; when TP1 fills the rest goes to breakeven (as before)
    smart  one target at the next zone (or your TPs); breakeven once price is +1R; and the moment the opposite
           setup confirms on that market (a 15m rejection the other way), the rest is closed at market
    zone   one target at the next zone, nothing else (gold tested best this way)
    playbook  VOL PLAYBOOK setups (backend/wickwall/playbook.py): one position at the setup's own stop and target;
           the engine moves the stop to breakeven at +1R where the index's setup uses it and closes the trade when
           its day / week is up, as the tested script does
"""
from __future__ import annotations

import os
import secrets
import time
from datetime import UTC, datetime

from sqlalchemy import select

from backend.utils.logger import get_logger

logger = get_logger(__name__)

TICKET_MINUTES = int(os.getenv("WICKWALL_TICKET_MINUTES", "30"))
CHASE_R = float(os.getenv("WICKWALL_TICKET_CHASE_R", "0.5"))
EXIT_MODES = ("plan", "smart", "zone", "playbook")
# What the research found best for each market (research/wickwall_fx/out/v2_exits_gold_nas.csv):
#   US Tech 100: one TP at the next zone, breakeven at +1R, out on the opposite setup: +0.18R/trade 2024, +0.09R
#                2025-26 (the 50/50 split: +0.02R / +0.02R)
#   Gold: one TP at the next zone and nothing else: +0.05R 2021-24, +0.07R 2025-26 (the split lost in both)
DEFAULT_EXIT = {"US Tech 100": ("smart", 1), "XAUUSD": ("zone", 1)}


def new_token() -> str:
    return secrets.token_urlsafe(12)[:16]


def freshness(side: str, entry: float, sl: float, price: float | None, expires_at: int, now: int | None = None,
              chase_r: float = CHASE_R) -> tuple[bool, str | None]:
    """Can this setup still be taken at `price`? (ok, why-not)."""
    now = int(now or time.time())
    if now > int(expires_at):
        return False, "this setup has expired"
    if price is None:
        return True, None                    # no live price: the order path prices it and checks the stop itself
    s = 1 if side.upper() == "BUY" else -1
    risk = abs(entry - sl)
    if s * (price - sl) <= 0:
        return False, "price has already gone through the setup's stop"
    if risk > 0 and s * (price - entry) > chase_r * risk:
        return False, f"price ran {s * (price - entry) / risk:.1f}R past the signal's entry: the reward is gone, skip it"
    return True, None


def smart_be_due(side: str, entry: float, risk: float | None, price: float, at_r: float = 1.0) -> bool:
    """Smart exit: has price reached +at_r R (time to move the stop to breakeven)?"""
    if not risk or risk <= 0:
        return False
    s = 1 if side.upper() == "BUY" else -1
    return s * (price - entry) >= at_r * risk


def closes_on(trade_side: str, signal_side: str) -> bool:
    """Smart exit: an opposite setup closes the trade."""
    return trade_side.upper() != signal_side.upper()


def min_lot(sym: str) -> float:
    """The smallest lot to offer on a card: the VOL PLAYBOOK index's Deriv minimum, else 0.01."""
    from backend.wickwall import playbook as PB
    st = PB.setup(sym) if PB.has_setup(sym) else None
    return float(st["lot_min"]) if st else 0.01


def lot_choices(saved: float | None, vmin: float = 0.01) -> list[float]:
    """The lot buttons on a Telegram card: half, your usual, double (never below the minimum)."""
    base = float(saved) if saved and saved > 0 else max(0.1, vmin)
    out = []
    for x in (base / 2, base, base * 2):
        v = max(round(x, 2), vmin)
        if v not in out:
            out.append(v)
    return out


def saved_lots(ui: dict | None, sym: str) -> float | None:
    """The lots the trader keeps for this market on the Manual Trading page (settings.ui = {values, ts})."""
    vals = (ui or {}).get("values") or {}
    for k in (f"lots:{sym}", "lots"):
        try:
            v = float(vals.get(k))
            if v > 0:
                return v
        except (TypeError, ValueError):
            continue
    return None


async def user_lots(user_id: str, sym: str) -> float | None:
    from backend.data.database import async_session
    from backend.wickwall.models import WickwallSettings
    async with async_session() as s:
        st = await s.get(WickwallSettings, user_id)
        return saved_lots(st.ui if st else None, sym)


def default_exit(sym: str) -> tuple[str, int]:
    from backend.wickwall import playbook as PB
    if sym not in DEFAULT_EXIT and PB.has_setup(sym):
        return ("playbook", 1)
    return DEFAULT_EXIT.get(sym, ("plan", 2))


async def create(user_id: str, sym: str, sig: dict, source: str = "WICKWALL", meta: dict | None = None) -> str | None:
    from backend.data.database import async_session
    from backend.wickwall.models import WickwallTicket
    try:
        tok = new_token()
        async with async_session() as s:
            s.add(WickwallTicket(token=tok, user_id=user_id, symbol=sym, side=sig["side"], grade=sig.get("grade"),
                                 entry=float(sig["entry"]), sl=float(sig["sl"]), tp1=sig.get("tp1"), tp2=sig.get("tp2"),
                                 source=source, expires_at=int(time.time()) + TICKET_MINUTES * 60,
                                 result=dict(meta) if meta else None))
            await s.commit()
        return tok
    except Exception as e:
        logger.warning(f"[WICKWALL] could not create a ticket: {e}")
        return None


def as_dict(t) -> dict:
    exit_mode, n_tps = default_exit(t.symbol)
    lot_min = min_lot(t.symbol)
    return {"token": t.token, "symbol": t.symbol, "side": t.side, "grade": t.grade, "entry": t.entry, "sl": t.sl,
            "tp1": t.tp1, "tp2": t.tp2, "source": t.source, "expires_at": t.expires_at, "status": t.status,
            "fired_from": t.fired_from, "result": t.result, "default_exit": exit_mode, "default_tps": n_tps,
            "seconds_left": max(0, int(t.expires_at) - int(time.time())), "lot_min": lot_min}


async def get(token: str, user_id: str | None = None):
    from backend.data.database import async_session
    from backend.wickwall.models import WickwallTicket
    async with async_session() as s:
        q = select(WickwallTicket).where(WickwallTicket.token == token)
        if user_id:
            q = q.where(WickwallTicket.user_id == user_id)
        return (await s.execute(q)).scalars().first()


async def skip(token: str, user_id: str | None = None) -> bool:
    from backend.data.database import async_session
    from backend.wickwall.models import WickwallTicket
    async with async_session() as s:
        q = select(WickwallTicket).where(WickwallTicket.token == token)
        if user_id:
            q = q.where(WickwallTicket.user_id == user_id)
        t = (await s.execute(q)).scalars().first()
        if not t or t.status != "open":
            return False
        t.status = "skipped"
        await s.commit()
    return True


async def fire(token: str, lots: float, user_id: str | None = None, n_tps: int | None = None,
               exit_mode: str | None = None, via: str = "site") -> dict:
    """Place the ticket's trade at `lots`. Returns {"ok": bool, "error"?: str, ...the order result}.
    The ticket is claimed BEFORE the order is sent, so two taps (site and Telegram) cannot place it twice."""
    from backend.data.database import async_session
    from backend.wickwall import live as L
    from backend.wickwall.models import WickwallTicket
    if not lots or lots <= 0:
        return {"ok": False, "error": "lots must be above zero"}
    async with async_session() as s:
        q = select(WickwallTicket).where(WickwallTicket.token == token)
        if user_id:
            q = q.where(WickwallTicket.user_id == user_id)
        t = (await s.execute(q)).scalars().first()
        if not t:
            return {"ok": False, "error": "no such setup"}
        if t.status != "open":
            return {"ok": False, "error": f"this setup was already {t.status}"}
        tk = None
        try:
            tk = await L.tick(t.symbol)
        except Exception:
            tk = None
        price = (tk["ask"] if t.side == "BUY" else tk["bid"]) if tk else None
        ok, why = freshness(t.side, t.entry, t.sl, price, t.expires_at)
        if not ok:
            if "expired" in (why or ""):
                t.status = "expired"
                await s.commit()
            return {"ok": False, "error": why}
        t.status, t.fired_at, t.fired_from = "fired", datetime.now(UTC), via
        await s.commit()
        uid, sym, side, sl, grade = t.user_id, t.symbol, t.side, t.sl, t.grade
    d_exit, d_n = default_exit(sym)
    mode = exit_mode if exit_mode in EXIT_MODES else d_exit
    n = int(n_tps or d_n)
    if t.source == "PLAYBOOK" or mode == "playbook":
        return await _fire_playbook(token, uid, sym, side, float(lots), sl, via)
    try:
        from backend.api.routes.wickwall import OrderIn, place_order
        body = OrderIn(symbol=sym, side=side, lots=float(lots), sl=sl, n_tps=n, exit_mode=mode,
                       entry_reason=f"Tap-to-trade from {via}: WICKWALL {grade or ''} setup".strip())
        res = await place_order(uid, body)
        out = {"ok": True, "exit_mode": mode, "n_tps": n, **res}
    except Exception as e:                          # refused (rules, stop, MT5): the ticket opens again
        detail = getattr(e, "detail", None) or str(e)
        async with async_session() as s:
            t = (await s.execute(select(WickwallTicket).where(WickwallTicket.token == token))).scalars().first()
            if t:
                t.status, t.fired_at, t.fired_from = "open", None, None
                await s.commit()
        return {"ok": False, "error": str(detail)}
    async with async_session() as s:
        t = (await s.execute(select(WickwallTicket).where(WickwallTicket.token == token))).scalars().first()
        if t:
            t.result = {"tickets": out.get("tickets"), "lots": lots, "exit_mode": mode, "n_tps": n}
            await s.commit()
    return out


async def playbook_block(uid: str, sym: str, lots: float, signal_time: int | None, token: str | None = None) -> str | None:
    """Why a VOL PLAYBOOK trade may not go on now (None = it may): one trade at a time per index (as the script
    trades), one trade per setup, the day's rules (the day-level locks: they hold for every market), and never
    a lot below the broker's minimum - it is refused, not quietly raised (V50's minimum is 4 lots)."""
    from backend.data.database import async_session
    from backend.wickwall import discipline as DSC
    from backend.wickwall import orders as O
    from backend.wickwall.models import WickwallSettings, WickwallTicket
    vmin, _ = await O.volume_limits(sym)
    if lots + 1e-9 < float(vmin):
        return f"the minimum lot on {sym} is {vmin:g} - {lots:g} is below it"
    open_ = await O.platform_positions({sym})
    if open_ is None:
        return "the terminal did not answer: try again in a moment"
    if open_:
        return f"a platform trade is already open on {sym}: VOL PLAYBOOK takes one at a time"
    async with async_session() as s:
        q = select(WickwallTicket).where(WickwallTicket.user_id == uid, WickwallTicket.symbol == sym,
                                         WickwallTicket.source == "PLAYBOOK", WickwallTicket.status == "fired")
        for t in (await s.execute(q)).scalars().all():
            if t.token != token and signal_time and (t.result or {}).get("signal_time") == signal_time:
                return "this setup was already taken"
        st = await s.get(WickwallSettings, uid)
    try:
        why = DSC.check(await DSC.state(uid, DSC.rules(st)), sym, None) if st else []
    except Exception as e:                       # the rules could not be read: do not block the trade over it
        logger.warning(f"[PLAYBOOK] rules check failed: {e}")
        why = []
    return ("Your rules say no trade now: " + "; ".join(why)) if why else None


async def _fire_playbook(token: str, uid: str, sym: str, side: str, lots: float, sl: float, via: str) -> dict:
    """A VOL PLAYBOOK setup: one market position with the setup's stop and target. The ticket's result keeps what
    the engine needs to manage it (breakeven at +1R, the time exit)."""
    from backend.data.database import async_session
    from backend.wickwall import orders as O
    from backend.wickwall import playbook as PB
    from backend.wickwall.models import WickwallTicket
    async with async_session() as s:
        t = (await s.execute(select(WickwallTicket).where(WickwallTicket.token == token))).scalars().first()
        tp = t.tp2 if t else None
        meta = dict((t.result or {}) if t else {})
    st = PB.setup(sym) or {}

    async def reopen(why: str) -> dict:
        async with async_session() as s:
            t = (await s.execute(select(WickwallTicket).where(WickwallTicket.token == token))).scalars().first()
            if t:
                t.status, t.fired_at, t.fired_from = "open", None, None
                await s.commit()
        return {"ok": False, "error": why}

    why = await playbook_block(uid, sym, lots, meta.get("signal_time"), token)
    if why:
        return await reopen(why)
    res = await O.place_legs(sym, side, [lots], sl, [tp])
    legs = [x for x in res.get("legs") or [] if x.get("success")]
    if not res.get("success") or not legs:
        return await reopen(res.get("error") or "order rejected")
    fill = float(legs[0].get("price") or 0.0)
    out = {"ok": True, "exit_mode": "playbook", "n_tps": 1, "tickets": [x.get("ticket") for x in legs], "legs": res["legs"],
           "warnings": list(res.get("notes") or [])}
    async with async_session() as s:
        t = (await s.execute(select(WickwallTicket).where(WickwallTicket.token == token))).scalars().first()
        if t:
            meta.update({"tickets": out["tickets"], "lots": lots, "exit_mode": "playbook", "n_tps": 1, "fill": fill,
                         "be": bool(st.get("be")), "cost": float(st.get("cost") or 0.0), "managed": True})
            t.result = meta
            await s.commit()
    return out
