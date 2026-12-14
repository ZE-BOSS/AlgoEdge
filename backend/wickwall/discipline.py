"""
backend/wickwall/discipline.py - the trader's daily rules, kept by the platform.

Written after 14 Dec 2026: +$185 by 09:23 UTC on 6 trades, then 9 more trades and -$231. The backtest behind the
numbers (Deriv year, WICKWALL v2, both markets): the system usually takes 1-3 trades per market per day; gold trades
taken after 2 losses that day averaged -0.25R; gold loses in the London morning; US Tech loses before 07:00 UTC.

    rules(st)                 the rules in force today (tighter changes at once, looser ones from tomorrow)
    propose(st, new)          save a change: what applies now and what waits for tomorrow
    state(user_id, rules)     today's trades per market (every source, MT5 included) and what is locked, and why
    check(state, sym, side)   may a new trade go on? -> list of reasons it may not (empty = allowed)

A trading day is a UTC day. Orders are counted once (a 2-TP order is one trade). A trade with no stop has no R; its
R is estimated from the money it made or lost and the trader's recent money per R on that market.
"""
from __future__ import annotations

import statistics
from datetime import UTC, date, datetime, timedelta

from backend.wickwall import strategy as S

DEFAULTS: dict = {
    "max_trades_market": 3,     # orders per market per day
    "max_trades_day": 5,        # orders per day, all markets
    "max_losses_market": 2,     # a market is done for the day after this many losses
    "max_losses_day": 3,        # the day is done after this many losses
    "max_loss_r_day": 2.0,      # ... or after losing this many R
    "protect_after_r": 2.0,     # once up this many R ...
    "protect_giveback": 0.5,    # ... stop if this share of the peak is given back
    "cooldown_min": 30,         # after a loss, no new trade for this long
    "no_flip_min": 60,          # after a loss, no trade the other way on that market for this long
    "sessions": True,           # only in the hours the strategy was tested in (gold: not 07-13 UTC; US Tech: from 07)
    "require_reason": True,     # the platform order needs a written reason
    "enforce_mt5": False,       # close MT5 trades opened while the rules say stop (off unless the trader turns it on)
}
# which way is stricter, per rule: "low" = a lower number is stricter
STRICT = {"max_trades_market": "low", "max_trades_day": "low", "max_losses_market": "low", "max_losses_day": "low",
          "max_loss_r_day": "low", "protect_after_r": "low", "protect_giveback": "low", "cooldown_min": "high",
          "no_flip_min": "high", "sessions": "true", "require_reason": "true", "enforce_mt5": "true"}
LIMITS = {"max_trades_market": (1, 20), "max_trades_day": (1, 40), "max_losses_market": (1, 10), "max_losses_day": (1, 20),
          "max_loss_r_day": (0.5, 20.0), "protect_after_r": (0.5, 50.0), "protect_giveback": (0.1, 1.0),
          "cooldown_min": (0, 240), "no_flip_min": (0, 480)}
LOSS_EPS = -0.05                # a closed order below this many R (or money below 0 without R) is a loss


def _clean(new: dict) -> dict:
    out = {}
    for k, v in (new or {}).items():
        if k not in DEFAULTS or v is None:
            continue
        if isinstance(DEFAULTS[k], bool):
            out[k] = bool(v)
        else:
            lo, hi = LIMITS[k]
            v = float(v)
            v = min(max(v, lo), hi)
            out[k] = int(round(v)) if isinstance(DEFAULTS[k], int) else round(v, 2)
    return out


def _stricter(k: str, new, old) -> bool:
    how = STRICT[k]
    if how == "low":
        return new <= old
    if how == "high":
        return new >= old
    return bool(new) or not bool(old)


def rules(st, today: date | None = None) -> dict:
    """The rules in force: defaults < saved < the pending change once its day has come."""
    today = today or datetime.now(UTC).date()
    cur = {**DEFAULTS, **_clean(getattr(st, "discipline", None) or {})}
    nxt = getattr(st, "discipline_next", None) or {}
    frm = getattr(st, "discipline_from", None)
    if nxt and frm and date.fromisoformat(frm) <= today:
        cur.update(_clean(nxt))
    return cur


