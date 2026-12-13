"""
backend/wickwall/live.py - WICKWALL on live data: MT5 bars in, zones / signals / trade levels out.

The strategy code works on closed bars only. MT5's copy_rates_from_pos includes the bar still forming, so it is
dropped here; the current price for a manual order comes from the tick instead.
"""
from __future__ import annotations

import time

import pandas as pd

from backend.utils.logger import get_logger
from backend.wickwall import strategy as S

logger = get_logger(__name__)

TF = {300: "M5", 900: "M15", 3600: "H1", 14400: "H4", 86400: "D1"}
COUNTS = {300: 2000, 900: 900, 3600: 700, 14400: 600, 86400: 200}
_cache: dict[str, tuple[float, dict]] = {}
CACHE_S = 20


def to_frame(df: pd.DataFrame, g: int, drop_forming: bool = True) -> pd.DataFrame:
    """DataFetcher frame (time, open, high, low, close, ...) -> core frame (t, o, h, l, c), closed bars only."""
    out = pd.DataFrame({"t": df["time"].astype("int64"), "o": df["open"].astype(float), "h": df["high"].astype(float),
                        "l": df["low"].astype(float), "c": df["close"].astype(float)})
    out = out.drop_duplicates("t").sort_values("t").reset_index(drop=True)
    if drop_forming and len(out) and out.t.iloc[-1] + g > time.time():
        out = out.iloc[:-1].reset_index(drop=True)
    return out


async def frames(symbol: str, use_cache: bool = True) -> dict:
    hit = _cache.get(symbol)
    if use_cache and hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    from backend.mt5.data_fetcher import DataFetcher
    out = {}
    for g, tf in TF.items():
        df = await DataFetcher.get_historical_data(symbol, tf, count=COUNTS[g])
        out[g] = to_frame(df, g)
    _cache[symbol] = (time.time(), out)
    return out


async def tick(symbol: str) -> dict | None:
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
        t = await run_mt5(mt5.symbol_info_tick, symbol)
        if t is None:
            return None
        return {"bid": float(t.bid), "ask": float(t.ask), "time": int(t.time)}
    except Exception as e:  # no terminal on this machine
        logger.debug(f"[WICKWALL] no tick for {symbol}: {e}")
        return None


def signal_from_event(ev: dict, fr: dict, profile: dict, zones: list[dict]) -> dict:
    """A confirmed setup at the newest bar, with its trade levels, grade and the confirmations seen."""
    side = "BUY" if ev["s"] == 1 else "SELL"
    s = ev["s"]
    A = ev["A"]
    stop = ev["ext"] - s * S.COMMON["buf"] * A
    e = ev["e"]
    r = s * (e - stop)
    if r < S.COMMON["slmin"] * A:
        stop, r = e - s * S.COMMON["slmin"] * A, S.COMMON["slmin"] * A
    r_eff = r + profile["spread"] / 2
    nz = ev.get("nz")
    rz = s * (nz - e) / r_eff if nz is not None else None
    tp2 = e + s * min(rz, S.COMMON["maxz"]) * r_eff if rz is not None else None
    reasons = []
    if r > S.COMMON["slmax"] * A:
        reasons.append("stop wider than 2 ATR")
    if rz is None or rz < S.COMMON["minz"]:
        reasons.append("next zone closer than 1.5R" if rz is not None else "no opposite zone")
    return {
        "time": int(ev["t"]), "side": side, "grade": "A+" if ev["both"] else "A", "entry": e, "sl": stop,
        "tp1": e + s * profile["p1"] * r_eff, "tp2": tp2, "tp2_r": round(rz, 2) if rz is not None else None,
        "confirmations": sorted(S.pattern_label(p) for p in ev["pats"]),
        "zone": {"method": ev.get("method"), "method_label": S.ZONE_METHOD_LABEL.get(ev.get("method"), ev.get("method")),
                 "top": ev["ztop"], "bottom": ev["zbot"]},
        "trend_with": bool(ev["withD"]), "valid": not reasons, "skip_reasons": reasons,
    }


async def scan(symbol: str, extra_zones: list | None = None, rejected: set | None = None) -> dict:
    """Zones and any setup confirmed on the newest closed bar.

    extra_zones: the trader's own zones (core.Zone objects); rejected: auto-zone ids ("method:origin") switched off."""
    sym = S.canonical(symbol)
    profile = S.PROFILES[sym]
    fr = await frames(sym)
    zones = S.active_zones(fr, profile)
    rejected = rejected or set()
    zones = [z for z in zones if f"{z['method']}:{z['origin']}" not in rejected]
    from backend.wickwall import core as C
    evs = S.events_for(fr, profile)
    if extra_zones:
        uev = C.gen_events(None, fr, [], extra=extra_zones)
        for e in uev:
            e["both"] = any(p.endswith("15") for p in e["pats"]) and any(p[-1] == "5" and not p.endswith("15") for p in e["pats"])
            e["withD"] = e["s"] == e["trd"]
            e["method"] = "user"
        evs += uev
    last = int(fr[300].t.values[-1] + 300)
    now_ev = [e for e in evs if int(e["t"]) == last and f"{e.get('method')}:{e['zorigin']}" not in rejected]
    signals = []
    for e in now_ev:
        sig = signal_from_event(e, fr, profile, zones)
        sig["filters_ok"] = S.selected(profile, e)
        if not sig["filters_ok"]:
            sig["skip_reasons"].append("outside the session/trend filter")
            sig["valid"] = False
        signals.append(sig)
    # one signal per side: the A+ one first
    signals.sort(key=lambda x: (x["side"], x["grade"] != "A+"))
    seen, uniq = set(), []
    for sgl in signals:
        if sgl["side"] in seen:
            continue
        seen.add(sgl["side"])
        uniq.append(sgl)
    return {"symbol": sym, "bar_close": last, "zones": zones, "signals": uniq, "frames": fr, "profile": profile}
