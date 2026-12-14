"""
backend/wickwall/debrief.py - the daily debrief: every Manual Trading trade of the day, reviewed.

    day_orders(user_id, day)     the day's trades grouped into orders (one page order = its 1-3 trades)
    summary(orders)              trades taken, won / lost, R, money, rules followed, hand closes
    market(day)                  how gold, US Tech 100 and the dollar moved, and the buying / selling behind it
    news(day)                    the day's high-impact US releases
    context(user_id, day)        all of the above plus Chris's own notes and reasons: what Claude reads
    write(user_id, day)          Claude writes the review (what went right / wrong / better, what moved the market)
    reply(user_id, day, text)    the discussion under a review: Chris writes, Claude answers

A trading day is a UTC day. The review is written automatically after the close (WickwallSettings.review_utc,
default REVIEW_UTC) on days with trades, and on demand from the page.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import and_, or_, select

from backend.utils.logger import get_logger
from backend.wickwall import flow as F
from backend.wickwall import strategy as S

logger = get_logger(__name__)

REVIEW_UTC = "21:30"          # after the US cash close and before Deriv's daily break
WEB_SEARCH = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]

SYSTEM = (
    "You are Claude, Chris's trading partner, writing the end-of-day debrief for his manual trades with the WICKWALL "
    "strategy (a 15m rejection at a zone that already turned price; stop beyond the rejection; TP1 then the rest to "
    "breakeven; the last target at the next opposite zone; gold avoids entries 07:00-13:00 UTC, US Tech none before "
    "07:00 UTC and wants the daily trend or an A+ setup; 2 losses per market per day ends that market's day). "
    "Write in plain, direct English for a trader, not a report generator. Use these markdown headings, in order:\n"
    "## The day in numbers  (2-3 lines)\n"
    "## Trade by trade  (one short paragraph per order: what he did, the rule check, his own reason, the result)\n"
    "## What you did right\n## What went wrong\n## What would have been better  (concrete: a level, a time, a rule)\n"
    "## What moved the market  (the releases and the dollar; say what the order flow showed; if you searched the "
    "web, name the source in a few words; never invent a figure)\n"
    "## For tomorrow  (2-4 bullets)\n"
    "Judge the decisions, not only the outcome: a loss on a trade that followed the rules is a good trade; a win that "
    "broke them is a warning. Take his reasons seriously and disagree when the data disagrees. Under 550 words. "
    "Write only the debrief: no preamble, no notes about searching."
)

REPLY_SYSTEM = (
    "You are Claude, discussing Chris's trading day with him after his debrief. Answer in plain words, at most 150 "
    "words, using the day's trades, his reasons and the market data given. Be honest: agree where the data agrees, "
    "push back where it does not, and end with one concrete thing to do next time when it helps."
)


def bounds(day: str) -> tuple[datetime, datetime]:
    d = date.fromisoformat(day)
    a = datetime(d.year, d.month, d.day, tzinfo=UTC)
    return a, a + timedelta(days=1)


async def day_rows(user_id: str, day: str):
    from backend.data.database import async_session
    from backend.wickwall.models import WickwallTrade
    a, b = bounds(day)
    async with async_session() as s:
        return list((await s.execute(select(WickwallTrade).where(
            WickwallTrade.user_id == user_id,
            or_(and_(WickwallTrade.open_time >= a, WickwallTrade.open_time < b),
                and_(WickwallTrade.close_time >= a, WickwallTrade.close_time < b)))
            .order_by(WickwallTrade.open_time))).scalars().all())


def _iso(t):
    return t.isoformat() if t else None


def orders(rows) -> list[dict]:
    """Trades grouped into orders, nearest target first, with the order's R weighted by lots."""
    groups: dict = {}
    for r in rows:
        groups.setdefault(r.group_id or f"row:{r.id}", []).append(r)
    rank = {"tp1": 0, "tp2": 1, None: 1, "runner": 2}
    out = []
    for legs in groups.values():
        legs = sorted(legs, key=lambda x: rank.get(x.leg, 1))
        f = legs[0]
        done = all(x.status == "CLOSED" for x in legs)
        lots = sum(x.lots or 0.0 for x in legs)
        rs = [(x.lots or 0.0, x.r_result) for x in legs]
        r = None
        if done and lots > 0 and all(v is not None for _, v in rs):
            r = round(sum(w * v for w, v in rs) / lots, 2)
        why = lambda k: next((getattr(x, k) for x in legs if getattr(x, k)), None)  # noqa: E731
        out.append({
            "id": f.id, "group_id": f.group_id, "symbol": f.symbol, "side": f.side, "source": f.source,
            "open_time": _iso(min((x.open_time for x in legs if x.open_time), default=None)),
            "close_time": _iso(max((x.close_time for x in legs if x.close_time), default=None)) if done else None,
            "status": "CLOSED" if done else "OPEN", "entry": f.entry, "sl": f.sl, "lots": round(lots, 8),
            "n_tps": f.n_tps or len(legs), "grade": f.grade, "zone": f.zone,
            "confirmations": f.confirmations or [], "n_confirmations": len(f.confirmations or []),
            "rules_followed": f.rules_followed,
            "rules_missed": [c["rule"] for c in (f.checks or []) if c.get("ok") is False],
            "exit_missed": sorted({c["rule"] for x in legs for c in (x.exit_review or []) if c.get("ok") is False}),
            "legs": [{"id": x.id, "leg": x.leg, "lots": x.lots, "tp": x.tp2, "outcome": x.outcome, "r": x.r_result,
                      "pnl": x.pnl, "exit_price": x.exit_price, "status": x.status} for x in legs],
            "outcome": " + ".join(x.outcome or ("open" if x.status == "OPEN" else "?") for x in legs),
            "r": r, "pnl": round(sum(x.pnl or 0.0 for x in legs), 2) if done else None,
            "entry_reason": why("entry_reason"), "exit_reason": why("exit_reason"),
            "key_confirmation": why("key_confirmation"), "weak_confirmation": why("weak_confirmation"),
            "loss_reason": why("loss_reason"), "notes": why("notes"),
            "hand_close": any(x.outcome == "HAND" for x in legs),
        })
    return sorted(out, key=lambda o: o["open_time"] or "")


