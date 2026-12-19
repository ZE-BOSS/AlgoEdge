"""
backend/api/routes/wickwall.py - the Manual Trading page (WICKWALL v2) API.

    GET  /api/wickwall/strategies          strategies the page can trade, with the entry confirmations and tested stats
    GET  /api/wickwall/status              engine state and this user's settings;   PUT /api/wickwall/settings
    GET  /api/wickwall/chart               candles + zones (algorithm's, with your review, and yours) + signals + positions
    GET  /api/wickwall/zones               the zone map for a symbol
    POST /api/wickwall/zones               mark your own zone, or a corrected copy of one of the algorithm's
    PUT  /api/wickwall/zones/{id}          move / resize / re-side / annotate / reject a stored zone;  DELETE removes it
    POST /api/wickwall/zones/review        accept or reject one of the algorithm's zones
    GET  /api/wickwall/zones/check         a zone against the rules the algorithm uses for its own
    GET  /api/wickwall/zones/thread        the discussion on a zone;  POST adds a note, and with ask_claude a reply
    GET  /api/wickwall/signals             setups the engine saw
    POST /api/wickwall/preview             SL / TP1 / TP2 for a trade now, and the money at risk per lot
    POST /api/wickwall/order               place it (lots are the trader's; SL can be overridden; TP from the next zone)
    POST /api/wickwall/close               close all or part of a position;   POST /api/wickwall/modify  move SL / TP
    GET  /api/wickwall/positions           open gold / US Tech positions, the page's and the trader's own
    GET  /api/wickwall/journal             the journal with rule checks;   PUT /api/wickwall/journal/{id}  exit reason, notes
    GET  /api/wickwall/brief               the morning brief (?fresh=1 builds it now)
"""
from __future__ import annotations

import asyncio

import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import desc, select

from backend.api.deps import get_current_user
from backend.data.database import async_session
from backend.data.models import User
from backend.utils.logger import get_logger
from backend.wickwall import debrief as DB
from backend.wickwall import discipline as DSC
from backend.wickwall import notify as NT
from backend.wickwall import flow as F
from backend.wickwall import live as L
from backend.wickwall import orders as O
from backend.wickwall import playbook as PB
from backend.wickwall import smc as SMC
from backend.wickwall import review as RV
from backend.wickwall import strategy as S
from backend.wickwall.engine import user_zone_objects, wickwall_engine, zone_dicts
from backend.wickwall.models import WickwallSettings, WickwallSignal, WickwallTrade, WickwallZone, WickwallZoneComment

router = APIRouter(prefix="/api/wickwall", tags=["wickwall"])
logger = get_logger(__name__)
UTC = timezone.utc


def _sym(symbol: str) -> str:
    """A market WICKWALL trades (orders, signals, journal)."""
    s = S.canonical(symbol)
    if not s:
        raise HTTPException(400, f"WICKWALL trades {', '.join(S.PROFILES)} only")
    return s


CHART_CAP = {"M5": 15000, "M15": 25000, "H1": 9000, "H4": 2500, "D1": 1500}   # about a year on M15
_symbols_cache: tuple[float, list[str]] = (0.0, [])


async def _mt5_symbols() -> list[str]:
    global _symbols_cache
    if time.time() - _symbols_cache[0] < 600 and _symbols_cache[1]:
        return _symbols_cache[1]
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
        names = sorted({x.name for x in (await run_mt5(mt5.symbols_get) or [])})
    except Exception as e:  # noqa: BLE001  no terminal here
        logger.debug(f"[WICKWALL] symbols: {e}")
        names = []
    if names:
        _symbols_cache = (time.time(), names)
    return names


async def _chart_sym(symbol: str) -> str:
    """Any market to chart and map zones on: a WICKWALL market, the USDX composite, or a symbol on this account."""
    if F.is_usdx(symbol):
        return F.USDX
    s = S.canonical(symbol)
    if s:
        return s
    sym = (symbol or "").strip()
    if not sym or len(sym) > 32:
        raise HTTPException(400, "unknown symbol")
    names = await _mt5_symbols()
    if names and sym not in names:
        hit = next((n for n in names if n.upper() == sym.upper()), None)
        if hit is None:
            raise HTTPException(400, f"{sym} is not a symbol on this account")
        sym = hit
    return sym


def _profile(sym: str) -> dict:
    return S.PROFILES.get(sym) or S.GENERIC


async def _frames(sym: str) -> dict:
    return await asyncio.to_thread(F.frames, sym) if sym == F.USDX else await L.frames(sym)


async def _settings(user_id: str) -> WickwallSettings:
    async with async_session() as s:
        row = await s.get(WickwallSettings, user_id)
        if row is None:
            row = WickwallSettings(user_id=user_id, alerts=True, symbols=[], brief_utc="06:30")
            s.add(row)
            await s.commit()
        return row


def _zone_row(r: WickwallZone) -> dict:
    return {"id": r.id, "symbol": r.symbol, "origin": r.origin, "auto_id": r.auto_id, "status": r.status, "side": r.side,
            "top": r.top, "bottom": r.bottom, "timeframe": r.timeframe, "note": r.note,
            "valid_until": r.valid_until.isoformat() if r.valid_until else None, "start_time": r.start_time,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None, "key": f"db:{r.id}"}


def _layers(layers: str | None) -> list[str]:
    return [x for x in (layers or "").split(",") if x in S.LAYERS]


async def _zone_map(user_id: str, sym: str, fr: dict | None = None, layers: list[str] | None = None) -> dict:
    fr = fr or await _frames(sym)
    prof = _profile(sym)
    if layers:
        prof = {**prof, "zones": tuple(prof["zones"]) + tuple(m for m in layers if m not in prof["zones"])}
    rows = await wickwall_engine.zones_for(user_id, sym)
    by_auto = {r.auto_id: r for r in rows if r.auto_id}
    auto = []
    for z in (S.active_zones(fr, prof) if len(fr[900]) > 50 else []):
        aid = f"{z['method']}:{z['origin']}"
        r = by_auto.get(aid)
        z["auto_id"] = aid
        z["key"] = f"auto:{aid}"
        z["review"] = None if r is None else ("rejected" if r.status == "rejected" else
                                              "edited" if (abs(r.top - z["top"]) > 1e-9 or abs(r.bottom - z["bottom"]) > 1e-9) else "accepted")
        z["review_id"] = r.id if r else None
        auto.append(z)
    return {"auto": auto, "mine": [_zone_row(r) for r in rows if r.origin == "user" or r.status != "rejected"],
            "rows": rows}


