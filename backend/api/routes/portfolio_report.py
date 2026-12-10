"""
backend/api/routes/portfolio_report.py - the Portfolio Report page's API.

    POST   /api/portfolio-report/run              start a run (strategies + copy channels on one balance)
    GET    /api/portfolio-report/jobs/{job_id}    its progress; when done, the saved report's id
    GET    /api/portfolio-report                  saved reports, newest first
    GET    /api/portfolio-report/{rid}            one report (everything the page draws)
    POST   /api/portfolio-report/{rid}/reprice    the money section again with other risk %, scale or minimum-lot rule
                                                (no backtest is re-run; ?save=true keeps it in the report and its PDF)
    GET    /api/portfolio-report/{rid}/pdf        the report as a PDF (?trades=false leaves out the trade list)
    GET    /api/portfolio-report/{rid}/trades.csv every trade
    DELETE /api/portfolio-report/{rid}

Reports are kept per user under data/portfolio_reports/. See backend/backtester/portfolio_report*.py.
"""
from __future__ import annotations

import asyncio
import csv
import io
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from backend.api.deps import get_current_user
from backend.data.models import User
from backend.utils.logger import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/api/portfolio-report", tags=["portfolio-report"])
UTC = timezone.utc

_jobs: dict[str, dict] = {}
_tasks: set = set()


class RunIn(BaseModel):
    start: str                                  # YYYY-MM-DD
    end: str | None = None                      # YYYY-MM-DD, default now
    balance: float = 10000.0
    target_dd: float = 20.0                     # worst fall the balanced sizings are scaled to (%)
    include_slots: bool = True                  # run every enabled slot in Settings now
    strategy_backtest_ids: list[str] = []       # and/or trades of saved backtests
    include_channels: bool = True
    channel_ids: list[int | str] = []           # empty = every enabled channel (the page sends ids as text)
    title: str = ""
    scale: float = 0.1                          # the "scaled" view: every risk % times this
    include_news: bool = False                  # News Trading on every past release in the period (saved settings)
    include_scalper: bool = False               # the Scalping Bot (last 120 days of the period at most)
    scalper_lot: float | None = None
    news_risk_pct: float | None = None


def _day(s: str | None, default: datetime) -> datetime:
    if not s:
        return default
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


@router.post("/run")
async def start_run(body: RunIn, user: User = Depends(get_current_user)):
    from backend.backtester import portfolio_report_run as pr

    if any(j["user_id"] == user.id and j["status"] == "running" for j in _jobs.values()):
        raise HTTPException(409, "a portfolio report is already running")
    start = _day(body.start, datetime.now(UTC))
    end = _day(body.end, datetime.now(UTC)) if body.end else datetime.now(UTC)
    if body.end and len(body.end) <= 10:
        end = end.replace(hour=23, minute=59, second=59)
    if end <= start:
        raise HTTPException(400, "the end must be after the start")
    if (end - start).days > 400:
        raise HTTPException(400, "at most about a year at a time (MT5 keeps ~100,000 bars)")
    if not (body.include_slots or body.strategy_backtest_ids or body.include_channels or body.include_news
            or body.include_scalper):
        raise HTTPException(400, "pick at least one source")
    try:
        [int(x) for x in body.channel_ids]
    except (TypeError, ValueError):
        raise HTTPException(400, "channel ids must be numbers") from None
    if not (0.01 <= body.scale <= 10):
        raise HTTPException(400, "the scale must be between 0.01 and 10")
    if body.balance <= 0 or not (1 <= body.target_dd <= 90):
        raise HTTPException(400, "the balance must be positive and the target fall between 1% and 90%")
    jid = uuid.uuid4().hex[:12]
    job = {"user_id": user.id, "status": "running", "started": datetime.now(UTC).isoformat(),
           "stage": "Starting", "pct": 0.0, "report_id": None, "error": None}
    _jobs[jid] = job

    def progress(msg: str, pct: float):
        job["stage"], job["pct"] = msg, round(pct * 100, 1)

    async def _go():
        try:
            rep = await pr.run(user, start, end, body.balance, body.target_dd, body.include_slots,
                               body.strategy_backtest_ids, [int(x) for x in body.channel_ids] or None, body.include_channels,
                               body.title, progress, scale=body.scale, include_news=body.include_news,
                               include_scalper=body.include_scalper, scalper_lot=body.scalper_lot,
                               news_risk_pct=body.news_risk_pct)
            job["report_id"] = pr.save(user.id, rep)
            job["status"], job["stage"], job["pct"] = "done", "Done", 100.0
        except Exception as e:  # noqa: BLE001
            logger.exception(f"[PF-REPORT] failed: {e}")
            job["status"], job["error"] = "error", f"{type(e).__name__}: {e}"

    task = asyncio.create_task(_go())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    for k in [k for k, j in _jobs.items() if j["status"] != "running" and k != jid][:-10]:
        _jobs.pop(k, None)
    return {"job_id": jid}


