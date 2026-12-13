"""
backend/wickwall/flow.py - order flow for the Manual Trading page.

Who is pushing price, and when are they running out? Read from the CME futures behind a broker symbol (Databento
trades, aggressor side; the shared 1-minute store in backend/marketdata), bucketed into the chart's timeframe.

Per bar
    buy / sell      volume bought at the ask / sold at the bid (aggressive buyers / sellers), in contracts
    delta           buy - sell;  cvd = running total of delta over the bars shown
    big_buy/sell    volume in single trades at or above the market's large-print size (instruments.py)
    flags           what the bar says about momentum (FLAGS below)

FLAGS (bull = points up, bear = points down)
    absorb_bull     heavy volume (>= 1.5x the 20-bar average), sellers more aggressive, yet the bar closed in its upper
                    half: passive buyers soaked up the selling
    absorb_bear     the mirror: buyers hit the ask hard and price still closed in the lower half
    div_bear        a new 20-bar high made with LESS cumulative buying than the previous high: buyers fading
    div_bull        a new 20-bar low with less cumulative selling: sellers fading
    fade_bear       price still rising but the 3-bar delta has shrunk three bars running: buying momentum dying
    fade_bull       the mirror for a falling market
    big_sell_in     large sellers outweigh large buyers after three bars of large buyers in charge
    big_buy_in      the mirror

State (the last 8 bars): buyers / sellers in control, fading, or absorbing - price direction against cvd direction.
At a zone: the flags of the last 3 bars that point the zone's way, as evidence for (or against) a rejection there.

USDX: the dollar index (ICE DX) is not on CME, so it is built from the CME FX futures with the DXY weights (euro 57.6 %,
yen 13.6 %, pound 11.9 %, Canadian dollar 9.1 %, Swiss franc 3.6 %; the krona's 4.2 % follows the euro at a fixed
EURSEK). Dollar flow = the dollar value of those futures sold aggressively (dollars bought) minus bought, in $ million.
Futures carry a small forward premium, so the level sits a little off the spot DXY; the moves match.
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from backend.marketdata import source, store
from backend.marketdata.instruments import lookup
from backend.utils.logger import get_logger

logger = get_logger(__name__)
UTC = timezone.utc

USDX = "USDX"
USDX_NAMES = {"USDX", "DXY", "DX", "USDINDEX", "DOLLARINDEX", "USDOLLARINDEX"}
# future, exponent in the DXY formula on the futures price, contract size (foreign currency units)
DXY_LEGS = (("6E.v.0", -0.576 - 0.042, 125_000), ("6J.v.0", -0.136, 12_500_000), ("6B.v.0", -0.119, 62_500),
            ("6C.v.0", -0.091, 100_000), ("6S.v.0", -0.036, 125_000))
DXY_K = 50.14348112 * 11.0 ** 0.042          # USDSEK ~= EURSEK / EURUSD with EURSEK held at 11.0
TF_S = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
CACHE_S = 10
_cache: dict[tuple, tuple[float, object]] = {}

FLAGS = {
    "absorb_bull": "buyers absorbing the selling",
    "absorb_bear": "sellers absorbing the buying",
    "div_bull": "new low on weaker selling (sellers fading)",
    "div_bear": "new high on weaker buying (buyers fading)",
    "fade_bull": "selling momentum dying",
    "fade_bear": "buying momentum dying",
    "big_buy_in": "large buyers stepped in",
    "big_sell_in": "large sellers stepped in",
}
BULL = {"absorb_bull", "div_bull", "fade_bull", "big_buy_in"}
BEAR = {"absorb_bear", "div_bear", "fade_bear", "big_sell_in"}


def is_usdx(symbol: str) -> bool:
    return "".join(ch for ch in str(symbol or "").upper() if ch.isalnum()) in USDX_NAMES


def source_of(symbol: str) -> dict | None:
    """Which futures feed this symbol's flow comes from, or None (synthetic indices, crosses without a future)."""
    if is_usdx(symbol):
        return {"symbol": USDX, "future": "6E 6J 6B 6C 6S", "name": "Dollar index from CME FX futures (DXY weights)",
                "units": "$M"}
    inst = lookup(symbol)
    if inst is None:
        return None
    return {"symbol": symbol, "future": inst.future, "name": inst.name, "units": "contracts", "inverse": inst.inverse}


# -- minutes ------------------------------------------------------------------------------------------------------
def minutes(symbol: str, start: datetime, end: datetime) -> pd.DataFrame:
    """1-minute bars with flow for the symbol's future (inverted for USDJPY-style quotes), or the USDX composite."""
    if is_usdx(symbol):
        return usdx_minutes(start, end)
    inst = lookup(symbol)
    if inst is None:
        return store.empty()
    m = store.read_range(inst.future, start, end)
    return source.invert(m) if (inst.inverse and len(m)) else m