def summary(ords: list[dict]) -> dict:
    closed = [o for o in ords if o["status"] == "CLOSED" and o["r"] is not None]
    wins = [o for o in closed if o["r"] > 0.05]
    losses = [o for o in closed if o["r"] < -0.05]
    followed = [o for o in closed if o["rules_followed"]]
    by: dict = {}
    for o in closed:
        b = by.setdefault(o["symbol"], {"orders": 0, "r": 0.0, "pnl": 0.0})
        b["orders"] += 1
        b["r"] = round(b["r"] + o["r"], 2)
        b["pnl"] = round(b["pnl"] + (o["pnl"] or 0.0), 2)
    return {
        "orders": len(ords), "closed": len(closed), "open": len(ords) - len(closed),
        "wins": len(wins), "losses": len(losses), "breakeven": len(closed) - len(wins) - len(losses),
        "win_rate": round(len(wins) / len(closed), 3) if closed else None,
        "total_r": round(sum(o["r"] for o in closed), 2), "pnl": round(sum(o["pnl"] or 0.0 for o in closed), 2),
        "best_r": max((o["r"] for o in closed), default=None), "worst_r": min((o["r"] for o in closed), default=None),
        "rules_followed": len(followed), "rules_broken": len([o for o in closed if o["rules_followed"] is False]),
        "hand_closes": len([o for o in closed if o["hand_close"]]),
        "avg_confirmations": round(sum(o["n_confirmations"] for o in ords) / len(ords), 1) if ords else None,
        "missing_reasons": len([o for o in ords if not o["entry_reason"]]),
        "by_symbol": by,
    }


def _day_bar(bars: list[dict], day: str) -> dict | None:
    for b in bars:
        if datetime.fromtimestamp(int(b["time"]), UTC).date().isoformat() == day:
            return b
    return None