@router.get("/strategies")
async def strategies(user: User = Depends(get_current_user)):
    return [{"id": "wickwall", "name": "WICKWALL v2", "summary": "Rejection at a zone that already turned price; "
             "half off early, runner to the next zone.", "confirmations": S.CONFIRMATIONS, "confirmation_options": S.CONFIRMATION_OPTIONS, "plan_differences": S.PLAN_DIFFERENCES,
             "instruments": [{"symbol": k, "label": v["label"], "rules": S.PROFILE_RULES[k], "tested": v["tested"],
                              "zones": [S.ZONE_METHOD_LABEL[m] for m in v["zones"]]} for k, v in S.PROFILES.items()]},
            {"id": "playbook", "name": "VOL PLAYBOOK v2", "summary": "The Dec 2026 research's winners on the Deriv "
             "volatility indices, on the 4-hour chart: each index with its own tested setup (as on TradingView).",
             "confirmations": PB.CONFIRMATIONS, "confirmation_options": [], "plan_differences": [],
             "chart_tf": "H4",
             "instruments": [{"symbol": x["symbol"], "label": x["symbol"].replace(" Index", ""), "rules": [x["name"]],
                              "grade": x["grade"], "grade_note": x["grade_note"], "lot_min": x["lot_min"],
                              "tested": None, "zones": ["4H swing highs/lows", "previous day/week high-low", "4H OB+FVG"]}
                             for x in PB.instruments()]},
            {"id": "smc", "name": "SMC ZONES", "summary": "Structure only, no indicators: 1H BOS/CHoCH, the 1H zone that caused "
             "the break (order block + FVG), an alert when price taps it, then the 5m CHoCH and the 5m order block entry "
             "(the V100 sniper-entry video). You take the entries yourself.",
             "confirmations": SMC.RULES, "confirmation_options": [], "plan_differences": [], "chart_tf": "H1",
             "instruments": [{"symbol": x, "label": SMC.label(x), "rules": SMC.RULES[:1], "tested": None, "grade": 0,
                              "zones": ["1H order block + FVG of each BOS / CHoCH"]} for x in SMC.SYMBOLS]}]


@router.get("/status")
async def status(user: User = Depends(get_current_user)):
    st = await _settings(user.id)
    wickwall_engine.start()
    from backend.wickwall.engine import sends_market_alerts, server_name
    return {"engine": wickwall_engine.status(), "server": server_name() or None,
            "market_alerts_here": sends_market_alerts(), "settings": {"alerts": st.alerts, "symbols": st.symbols or [],
            "brief_utc": st.brief_utc, "last_brief": st.last_brief,
            "review_utc": st.review_utc or DB.REVIEW_UTC, "last_review": st.last_review, "ui": st.ui},
            "tp_plans": {n: {**p, "advice": S.TP_PLAN_NOTES[n]} for n, p in S.TP_PLANS.items()}}


class SettingsIn(BaseModel):
    alerts: bool | None = None
    symbols: list[str] | None = None
    brief_utc: str | None = None
    review_utc: str | None = None
    ui: dict | None = None          # the page's own settings, kept so a reload (or another device) opens as you left it


UI_MAX_BYTES = 32_000


def _hhmm(v: str, name: str) -> str:
    try:
        hh, mm = v.split(":")
        if 0 <= int(hh) < 24 and 0 <= int(mm) < 60:
            return f"{int(hh):02d}:{int(mm):02d}"
    except ValueError:
        pass
    raise HTTPException(400, f"{name} must be HH:MM")


@router.put("/settings")
async def save_settings(body: SettingsIn, user: User = Depends(get_current_user)):
    await _settings(user.id)
    async with async_session() as s:
        row = await s.get(WickwallSettings, user.id)
        if body.alerts is not None:
            row.alerts = body.alerts
        if body.symbols is not None:
            row.symbols = [_sym(x) for x in body.symbols]
        if body.brief_utc:
            row.brief_utc = _hhmm(body.brief_utc, "brief_utc")
        if body.review_utc:
            row.review_utc = _hhmm(body.review_utc, "review_utc")
        if body.ui is not None:
            import json
            if len(json.dumps(body.ui)) > UI_MAX_BYTES:
                raise HTTPException(413, "page settings too large")
            row.ui = body.ui
        await s.commit()
    return {"ok": True}


@router.get("/symbols")
async def symbols(q: str = "", user: User = Depends(get_current_user)):
    """Markets to chart: the WICKWALL ones, the USDX composite, and every symbol on this account matching `q`."""
    names = await _mt5_symbols()
    fixed = [{"symbol": k, "label": v["label"], "wickwall": True} for k, v in S.PROFILES.items()]
    fixed.append({"symbol": F.USDX, "label": "USDX · dollar index (CME FX futures)", "wickwall": False})
    qq = q.strip().upper()
    other = [n for n in names if n not in S.PROFILES and (not qq or qq in n.upper())][:60]
    out = [x for x in fixed if not qq or qq in x["symbol"].upper() or qq in x["label"].upper()]
    out += [{"symbol": n, "label": n, "wickwall": False} for n in other]
    for x in out:
        x["flow"] = F.source_of(x["symbol"]) is not None
    return out


@router.get("/chart")
async def chart(symbol: str, tf: str = "M15", count: int = 400, layers: str = "", strategy: str = "wickwall",
                user: User = Depends(get_current_user)):
    """Candles, zones, setups and positions for any market. `count` goes up to about a year of M15 (CHART_CAP):
    the page asks for more as you scroll back."""
    sym = await _chart_sym(symbol)
    tf = tf.upper()
    if tf not in CHART_CAP:
        raise HTTPException(400, "tf must be M5, M15, H1, H4 or D1")
    n = min(max(int(count), 50), CHART_CAP[tf])
    if sym == F.USDX:
        bars = await asyncio.to_thread(F.price_bars, sym, tf, n)
    else:
        from backend.mt5.data_fetcher import DataFetcher
        df = await DataFetcher.get_historical_data(sym, tf, count=n)
        bars = [{"time": int(r.time), "open": float(r.open), "high": float(r.high), "low": float(r.low),
                 "close": float(r.close)} for r in df.itertuples()]
    zm = await _zone_map(user.id, sym, layers=_layers(layers))
    sigs = []
    if sym in S.PROFILES:
        since = int(time.time()) - 3 * 86400
        async with async_session() as s:
            sigs = list((await s.execute(select(WickwallSignal).where(
                WickwallSignal.user_id == user.id, WickwallSignal.symbol == sym, WickwallSignal.bar_time >= since)
                .order_by(desc(WickwallSignal.bar_time)).limit(50))).scalars().all())
    pb = None
    if strategy == "playbook" and PB.has_setup(sym):
        try:
            res = await PB.scan(sym)
            pb = _playbook_view(res)
            zm = {**zm, "auto": res["zones"]}
            sigs = []
        except Exception as e:
            pb = {"error": str(e)[:200]}
    smc = None
    if strategy == "smc" and SMC.has(sym):
        try:
            smc = SMC.view(await SMC.scan(sym))
            zm = {**zm, "auto": smc["zones"]}
            sigs = []
        except Exception as e:
            smc = {"error": str(e)[:200]}
    out_signals = [{"id": x.id, **(x.payload or {})} for x in sigs]
    if pb and not pb.get("error"):
        out_signals = pb.pop("markers")
    marks, lines = [], (pb or {}).get("lines") or []
    if smc and not smc.get("error"):
        marks, lines = smc.pop("marks"), smc.pop("lines")
    return {"symbol": sym, "tf": tf, "bars": bars, "count": n, "cap": CHART_CAP[tf], "wickwall": sym in S.PROFILES,
            "playbook": pb, "smc": smc, "lines": lines, "marks": marks,
            "flow": F.source_of(sym) is not None, "zones": zm["auto"], "my_zones": zm["mine"],
            "zone_methods": [S.ZONE_METHOD_LABEL[m] for m in _profile(sym)["zones"]], "layers": _layers(layers),
            "signals": out_signals,
            "positions": [] if sym == F.USDX else [p for p in await O.positions([sym])],
            "tick": None if sym == F.USDX else await L.tick(sym)}


