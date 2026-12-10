"""
backend/api/routes/news.py - the News Trading page's API.

    GET    /api/news/status                  news terminal, engine state, next release
    POST   /api/news/account/login           log the news terminal in to the news account (never a main account)
    GET    /api/news/settings                on/off and rules (+ defaults)
    PUT    /api/news/settings                save them
    GET    /api/news/calendar                upcoming releases (feed + NFP rule + added by hand), marked if selected
    POST   /api/news/events                  add a release by hand
    DELETE /api/news/events/{id}
    GET    /api/news/past-events             releases a backtest can use
    GET    /api/news/journal                 what the engine did, newest first
    GET    /api/news/journal/{id}
    POST   /api/news/stop                    close everything of the release in progress now
    GET    /api/news/positions               open positions on the news account (?scope=news|scalper|bots|account)
    POST   /api/news/close                   close positions now: all / in profit / at a loss / buys / sells
    POST   /api/news/test                    a dry run starting in a minute (or live on a DEMO news account)
    POST   /api/news/backtest                start a backtest (job)
    GET    /api/news/backtest/jobs/{job_id}
    GET    /api/news/backtests               saved backtests
    GET    /api/news/backtests/{rid}
    DELETE /api/news/backtests/{rid}

News trading runs on its own MT5 account (backend/news/terminal.py) - never the instance's trading account.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import desc, select

from backend.api.deps import get_current_user
from backend.data.database import async_session
from backend.data.models import User
from backend.news import backtest as nbt, calendar, rules as R, terminal as T
from backend.news.engine import news_engine
from backend.news.models import NewsCustomEvent, NewsRun, NewsSettings
from backend.utils.logger import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/api/news", tags=["news"])
UTC = timezone.utc
_jobs: dict[str, dict] = {}
_tasks: set = set()


async def _settings(user_id: str) -> NewsSettings:
    async with async_session() as s:
        row = await s.get(NewsSettings, user_id)
        if row is None:
            row = NewsSettings(user_id=user_id, enabled=False, rules={})
            s.add(row)
            await s.commit()
        return row


async def _custom(user_id: str) -> list[dict]:
    return await news_engine._custom(user_id)


def _run_json(r: NewsRun, full: bool = False) -> dict:
    d = {"id": str(r.id), "event_key": r.event_key, "kind": r.kind, "title": r.title, "symbol": r.symbol,
         "release_time": (r.release_time if r.release_time.tzinfo else r.release_time.replace(tzinfo=UTC)).isoformat(),
         "mode": r.mode, "status": r.status, "base_lot": r.base_lot, "account": r.account,
         "balance_before": r.balance_before, "balance_after": r.balance_after, "pnl": r.pnl,
         "fills_buy": r.fills_buy, "fills_sell": r.fills_sell, "max_lots": r.max_lots, "worst_float": r.worst_float,
         "move_up": r.move_up, "move_down": r.move_down, "spread_at_place": r.spread_at_place,
         "spread_release_max": r.spread_release_max, "sl_moves": r.sl_moves, "note": r.note}
    if full:
        d.update({"rules": r.rules, "log": r.log, "orders": r.orders})
    return d


@router.get("/status")
async def status(user: User = Depends(get_current_user)):
    st = await T.status()
    row = await _settings(user.id)
    rules = R.merge(row.rules)
    nxt = await news_engine.next_event(user.id, rules)
    return {"terminal": st, "engine": news_engine.state(), "enabled": bool(row.enabled),
            "dry_run": bool(rules.get("dry_run", True)), "next_event": nxt,
            "instruments": [i["symbol"] for i in R.enabled_instruments(rules)]}


class AccountLoginIn(BaseModel):
    login: int
    password: str
    server: str


@router.post("/account/login")
async def account_login(body: AccountLoginIn, user: User = Depends(get_current_user)):
    if body.login <= 0 or not body.password or not body.server.strip():
        raise HTTPException(400, "Account number, password and server are all needed.")
    if news_engine.active:
        raise HTTPException(409, "A release is being traded right now. Log in again once it has finished.")
    res = await T.login(int(body.login), body.password, body.server.strip())
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "Login failed.")
    return res["status"]


@router.get("/positions")
async def open_positions(scope: str = "account", user: User = Depends(get_current_user)):
    from backend.news import closer

    if scope not in closer.SCOPES:
        raise HTTPException(400, f"scope must be one of {', '.join(closer.SCOPES)}")
    got = await closer.positions(scope)
    if got is None:
        raise HTTPException(503, "the news terminal did not answer")
    return {"positions": got, "floating": round(sum(p["profit"] for p in got), 2)}


class CloseIn(BaseModel):
    scope: str = "news"                 # news | scalper | bots | account
    which: str = "all"                  # all | profit | loss | buy | sell
    cancel_orders: bool = False
    symbol: str | None = None


@router.post("/close")
async def close_positions(body: CloseIn, user: User = Depends(get_current_user)):
    """The page's close buttons, straight on the news terminal. The engine treats these like closes by hand."""
    from backend.news import closer

    if body.scope not in closer.SCOPES or body.which not in closer.WHICH:
        raise HTTPException(400, "bad scope or which")
    res = await closer.close(body.scope, body.which, body.cancel_orders, body.symbol)
    logger.info(f"[NEWS] close from the page: {body.scope}/{body.which}: {res}")
    return res