async def market(day: str) -> list[dict]:
    """The day's candle for gold, US Tech 100 and the dollar index, with the futures buying and selling behind it."""
    out = []
    from backend.mt5.data_fetcher import DataFetcher
    for sym in [*S.PROFILES, F.USDX]:
        row = {"symbol": sym, "label": S.PROFILES.get(sym, {}).get("label") or "Dollar index (USDX)"}
        try:
            if sym == F.USDX:
                bars = await asyncio.to_thread(F.price_bars, sym, "D1", 10)
            else:
                df = await DataFetcher.get_historical_data(sym, "D1", count=10)
                bars = [{"time": int(r.time), "open": float(r.open), "high": float(r.high), "low": float(r.low),
                         "close": float(r.close)} for r in df.itertuples()]
            b = _day_bar(bars, day)
            if b:
                row.update(open=b["open"], high=b["high"], low=b["low"], close=b["close"],
                           change_pct=round((b["close"] / b["open"] - 1) * 100, 2) if b["open"] else None)
        except Exception as e:
            row["error"] = str(e)[:120]
        try:
            if F.source_of(sym):
                fb = await asyncio.to_thread(F.flow_bars, sym, "H1", 72)
                a, z = bounds(day)
                d = fb[(fb.time >= a.timestamp()) & (fb.time < z.timestamp())] if len(fb) else fb
                if len(d) and "delta" in d:
                    row["flow"] = {"delta": round(float(d.delta.sum()), 1),
                                   "buyers_hours": int((d.delta > 0).sum()), "sellers_hours": int((d.delta < 0).sum()),
                                   "note": ("dollar flow: + means dollars bought" if sym == F.USDX else
                                            "aggressive buying minus selling on the futures, contracts")}
        except Exception as e:
            logger.debug(f"[DEBRIEF] flow {sym}: {e}")
        out.append(row)
    return out


async def news(day: str) -> list[dict]:
    from backend.news import calendar
    out = []
    try:
        for e in await calendar._feed() + calendar.past():
            t = datetime.fromisoformat(str(e["time"])).astimezone(UTC)
            if t.date().isoformat() == day:
                out.append({"time": t.strftime("%H:%M"), "title": e.get("title"), "forecast": e.get("forecast"),
                            "previous": e.get("previous")})
    except Exception as e:
        logger.debug(f"[DEBRIEF] news: {e}")
    seen, uniq = set(), []
    for n in sorted(out, key=lambda x: x["time"]):
        k = (n["time"], n["title"])
        if k not in seen:
            seen.add(k)
            uniq.append(n)
    return uniq


async def get(user_id: str, day: str):
    from backend.data.database import async_session
    from backend.wickwall.models import WickwallDayReview
    async with async_session() as s:
        return (await s.execute(select(WickwallDayReview).where(
            WickwallDayReview.user_id == user_id, WickwallDayReview.day == day))).scalars().first()


async def thread(user_id: str, day: str) -> list[dict]:
    from backend.data.database import async_session
    from backend.wickwall.models import WickwallZoneComment
    async with async_session() as s:
        rows = list((await s.execute(select(WickwallZoneComment).where(
            WickwallZoneComment.user_id == user_id, WickwallZoneComment.zone_key == f"day:{day}")
            .order_by(WickwallZoneComment.created_at))).scalars().all())
    return [{"id": r.id, "author": r.author, "body": r.body, "time": _iso(r.created_at)} for r in rows]


async def context(user_id: str, day: str) -> dict:
    ords = orders(await day_rows(user_id, day))
    rv = await get(user_id, day)
    mk, nw = await asyncio.gather(market(day), news(day))
    return {"day": day, "summary": summary(ords), "orders": ords, "market": mk, "news": nw,
            "trader_notes": rv.trader_notes if rv else None, "thread": await thread(user_id, day)}


def _prompt(ctx: dict) -> str:
    import json
    lines = [f"Trading day (UTC): {ctx['day']}", "Summary: " + json.dumps(ctx["summary"]), "", "Orders:"]
    for o in ctx["orders"]:
        lines.append(json.dumps({k: o[k] for k in (
            "symbol", "side", "source", "open_time", "close_time", "entry", "sl", "lots", "n_tps", "grade",
            "confirmations", "rules_missed", "exit_missed", "outcome", "r", "pnl", "entry_reason", "exit_reason",
            "key_confirmation", "weak_confirmation", "loss_reason", "notes")}, default=str))
    lines += ["", "Market on the day: " + json.dumps(ctx["market"], default=str),
              "High-impact US releases (UTC): " + json.dumps(ctx["news"]),
              "", "Chris's own notes on the day: " + (ctx.get("trader_notes") or "(none yet)")]
    if ctx.get("thread"):
        lines += ["", "Discussion so far:"] + [f"{m['author']}: {m['body']}" for m in ctx["thread"][-12:]]
    return "\n".join(lines)