def usdx_minutes(start: datetime, end: datetime) -> pd.DataFrame:
    legs = {f: store.read_range(f, start, end) for f, _, _ in DXY_LEGS}
    idx = None
    for df in legs.values():
        if len(df):
            idx = df.index if idx is None else idx.union(df.index)
    if idx is None or not len(idx):
        return store.empty()
    logv = pd.Series(math.log(DXY_K), index=idx)
    usd_buy = pd.Series(0.0, index=idx)
    usd_sell = pd.Series(0.0, index=idx)
    big_b = pd.Series(0.0, index=idx)
    big_s = pd.Series(0.0, index=idx)
    vol = pd.Series(0.0, index=idx)
    for fut, w, size in DXY_LEGS:
        df = legs[fut].reindex(idx)
        px = df["close"].ffill().bfill()          # a leg with a gap holds its last price (6C/6S history is short)
        if px.isna().all():
            return store.empty()
        logv = logv + w * np.log(px)
        usd = size * px / 1e6                     # $ million per contract
        # selling a foreign-currency future = buying dollars
        usd_buy = usd_buy + (df["sell"].fillna(0) * usd)
        usd_sell = usd_sell + (df["buy"].fillna(0) * usd)
        big_b = big_b + (df["big_sell"].fillna(0) * usd)
        big_s = big_s + (df["big_buy"].fillna(0) * usd)
        vol = vol + (df["volume"].fillna(0) * usd)
    v = np.exp(logv)
    out = pd.DataFrame({"open": v, "high": v, "low": v, "close": v, "volume": vol, "buy": usd_buy, "sell": usd_sell,
                        "big_buy": big_b, "big_sell": big_s, "pv": v * vol}, index=idx)
    out.index.name = "minute"
    return out


def _span(tf: str, count: int) -> timedelta:
    # weekends and the daily break: ask for more calendar time than count x tf
    return timedelta(seconds=TF_S[tf] * count * 1.6 + 4 * 86400)