def _playbook_view(res: dict) -> dict:
    """What the page shows for VOL PLAYBOOK on one index: the setup, the direction, the open (script) trade, the
    last setups and how the script's trades went on this history, plus chart marks for every setup."""
    st = res["setup"]
    sigs = res["signals"]
    markers = [{"time": x["time"], "side": x["side"], "valid": bool(x["valid"] and x["taken"]),
                "grade": "PB" if x["taken"] else "PB·", "entry": x["entry"], "sl": x["sl"], "tp1": x["tp"]}
               for x in sigs[-150:]]
    last = sigs[-1] if sigs else None
    return {"setup": {k: st[k] for k in ("name", "grade", "grade_note", "hold", "be", "tp_r", "lot_min", "lot_step")},
            "direction": res["direction"], "bar_close": res["bar_close"], "open": res["open"],
            "stats": res.get("stats") or PB.stats(res["trades"]),
            "recent": [{k: x[k] for k in ("side", "entry_time", "exit_time", "entry", "exit", "sl", "tp", "how", "r", "win")}
                       for x in res["trades"][-12:]][::-1],
            "last_signal": None if last is None else {k: last[k] for k in ("time", "side", "entry", "sl", "tp", "valid",
                                                                           "taken", "skip_reasons")},
            "lines": res["lines"], "markers": markers}


@router.get("/playbook")
async def playbook(symbol: str, user: User = Depends(get_current_user)):
    """VOL PLAYBOOK on one volatility index (the same as the chart's `playbook`, without candles)."""
    if not PB.has_setup(symbol):
        raise HTTPException(400, f"no VOL PLAYBOOK setup for {symbol}")
    st = await _settings(user.id)
    v = _playbook_view(await PB.scan(PB.setup(symbol)["symbol"]))
    v.pop("markers", None)
    v["alerts_on"] = PB.setup(symbol)["symbol"] in wickwall_engine.playbook_watch(st)
    return v


@router.get("/smc")
async def smc_view(symbol: str, user: User = Depends(get_current_user)):
    """SMC ZONES on one volatility index (the same as the chart's `smc`, without candles)."""
    if not SMC.has(symbol):
        raise HTTPException(400, f"SMC ZONES covers {', '.join(SMC.SYMBOLS)}")
    st = await _settings(user.id)
    try:
        v = SMC.view(await SMC.scan(symbol))
    except ValueError as e:
        raise HTTPException(503, str(e)) from e
    v.pop("marks", None)
    v["alerts_on"] = symbol in wickwall_engine.smc_watch(st)
    return v


class PlaybookOrderIn(BaseModel):
    symbol: str
    lots: float


@router.post("/playbook/order")
async def playbook_order(body: PlaybookOrderIn, user: User = Depends(get_current_user)):
    """Take the VOL PLAYBOOK setup that confirmed on the 4H candle that just closed: one position at the setup's stop
    and target, managed like a tap-to-trade (breakeven at +1R where used, the time exit). Same freshness checks as a
    ticket: refused once price has gone through the stop or run 0.5R past the entry."""
    from backend.wickwall import tickets as TKT
    if not PB.has_setup(body.symbol):
        raise HTTPException(400, f"no VOL PLAYBOOK setup for {body.symbol}")
    if body.lots <= 0:
        raise HTTPException(400, "lots must be above zero")
    sym = PB.setup(body.symbol)["symbol"]
    res = await PB.scan(sym)
    now_sigs = [x for x in res["signals"] if x["time"] == res["bar_close"] and x["valid"] and x["taken"]]
    if not now_sigs:
        raise HTTPException(400, "no setup on the 4H candle that just closed - wait for the next one")
    sig = now_sigs[-1]
    if time.time() - sig["time"] > TKT.TICKET_MINUTES * 60:
        raise HTTPException(400, f"the setup is {int((time.time() - sig['time']) // 60)} minutes old: it is taken only in "
                                 f"the first {TKT.TICKET_MINUTES} minutes after its candle closes, as tested")
    payload = PB.signal_payload(sym, res, sig)
    meta = {"exit_by": payload["exit_by"], "rr": sig["risk"], "entry_signal": sig["entry"], "setup": payload["setup"],
            "signal_time": sig["time"]}
    token = await TKT.create(user.id, sym, payload, source="PLAYBOOK", meta=meta)
    if not token:
        raise HTTPException(500, "could not record the setup")
    out = await TKT.fire(token, float(body.lots), user.id, via="site")
    if not out.get("ok"):
        raise HTTPException(400, out.get("error") or "order refused")
    return out


def _ws_user_id(token: str | None) -> str | None:
    """The user a WebSocket token belongs to (an access token, not expired), else None."""
    if not token:
        return None
    from jose import JWTError, jwt

    from backend.api.deps import JWT_ALGORITHM, JWT_SECRET_KEY
    try:
        p = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
    except JWTError:
        return None
    if p.get("type", "access") != "access":
        return None
    return p.get("sub")


@router.websocket("/ticks")
async def ticks(ws: WebSocket, symbol: str, token: str | None = None):
    """Every price change on a chart's market, as MT5 shows it (see backend/wickwall/ticks.py)."""
    from backend.wickwall import ticks as TK
    await ws.accept()
    if not _ws_user_id(token):
        await ws.close(code=4001, reason="Token expired")
        return
    try:
        sym = await _chart_sym(symbol)
    except HTTPException as e:
        await ws.close(code=4004, reason=str(e.detail)[:100])
        return
    if sym == F.USDX:
        await ws.send_json({"type": "none", "reason": "USDX is built from futures minute bars: no ticks"})
        await ws.close()
        return
    try:
        await TK.stream(ws, sym)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except Exception as e:
        logger.debug(f"[WICKWALL] tick stream {sym} ended: {e}")