async def _claude(user_id: str, prompt: str, system: str, max_tokens: int, search: bool) -> str:
    from backend.api.routes.analysis import _user_api_keys
    from backend.services.llm_service import DEFAULT_MODELS, LLMService, LLMUnavailable
    svc = LLMService(await _user_api_keys(user_id), caller="wickwall-debrief")
    if search:
        try:
            out = await svc._call_provider("anthropic", DEFAULT_MODELS["anthropic"], prompt, system=system,
                                           max_tokens=max_tokens, strict=True, tools=WEB_SEARCH)
            if out.strip():
                return out
        except LLMUnavailable as e:
            logger.info(f"[DEBRIEF] web search unavailable, writing from the data only: {e}")
    return await svc._call_provider("anthropic", DEFAULT_MODELS["anthropic"], prompt, system=system,
                                    max_tokens=max_tokens, strict=True)


async def write(user_id: str, day: str) -> dict:
    """Claude writes (or rewrites) the day's debrief; returns the stored row as a dict."""
    from backend.data.database import async_session
    from backend.services.llm_service import LLMUnavailable
    from backend.wickwall.models import WickwallDayReview
    ctx = await context(user_id, day)
    try:
        text = await _claude(user_id, _prompt(ctx) + "\n\nWrite the debrief.", SYSTEM, 4000, search=True)
    except LLMUnavailable as e:
        text = f"_Claude could not write this review: {e}. Check the Anthropic key in Settings, then press Rewrite._"
    async with async_session() as s:
        row = (await s.execute(select(WickwallDayReview).where(
            WickwallDayReview.user_id == user_id, WickwallDayReview.day == day))).scalars().first()
        if row is None:
            row = WickwallDayReview(user_id=user_id, day=day)
            s.add(row)
        row.review, row.stats, row.written_at = text, ctx["summary"], datetime.now(UTC)
        await s.commit()
    return {"review": text, "summary": ctx["summary"]}


async def save_notes(user_id: str, day: str, notes: str) -> None:
    from backend.data.database import async_session
    from backend.wickwall.models import WickwallDayReview
    async with async_session() as s:
        row = (await s.execute(select(WickwallDayReview).where(
            WickwallDayReview.user_id == user_id, WickwallDayReview.day == day))).scalars().first()
        if row is None:
            row = WickwallDayReview(user_id=user_id, day=day)
            s.add(row)
        row.trader_notes = notes
        await s.commit()


async def reply(user_id: str, day: str, body: str, ask_claude: bool = True) -> str | None:
    from backend.data.database import async_session
    from backend.services.llm_service import LLMUnavailable
    from backend.wickwall.models import WickwallZoneComment
    async with async_session() as s:
        s.add(WickwallZoneComment(user_id=user_id, zone_key=f"day:{day}", symbol="DAY", author="trader", body=body))
        await s.commit()
    if not ask_claude:
        return None
    ctx = await context(user_id, day)
    rv = await get(user_id, day)
    prompt = _prompt(ctx) + "\n\nThe debrief you wrote:\n" + ((rv.review if rv else None) or "(not written yet)") + \
        f"\n\nChris: {body}"
    try:
        text = await _claude(user_id, prompt, REPLY_SYSTEM, 1500, search=False)
    except LLMUnavailable as e:
        text = f"(Claude is not available on this server: {e}. Add an Anthropic key in Settings.)"
    async with async_session() as s:
        s.add(WickwallZoneComment(user_id=user_id, zone_key=f"day:{day}", symbol="DAY", author="claude", body=text))
        await s.commit()
    return text


async def days(user_id: str, limit: int = 60) -> list[dict]:
    """Days with trades or a review, newest first, with their headline numbers."""
    from backend.data.database import async_session
    from backend.wickwall.models import WickwallDayReview, WickwallTrade
    since = datetime.now(UTC) - timedelta(days=limit * 2)
    async with async_session() as s:
        rows = list((await s.execute(select(WickwallTrade).where(
            WickwallTrade.user_id == user_id, WickwallTrade.open_time >= since))).scalars().all())
        revs = {r.day: r for r in (await s.execute(select(WickwallDayReview).where(
            WickwallDayReview.user_id == user_id))).scalars().all()}
    by: dict = {}
    for r in rows:
        t = r.close_time or r.open_time
        if t:
            by.setdefault(t.astimezone(UTC).date().isoformat(), []).append(r)
    out = []
    for d in sorted(set(by) | set(revs), reverse=True)[:limit]:
        sm = summary(orders(by.get(d, [])))
        rv = revs.get(d)
        out.append({"day": d, "orders": sm["orders"], "total_r": sm["total_r"], "pnl": sm["pnl"], "wins": sm["wins"],
                    "losses": sm["losses"], "reviewed": bool(rv and rv.review), "notes": bool(rv and rv.trader_notes)})
    return out