def flow_bars(symbol: str, tf: str = "M15", count: int = 500, end: datetime | None = None) -> pd.DataFrame:
    """Bars of the symbol's future flow on the chart's timeframe: time, open, high, low, close, of_vol, buy, sell,
    delta, delta_h2, big_buy, big_sell. Empty when the store has nothing for it."""
    tf = tf.upper()
    if tf not in TF_S or tf == "M1":
        raise ValueError(f"timeframe {tf}")
    key = ("bars", symbol, tf, count, end and int(end.timestamp()) // 60)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1].copy()
    end = end or datetime.now(UTC) + timedelta(minutes=1)
    m = minutes(symbol, end - _span(tf, count), end)
    if not len(m):
        return pd.DataFrame()
    b = source.resample(m, tf)
    if not len(b):
        return pd.DataFrame()
    g = m.copy()
    rule = "1D" if tf == "D1" else f"{TF_S[tf] // 60}min"
    start = g.index.floor(rule) if tf != "D1" else g.index.normalize()
    sums = g[["buy", "sell"]].groupby(start).sum(min_count=1)
    b["buy"], b["sell"] = sums["buy"].reindex(b.index), sums["sell"].reindex(b.index)
    b = b.tail(count)
    _cache[key] = (time.time(), b)
    return b.copy()


def price_bars(symbol: str, tf: str, count: int) -> list[dict]:
    """Candles for a symbol charted from the futures store (the USDX composite)."""
    b = flow_bars(symbol, tf, count)
    return [{"time": int(r.time), "open": float(r.open), "high": float(r.high), "low": float(r.low), "close": float(r.close)}
            for r in b.itertuples()] if len(b) else []


def frames(symbol: str) -> dict:
    """Closed bars in the core's frame format (t, o, h, l, c) for every timeframe the zone code uses."""
    counts = {300: 2000, 900: 900, 3600: 700, 14400: 600, 86400: 200}
    names = {300: "M5", 900: "M15", 3600: "H1", 14400: "H4", 86400: "D1"}
    now = time.time()
    out = {}
    for g, n in counts.items():
        b = flow_bars(symbol, names[g], n + 1)
        df = pd.DataFrame({"t": b["time"].astype("int64"), "o": b["open"], "h": b["high"], "l": b["low"], "c": b["close"]}) \
            if len(b) else pd.DataFrame(columns=["t", "o", "h", "l", "c"])
        if len(df) and df.t.iloc[-1] + g > now:
            df = df.iloc[:-1]
        out[g] = df.reset_index(drop=True)
    return out


# -- analysis -------------------------------------------------------------------------------------------------------
def _f(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def analyse(b: pd.DataFrame, n_div: int = 20) -> dict:
    """Per-bar flow with flags, and the current state. `b` is flow_bars() output (oldest first)."""
    if not len(b) or b["delta"].notna().sum() == 0:
        return {"bars": [], "state": None}
    o, h, l, c = (b[k].to_numpy(float) for k in ("open", "high", "low", "close"))  # noqa: E741
    vol = b["of_vol"].to_numpy(float)
    dl = b["delta"].to_numpy(float)
    has = np.isfinite(dl)
    dl0 = np.where(has, dl, 0.0)
    cvd = np.cumsum(dl0)
    bb = b["big_buy"].fillna(0).to_numpy(float)
    bs = b["big_sell"].fillna(0).to_numpy(float)
    vavg = pd.Series(vol).shift(1).rolling(20, min_periods=8).mean().to_numpy()
    d3 = pd.Series(dl0).rolling(3, min_periods=3).sum().to_numpy()
    rng = h - l
    out = []
    n = len(b)
    for i in range(n):
        fl = []
        if has[i]:
            heavy = np.isfinite(vavg[i]) and vavg[i] > 0 and vol[i] >= 1.5 * vavg[i] and rng[i] > 0
            if heavy and dl[i] < 0 and (c[i] - l[i]) / rng[i] >= 0.5:
                fl.append("absorb_bull")
            if heavy and dl[i] > 0 and (h[i] - c[i]) / rng[i] >= 0.5:
                fl.append("absorb_bear")
            if i >= n_div:
                w = slice(i - n_div, i)
                j = i - n_div + int(np.argmax(h[w]))
                if h[i] > h[j] and cvd[i] < cvd[j] and i - j >= 3:
                    fl.append("div_bear")
                j = i - n_div + int(np.argmin(l[w]))
                if l[i] < l[j] and cvd[i] > cvd[j] and i - j >= 3:
                    fl.append("div_bull")
            if i >= 5 and np.isfinite(d3[i - 2]):
                if c[i] > c[i - 3] and d3[i - 2] > 0 and d3[i] < d3[i - 1] < d3[i - 2]:
                    fl.append("fade_bear")
                if c[i] < c[i - 3] and d3[i - 2] < 0 and d3[i] > d3[i - 1] > d3[i - 2]:
                    fl.append("fade_bull")
            if i >= 3:
                prev = float(np.sum(bb[i - 3:i] - bs[i - 3:i]))
                if bs[i] > bb[i] and bs[i] > 0 and prev > 0:
                    fl.append("big_sell_in")
                if bb[i] > bs[i] and bb[i] > 0 and prev < 0:
                    fl.append("big_buy_in")
        out.append({"time": int(b["time"].iloc[i]), "buy": _f(b["buy"].iloc[i]), "sell": _f(b["sell"].iloc[i]),
                    "delta": _f(dl[i]), "cvd": round(float(cvd[i]), 4), "volume": _f(vol[i]),
                    "big_buy": _f(bb[i]), "big_sell": _f(bs[i]), "close": _f(c[i]), "flags": fl})
    return {"bars": out, "state": state(b, out)}


def state(b: pd.DataFrame, rows: list[dict], k: int = 8) -> dict | None:
    """Who is in control over the last k bars: price direction against cumulative delta direction."""
    if len(rows) < k + 2:
        return None
    c = b["close"].to_numpy(float)
    hi, lo = b["high"].to_numpy(float), b["low"].to_numpy(float)
    atr = float(np.nanmean((hi - lo)[-14:])) or 1e-9
    dp = (c[-1] - c[-1 - k]) / atr
    d = np.array([r["delta"] or 0.0 for r in rows])
    sd = float(np.nanstd(d[-50:])) or 1e-9
    dz = float(np.sum(d[-k:])) / (sd * math.sqrt(k))
    buy = sum((r["buy"] or 0.0) for r in rows[-k:])
    sell = sum((r["sell"] or 0.0) for r in rows[-k:])
    up, down = dp > 0.6, dp < -0.6
    if up and dz > 0.5:
        label, bias = "Buyers in control", "bull"
    elif up:
        label, bias = "Buyers fading: price up on weak buying", "bear"
    elif down and dz < -0.5:
        label, bias = "Sellers in control", "bear"
    elif down:
        label, bias = "Sellers fading: price down on weak selling", "bull"
    elif dz > 1.0:
        label, bias = "Sellers absorbing: heavy buying, price not rising", "bear"
    elif dz < -1.0:
        label, bias = "Buyers absorbing: heavy selling, price not falling", "bull"
    else:
        label, bias = "Balanced: no side in control", "flat"
    recent = [f for r in rows[-3:] for f in r["flags"]]
    return {"label": label, "bias": bias, "bars": k, "price_move_atr": round(dp, 2), "delta_z": round(dz, 2),
            "buy_pct": round(buy / (buy + sell), 3) if (buy + sell) > 0 else None,
            "buy": round(buy, 2), "sell": round(sell, 2),
            "recent_flags": [{"code": f, "text": FLAGS[f]} for f in dict.fromkeys(recent)]}


def at_zone(rows: list[dict], st: dict | None, zones: list[dict], price: float, atr: float) -> dict | None:
    """The nearest zone price is in (or within 0.3 ATR of), and what the last 3 bars' flow says about it."""
    near = []
    for z in zones:
        top, bot = float(z["top"]), float(z["bottom"])
        dist = 0.0 if bot <= price <= top else min(abs(price - top), abs(price - bot))
        if dist <= 0.3 * atr:
            near.append((dist, z))
    if not near:
        return None
    near.sort(key=lambda x: x[0])
    z = near[0][1]
    side = z.get("side", "BOTH")
    want = BEAR if side == "SELL" else BULL if side == "BUY" else (BEAR if price >= (z["top"] + z["bottom"]) / 2 else BULL)
    against = BULL if want is BEAR else BEAR
    recent = [f for r in rows[-3:] for f in r["flags"]]
    pro = [f for f in dict.fromkeys(recent) if f in want]
    con = [f for f in dict.fromkeys(recent) if f in against]
    st_ok = st and st["bias"] == ("bear" if want is BEAR else "bull")
    if pro and not con:
        verdict = "order flow supports a rejection here"
    elif con and not pro:
        verdict = "order flow is still pushing through: wait"
    elif st_ok:
        verdict = "momentum is turning the zone's way; wait for the 15m confirmation"
    else:
        verdict = "no clear order-flow sign yet"
    # The rejection candle's own aggressive flow. On US Tech 100 (futures, Feb-Dec 2026) WICKWALL trades whose
    # confirmation candle had delta in the trade's direction made +0.30R (45 trades, 67% won) against -0.01R when it
    # pointed the other way; on gold it made no reliable difference. Shown as a check, not used as a rule.
    last = rows[-1] if rows else {}
    d = last.get("delta")
    candle = None
    if d is not None:
        with_ = (d < 0) if want is BEAR else (d > 0)
        who = "sellers hit the bid harder" if d < 0 else "buyers lifted the ask harder"
        candle = {"delta": d, "with": with_,
                  "text": f"Last candle: {who} ({d:+,.0f}): {'with' if with_ else 'against'} a move {'down' if want is BEAR else 'up'}"}
    return {"side": side, "top": z["top"], "bottom": z["bottom"], "label": z.get("method_label") or z.get("note") or "zone",
            "direction": "down" if want is BEAR else "up", "for": [{"code": f, "text": FLAGS[f]} for f in pro],
            "against": [{"code": f, "text": FLAGS[f]} for f in con], "verdict": verdict, "candle": candle}


def session_levels(symbol: str) -> dict | None:
    """Today's futures session levels (POC, value area, VWAP, large prints) in the broker's prices, from the live
    order-flow snapshot (gold and Nasdaq)."""
    try:
        from backend.orderflow.feed import read_snapshot
        snap = read_snapshot()
    except Exception:  # noqa: BLE001
        return None
    inst = lookup(symbol)
    if inst is None:
        return None
    for m in snap.get("markets") or []:
        if m.get("future") == inst.future:
            lv = m.get("cfd_levels") or {}
            fut = m.get("futures") or {}
            return {"poc": lv.get("poc"), "vah": lv.get("vah"), "val": lv.get("val"), "vwap": lv.get("vwap"),
                    "prev": lv.get("prev"), "big_prints": (lv.get("big_prints") or [])[-10:],
                    "session_delta": fut.get("delta"), "delta_30m": fut.get("delta_30m"), "updated": snap.get("updated")}
    return None


def live_lag(symbol: str) -> float | None:
    """Seconds since the newest streamed minute ended (None when nothing is streamed for it)."""
    if is_usdx(symbol):
        lags = [store.live_lag(f) for f, _, _ in DXY_LEGS]
        lags = [x for x in lags if x is not None]
        return max(lags) if lags else None
    inst = lookup(symbol)
    return store.live_lag(inst.future) if inst else None
