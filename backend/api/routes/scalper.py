"""
backend/api/routes/scalper.py - the Scalping Bot page's API.

    GET  /api/scalper/status      engine state, positions, orders, news stand-aside, today's and total result
    GET  /api/scalper/settings    on/off and rules (+ defaults)
    PUT  /api/scalper/settings    save them (turning it on live needs the news terminal logged in)
    POST /api/scalper/resume      trade again after a hand close paused it
    POST /api/scalper/close       close positions now: all / in profit / at a loss / buys / sells (paper or live)
    GET  /api/scalper/trades      closed positions, newest first (paper and live)
    POST /api/scalper/backtest    backtest the scalper, News Trading, or both together on one balance (a job)
    GET  /api/scalper/backtest/jobs/{id}
    GET  /api/scalper/backtests   saved backtests;  GET/DELETE /api/scalper/backtests/{id}

The bot trades the NEWS MT5 account (backend/news/terminal.py), never the instance's trading account.
"""
from __future__ import annotations

import asyncio
import uuid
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
_jobs: dict[str, dict] = {}
_tasks: set = set()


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
    return {"enabled": bool(row.enabled), "rules": R.merge(row.rules), "defaults": R.DEFAULT_RULES,
            "presets": R.PRESETS, "synthetic": R.is_synthetic(R.merge(row.rules)["symbol"])}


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


class CloseIn(BaseModel):
    scope: str = "scalper"              # scalper | bots (scalper + news) | account (everything on the news account)
    which: str = "all"                  # all | profit | loss | buy | sell
    cancel_orders: bool = False


@router.post("/close")
async def close_positions(body: CloseIn, user: User = Depends(get_current_user)):
    from backend.news import closer

    if body.scope not in ("scalper", "bots", "account") or body.which not in closer.WHICH:
        raise HTTPException(400, "bad scope or which")
    res = await scalper_engine.close_positions(body.which, body.cancel_orders)
    if body.scope != "scalper" and T.configured():
        other = await closer.close("news" if body.scope == "bots" else "account", body.which, body.cancel_orders)
        for k in ("matched", "closed", "orders_removed"):
            res[k] = int(res.get(k) or 0) + int(other.get(k) or 0)
        res["pnl"] = round(float(res.get("pnl") or 0) + float(other.get("pnl") or 0), 2)
        res["failed"] = list(res.get("failed") or []) + list(other.get("failed") or [])
        res["ok"] = bool(res.get("ok", True)) and bool(other.get("ok", True))
    return res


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


# ── backtests: the scalper, News Trading, both together ───────────────────────
class BacktestIn(BaseModel):
    start: str                          # YYYY-MM-DD
    end: str | None = None              # YYYY-MM-DD, default yesterday
    balance: float = 500.0
    what: str = "together"              # scalper | news | together
    lot: float | None = None            # scalper lot per level (default: the settings')
    slippage: float = 0.05              # scalper: price units worse on every fill and stop
    rules: dict | None = None           # scalper settings to test (default: the saved ones)
    news_rules: dict | None = None      # News Trading settings to test (default: the saved ones)
    news_risk_pct: float | None = None  # shortcut: News Trading's account share at risk


@router.post("/backtest")
async def start_backtest(body: BacktestIn, user: User = Depends(get_current_user)):
    from backend.news import rules as NR
    from backend.news.models import NewsSettings
    from backend.scalper import backtest as SB

    if any(j["user_id"] == user.id and j["status"] == "running" for j in _jobs.values()):
        raise HTTPException(409, "a backtest is already running")
    if body.what not in ("scalper", "news", "together"):
        raise HTTPException(400, "what must be scalper, news or together")
    try:
        start = datetime.fromisoformat(body.start).replace(tzinfo=UTC)
        end = (datetime.fromisoformat(body.end).replace(tzinfo=UTC) + timedelta(days=1) - timedelta(seconds=1)
               if body.end else datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(seconds=1))
    except ValueError:
        raise HTTPException(400, "dates as YYYY-MM-DD") from None
    if end <= start:
        raise HTTPException(400, "the end must be after the start")
    if body.what != "news" and (end - start).days > 120:
        raise HTTPException(400, "the scalper needs every tick: at most 120 days at a time")
    if body.balance <= 0 or (body.lot is not None and body.lot <= 0) or body.slippage < 0:
        raise HTTPException(400, "balance and lot must be above 0, slippage not negative")
    row = await _row(user.id)
    rules = R.merge(body.rules if body.rules is not None else row.rules)
    errs = R.validate(rules)
    if errs:
        raise HTTPException(400, "; ".join(errs))
    async with async_session() as s:
        nrow = await s.get(NewsSettings, user.id)
    nrules = NR.merge(body.news_rules if body.news_rules is not None else (nrow.rules if nrow else {}))
    if body.news_risk_pct is not None:
        if not 1 <= body.news_risk_pct <= 100:
            raise HTTPException(400, "news_risk_pct must be 1-100")
        nrules = dict(nrules, sizing="risk", risk_pct=float(body.news_risk_pct))
    jid = uuid.uuid4().hex[:12]
    job = {"user_id": user.id, "status": "running", "stage": "Starting", "pct": 0.0, "result_id": None, "error": None}
    _jobs[jid] = job

    def progress(msg: str, pct: float):
        job["stage"], job["pct"] = msg, round(pct * 100, 1)

    async def go():
        try:
            res = await SB.run(user.id, rules, nrules, start, end, body.balance, body.what, body.lot, body.slippage, progress)
            job["result_id"] = SB.save(user.id, res)
            job["status"], job["stage"], job["pct"] = "done", "Done", 100.0
        except Exception as e:  # noqa: BLE001
            job["status"], job["error"] = "error", f"{type(e).__name__}: {e}"
    t = asyncio.create_task(go())
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    for k in [k for k, j in _jobs.items() if j["status"] != "running" and k != jid][:-10]:
        _jobs.pop(k, None)
    return {"job_id": jid}


@router.get("/backtest/jobs/{job_id}")
async def backtest_job(job_id: str, user: User = Depends(get_current_user)):
    job = _jobs.get(job_id)
    if not job or job["user_id"] != user.id:
        raise HTTPException(404, "no such backtest")
    return {k: v for k, v in job.items() if k != "user_id"}


@router.get("/backtests")
async def backtests(user: User = Depends(get_current_user)):
    from backend.scalper import backtest as SB
    return {"backtests": SB.listing(user.id)}


@router.get("/backtests/{rid}")
async def backtest_get(rid: str, user: User = Depends(get_current_user)):
    from backend.scalper import backtest as SB
    res = SB.load(user.id, rid)
    if res is None:
        raise HTTPException(404, "no such backtest")
    return res


@router.delete("/backtests/{rid}")
async def backtest_delete(rid: str, user: User = Depends(get_current_user)):
    from backend.scalper import backtest as SB
    if not SB.delete(user.id, rid):
        raise HTTPException(404, "no such backtest")
    return {"ok": True}