def propose(st, new: dict, today: date | None = None) -> tuple[dict, dict, str | None]:
    """(rules now, pending for tomorrow, tomorrow's date). Tighter values apply at once; looser ones wait until the
    next UTC day, so a rule cannot be loosened in the middle of a bad day."""
    today = today or datetime.now(UTC).date()
    cur = rules(st, today)
    now, later = dict(cur), {}
    for k, v in _clean(new).items():
        if v == cur[k]:
            continue
        if _stricter(k, v, cur[k]):
            now[k] = v
        else:
            later[k] = v
    return now, later, ((today + timedelta(days=1)).isoformat() if later else None)


def _money_per_r(rows) -> dict:
    """Money per 1R by market from trades that had a stop (recent first); used for trades opened without one."""
    per: dict = {}
    for r in rows:
        if r.r_result and r.pnl is not None and abs(r.r_result) > 0.2:
            per.setdefault(r.symbol, []).append(abs(r.pnl / r.r_result))
    out = {k: statistics.median(v[-30:]) for k, v in per.items() if v}
    allv = [x for v in per.values() for x in v[-30:]]
    if allv:
        out["*"] = statistics.median(allv)
    return out


def summarize(orders: list[dict], recent_rows, rules_: dict, now: datetime | None = None) -> dict:
    """Today's state from today's orders (debrief.orders) and recent closed trades (for money per R)."""
    now = now or datetime.now(UTC)
    mpr = _money_per_r(recent_rows)
    markets: dict = {}
    seq = []                      # (close time, R) of closed orders, to find the day's peak
    day = {"trades": 0, "losses": 0, "r": 0.0, "money": 0.0, "open": 0}
    for o in orders:
        sym = S.canonical(o["symbol"]) or o["symbol"]
        m = markets.setdefault(sym, {"trades": 0, "losses": 0, "r": 0.0, "money": 0.0, "open": 0,
                                     "last_loss": None, "last_loss_side": None})
        m["trades"] += 1
        day["trades"] += 1
        if o["status"] != "CLOSED":
            m["open"] += 1
            day["open"] += 1
            continue
        r = o["r"]
        est = False
        if r is None and o["pnl"] is not None:
            unit = mpr.get(o["symbol"]) or mpr.get("*")
            if unit:
                r, est = round(o["pnl"] / unit, 2), True
        money = o["pnl"] or 0.0
        lost = (r is not None and r < LOSS_EPS) or (r is None and money < 0)
        m["money"] = round(m["money"] + money, 2)
        day["money"] = round(day["money"] + money, 2)
        if r is not None:
            m["r"] = round(m["r"] + r, 2)
            day["r"] = round(day["r"] + r, 2)
        o["r_used"], o["r_estimated"] = r, est
        if lost:
            m["losses"] += 1
            day["losses"] += 1
            t = o["close_time"]
            if t and (m["last_loss"] is None or t > m["last_loss"]):
                m["last_loss"], m["last_loss_side"] = t, o["side"]
        if o["close_time"]:
            seq.append((o["close_time"], r or 0.0))
    peak = run = 0.0
    for _, r in sorted(seq):
        run += r
        peak = max(peak, run)
    day.update(peak_r=round(peak, 2), r=round(run, 2) if seq else day["r"])
    locks_day = []
    if day["trades"] >= rules_["max_trades_day"]:
        locks_day.append(f"{day['trades']} trades today: the limit is {rules_['max_trades_day']}")
    if day["losses"] >= rules_["max_losses_day"]:
        locks_day.append(f"{day['losses']} losses today: the day is done at {rules_['max_losses_day']}")
    if day["r"] <= -rules_["max_loss_r_day"]:
        locks_day.append(f"down {abs(day['r']):.1f}R today: the day is done at -{rules_['max_loss_r_day']:g}R")
    if peak >= rules_["protect_after_r"] and day["r"] <= peak * (1 - rules_["protect_giveback"]):
        locks_day.append(f"gave back {peak - day['r']:.1f}R of a +{peak:.1f}R day: protect the day")
    out_m = {}
    for sym in sorted(set(S.PROFILES) | set(markets)):
        m = markets.get(sym, {"trades": 0, "losses": 0, "r": 0.0, "money": 0.0, "open": 0, "last_loss": None,
                              "last_loss_side": None})
        locks, cool, flip = [], None, None
        if m["trades"] >= rules_["max_trades_market"]:
            locks.append(f"{m['trades']} trades on this market today: the limit is {rules_['max_trades_market']}")
        if m["losses"] >= rules_["max_losses_market"]:
            locks.append(f"{m['losses']} losses on this market today: done at {rules_['max_losses_market']}")
        if m["last_loss"]:
            t = datetime.fromisoformat(m["last_loss"])
            if t.tzinfo is None:
                t = t.replace(tzinfo=UTC)
            if rules_["cooldown_min"] and now < t + timedelta(minutes=rules_["cooldown_min"]):
                cool = (t + timedelta(minutes=rules_["cooldown_min"])).isoformat()
            if rules_["no_flip_min"] and now < t + timedelta(minutes=rules_["no_flip_min"]):
                flip = {"blocked_side": "BUY" if m["last_loss_side"] == "SELL" else "SELL",
                        "until": (t + timedelta(minutes=rules_["no_flip_min"])).isoformat()}
        prof = S.PROFILES.get(sym)
        session_ok = True if not (prof and rules_["sessions"]) else S.hour_ok(prof, now.hour)
        out_m[sym] = {"trades": m["trades"], "losses": m["losses"], "r": m["r"], "money": m["money"], "open": m["open"],
                      "locks": locks, "cooldown_until": cool, "no_flip": flip, "session_open": session_ok,
                      "session": _session_text(prof) if prof else None}
    return {"day": now.date().isoformat(), "rules": rules_, "totals": day, "day_locks": locks_day, "markets": out_m,
            "stopped": bool(locks_day), "now": now.isoformat()}