@router.get("/jobs/{job_id}")
async def job_status(job_id: str, user: User = Depends(get_current_user)):
    job = _jobs.get(job_id)
    if not job or job["user_id"] != user.id:
        raise HTTPException(404, "no such run")
    return {k: v for k, v in job.items() if k != "user_id"}


@router.get("")
async def list_reports(user: User = Depends(get_current_user)):
    from backend.backtester import portfolio_report_run as pr
    return {"reports": pr.listing(user.id)}


def _get(user: User, rid: str) -> dict:
    from backend.backtester import portfolio_report_run as pr
    rep = pr.load(user.id, rid)
    if rep is None:
        raise HTTPException(404, "no such report")
    return rep


@router.get("/{rid}")
async def get_report(rid: str, user: User = Depends(get_current_user)):
    return _get(user, rid)


class RepriceIn(BaseModel):
    scale: float = 0.1
    overrides: dict[str, float] = {}           # source -> risk % per trade
    exclude: list[str] = []                    # sources left out
    floor: bool | None = None                  # force the minimum-lot rule on / off for every source


@router.post("/{rid}/reprice")
async def reprice(rid: str, body: RepriceIn, save: bool = False, user: User = Depends(get_current_user)):
    from backend.backtester import portfolio_report_run as pr

    rep = _get(user, rid)
    if not rep.get("money_inputs"):
        raise HTTPException(400, "this report was made before re-pricing existed: run it again")
    if not (0.01 <= body.scale <= 10) or any(not (0 <= v <= 100) for v in body.overrides.values()):
        raise HTTPException(400, "scale 0.01-10, risk % 0-100")
    money = await asyncio.to_thread(pr.money_from_inputs, rep, body.scale, body.overrides, body.exclude, body.floor)
    if save:
        rep["money"] = money
        pr.REPORT_DIR.joinpath(str(user.id), f"{rid}.json").write_text(__import__("json").dumps(rep, default=str))
    return money


@router.get("/{rid}/pdf")
async def get_pdf(rid: str, trades: bool = True, user: User = Depends(get_current_user)):
    from backend.backtester.portfolio_report import render_pdf

    rep = _get(user, rid)
    if rep.get("money"):                      # broker-accurate report, laid out like the research report
        from backend.backtester.portfolio_pdf import render_money_pdf
        pdf = await asyncio.to_thread(render_money_pdf, rep, trades)
    else:                                     # a report from before the money section
        pdf = await asyncio.to_thread(render_pdf, rep, trades)
    name = f"portfolio_report_{rep.get('start')}_{(rep.get('end') or '')[:10]}.pdf"
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/{rid}/trades.csv")
async def get_csv(rid: str, user: User = Depends(get_current_user)):
    rep = _get(user, rid)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["source", "type", "symbol", "side", "entry_utc", "exit_utc", "r", "risk_usd_n", "pnl_usd_n", "exit"])
    for t in rep.get("trades") or []:
        w.writerow([t.get("source"), t.get("kind"), t.get("symbol"), t.get("side"), t.get("entry"), t.get("exit"),
                    t.get("r"), t.get("risk_usd"), t.get("pnl_usd"), t.get("how")])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="portfolio_trades_{rid}.csv"'})


@router.delete("/{rid}")
async def delete_report(rid: str, user: User = Depends(get_current_user)):
    from backend.backtester import portfolio_report_run as pr
    if not pr.delete(user.id, rid):
        raise HTTPException(404, "no such report")
    return {"deleted": rid}