@router.get("/orderflow")
async def orderflow(symbol: str, tf: str = "M15", count: int = 300, user: User = Depends(get_current_user)):
    """Who is pushing price, from the CME futures behind the market: per-bar buying / selling, delta, cumulative
    delta, large trades, absorption / exhaustion flags, the current state, and what the flow says at the nearest zone."""
    sym = await _chart_sym(symbol)
    tf = tf.upper()
    if tf not in CHART_CAP:
        raise HTTPException(400, "tf must be M5, M15, H1, H4 or D1")
    src = F.source_of(sym)
    if src is None:
        return {"available": False, "symbol": sym,
                "reason": "No exchange order flow for this market: it is a synthetic index or has no CME future behind it."}
    n = min(max(int(count), 50), 1500)
    b = await asyncio.to_thread(F.flow_bars, sym, tf, n)
    if not len(b) or b["delta"].notna().sum() == 0:
        return {"available": False, "symbol": sym, "source": src, "reason": "No order-flow data stored for this market yet."}
    an = F.analyse(b)
    fr = await _frames(sym)
    zone = None
    if len(fr[900]) > 20:
        from backend.wickwall import core as C
        zm = await _zone_map(user.id, sym, fr)
        zones = [z for z in zm["auto"] if z.get("review") != "rejected"] + \
                [z for z in zm["mine"] if z.get("status") == "active"]
        tk = None if sym == F.USDX else await L.tick(sym)
        price = (tk["bid"] + tk["ask"]) / 2 if tk else float(fr[900].c.values[-1])
        zone = F.at_zone(an["bars"], an["state"], zones, price, float(C.atr(fr[900])[-1]))
    return {"available": True, "symbol": sym, "tf": tf, "source": src, "live_lag_s": F.live_lag(sym),
            "bars": an["bars"], "state": an["state"], "zone": zone,
            "session": None if sym == F.USDX else F.session_levels(sym), "legend": F.FLAGS}


@router.get("/zones")
async def zones(symbol: str, user: User = Depends(get_current_user)):
    sym = await _chart_sym(symbol)
    zm = await _zone_map(user.id, sym)
    return {"symbol": sym, "auto": zm["auto"], "mine": zm["mine"]}


class ZoneIn(BaseModel):
    symbol: str
    side: str = "BOTH"              # BUY | SELL | BOTH
    top: float
    bottom: float
    timeframe: str = "H4"
    valid_days: float = 10
    note: str | None = None
    auto_id: str | None = None      # set when this corrects one of the algorithm's zones
    start_time: int | None = None   # where a zone drawn on the chart starts (epoch s)


def _check_zone(side: str, top: float, bottom: float):
    if side not in ("BUY", "SELL", "BOTH"):
        raise HTTPException(400, "side must be BUY, SELL or BOTH")
    if not top > bottom:
        raise HTTPException(400, "top must be above bottom")


@router.post("/zones")
async def add_zone(body: ZoneIn, user: User = Depends(get_current_user)):
    sym = await _chart_sym(body.symbol)
    _check_zone(body.side, body.top, body.bottom)
    async with async_session() as s:
        if body.auto_id:
            old = (await s.execute(select(WickwallZone).where(WickwallZone.user_id == user.id,
                   WickwallZone.symbol == sym, WickwallZone.auto_id == body.auto_id))).scalars().first()
            if old:
                await s.delete(old)
        row = WickwallZone(user_id=user.id, symbol=sym, origin="auto" if body.auto_id else "user", auto_id=body.auto_id,
                           status="active", side=body.side, top=body.top, bottom=body.bottom, timeframe=body.timeframe,
                           valid_until=datetime.now(UTC) + timedelta(days=body.valid_days), note=body.note,
                           start_time=body.start_time)
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return _zone_row(row)


class ZoneEdit(BaseModel):
    side: str | None = None
    top: float | None = None
    bottom: float | None = None
    status: str | None = None       # active | rejected
    note: str | None = None
    valid_days: float | None = None


@router.put("/zones/{zone_id}")
async def edit_zone(zone_id: int, body: ZoneEdit, user: User = Depends(get_current_user)):
    async with async_session() as s:
        row = await s.get(WickwallZone, zone_id)
        if row is None or row.user_id != user.id:
            raise HTTPException(404, "zone not found")
        side = body.side or row.side
        top = body.top if body.top is not None else row.top
        bottom = body.bottom if body.bottom is not None else row.bottom
        _check_zone(side, top, bottom)
        row.side, row.top, row.bottom = side, top, bottom
        if body.status in ("active", "rejected"):
            row.status = body.status
        if body.note is not None:
            row.note = body.note
        if body.valid_days is not None:
            row.valid_until = datetime.now(UTC) + timedelta(days=body.valid_days)
        await s.commit()
        return _zone_row(row)


@router.delete("/zones/{zone_id}")
async def delete_zone(zone_id: int, user: User = Depends(get_current_user)):
    async with async_session() as s:
        row = await s.get(WickwallZone, zone_id)
        if row is None or row.user_id != user.id:
            raise HTTPException(404, "zone not found")
        await s.delete(row)
        await s.commit()
    return {"ok": True}


class ReviewIn(BaseModel):
    symbol: str
    auto_id: str
    action: str                     # accept | reject | reset
    layers: str | None = None       # zone layers switched on when the zone was shown (clu15)


@router.post("/zones/review")
async def review_zone(body: ReviewIn, user: User = Depends(get_current_user)):
    sym = await _chart_sym(body.symbol)
    zm = await _zone_map(user.id, sym, layers=_layers(body.layers or body.auto_id.split(":")[0]))
    z = next((a for a in zm["auto"] if a["auto_id"] == body.auto_id), None)
    async with async_session() as s:
        old = (await s.execute(select(WickwallZone).where(WickwallZone.user_id == user.id, WickwallZone.symbol == sym,
               WickwallZone.auto_id == body.auto_id))).scalars().first()
        if old:
            await s.delete(old)
        if body.action in ("accept", "reject"):
            if z is None and body.action == "accept":
                raise HTTPException(404, "that zone is no longer on the map")
            s.add(WickwallZone(user_id=user.id, symbol=sym, origin="auto", auto_id=body.auto_id,
                               status="active" if body.action == "accept" else "rejected",
                               side=(z["side"] if z else "BOTH"), top=(z["top"] if z else 0.0),
                               bottom=(z["bottom"] if z else 0.0), timeframe=z["method"] if z else None,
                               valid_until=datetime.fromtimestamp(z["expires"], UTC) if z and z.get("expires") else None))
        await s.commit()
    return {"ok": True}


@router.get("/zones/check")
async def check_zone(symbol: str, top: float, bottom: float, side: str = "BOTH", user: User = Depends(get_current_user)):
    sym = await _chart_sym(symbol)
    fr = await _frames(sym)
    zm = await _zone_map(user.id, sym, fr)
    return {"checks": RV.zone_checks(fr, _profile(sym), {"top": top, "bottom": bottom, "side": side}, zm["auto"])}


@router.get("/zones/thread")
async def thread(key: str, user: User = Depends(get_current_user)):
    async with async_session() as s:
        rows = list((await s.execute(select(WickwallZoneComment).where(
            WickwallZoneComment.user_id == user.id, WickwallZoneComment.zone_key == key)
            .order_by(WickwallZoneComment.created_at))).scalars().all())
    return [{"id": r.id, "author": r.author, "body": r.body, "time": r.created_at.isoformat() if r.created_at else None}
            for r in rows]


class CommentIn(BaseModel):
    key: str
    symbol: str
    body: str
    ask_claude: bool = True
    zone: dict | None = None        # the zone as shown (side, top, bottom, method_label)


