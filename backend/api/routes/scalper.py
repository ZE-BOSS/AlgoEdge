"""
backend/api/routes/scalper.py - the Scalping Bot page's API.

    GET  /api/scalper/status      engine state, positions, orders, news stand-aside, today's and total result
    GET  /api/scalper/settings    on/off and rules (+ defaults)
    PUT  /api/scalper/settings    save them (turning it on live needs the news terminal logged in)
    POST /api/scalper/resume      trade again after a hand close paused it
    GET  /api/scalper/trades      closed positions, newest first (paper and live)

The bot trades the NEWS MT5 account (backend/news/terminal.py), never the instance's trading account.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import desc, func, select

from backend.api.deps import get_current_user
from backend.data.database import async_session
from backend.data.models import User
from backend.news import terminal as T
from backend.scalper import rules as R
from backend.scalper.engine import scalper_engine
from backend.scalper.models import ScalperSettings, ScalperTrade

router = APIRouter(prefix="/api/scalper", tags=["scalper"])
UTC = timezone.utc


async def _row(user_id: str) -> ScalperSettings:
    async with async_session() as s:
        row = await s.get(ScalperSettings, user_id)
        if row is None:
            row = ScalperSettings(user_id=user_id, enabled=False, rules={})
            s.add(row)
            await s.commit()
        return row


async def _sums(user_id: str, mode: str) -> dict:
    day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    out = {}
    async with async_session() as s:
        for key, since in (("today", day), ("week", day - timedelta(days=day.weekday())), ("all", None)):
            q = select(func.count(ScalperTrade.id), func.coalesce(func.sum(ScalperTrade.pnl), 0.0)).where(
                ScalperTrade.user_id == user_id, ScalperTrade.mode == mode)
            if since is not None:
                q = q.where(ScalperTrade.close_time >= since)
            n, pnl = (await s.execute(q)).one()
            wins = (await s.execute(select(func.count(ScalperTrade.id)).where(
                ScalperTrade.user_id == user_id, ScalperTrade.mode == mode, ScalperTrade.pnl > 0,
                *([ScalperTrade.close_time >= since] if since is not None else [])))).scalar_one()
            out[key] = {"trades": int(n), "pnl": round(float(pnl), 2),
                        "win_rate": round(100 * int(wins) / int(n), 1) if n else None}
    return out


@router.get("/status")
async def status(user: User = Depends(get_current_user)):
    row = await _row(user.id)
    rules = R.merge(row.rules)
    mode = "live" if rules.get("live") else "paper"
    eng = scalper_engine.status()
    out = {"enabled": bool(row.enabled), "live": bool(rules.get("live")), "symbol": rules["symbol"],
           "engine": eng, "results": await _sums(user.id, mode), "terminal": None}
    if T.configured():
        out["terminal"] = await T.status()
    if mode == "paper":
        out["paper_balance"] = round(float(rules["paper_balance"]) + await scalper_engine._total_paper_pnl(user.id), 2)
    return out


@router.get("/settings")
async def get_settings(user: User = Depends(get_current_user)):
    row = await _row(user.id)
    return {"enabled": bool(row.enabled), "rules": R.merge(row.rules), "defaults": R.DEFAULT_RULES}


class SettingsIn(BaseModel):
    enabled: bool | None = None
    rules: dict | None = None


@router.put("/settings")
async def put_settings(body: SettingsIn, user: User = Depends(get_current_user)):
    if not T.configured():
        raise HTTPException(400, "This server has no news MT5 terminal - the scalping bot runs on the news account.")
    async with async_session() as s:
        row = await s.get(ScalperSettings, user.id)
        if row is None:
            row = ScalperSettings(user_id=user.id, enabled=False, rules={})
            s.add(row)
        rules = R.merge(body.rules if body.rules is not None else row.rules)
        errs = R.validate(rules)
        if errs:
            raise HTTPException(400, "; ".join(errs))
        turning_on = body.enabled if body.enabled is not None else bool(row.enabled)
        if turning_on and rules.get("live"):
            st = await T.status()
            if not st.get("connected"):
                raise HTTPException(400, "live scalping needs the news terminal logged in: " + (st.get("message") or ""))
            if st.get("main_account"):
                raise HTTPException(400, "the news terminal is logged in to a main trading account - not allowed")
        row.rules = rules
        if body.enabled is not None:
            row.enabled = bool(body.enabled)
        await s.commit()
    if row.enabled:
        scalper_engine.start()
    return {"enabled": bool(row.enabled), "rules": rules}


@router.post("/resume")
async def resume(user: User = Depends(get_current_user)):
    scalper_engine.resume()
    return {"ok": True}


def _trade_json(t: ScalperTrade) -> dict:
    iso = lambda d: (d if d is None or d.tzinfo else d.replace(tzinfo=UTC)).isoformat() if d else None  # noqa: E731
    return {"id": str(t.id), "mode": t.mode, "account": t.account, "ticket": t.ticket, "symbol": t.symbol,
            "side": t.side, "lots": t.lots, "open_price": t.open_price, "close_price": t.close_price,
            "open_time": iso(t.open_time), "close_time": iso(t.close_time), "pnl": t.pnl, "reason": t.reason}


@router.get("/trades")
async def trades(mode: str | None = None, limit: int = 200, user: User = Depends(get_current_user)):
    q = select(ScalperTrade).where(ScalperTrade.user_id == user.id)
    if mode in ("paper", "live"):
        q = q.where(ScalperTrade.mode == mode)
    async with async_session() as s:
        rows = (await s.execute(q.order_by(desc(ScalperTrade.close_time)).limit(min(limit, 1000)))).scalars().all()
    return {"trades": [_trade_json(t) for t in rows]}