@router.get("/settings")
async def get_settings(user: User = Depends(get_current_user)):
    row = await _settings(user.id)
    return {"enabled": bool(row.enabled), "rules": R.merge(row.rules), "defaults": R.DEFAULT_RULES,
            "kinds": list(calendar.KINDS)}


class SettingsIn(BaseModel):
    enabled: bool | None = None
    rules: dict | None = None


@router.put("/settings")
async def put_settings(body: SettingsIn, user: User = Depends(get_current_user)):
    async with async_session() as s:
        row = await s.get(NewsSettings, user.id)
        if row is None:
            row = NewsSettings(user_id=user.id, enabled=False, rules={})
            s.add(row)
        rules = R.merge(body.rules if body.rules is not None else row.rules)
        errs = R.validate(rules)
        if errs:
            raise HTTPException(400, "; ".join(errs))
        if body.enabled and not rules.get("dry_run", True):
            st = await T.status()
            if not st.get("connected"):
                raise HTTPException(400, "live news trading needs the news terminal logged in: " + st.get("message", ""))
        row.rules = rules
        if body.enabled is not None:
            row.enabled = bool(body.enabled)
        await s.commit()
    if body.enabled:
        news_engine.start()
    return {"enabled": bool(row.enabled), "rules": rules}


@router.get("/calendar")
async def get_calendar(user: User = Depends(get_current_user)):
    row = await _settings(user.id)
    rules = R.merge(row.rules)
    evs = await calendar.upcoming(await _custom(user.id))
    for e in evs:
        e["selected"] = calendar.selected(e["kind"], rules.get("events")) or e["source"] == "manual"
    return {"events": evs}


class EventIn(BaseModel):
    title: str
    time: str                    # ISO, with a timezone or UTC
    kind: str = "CUSTOM"


@router.post("/events")
async def add_event(body: EventIn, user: User = Depends(get_current_user)):
    try:
        t = datetime.fromisoformat(body.time.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, "time must be an ISO date and time") from None
    t = t if t.tzinfo else t.replace(tzinfo=UTC)
    if t < datetime.now(UTC):
        raise HTTPException(400, "that time has passed")
    kind = body.kind.upper() if body.kind.upper() in calendar.KINDS else "CUSTOM"
    async with async_session() as s:
        row = NewsCustomEvent(user_id=user.id, kind=kind, title=body.title[:128], time=t)
        s.add(row)
        await s.commit()
        return {"id": str(row.id)}


@router.delete("/events/{eid}")
async def del_event(eid: int, user: User = Depends(get_current_user)):
    async with async_session() as s:
        row = await s.get(NewsCustomEvent, eid)
        if row is None or row.user_id != user.id:
            raise HTTPException(404, "no such event")
        await s.delete(row)
        await s.commit()
    return {"ok": True}


@router.get("/past-events")
async def past_events(user: User = Depends(get_current_user)):
    return {"events": calendar.past(), "kinds": sorted(calendar.PAST)}


@router.get("/journal")
async def journal(limit: int = 100, user: User = Depends(get_current_user)):
    async with async_session() as s:
        rows = (await s.execute(select(NewsRun).where(NewsRun.user_id == user.id)
                                .order_by(desc(NewsRun.release_time)).limit(min(limit, 500)))).scalars().all()
    return {"runs": [_run_json(r) for r in rows]}