ZONE_SYSTEM = ("You are Claude, reviewing a price zone with Chris for the WICKWALL strategy (rejection at a zone that "
               "already turned price; 15m confirmation; TP1 then the rest to breakeven; the last target at the next zone). Answer in plain "
               "words, at most 120 words. Say whether the zone meets the rules and why, what to watch for at it, and "
               "anything in today's news that matters. Disagree when the data disagrees with him.")


@router.post("/zones/thread")
async def comment(body: CommentIn, user: User = Depends(get_current_user)):
    sym = await _chart_sym(body.symbol)
    if not body.body.strip():
        raise HTTPException(400, "empty note")
    async with async_session() as s:
        s.add(WickwallZoneComment(user_id=user.id, zone_key=body.key, symbol=sym, author="trader", body=body.body.strip()))
        await s.commit()
    reply = None
    if body.ask_claude:
        fr = await _frames(sym)
        zm = await _zone_map(user.id, sym, fr)
        z = body.zone or {}
        checks = RV.zone_checks(fr, _profile(sym), z, zm["auto"]) if z.get("top") is not None else []
        brief = await wickwall_engine.brief(user.id)
        sb = next((x for x in brief["symbols"] if x.get("symbol") == sym), {})
        async with async_session() as s:
            hist = list((await s.execute(select(WickwallZoneComment).where(
                WickwallZoneComment.user_id == user.id, WickwallZoneComment.zone_key == body.key)
                .order_by(WickwallZoneComment.created_at))).scalars().all())[-10:]
        ctx = (f"Instrument: {sym}. Price {sb.get('price')}, daily trend {sb.get('trend')}.\n"
               f"Zone: {z}\nRule checks: {checks}\nToday's high-impact news: {brief.get('news')}\n"
               f"Profile rules: {S.PROFILE_RULES.get(sym, ['zone mapping only: WICKWALL is not tested on this market'])}\n"
               f"Entry confirmations: {S.CONFIRMATIONS}\n"
               "Discussion so far:\n" + "\n".join(f"{h.author}: {h.body}" for h in hist))
        from backend.api.routes.analysis import _user_api_keys
        from backend.services.llm_service import DEFAULT_MODELS, LLMService, LLMUnavailable
        try:
            svc = LLMService(await _user_api_keys(user.id), caller="wickwall-zone")
            reply = await svc._call_provider("anthropic", DEFAULT_MODELS["anthropic"], ctx + f"\n\nChris: {body.body}",
                                             system=ZONE_SYSTEM, max_tokens=600, strict=True)
        except LLMUnavailable as e:
            reply = f"(Claude is not available on this server: {e}. Add an Anthropic key in Settings.)"
        async with async_session() as s:
            s.add(WickwallZoneComment(user_id=user.id, zone_key=body.key, symbol=sym, author="claude", body=reply))
            await s.commit()
    return {"ok": True, "reply": reply}


@router.get("/signals")
async def signals(symbol: str | None = None, limit: int = 50, user: User = Depends(get_current_user)):
    async with async_session() as s:
        q = select(WickwallSignal).where(WickwallSignal.user_id == user.id)
        if symbol:
            q = q.where(WickwallSignal.symbol == (PB.setup(symbol)["symbol"] if PB.has_setup(symbol) else _sym(symbol)))
        rows = list((await s.execute(q.order_by(desc(WickwallSignal.bar_time)).limit(min(limit, 500)))).scalars().all())
    return [{"id": r.id, "symbol": r.symbol, **(r.payload or {})} for r in rows]


class PreviewIn(BaseModel):
    symbol: str
    side: str
    sl: float | None = None
    lots: float | None = None
    n_tps: int = 2                   # 1, 2 or 3 take-profits (one trade each)
    tps: list[float | None] | None = None        # your target prices, nearest first; None = the plan's
    leg_lots: list[float | None] | None = None   # your lots per target; None = the plan's split


def _tp_plan(lv: dict, n: int, tps, leg_lots, lots: float | None, vmin: float, step: float) -> dict:
    """The order's trades: target and lots for each, from the tested plan unless the trader set them."""
    if n not in S.TP_PLANS:
        raise HTTPException(400, "1, 2 or 3 take-profits")
    plan = S.TP_PLANS[n]
    targets = S.plan_targets(lv, n)
    tps = list(tps or []) + [None] * n
    targets = [float(tps[i]) if tps[i] not in (None, "") else targets[i] for i in range(n)]
    sgn = 1 if lv["side"] == "BUY" else -1
    errors = [f"{plan['names'][i]} {t:g} is on the losing side of the entry" for i, t in enumerate(targets)
              if sgn * (t - lv["entry"]) <= 0]
    mine = list(leg_lots or []) + [None] * n
    note = None
    if lots and any(mine[i] not in (None, "") for i in range(n)):
        # fill the trades you left blank with what is left of the total, in the plan's proportions
        set_ = {i: float(mine[i]) for i in range(n) if mine[i] not in (None, "")}
        rest = max(float(lots) - sum(set_.values()), 0.0)
        free = [i for i in range(n) if i not in set_]
        if free:
            parts, note = O.split_weights(rest, [plan["weights"][i] for i in free], vmin, step) if rest > 0 else ([vmin] * len(free), None)
            for i, v in zip(free, parts):
                set_[i] = v
        vols = [O.split_weights(set_[i], [1.0], vmin, step)[0][0] for i in range(n)]
    elif lots:
        vols, note = O.split_weights(float(lots), plan["weights"], vmin, step)
    else:
        vols = None
    r_eff = lv["risk_price"]
    legs = [{"leg": O.LEG_NAMES[n][i], "name": plan["names"][i], "tp": targets[i],
             "r": round(sgn * (targets[i] - lv["entry"]) / r_eff, 2) if r_eff else None,
             "lots": vols[i] if vols else None, "weight": plan["weights"][i]} for i in range(n)]
    return {"n": n, "legs": legs, "total": round(sum(vols), 8) if vols else None, "note": note, "errors": errors,
            "advice": S.TP_PLAN_NOTES[n]}


async def _money_per_price(sym: str) -> float | None:
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
        info = await run_mt5(mt5.symbol_info, sym)
        if info and info.trade_tick_size:
            return float(info.trade_tick_value) / float(info.trade_tick_size)
    except Exception:
        return None
    return None


async def _levels(user_id: str, sym: str, side: str, sl: float | None) -> dict:
    side = side.upper()
    if side not in ("BUY", "SELL"):
        raise HTTPException(400, "side must be BUY or SELL")
    fr = await L.frames(sym)
    zm = await _zone_map(user_id, sym, fr)
    _, rejected = user_zone_objects(zm["rows"])
    zones = [z for z in zm["auto"] if z["auto_id"] not in rejected] + zone_dicts(zm["rows"])
    tk = await L.tick(sym)
    price = (tk["ask"] if side == "BUY" else tk["bid"]) if tk else float(fr[300].c.values[-1])
    lv = S.levels(fr, S.PROFILES[sym], side, price, zones, sl_override=sl)
    lv["live_price"] = bool(tk)
    return lv