def _session_text(prof: dict) -> str:
    bad = prof.get("no_entry_hours_utc")
    mh = prof.get("min_hour_utc")
    parts = []
    if bad:
        parts.append(f"no entries {bad[0]:02d}:00-{bad[1]:02d}:00 UTC")
    if mh is not None:
        parts.append(f"from {mh:02d}:00 UTC")
    return ", ".join(parts) or "any hour"


def check(state: dict, sym: str, side: str | None = None) -> list[str]:
    """Why a new trade on `sym` (and `side`) may not go on now. Empty = allowed."""
    why = list(state["day_locks"])
    m = state["markets"].get(S.canonical(sym) or sym)
    if not m:
        return why
    why += m["locks"]
    now = datetime.fromisoformat(state["now"])
    if m["cooldown_until"]:
        mins = int((datetime.fromisoformat(m["cooldown_until"]) - now).total_seconds() // 60) + 1
        why.append(f"cooling off after a loss: {mins} more minute(s)")
    if side and m["no_flip"] and side == m["no_flip"]["blocked_side"]:
        mins = int((datetime.fromisoformat(m["no_flip"]["until"]) - now).total_seconds() // 60) + 1
        why.append(f"no {side} right after a losing {'SELL' if side == 'BUY' else 'BUY'} on this market: {mins} more minute(s)")
    if not m["session_open"]:
        why.append(f"outside the tested hours ({m['session']})")
    return why


async def state(user_id: str, rules_: dict, now: datetime | None = None) -> dict:
    from backend.data.database import async_session
    from backend.wickwall import debrief as DB
    from backend.wickwall.models import WickwallTrade
    from sqlalchemy import select
    now = now or datetime.now(UTC)
    rows = await DB.day_rows(user_id, now.date().isoformat())
    a, _ = DB.bounds(now.date().isoformat())
    today = [r for r in rows if r.open_time and (r.open_time if r.open_time.tzinfo else r.open_time.replace(tzinfo=UTC)) >= a]
    async with async_session() as s:
        recent = list((await s.execute(select(WickwallTrade).where(
            WickwallTrade.user_id == user_id, WickwallTrade.status == "CLOSED",
            WickwallTrade.close_time >= now - timedelta(days=30)).order_by(WickwallTrade.close_time))).scalars().all())
    return summarize(DB.orders(today), recent, rules_, now)
