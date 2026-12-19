"""
backend/wickwall/smc.py - SMC ZONES on the volatility indices: structure, zones and sniper entries for the Manual
Trading page (chart zones, a panel and alerts). No indicators: everything comes from the candles' structure.

The method is the one in the V100 "sniper entry" video (SammybrainFx, Oct 2026), tested in research/r2612/smc:

  1H structure  swings (a high/low with 3 lower highs / higher lows on each side), BOS = a 1H close beyond the last
                swing high/low in the trend's direction, CHoCH = against it (the trend flips)
  1H POI        the zone that caused the break: the last opposite candle at the base of the leg that broke structure
                (the order block), with the leg's fair value gap. Fresh until price comes back to it (the tap)
  tap           price trades into a fresh POI in the 1H trend's direction: watch the 5m
  5m CHoCH      a 5m close beyond the last 5m swing that led price into the zone (swings of 2 bars each side)
  entry         a limit at the middle of the small 5m order block that caused the 5m CHoCH
  SL            beyond the 1H zone (or the 5m order block if that is further)
  TP            1R (the tested exit), and the previous 1H high/low the video targets as a runner

Everything is computed on MT5's 5-minute bars (the 1H candles are built from them, 00:00 UTC hours, which is what
TradingView's 1H shows too). run() replays the rules over the bars it is given, so the page shows the zones, the setups
and how they went on recent history the same way the backtest counted them. Bearish setups run the same code on
mirrored prices (high -> -low).
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd

SYMBOLS = ["Volatility 100 (1s) Index", "Volatility 100 Index", "Volatility 90 (1s) Index", "Volatility 90 Index"]
LABEL = {"Volatility 100 (1s) Index": "V100 (1s)", "Volatility 100 Index": "V100",
         "Volatility 90 (1s) Index": "V90 (1s)", "Volatility 90 Index": "V90"}
# round-trip cost in price (MT5 measured spread), broker minimum lot, lot step
SPECS = {"Volatility 100 (1s) Index": (0.455, 1.0, 0.01), "Volatility 100 Index": (0.299, 1.0, 0.01),
         "Volatility 90 (1s) Index": (4.1873, 0.1, 0.01), "Volatility 90 Index": (61.6798, 0.05, 0.01)}

M5, H1 = 300, 3600
P = dict(n_htf=3, n_ltf=2, sl="htf", entry="mid", tp_r=1.0, limit_h=24, watch_h=24, zone_age_h=240, sl_buf=0.0)
RULES = [
    "1H trend from structure: a close beyond the last 1H swing high/low (BOS with the trend, CHoCH against it)",
    "1H POI: the last opposite candle at the base of the leg that broke structure (order block) and its FVG",
    "Wait for price to tap a fresh POI in the 1H trend's direction (alert: price at zone)",
    "5m confirmation: a 5m close beyond the last 5m swing that led into the zone (CHoCH)",
    "Entry: limit at the middle of the 5m order block that caused the 5m CHoCH (alert: setup)",
    "Stop beyond the 1H zone; take 1R, the previous 1H high/low is the video's runner target",
    "Tested Jan-Dec 2026 on V100, V100 (1s), V90, V90 (1s): no reliable edge as a mechanical system - "
    "use the zones and alerts to read the chart yourself",
]
M5_COUNT = 9000                    # ~31 days of 5-minute bars
TAP_ALERT_S = 1200                 # a tap / setup older than this is not alerted (after a restart)


def label(sym: str) -> str:
    return LABEL.get(sym, sym.replace(" Index", ""))


def has(sym: str) -> bool:
    return sym in SPECS


# ── structure ────────────────────────────────────────────────────────────────
def pivots(h: np.ndarray, l: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """Swing highs/lows with n bars each side (a bar's own high must beat the n before it and at least equal the n
    after). Known only n bars later."""
    N = len(h)
    ph = np.zeros(N, bool)
    pl = np.zeros(N, bool)
    for j in range(n, N - n):
        if h[j] > h[j - n:j].max() and h[j] >= h[j + 1:j + n + 1].max():
            ph[j] = True
        if l[j] < l[j - n:j].min() and l[j] <= l[j + 1:j + n + 1].min():
            pl[j] = True
    return ph, pl


def ob_of_leg(o, h, l, c, a: int, b: int) -> tuple[float, float, int, int]:
    """Order block of a leg that broke structure upward between bars a..b: the leg's base is its lowest low, the OB is
    the last bearish candle at (or up to 3 bars before) the base, else the base candle. (lo, hi, ob index, base)."""
    k = a + int(np.argmin(l[a:b + 1]))
    j = k
    while j >= a and not (c[j] < o[j]):
        j -= 1
    if j < a or k - j > 3:
        j = k
    return min(l[j], l[k]), h[j], j, k


def has_fvg(h, l, a: int, b: int) -> bool:
    return any(l[j + 1] > h[j - 1] for j in range(a + 1, b))


def structure(t, o, h, l, c, n: int, step: int) -> list[dict]:
    """BOS / CHoCH events on one timeframe, in time order. Prices are as given (call with mirrored prices for
    nothing: both directions are found here, and the down legs are mirrored for ob_of_leg)."""
    ph, pl = pivots(h, l, n)
    top = bot = None
    top_x = bot_x = True
    trend = 0
    ev = []
    for i in range(len(c)):
        j = i - n
        if j >= 0:
            if ph[j]:
                top, top_x = (h[j], j), False
            if pl[j]:
                bot, bot_x = (l[j], j), False
        if top is not None and not top_x and c[i] > top[0]:
            lo, hi, obi, k = ob_of_leg(o, h, l, c, top[1], i)
            ev.append({"i": i, "d": 1, "kind": "BOS" if trend == 1 else "CHoCH", "level": float(top[0]), "swing": top[1],
                       "base": k, "ob": (float(lo), float(hi)), "ob_i": obi, "fvg": has_fvg(h, l, k, i),
                       "t": int(t[i]), "t_close": int(t[i]) + step})
            trend, top_x = 1, True
        if bot is not None and not bot_x and c[i] < bot[0]:
            lo, hi, obi, k = ob_of_leg(-o, -l, -h, -c, bot[1], i)        # mirrored: a down leg as an up leg
            ev.append({"i": i, "d": -1, "kind": "BOS" if trend == -1 else "CHoCH", "level": float(bot[0]),
                       "swing": bot[1], "base": k, "ob": (float(-hi), float(-lo)), "ob_i": obi,
                       "fvg": has_fvg(-l, -h, k, i), "t": int(t[i]), "t_close": int(t[i]) + step})
            trend, bot_x = -1, True
    return ev


def _last_idx(flags: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(flags), -1, np.int64)
    last = -1
    for i in range(len(flags)):
        j = i - n
        if j >= 0 and flags[j]:
            last = j
        out[i] = last
    return out


def hourly(m5: pd.DataFrame) -> pd.DataFrame:
    g = (m5.t.values // H1) * H1
    x = m5.assign(k=g).groupby("k", sort=True).agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"))
    x.index.name = "t"
    return x.reset_index()


# ── the rules over a run of 5-minute bars ───────────────────────────────────
def run(sym: str, m5: pd.DataFrame, p: dict | None = None, now: float | None = None) -> dict:
    """m5: closed 5-minute bars (t o h l c, UTC open times). Returns zones, structure marks, setups (each with how it
    went), the 1H trend, and the events the alerts use."""
    p = {**P, **(p or {})}
    cost = SPECS.get(sym, (0.0, 0.01, 0.01))[0]
    t = m5.t.values.astype(np.int64)
    N = len(t)
    now = time.time() if now is None else now
    O = {1: m5.o.values.astype(float), -1: -m5.o.values.astype(float)}
    H = {1: m5.h.values.astype(float), -1: -m5.l.values.astype(float)}
    L = {1: m5.l.values.astype(float), -1: -m5.h.values.astype(float)}
    C = {1: m5.c.values.astype(float), -1: -m5.c.values.astype(float)}
    ph, pl = pivots(m5.h.values.astype(float), m5.l.values.astype(float), p["n_ltf"])
    LSH = {1: _last_idx(ph, p["n_ltf"]), -1: _last_idx(pl, p["n_ltf"])}

    h1 = hourly(m5)
    if N and len(h1) and int(h1.t.iloc[-1]) + H1 > int(t[-1]) + M5:        # the hour still forming
        h1 = h1.iloc[:-1].reset_index(drop=True)
    ev = structure(h1.t.values.astype(np.int64), h1.o.values.astype(float), h1.h.values.astype(float),
                   h1.l.values.astype(float), h1.c.values.astype(float), p["n_htf"], H1)
    hh = {1: h1.h.values.astype(float), -1: -h1.l.values.astype(float)}

    zones, allz, setups = [], [], []
    ei = 0
    trend = 0
    state = None
    for i in range(N):
        T = int(t[i])
        while ei < len(ev) and ev[ei]["t_close"] <= T:
            e = ev[ei]
            ei += 1
            trend = e["d"]
            d = e["d"]
            lo, hi = e["ob"] if d > 0 else (-e["ob"][1], -e["ob"][0])
            z = {"d": d, "lo": lo, "hi": hi, "t": T, "ext": float(hh[d][e["base"]:e["i"] + 1].max()), "ext_i": i,
                 "kind": e["kind"], "fvg": e["fvg"], "born": int(h1.t.values[e["ob_i"]]), "status": "fresh",
                 "tap_t": None}
            zones.append(z)
            allz.append(z)
        keep = []
        for z in zones:
            d = z["d"]
            if T - z["t"] > p["zone_age_h"] * 3600:
                z["status"] = "old"
                continue
            if L[d][i] <= z["hi"]:
                z["tap_t"] = T
                z["status"] = "tapped" if trend == d else "tapped (against the 1H trend)"
                if state is None and trend == d:
                    state = {"k": "watch", "z": z, "t0": i, "desc": z["ext_i"]}
                    z["status"] = "watching 5m"
                continue
            if H[d][i] > z["ext"]:
                z["ext"], z["ext_i"] = float(H[d][i]), i
            keep.append(z)
        zones = keep
        if state is None:
            continue
        k = state["k"]
        if k == "watch":
            z, t0 = state["z"], state["t0"]
            d = z["d"]
            if C[d][i] < z["lo"]:
                z["status"] = "broken"
                state = None
                continue
            if i - t0 > p["watch_h"] * 12:
                z["status"] = "no 5m CHoCH"
                state = None
                continue
            j = LSH[d][i]
            if j >= state["desc"] and j >= 0 and i > t0 and C[d][i] > H[d][j]:
                lo, hi, _, _ = ob_of_leg(O[d], H[d], L[d], C[d], j, i)
                E = (lo + hi) / 2 if p["entry"] == "mid" else hi
                SL = (lo if p["sl"] == "ltf" else min(lo, z["lo"])) - p["sl_buf"] * (hi - lo) - cost
                risk = E - SL
                TP = E + p["tp_r"] * risk
                if risk <= 0 or TP - E < cost:
                    z["status"] = "5m CHoCH (no room)"
                    state = None
                    continue
                s = {"side": "BUY" if d > 0 else "SELL", "d": d, "zone": z, "t_tap": int(t[t0]), "t": T + M5,
                     "choch": float(H[d][j] * d), "ob": sorted([float(lo * d), float(hi * d)]), "entry": float(E * d), "sl": float(SL * d),
                     "tp": float(TP * d), "tp2": float(z["ext"] * d), "risk": float(risk), "status": "pending", "fill_t": None,
                     "exit_t": None, "r": None}
                z["status"] = "setup"
                setups.append(s)
                state = {"k": "pend", "s": s, "i": i}
            continue
        s = state["s"]
        d = s["d"]
        E, SL, TP = s["entry"] * d, s["sl"] * d, s["tp"] * d
        if k == "pend":
            if H[d][i] >= TP or i - state["i"] > p["limit_h"] * 12 or C[d][i] < SL:
                s["status"] = "missed" if H[d][i] >= TP else "expired"
                state = None
                continue
            if L[d][i] <= E:
                fill = min(O[d][i], E)
                s["fill_t"], s["fill"] = T, float(fill * d)
                if L[d][i] <= SL:
                    s.update(status="lost", exit_t=T + M5, r=round(float((SL - fill - cost) / (fill - SL)), 3))
                    state = None
                else:
                    s["status"] = "open"
                    state = {"k": "pos", "s": s, "i": i, "fill": fill}
            continue
        if k == "pos" and i > state["i"]:
            fill = state["fill"]
            if L[d][i] <= SL:
                px = min(O[d][i], SL)
                s.update(status="lost", exit_t=T + M5, r=round(float((px - fill - cost) / (fill - SL)), 3))
                state = None
            elif H[d][i] >= TP:
                s.update(status="won", exit_t=T + M5, r=round(float((TP - fill - cost) / (fill - SL)), 3))
                state = None

    last = float(m5.c.values[-1]) if N else None
    fresh = [z for z in zones if z["status"] == "fresh"]
    watching = state["z"] if state and state["k"] == "watch" else None
    return {"symbol": sym, "trend": "UP" if trend == 1 else "DOWN" if trend == -1 else "-", "last": last,
            "bar_close": int(t[-1]) + M5 if N else None, "events": ev, "h1": h1, "zones": allz, "fresh": fresh,
            "watching": watching, "setups": setups, "state": None if state is None else state["k"],
            "live_setup": state["s"] if state and state["k"] in ("pend", "pos") else None}


# ── views ────────────────────────────────────────────────────────────────────
def zone_view(z: dict) -> dict:
    d = z["d"]
    top, bottom = (z["hi"], z["lo"]) if d > 0 else (-z["lo"], -z["hi"])
    side = "BUY" if d > 0 else "SELL"
    name = f"1H {'demand' if d > 0 else 'supply'} ({z['kind']}{' + FVG' if z['fvg'] else ''})"
    return {"side": side, "top": float(top), "bottom": float(bottom), "method": "smc_poi", "method_label": name,
            "born": z["born"], "status": z["status"], "tap_t": z["tap_t"], "target": float(z["ext"] * d)}


def setup_view(s: dict) -> dict:
    return {k: (round(float(v), 6) if isinstance(v, (float, np.floating)) else v) for k, v in s.items()
            if k not in ("zone", "d", "risk")} | {"zone": zone_view(s["zone"])}


def stats(setups: list[dict]) -> dict:
    done = [s for s in setups if s["r"] is not None]
    if not done:
        return {"trades": 0, "setups": len(setups)}
    rs = [s["r"] for s in done]
    eq = peak = dd = 0.0
    streak = worst = 0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        streak = streak + 1 if r < 0 else 0
        worst = max(worst, streak)
    days = max(1.0, (done[-1]["exit_t"] - done[0]["t"]) / 86400)
    return {"trades": len(done), "setups": len(setups),
            "win_rate": round(100.0 * sum(1 for r in rs if r > 0) / len(rs), 1), "total_r": round(float(sum(rs)), 2),
            "max_dd_r": round(float(dd), 2), "losing_streak": worst, "per_week": round(len(done) / days * 7, 2)}


def view(res: dict, n_events: int = 40) -> dict:
    """What the page draws and lists for one index."""
    ev = res["events"][-n_events:]
    marks = [{"time": e["t"], "position": "aboveBar" if e["d"] > 0 else "belowBar", "shape": "square",
              "color": "#94a3b8" if e["kind"] == "BOS" else "#f59e0b", "text": e["kind"]} for e in ev]
    for s in res["setups"][-30:]:
        marks.append({"time": s["t"] - M5, "position": "belowBar" if s["d"] > 0 else "aboveBar",
                      "shape": "arrowUp" if s["d"] > 0 else "arrowDown",
                      "color": "#22c55e" if s["d"] > 0 else "#ef4444", "text": f"SMC {s['status']}"})
    lines = []
    if ev:
        up = [e for e in res["events"] if e["d"] > 0]
        dn = [e for e in res["events"] if e["d"] < 0]
        if up:
            lines.append({"price": up[-1]["level"], "title": f"last 1H {up[-1]['kind']} up", "color": "#64748b", "style": 2})
        if dn:
            lines.append({"price": dn[-1]["level"], "title": f"last 1H {dn[-1]['kind']} down", "color": "#64748b", "style": 2})
    live = res["live_setup"]
    if live:
        lines += [{"price": live["entry"], "title": f"SMC {live['side']} limit", "color": "#e2e8f0", "style": 1},
                  {"price": live["sl"], "title": "SMC SL", "color": "rgba(239,68,68,0.75)", "style": 1},
                  {"price": live["tp"], "title": "SMC TP 1R", "color": "rgba(34,197,94,0.75)", "style": 1},
                  {"price": live["tp2"], "title": "previous high/low", "color": "rgba(34,197,94,0.45)", "style": 3}]
    zones = [zone_view(z) for z in res["fresh"]]
    if res["watching"] is not None:
        zones.append(zone_view(res["watching"]))
    for k, z in enumerate(zones):
        z["key"] = f"smc:{k}:{round(z['bottom'], 6)}"
        z["auto_id"] = None
        z["playbook"] = True          # the page's read-only zone rows (no accept / edit / discuss)
    st = stats(res["setups"])
    return {"symbol": res["symbol"], "label": label(res["symbol"]), "trend": res["trend"], "last": res["last"],
            "bar_close": res["bar_close"], "zones": zones, "lines": lines, "marks": marks,
            "watching": zone_view(res["watching"]) if res["watching"] is not None else None,
            "live_setup": setup_view(live) if live else None,
            "recent": [setup_view(s) for s in res["setups"][-12:]][::-1], "stats": st,
            "params": {k: P[k] for k in ("tp_r", "limit_h", "watch_h")}}


# ── live scan ────────────────────────────────────────────────────────────────
_cache: dict[str, tuple[float, dict]] = {}
_failed: dict[str, tuple[float, str]] = {}
FAIL_RETRY_S = 1800


async def scan(symbol: str, use_cache: bool = True) -> dict:
    """run() on the last month of MT5 5-minute bars, cached until the next 5-minute bar closes."""
    if not has(symbol):
        raise ValueError(f"SMC ZONES covers {', '.join(SYMBOLS)}")
    hit = _cache.get(symbol)
    if use_cache and hit and time.time() < hit[0]:
        return hit[1]
    bad = _failed.get(symbol)
    if use_cache and bad and time.time() < bad[0]:
        raise ValueError(bad[1])
    from backend.mt5.data_fetcher import DataFetcher
    try:
        df = await DataFetcher.get_historical_data(symbol, "M5", count=M5_COUNT, _mt5_only=True)
    except Exception as e:
        _failed[symbol] = (time.time() + FAIL_RETRY_S, f"{symbol}: no 5-minute bars on this server ({str(e)[:120]})")
        raise ValueError(_failed[symbol][1]) from e
    m5 = pd.DataFrame({"t": df["time"].astype("int64"), "o": df["open"].astype(float), "h": df["high"].astype(float),
                       "l": df["low"].astype(float), "c": df["close"].astype(float)})
    m5 = m5.drop_duplicates("t").sort_values("t").reset_index(drop=True)
    now = time.time()
    if len(m5) and int(m5.t.iloc[-1]) + M5 > now:              # the bar still forming
        m5 = m5.iloc[:-1].reset_index(drop=True)
    if len(m5) < 2000:
        _failed[symbol] = (now + FAIL_RETRY_S, f"not enough history for {symbol} ({len(m5)} 5-minute bars)")
        raise ValueError(_failed[symbol][1])
    _failed.pop(symbol, None)
    import asyncio
    res = await asyncio.to_thread(run, symbol, m5, None, now)
    nxt = (res["bar_close"] or now) + M5 + 15
    _cache[symbol] = (min(nxt, now + M5), res)
    return res


def alerts(res: dict, now: float | None = None) -> list[dict]:
    """New things to tell the trader about on this scan: price tapped a fresh 1H zone in the trend's direction (watch
    the 5m), or the 5m confirmed (a limit plan). Each has a key, so it is sent once."""
    now = time.time() if now is None else now
    out = []
    sym = res["symbol"]
    for z in res["zones"]:
        if z["tap_t"] and now - z["tap_t"] < TAP_ALERT_S and not z["status"].startswith("tapped (against"):
            zv = zone_view(z)
            out.append({"key": f"smc:{sym}:tap:{z['tap_t']}:{zv['bottom']:.6g}", "kind": "tap", "side": zv["side"],
                        "zone": zv, "time": z["tap_t"]})
    s = res["live_setup"]
    if s is not None and now - s["t"] < TAP_ALERT_S:
        out.append({"key": f"smc:{sym}:setup:{s['t']}", "kind": "setup", "side": s["side"], "setup": setup_view(s),
                    "time": s["t"]})
    return out


def fmt(v: float | None) -> str:
    if v is None:
        return "-"
    a = abs(v)
    return f"{v:,.3f}" if a < 10000 else f"{v:,.2f}" if a < 100000 else f"{v:,.1f}"


def alert_text(sym: str, a: dict) -> tuple[str, str]:
    lab = label(sym)
    if a["kind"] == "tap":
        z = a["zone"]
        return (f"{lab}: price at a 1H {'demand' if a['side'] == 'BUY' else 'supply'} zone",
                f"{z['method_label']} {fmt(z['bottom'])}-{fmt(z['top'])}. Watch the 5m for a CHoCH "
                f"({'break of the last lower high' if a['side'] == 'BUY' else 'break of the last higher low'}).")
    s = a["setup"]
    return (f"{lab} SMC {a['side']}: 5m CHoCH at the 1H zone",
            f"Limit {fmt(s['entry'])} · SL {fmt(s['sl'])} · TP {fmt(s['tp'])} (1R) · runner {fmt(s['tp2'])}. "
            f"Valid {P['limit_h']}h or until TP prints first.")