@router.post("/preview")
async def preview(body: PreviewIn, user: User = Depends(get_current_user)):
    sym = _sym(body.symbol)
    lv = await _levels(user.id, sym, body.side, body.sl)
    if not lv.get("ok"):
        return lv
    try:
        ds = await DSC.state(user.id, DSC.rules(await _settings(user.id)))
        why = DSC.check(ds, sym, lv.get("side"))
        lv["discipline"] = {"allowed": not why, "why": why, "market": ds["markets"].get(sym), "totals": ds["totals"],
                            "rules": ds["rules"]}
    except Exception as e:
        logger.debug(f"[WICKWALL] rules state: {e}")
    mpp = await _money_per_price(sym)
    vmin, step = await _volume_limits(sym)
    lv["plan"] = _tp_plan(lv, body.n_tps, body.tps, body.leg_lots, body.lots, vmin, step)
    lv["lot_min"], lv["lot_step"] = vmin, step
    if lv["plan"]["total"] and body.n_tps >= 2:      # kept for older pages
        lg = lv["plan"]["legs"]
        lv["split"] = {"tp1_lots": lg[0]["lots"], "runner_lots": lg[-1]["lots"], "total": lv["plan"]["total"],
                       "note": lv["plan"]["note"]}
    if mpp:
        lv["risk_money_per_lot"] = round(lv["risk_price"] * mpp, 2)
        if lv["plan"]["total"]:
            lv["risk_money"] = round(lv["risk_price"] * mpp * lv["plan"]["total"], 2)
            for x in lv["plan"]["legs"]:
                x["money"] = round(abs(x["tp"] - lv["entry"]) * mpp * x["lots"], 2)
    return lv


async def _volume_limits(sym: str) -> tuple[float, float]:
    return await O.volume_limits(sym)


class OrderIn(BaseModel):
    symbol: str
    side: str
    lots: float
    sl: float | None = None
    tp: float | None = None         # overrides the last (zone) target
    n_tps: int = 2
    tps: list[float | None] | None = None
    leg_lots: list[float | None] | None = None
    entry_reason: str | None = None          # why you are taking it, in your words
    key_confirmation: str | None = None      # the confirmation that mattered most
    weak_confirmation: str | None = None     # the one that mattered least / you were unsure of
    exit_mode: str | None = None             # plan | smart | zone (tickets.py); None = plan


@router.post("/order")
async def order(body: OrderIn, user: User = Depends(get_current_user)):
    """One click = 1-3 positions with the same stop, one per take-profit (TP1 first, the last to the next zone or your
    TP). When the first target fills, the engine moves the rest to breakeven.

    Once MT5 has filled anything, this answers ok: the journal is written afterwards and a failure there is
    reported as a warning, never as an error that would invite a second click."""
    return await place_order(user.id, body)


async def place_order(user_id: str, body: OrderIn) -> dict:
    """The order path shared by the order panel and tap-to-trade tickets (raises HTTPException when refused)."""
    from backend.wickwall.tickets import EXIT_MODES
    if body.exit_mode is not None and body.exit_mode not in EXIT_MODES:
        raise HTTPException(400, "exit_mode must be plan, smart or zone")
    sym = _sym(body.symbol)
    if body.lots <= 0:
        raise HTTPException(400, "lots must be above zero")
    if body.exit_mode in ("smart", "zone") and body.n_tps != 1:
        # Smart and One TP are one trade to one target (the research's test, and what manages them)
        given = [x for x in (body.tps or []) if x not in (None, "")]
        body = body.model_copy(update={"n_tps": 1, "tps": [given[-1]] if given else None, "leg_lots": None})
    side = body.side.upper()
    rules_warn = None
    try:
        rules_ = DSC.rules(await _settings(user_id))
        why = DSC.check(await DSC.state(user_id, rules_), sym, side)
    except Exception as e:                     # the rules could not be read: do not block the trade over it
        logger.warning(f"[WICKWALL] rules check failed: {e}")
        rules_, why, rules_warn = dict(DSC.DEFAULTS), [], "today's rules could not be checked"
    if why:
        raise HTTPException(423, "Your rules say no trade now: " + "; ".join(why))
    if rules_["require_reason"] and not (body.entry_reason or "").strip():
        raise HTTPException(400, "Write why you are taking this trade first (one line is enough).")
    lv = await _levels(user_id, sym, side, body.sl)
    if not lv.get("ok"):
        raise HTTPException(400, lv.get("error", "cannot price this trade"))
    n = body.n_tps
    tps = list(body.tps or []) + [None] * n
    if body.tp is not None:
        tps[n - 1] = body.tp
    vmin, step = await _volume_limits(sym)
    plan = _tp_plan(lv, n, tps[:n], body.leg_lots, body.lots, vmin, step)
    if plan["errors"]:
        raise HTTPException(400, "; ".join(plan["errors"]))
    targets = [x["tp"] for x in plan["legs"]]
    tp2 = targets[-1]
    res = await O.place_legs(sym, side, [x["lots"] for x in plan["legs"]], lv["sl"], targets)
    if not res.get("success"):
        raise HTTPException(400, res.get("error") or "order rejected")
    legs = [x for x in res["legs"] if x.get("success")]
    warnings = list(res.get("notes") or []) + ([rules_warn] if rules_warn else [])
    checks = None
    try:
        await _settings(user_id)
        group = int(legs[0]["ticket"]) if legs[0].get("ticket") else None
        async with async_session() as s:
            proto = WickwallTrade(user_id=user_id, source="platform", symbol=sym, side=side, entry=lv["entry"],
                                  sl=lv["sl"])
            await wickwall_engine._review_entry(s, user_id, proto, int(time.time()))
            checks = proto.checks
        why = {"entry_reason": (body.entry_reason or "").strip() or None,
               "key_confirmation": (body.key_confirmation or "").strip() or None,
               "weak_confirmation": (body.weak_confirmation or "").strip() or None}
        for x in legs:
            await _journal_leg(user_id, sym, side, x, lv, targets[0] if n > 1 else None, x.get("tp") or tp2, group, proto, why, n,
                               body.exit_mode)
    except Exception as e:  # the trades are open; only the journal is missing
        logger.exception(f"[WICKWALL] journal write after a filled order failed: {e}")
        warnings.append("the trades are open, but the journal entry was not saved: it will be added within a minute")
    return {"ok": True, "tickets": [x.get("ticket") for x in legs], "legs": res["legs"], "levels": lv,
            "warnings": warnings, "checks": checks}


