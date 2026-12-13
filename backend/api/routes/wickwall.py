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

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import desc, select

from backend.api.deps import get_current_user
from backend.data.database import async_session
from backend.data.models import User
from backend.utils.logger import get_logger
from backend.wickwall import flow as F
from backend.wickwall import live as L
from backend.wickwall import orders as O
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
             "half off early, runner to the next zone.", "confirmations": S.CONFIRMATIONS, "plan_differences": S.PLAN_DIFFERENCES,
             "instruments": [{"symbol": k, "label": v["label"], "rules": S.PROFILE_RULES[k], "tested": v["tested"],
                              "zones": [S.ZONE_METHOD_LABEL[m] for m in v["zones"]]} for k, v in S.PROFILES.items()]}]


@router.get("/status")
async def status(user: User = Depends(get_current_user)):
    st = await _settings(user.id)
    wickwall_engine.start()
    from backend.wickwall.engine import sends_market_alerts, server_name
    return {"engine": wickwall_engine.status(), "server": server_name() or None,
            "market_alerts_here": sends_market_alerts(), "settings": {"alerts": st.alerts, "symbols": st.symbols or [],
            "brief_utc": st.brief_utc, "last_brief": st.last_brief}}


class SettingsIn(BaseModel):
    alerts: bool | None = None
    symbols: list[str] | None = None
    brief_utc: str | None = None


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
            hh, mm = body.brief_utc.split(":")
            if not (0 <= int(hh) < 24 and 0 <= int(mm) < 60):
                raise HTTPException(400, "brief_utc must be HH:MM")
            row.brief_utc = f"{int(hh):02d}:{int(mm):02d}"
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
async def chart(symbol: str, tf: str = "M15", count: int = 400, layers: str = "", user: User = Depends(get_current_user)):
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
    return {"symbol": sym, "tf": tf, "bars": bars, "count": n, "cap": CHART_CAP[tf], "wickwall": sym in S.PROFILES,
            "flow": F.source_of(sym) is not None, "zones": zm["auto"], "my_zones": zm["mine"],
            "zone_methods": [S.ZONE_METHOD_LABEL[m] for m in _profile(sym)["zones"]], "layers": _layers(layers),
            "signals": [{"id": x.id, **(x.payload or {})} for x in sigs],
            "positions": [] if sym == F.USDX else [p for p in await O.positions([sym])],
            "tick": None if sym == F.USDX else await L.tick(sym)}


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
               "already turned price; 15m confirmation; half off at TP1; runner to the next zone). Answer in plain "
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
            q = q.where(WickwallSignal.symbol == _sym(symbol))
        rows = list((await s.execute(q.order_by(desc(WickwallSignal.bar_time)).limit(min(limit, 500)))).scalars().all())
    return [{"id": r.id, "symbol": r.symbol, **(r.payload or {})} for r in rows]


class PreviewIn(BaseModel):
    symbol: str
    side: str
    sl: float | None = None
    lots: float | None = None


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
    mpp = await _money_per_price(sym)
    if body.lots:
        vmin, step = await _volume_limits(sym)
        a, b, note = O.split_lots(body.lots, vmin, step)
        lv["split"] = {"tp1_lots": a, "runner_lots": b, "total": round(a + b, 8), "note": note}
    if lv.get("ok") and mpp:
        lv["risk_money_per_lot"] = round(lv["risk_price"] * mpp, 2)
        if body.lots:
            lv["risk_money"] = round(lv["risk_price"] * mpp * lv["split"]["total"], 2)
    return lv


async def _volume_limits(sym: str) -> tuple[float, float]:
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
        info = await run_mt5(mt5.symbol_info, sym)
        if info:
            return float(info.volume_min or 0.01), float(info.volume_step or 0.01)
    except Exception:
        pass
    return 0.01, 0.01


class OrderIn(BaseModel):
    symbol: str
    side: str
    lots: float
    sl: float | None = None
    tp: float | None = None         # overrides the zone target


@router.post("/order")
async def order(body: OrderIn, user: User = Depends(get_current_user)):
    """One click = two positions with the same stop: one closes at TP1, the runner goes to the next zone (or your TP).

    Once MT5 has filled anything, this answers ok: the journal is written afterwards and a failure there is
    reported as a warning, never as an error that would invite a second click."""
    sym = _sym(body.symbol)
    if body.lots <= 0:
        raise HTTPException(400, "lots must be above zero")
    side = body.side.upper()
    lv = await _levels(user.id, sym, side, body.sl)
    if not lv.get("ok"):
        raise HTTPException(400, lv.get("error", "cannot price this trade"))
    tp2 = body.tp or lv["tp2"]
    res = await O.place_pair(sym, side, body.lots, lv["sl"], lv["tp1"], tp2)
    if not res.get("success"):
        raise HTTPException(400, res.get("error") or "order rejected")
    legs = [x for x in res["legs"] if x.get("success")]
    warnings = list(res.get("notes") or [])
    checks = None
    try:
        await _settings(user.id)
        group = int(legs[0]["ticket"]) if legs[0].get("ticket") else None
        async with async_session() as s:
            proto = WickwallTrade(user_id=user.id, source="platform", symbol=sym, side=side, entry=lv["entry"],
                                  sl=lv["sl"])
            await wickwall_engine._review_entry(s, user.id, proto, int(time.time()))
            checks = proto.checks
        for x in legs:
            await _journal_leg(user.id, sym, side, x, lv, tp2, group, proto)
    except Exception as e:  # the trades are open; only the journal is missing
        logger.exception(f"[WICKWALL] journal write after a filled order failed: {e}")
        warnings.append("the trades are open, but the journal entry was not saved: it will be added within a minute")
    return {"ok": True, "tickets": [x.get("ticket") for x in legs], "legs": res["legs"], "levels": lv,
            "warnings": warnings, "checks": checks}


async def _journal_leg(user_id: str, sym: str, side: str, leg: dict, lv: dict, tp2: float, group, proto) -> None:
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
        row.sl, row.tp1, row.tp2, row.risk_price = lv["sl"], lv["tp1"], tp2, lv["risk_price"]
        row.group_id, row.leg = group, leg["leg"]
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
            "leg": r.leg, "group_id": r.group_id,
            "needs_reason": r.status == "CLOSED" and r.outcome == "HAND" and not r.exit_reason}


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


@router.put("/journal/{trade_id}")
async def journal_edit(trade_id: int, body: JournalEdit, user: User = Depends(get_current_user)):
    async with async_session() as s:
        row = await s.get(WickwallTrade, trade_id)
        if row is None or row.user_id != user.id:
            raise HTTPException(404, "trade not found")
        if body.exit_reason is not None:
            row.exit_reason = body.exit_reason
        if body.notes is not None:
            row.notes = body.notes
        await s.commit()
        return _trade(row)


@router.get("/brief")
async def brief(fresh: bool = False, user: User = Depends(get_current_user)):
    st = await _settings(user.id)
    if fresh or not st.brief:
        return await wickwall_engine.brief(user.id)
    return st.brief