@router.get("/journal/{rid}")
async def journal_one(rid: int, user: User = Depends(get_current_user)):
    async with async_session() as s:
        r = await s.get(NewsRun, rid)
    if r is None or r.user_id != user.id:
        raise HTTPException(404, "no such run")
    return _run_json(r, full=True)


@router.post("/stop")
async def stop(user: User = Depends(get_current_user)):
    news_engine.request_stop()
    return {"ok": True, "active": len(news_engine.state()["active"])}


@router.post("/test")
async def test_run(user: User = Depends(get_current_user)):
    """A release one minute after the grid time, now. Dry unless the news account is a DEMO account and dry run is off."""
    if news_engine.active:
        raise HTTPException(409, "a release is being traded right now")
    row = await _settings(user.id)
    rules = R.merge(row.rules)
    st = await T.status()
    if not st.get("connected"):
        raise HTTPException(400, "the news terminal is not connected: " + st.get("message", ""))
    if not rules.get("dry_run", True) and not st.get("demo"):
        rules["dry_run"] = True                       # never a live test on a real-money news account
    t = datetime.now(UTC) + timedelta(seconds=int(rules["lead_seconds"]) + 5)
    ev = {"key": f"TEST:{t:%Y-%m-%dT%H:%M:%S}", "kind": "TEST", "title": "Test release", "time": t.isoformat(),
          "source": "manual"}
    task = asyncio.create_task(news_engine.trade(user.id, rules, ev))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"ok": True, "release_time": t.isoformat(), "dry_run": bool(rules["dry_run"])}


class BacktestIn(BaseModel):
    kinds: list[str] = ["ALL"]
    balance: float = 500.0
    sweep: bool = False
    rules: dict | None = None        # unsaved settings from the page; the saved ones when absent


@router.post("/backtest")
async def start_backtest(body: BacktestIn, user: User = Depends(get_current_user)):
    if any(j["user_id"] == user.id and j["status"] == "running" for j in _jobs.values()):
        raise HTTPException(409, "a news backtest is already running")
    if body.balance <= 0:
        raise HTTPException(400, "the balance must be positive")
    rules = R.merge(body.rules if body.rules is not None else (await _settings(user.id)).rules)
    errs = R.validate(rules)
    if errs:
        raise HTTPException(400, "; ".join(errs))
    jid = uuid.uuid4().hex[:12]
    job = {"user_id": user.id, "status": "running", "stage": "Starting", "pct": 0.0, "result_id": None, "error": None}
    _jobs[jid] = job

    def progress(msg: str, pct: float):
        job["stage"], job["pct"] = msg, round(pct * 100, 1)

    async def go():
        try:
            rep = await nbt.run(user.id, rules, [k.upper() for k in body.kinds], body.balance, body.sweep, progress)
            job["result_id"] = nbt.save(user.id, rep)
            job["status"], job["stage"], job["pct"] = "done", "Done", 100.0
        except Exception as e:  # noqa: BLE001
            logger.exception(f"[NEWS] backtest failed: {e}")
            job["status"], job["error"] = "error", f"{type(e).__name__}: {e}"

    task = asyncio.create_task(go())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"job_id": jid}


@router.get("/backtest/jobs/{job_id}")
async def backtest_job(job_id: str, user: User = Depends(get_current_user)):
    job = _jobs.get(job_id)
    if not job or job["user_id"] != user.id:
        raise HTTPException(404, "no such job")
    return {k: v for k, v in job.items() if k != "user_id"}


@router.get("/backtests")
async def backtests(user: User = Depends(get_current_user)):
    return {"backtests": nbt.listing(user.id)}


@router.get("/backtests/{rid}")
async def backtest_one(rid: str, user: User = Depends(get_current_user)):
    rep = nbt.load(user.id, rid)
    if rep is None:
        raise HTTPException(404, "no such backtest")
    return rep


@router.delete("/backtests/{rid}")
async def backtest_del(rid: str, user: User = Depends(get_current_user)):
    if not nbt.delete(user.id, rid):
        raise HTTPException(404, "no such backtest")
    return {"ok": True}