async def _journal_leg(user_id: str, sym: str, side: str, leg: dict, lv: dict, tp1: float | None, target: float, group,
                       proto, why: dict | None = None, n_tps: int = 2, exit_mode: str | None = None) -> None:
    """Write (or complete, if the engine logged the position first) the journal row for one leg."""
    ticket = leg.get("ticket")
    async with async_session() as s:
        row = None
        if ticket:
            row = (await s.execute(select(WickwallTrade).where(WickwallTrade.ticket == ticket))).scalars().first()
        if row is None:
            row = WickwallTrade(user_id=user_id, ticket=ticket, open_time=datetime.now(UTC), status="OPEN")
            s.add(row)
        row.source, row.symbol, row.side, row.lots = "platform", sym, side, float(leg["lots"])
        row.entry = float(leg.get("price") or lv["entry"])
        # tp1: the first target (moves the rest to breakeven); tp2: this trade's own target
        row.sl, row.tp1, row.tp2, row.risk_price = lv["sl"], tp1, target, lv["risk_price"]
        row.group_id, row.leg, row.n_tps = group, leg["leg"], n_tps
        if exit_mode and exit_mode != "plan":
            row.exit_mode = exit_mode
        for k, v in (why or {}).items():
            if v:
                setattr(row, k, v)
        row.checks, row.grade, row.zone = proto.checks, proto.grade, proto.zone
        row.confirmations, row.rules_followed = proto.confirmations, proto.rules_followed
        await s.commit()


class CloseIn(BaseModel):
    ticket: int
    fraction: float = 1.0


@router.post("/close")
async def close(body: CloseIn, user: User = Depends(get_current_user)):
    vol = None
    if body.fraction < 1.0:
        pos = [p for p in await O.positions(list(S.PROFILES)) if p["ticket"] == body.ticket]
        if not pos:
            raise HTTPException(404, "position not found")
        vol = pos[0]["lots"] * max(min(body.fraction, 1.0), 0.0)
    res = await O.close(body.ticket, vol)
    if not res.get("success"):
        raise HTTPException(400, res.get("error") or "close failed")
    return res


class ModifyIn(BaseModel):
    ticket: int
    sl: float | None = None
    tp: float | None = None


@router.post("/modify")
async def modify(body: ModifyIn, user: User = Depends(get_current_user)):
    if body.sl is None and body.tp is None:
        raise HTTPException(400, "nothing to change")
    res = await O.set_sltp(body.ticket, body.sl, body.tp)
    if not res.get("success"):
        raise HTTPException(400, res.get("error") or "modify failed")
    async with async_session() as s:
        row = (await s.execute(select(WickwallTrade).where(WickwallTrade.user_id == user.id,
               WickwallTrade.ticket == body.ticket))).scalars().first()
        if row:
            if body.sl is not None:
                row.sl = res["sl"]
            if body.tp is not None:
                row.tp2 = res["tp"]
            await s.commit()
    return res


@router.get("/positions")
async def positions(user: User = Depends(get_current_user)):
    pos = await O.positions(list(S.PROFILES))
    try:
        pos += await O.platform_positions({x["symbol"] for x in PB.instruments()}) or []   # VOL PLAYBOOK trades
    except Exception as e:
        logger.debug(f"[WICKWALL] playbook positions: {e}")
    async with async_session() as s:
        rows = {r.ticket: r for r in (await s.execute(select(WickwallTrade).where(
            WickwallTrade.user_id == user.id, WickwallTrade.status == "OPEN"))).scalars().all()}
    for p in pos:
        r = rows.get(p["ticket"])
        p["journal"] = None if r is None else {"id": r.id, "tp1": r.tp1, "tp1_done": r.tp1_done, "grade": r.grade,
                                               "leg": r.leg, "group_id": r.group_id,
                                               "rules_followed": r.rules_followed}
    return pos


def _trade(r: WickwallTrade) -> dict:
    return {"id": r.id, "ticket": r.ticket, "source": r.source, "symbol": r.symbol, "side": r.side, "lots": r.lots,
            "entry": r.entry, "sl": r.sl, "tp1": r.tp1, "tp2": r.tp2, "status": r.status, "outcome": r.outcome,
            "open_time": r.open_time.isoformat() if r.open_time else None,
            "close_time": r.close_time.isoformat() if r.close_time else None, "exit_price": r.exit_price,
            "pnl": r.pnl, "r": r.r_result, "grade": r.grade, "zone": r.zone, "confirmations": r.confirmations or [],
            "checks": r.checks or [], "exit_review": r.exit_review or [], "rules_followed": r.rules_followed,
            "exit_reason": r.exit_reason, "notes": r.notes, "tp1_done": r.tp1_done,
            "leg": r.leg, "group_id": r.group_id, "n_tps": r.n_tps, "entry_reason": r.entry_reason,
            "key_confirmation": r.key_confirmation, "weak_confirmation": r.weak_confirmation,
            "loss_reason": r.loss_reason, "close_time_ts": int(r.close_time.timestamp()) if r.close_time else None,
            "needs_reason": r.status == "CLOSED" and r.outcome == "HAND" and not r.exit_reason,
            "needs_loss_reason": r.status == "CLOSED" and (r.r_result or 0) < 0 and not r.loss_reason}


def _group_results(rows) -> list[dict]:
    """One result per trade idea: the TP1 trade and its runner count once, their R weighted by lots
    (both share the stop, so this is R on the whole order's risk)."""
    groups: dict = {}
    for r in rows:
        groups.setdefault(r.group_id or f"row:{r.id}", []).append(r)
    out = []
    for legs in groups.values():
        done = all(x.status == "CLOSED" for x in legs)
        rs = [(x.lots or 0.0, x.r_result) for x in legs]
        r = None
        if done and all(v is not None for _, v in rs) and sum(w for w, _ in rs) > 0:
            r = round(sum(w * v for w, v in rs) / sum(w for w, _ in rs), 2)
        out.append({"closed": done, "r": r, "rules_followed": legs[0].rules_followed})
    return out


@router.get("/journal")
async def journal(symbol: str | None = None, limit: int = 200, user: User = Depends(get_current_user)):
    async with async_session() as s:
        q = select(WickwallTrade).where(WickwallTrade.user_id == user.id)
        if symbol:
            q = q.where(WickwallTrade.symbol == _sym(symbol))
        rows = list((await s.execute(q.order_by(desc(WickwallTrade.open_time)).limit(min(limit, 1000)))).scalars().all())
    trades = _group_results(rows)
    closed = [t for t in trades if t["closed"] and t["r"] is not None]
    followed = [t for t in closed if t["rules_followed"]]
    broke = [t for t in closed if t["rules_followed"] is False]

    def avg(xs):
        return round(sum(x["r"] for x in xs) / len(xs), 2) if xs else None
    summary = {"closed": len(closed), "win_rate": round(sum(t["r"] > 0 for t in closed) / len(closed), 3) if closed else None,
               "avg_r": avg(closed), "total_r": round(sum(t["r"] for t in closed), 2) if closed else 0,
               "rules_followed_pct": round(len(followed) / len(closed), 3) if closed else None,
               "avg_r_followed": avg(followed), "avg_r_broken": avg(broke),
               "needs_reason": sum(1 for r in rows if r.status == "CLOSED" and r.outcome == "HAND" and not r.exit_reason)}
    return {"summary": summary, "trades": [_trade(r) for r in rows]}


class JournalEdit(BaseModel):
    exit_reason: str | None = None
    notes: str | None = None
    entry_reason: str | None = None
    key_confirmation: str | None = None
    weak_confirmation: str | None = None
    loss_reason: str | None = None
    whole_order: bool = True        # the reasons are about the trade idea: write them on every trade of the order


JOURNAL_TEXT = ("exit_reason", "notes", "entry_reason", "key_confirmation", "weak_confirmation", "loss_reason")


@router.put("/journal/{trade_id}")
async def journal_edit(trade_id: int, body: JournalEdit, user: User = Depends(get_current_user)):
    async with async_session() as s:
        row = await s.get(WickwallTrade, trade_id)
        if row is None or row.user_id != user.id:
            raise HTTPException(404, "trade not found")
        rows = [row]
        if body.whole_order and row.group_id:
            rows = list((await s.execute(select(WickwallTrade).where(
                WickwallTrade.user_id == user.id, WickwallTrade.group_id == row.group_id))).scalars().all()) or [row]
        for r in rows:
            for k in JOURNAL_TEXT:
                v = getattr(body, k)
                if v is not None:
                    setattr(r, k, v.strip()[:80] if k.endswith("confirmation") else v.strip())
        await s.commit()
        return _trade(row)


@router.get("/brief")
async def brief(fresh: bool = False, user: User = Depends(get_current_user)):
    st = await _settings(user.id)
    if fresh or not st.brief:
        return await wickwall_engine.brief(user.id)
    return st.brief


# ── Daily debrief ────────────────────────────────────────────────────────────
def _day(day: str | None) -> str:
    if not day:
        return datetime.now(UTC).date().isoformat()
    try:
        return datetime.fromisoformat(day).date().isoformat()
    except ValueError:
        raise HTTPException(400, "day must be YYYY-MM-DD") from None


@router.get("/debrief/days")
async def debrief_days(limit: int = 60, user: User = Depends(get_current_user)):
    return await DB.days(user.id, min(max(limit, 1), 365))


@router.get("/debrief")
async def debrief(day: str | None = None, user: User = Depends(get_current_user)):
    """One day: its orders and numbers (live), the market and news, Claude's review, your notes, the discussion."""
    d = _day(day)
    ctx = await DB.context(user.id, d)
    rv = await DB.get(user.id, d)
    return {**ctx, "review": rv.review if rv else None, "written_at": rv.written_at.isoformat() if rv and rv.written_at else None,
            "trader_notes": rv.trader_notes if rv else None}


class DayIn(BaseModel):
    day: str | None = None


@router.post("/debrief/write")
async def debrief_write(body: DayIn, user: User = Depends(get_current_user)):
    return await DB.write(user.id, _day(body.day))


class DayNotesIn(BaseModel):
    day: str | None = None
    notes: str


@router.put("/debrief/notes")
async def debrief_notes(body: DayNotesIn, user: User = Depends(get_current_user)):
    await DB.save_notes(user.id, _day(body.day), body.notes.strip())
    return {"ok": True}


class DayCommentIn(BaseModel):
    day: str | None = None
    body: str
    ask_claude: bool = True


@router.post("/debrief/thread")
async def debrief_thread(body: DayCommentIn, user: User = Depends(get_current_user)):
    if not body.body.strip():
        raise HTTPException(400, "empty note")
    reply = await DB.reply(user.id, _day(body.day), body.body.strip(), body.ask_claude)
    return {"ok": True, "reply": reply}


# ── Daily rules (discipline) ─────────────────────────────────────────────────
@router.get("/discipline")
async def discipline(user: User = Depends(get_current_user)):
    """Today's trades against the rules: per market and for the day, what is locked and why, and the rules."""
    st = await _settings(user.id)
    ds = await DSC.state(user.id, DSC.rules(st))
    ds["pending"] = st.discipline_next if (st.discipline_next and st.discipline_from and
                                           st.discipline_from > ds["day"]) else None
    ds["pending_from"] = st.discipline_from if ds["pending"] else None
    ds["defaults"], ds["limits"] = DSC.DEFAULTS, {k: list(v) for k, v in DSC.LIMITS.items()}
    for sym, m in ds["markets"].items():
        m["blocked_now"] = DSC.check(ds, sym)
    return ds


class DisciplineIn(BaseModel):
    rules: dict


@router.put("/discipline")
async def discipline_save(body: DisciplineIn, user: User = Depends(get_current_user)):
    """Change the rules. Tighter values apply at once; looser ones from tomorrow (UTC), so a bad day cannot talk
    you into loosening them."""
    await _settings(user.id)
    async with async_session() as s:
        row = await s.get(WickwallSettings, user.id)
        now, later, frm = DSC.propose(row, body.rules)
        row.discipline = now
        if later:
            row.discipline_next = {**({} if not row.discipline_from or row.discipline_from <= now_day() else
                                      (row.discipline_next or {})), **later}
            row.discipline_from = frm
        await s.commit()
    return {"now": now, "later": later, "from": frm}


def now_day() -> str:
    return datetime.now(UTC).date().isoformat()


# ── Notifications (the site's bell, pop-ups and phone notifications) ────────
# ── Tap-to-trade tickets (tickets.py) ─────────────────────────────────────────
@router.get("/tickets/{token}")
async def ticket(token: str, user: User = Depends(get_current_user)):
    from backend.wickwall import tickets as TK
    t = await TK.get(token, user.id)
    if not t:
        raise HTTPException(404, "no such setup")
    out = TK.as_dict(t)
    try:
        tk = await L.tick(t.symbol)
        px = (tk["ask"] if t.side == "BUY" else tk["bid"]) if tk else None
        out["price"] = px
        out["fresh"], out["why"] = TK.freshness(t.side, t.entry, t.sl, px, t.expires_at) if t.status == "open" else (False, f"already {t.status}")
    except Exception:
        out["price"], out["fresh"], out["why"] = None, t.status == "open", None
    return out


class FireIn(BaseModel):
    lots: float
    n_tps: int | None = None
    exit_mode: str | None = None


@router.post("/tickets/{token}/fire")
async def fire_ticket(token: str, body: FireIn, user: User = Depends(get_current_user)):
    from backend.wickwall import tickets as TK
    res = await TK.fire(token, body.lots, user.id, body.n_tps, body.exit_mode, via="site")
    if not res.get("ok"):
        raise HTTPException(409, res.get("error") or "not placed")
    return res


@router.post("/tickets/{token}/skip")
async def skip_ticket(token: str, user: User = Depends(get_current_user)):
    from backend.wickwall import tickets as TK
    return {"ok": await TK.skip(token, user.id)}


@router.get("/notifications")
async def notifications(after: int | None = None, limit: int = 50, user: User = Depends(get_current_user)):
    return await NT.recent(user.id, after, min(max(limit, 1), 200))


class ReadIn(BaseModel):
    ids: list[int] | None = None


@router.post("/notifications/read")
async def notifications_read(body: ReadIn, user: User = Depends(get_current_user)):
    return {"marked": await NT.mark_read(user.id, body.ids)}

