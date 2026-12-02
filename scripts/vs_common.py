"""
scripts/vs_common.py - shared pieces for the video-strategy study (scripts/video_strats.py):
data loading, indicators, swing/structure helpers, the trade simulator and the report metrics.

Simulator conventions (deliberately conservative):
  * MT5 bars are bid; a buy fills at ask (= bid + the bar's recorded spread), a sell is closed at ask.
  * Market orders fill at the NEXT bar's open. Limits fill when touched (at the better of the limit and the
    open if price gaps through). Stops fill at the worse of the stop and the open.
  * Within one bar the stop is checked before any target (a bar touching both is a loss); targets are not
    taken on the bar that filled a limit/stop order.
  * One position per symbol at a time; a signal that arrives while a trade is open is ignored.
  * R = profit / initial risk (entry to stop). Partial exits add their share.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SLIP = 0.5        # stop entries and stop-loss exits fill this many spreads worse than the level (slippage)
TF_SEC = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}


# ----------------------------------------------------------------------------------------------- data
def load(mt5, sym: str, tf: str, start: datetime, end: datetime):
    import asyncio
    from backend.mt5.data_fetcher import DataFetcher
    try:
        df = asyncio.run(DataFetcher.get_data_range(sym, tf, start, end))
    except Exception as e:  # noqa: BLE001
        print(f"  {sym} {tf}: no data ({type(e).__name__}: {str(e)[:80]})", flush=True)
        return None
    if df is None or len(df) < 300:
        return None
    info = mt5.symbol_info(sym)
    pt = float(info.point) if info else 0.0
    D = {"t": df["time"].to_numpy(np.int64), "o": df["open"].to_numpy(float), "h": df["high"].to_numpy(float),
         "l": df["low"].to_numpy(float), "c": df["close"].to_numpy(float),
         "sp": (df["spread"].to_numpy(float) * pt) if "spread" in df.columns else np.zeros(len(df)),
         "tf": tf, "sym": sym}
    D["atr"] = atr(D, 14)
    return D


# ----------------------------------------------------------------------------------------- indicators
def sma(x, n):
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        cs = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def ema(x, n):
    out = np.empty(len(x))
    a = 2.0 / (n + 1)
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def lwma(x, n):
    w = np.arange(1, n + 1, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        v = np.lib.stride_tricks.sliding_window_view(x, n)
        out[n - 1:] = v @ w / w.sum()
    return out


def rsi(c, n):
    d = np.diff(c, prepend=c[0])
    up, dn = np.maximum(d, 0), np.maximum(-d, 0)
    au, ad = np.empty(len(c)), np.empty(len(c))
    au[0], ad[0] = up[0], dn[0]
    for i in range(1, len(c)):
        au[i] = (au[i - 1] * (n - 1) + up[i]) / n
        ad[i] = (ad[i - 1] * (n - 1) + dn[i]) / n
    with np.errstate(divide="ignore", invalid="ignore"):
        r = 100 - 100 / (1 + au / ad)
    r[ad == 0] = 100.0
    r[(au == 0) & (ad == 0)] = 50.0
    return r


def stoch_rsi(c, n_rsi=14, n_st=14, k=3, d=3):
    r = rsi(c, n_rsi)
    lo = pd.Series(r).rolling(n_st).min().to_numpy()
    hi = pd.Series(r).rolling(n_st).max().to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        st = np.where(hi > lo, (r - lo) / (hi - lo) * 100, 50.0)
    K = sma(np.nan_to_num(st, nan=50.0), k)
    Dd = sma(np.nan_to_num(K, nan=50.0), d)
    return K, Dd


def atr(D, n=14):
    h, l_, c = D["h"], D["l"], D["c"]
    pc = np.roll(c, 1)
    pc[0] = c[0]
    tr = np.maximum(h - l_, np.maximum(abs(h - pc), abs(l_ - pc)))
    out = np.empty(len(tr))
    out[0] = tr[0]
    for i in range(1, len(tr)):
        out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


def awesome(D):
    m = (D["h"] + D["l"]) / 2
    return sma(m, 5) - sma(m, 34)


_MEMO: dict = {}


def pivots(h, l_, n):
    """Swing highs/lows with n bars each side. Returns arrays sh, sl (price or nan) indexed at the pivot bar;
    a pivot at bar p is only KNOWN at bar p+n."""
    N = len(h)
    sh = np.full(N, np.nan)
    sl = np.full(N, np.nan)
    if N < 2 * n + 1:
        return sh, sl
    wh = np.lib.stride_tricks.sliding_window_view(h, 2 * n + 1)
    wl = np.lib.stride_tricks.sliding_window_view(l_, 2 * n + 1)
    mid = np.arange(n, N - n)
    ish = wh.argmax(axis=1) == n
    isl = wl.argmin(axis=1) == n
    sh[mid[ish]] = h[mid[ish]]
    sl[mid[isl]] = l_[mid[isl]]
    return sh, sl


def structure_events(D, n):
    key = ("ev", D["sym"], D["tf"], len(D["c"]), n)
    if key not in _MEMO:
        _MEMO[key] = _structure_events(D, n)
    return _MEMO[key]


def _structure_events(D, n):
    """Break-of-structure events from confirmed pivots.
    Returns list of (i_break, dir, i_pivot_broken, leg_origin_index) in time order; dir +1 = close above the last
    confirmed swing high, -1 = close below the last confirmed swing low. leg_origin = the lowest low (for +1)
    / highest high (for -1) between the broken pivot and the break, i.e. where the breaking leg started."""
    h, l_, c = D["h"], D["l"], D["c"]
    sh, sl = pivots(h, l_, n)
    N = len(c)
    last_h = last_l = None          # (index, price) of the latest CONFIRMED pivot
    used_h = used_l = -1
    ev = []
    for i in range(N):
        p = i - n
        if p >= 0:
            if not np.isnan(sh[p]):
                last_h = (p, sh[p])
            if not np.isnan(sl[p]):
                last_l = (p, sl[p])
        if last_h and last_h[0] != used_h and c[i] > last_h[1]:
            a = last_h[0]
            o = a + int(np.argmin(l_[a:i + 1]))
            ev.append((i, 1, a, o))
            used_h = last_h[0]
        if last_l and last_l[0] != used_l and c[i] < last_l[1]:
            a = last_l[0]
            o = a + int(np.argmax(h[a:i + 1]))
            ev.append((i, -1, a, o))
            used_l = last_l[0]
    return ev


def trend_state(D, n):
    """+1/-1 per bar = direction of the latest break of structure (0 before the first)."""
    st = np.zeros(len(D["c"]), dtype=int)
    cur = 0
    ev = {i: d for i, d, _, _ in structure_events(D, n)}
    for i in range(len(st)):
        if i in ev:
            cur = ev[i]
        st[i] = cur
    return st


def htf_map(D_ltf, D_htf, arr_htf):
    """Value of a higher-timeframe series as known at each lower-timeframe bar: the last HTF bar that has CLOSED."""
    sec = TF_SEC[D_htf["tf"]]
    close_t = D_htf["t"] + sec
    idx = np.searchsorted(close_t, D_ltf["t"] + TF_SEC[D_ltf["tf"]], side="right") - 1
    out = np.zeros(len(D_ltf["t"]), dtype=arr_htf.dtype)
    ok = idx >= 0
    out[ok] = arr_htf[idx[ok]]
    return out


# ------------------------------------------------------------------------------------------ simulator
@dataclass
class Sig:
    i: int                  # bar on whose close the signal is known
    d: int                  # +1 buy, -1 sell
    kind: str               # "market" | "limit" | "stop"
    px: float = 0.0         # entry price for limit/stop
    sl: float = 0.0
    tp1: float | None = None
    tp2: float | None = None
    split: float = 1.0      # share closed at tp1 (1.0 = all)
    be: bool = False        # stop to entry after tp1
    expiry: int = 20        # bars a pending order stays live
    max_hold: int = 500
    tag: str = ""
    sl_from_fill: float | None = None     # stop distance measured from the actual fill (overrides sl)
    tp_r: tuple | None = None             # targets as R multiples from the fill (overrides tp1/tp2)
    gate: object = None                   # optional f(fill_bar, d) -> True/False/None checked at the fill (order flow)


def _conservative(ev):
    """When one bar reaches both a stop and a target (or, pending, both a stop-entry and the invalidation), the
    true order inside the bar is unknown: assume the worse one (filled, then stopped)."""
    names = [n for n, _ in ev]
    if any(n.startswith("sl") for n in names) and any(n.startswith(("tp", "fill")) for n in names):
        fills = [x for x in ev if x[0].startswith("fill")][:1]
        sls = [x for x in ev if x[0].startswith("sl")][:1]
        rest = [x for x in ev if not x[0].startswith(("fill", "sl"))]
        return fills + sls + rest
    return ev


def _crossings(o, h, l_, c, levels):
    """Order in which a bar's price path reaches each level. The path is open -> low -> high -> close for an up
    bar and open -> high -> low -> close for a down bar (the usual OHLC assumption). levels: {name: bid_price}.
    Returns [(name, at_open)] in path order, every crossing (a level can be crossed more than once)."""
    pts = (o, l_, h, c) if c >= o else (o, h, l_, c)
    ev = []
    for name, lv in levels.items():
        if lv is None:
            continue
        if o == lv:
            ev.append((0.0, name, True))
    for k in range(3):
        a, b = pts[k], pts[k + 1]
        lo, hi = min(a, b), max(a, b)
        for name, lv in levels.items():
            if lv is None or not (lo <= lv <= hi) or a == lv:
                continue
            frac = abs(lv - a) / (hi - lo) if hi > lo else 0.0
            ev.append((k + frac, name, False))
    for name, lv in levels.items():               # a level the bar OPENED beyond (gap) counts at the open
        if lv is None:
            continue
        if (name in ("fill_up", "tp_up", "sl_up") and o > lv) or (name in ("fill_dn", "tp_dn", "sl_dn") and o < lv):
            ev.append((-1.0, name, True))
    ev.sort()
    return [(n, at0) for _, n, at0 in ev]


def simulate(D, sigs, exit1=None, exit2=None):
    """Run signals through the bars. exit1/exit2: optional boolean arrays per bar meaning 'take target 1 / 2 at
    this bar's close' (indicator-based exits); either may be a (long_array, short_array) pair. Returns trades.

    Every bar is walked along its OHLC path (see _crossings), so a fill, stop and target inside the same bar happen
    in a definite order. Buy-side levels (a buy's entry, a sell's stop and target) are reached on the ask =
    bid + that bar's spread."""
    o, h, l_, c, sp, t = D["o"], D["h"], D["l"], D["c"], D["sp"], D["t"]
    N = len(c)
    out = []
    busy_until = -1
    for s in sorted(sigs, key=lambda x: x.i):
        if s.i <= busy_until or s.i + 1 >= N:
            continue
        d = s.d
        if s.gate is not None and s.kind != "limit":
            if not s.gate(s.i, d):                       # flow judged on the signal bar, known before the entry
                continue
        # ---- entry
        fill = E = None
        same_bar_ok = False                            # may targets/stops act in the fill bar after the fill?
        if s.kind == "market":
            fill = s.i + 1
            E = o[fill] + (sp[fill] if d > 0 else 0.0)
            same_bar_ok = True
        else:
            for j in range(s.i + 1, min(s.i + 1 + s.expiry, N)):
                cost = sp[j]
                # entry level on the bid path: a buy is filled on the ask, a sell on the bid
                lv = s.px - (cost if d > 0 else 0.0)
                inval = s.sl if d > 0 else s.sl - cost   # the idea is dead once the stop trades before the fill
                if s.kind == "limit":
                    levels = {("fill_dn" if d > 0 else "fill_up"): lv, ("sl_dn" if d > 0 else "sl_up"): inval}
                    evs = _crossings(o[j], h[j], l_[j], c[j], levels)
                else:
                    levels = {("fill_up" if d > 0 else "fill_dn"): lv, ("sl_dn" if d > 0 else "sl_up"): inval}
                    evs = _conservative(_crossings(o[j], h[j], l_[j], c[j], levels))
                dead = False
                for name, at0 in evs:
                    if name.startswith("sl"):
                        dead = True
                        break
                    if name.startswith("fill"):
                        fill = j
                        if at0:
                            E = o[j] + (cost if d > 0 else 0.0)     # gapped through: filled at the open
                        else:
                            E = s.px + (d * SLIP * cost if s.kind == "stop" else 0.0)
                        break
                if fill is not None or dead:
                    break
            if fill is None:
                continue
            if s.gate is not None and s.kind == "limit":
                # order-flow variant: the touch is only an alert; its bar's flow decides, entry at the next open
                if fill + 1 >= N or not s.gate(fill, d):
                    continue
                fill += 1
                E = o[fill] + (sp[fill] if d > 0 else 0.0)
                same_bar_ok = True
            else:
                same_bar_ok = s.kind == "stop"           # a stop fills on the way, the bar can carry on to a level
        x1 = exit1[0 if d > 0 else 1] if isinstance(exit1, tuple) else exit1
        x2 = exit2[0 if d > 0 else 1] if isinstance(exit2, tuple) else exit2
        sl = E - d * s.sl_from_fill if s.sl_from_fill else s.sl
        risk = (E - sl) * d
        if risk <= 0:
            continue
        tp1, tp2 = s.tp1, s.tp2
        if s.tp_r:
            tp1 = E + d * s.tp_r[0] * risk
            tp2 = E + d * s.tp_r[1] * risk if len(s.tp_r) > 1 and s.tp_r[1] else None
        if tp1 is not None and (tp1 - E) * d <= 0:
            tp1 = None
        if tp2 is not None and ((tp2 - E) * d <= 0 or tp1 is None or (tp2 - tp1) * d <= 0):
            tp2 = None
        split = s.split if (tp2 is not None or x2 is not None) else 1.0
        left, R, sl_cur, hit1 = 1.0, 0.0, sl, False
        j_end = min(fill + s.max_hold, N - 1)
        reason = "time"
        j = fill
        while j <= j_end and left > 1e-9:
            cost = sp[j]
            if j == fill and not same_bar_ok:
                # a limit filled in this bar: only the stop can still act in it (price kept going against us)
                if (d > 0 and l_[j] <= sl_cur) or (d < 0 and h[j] + cost >= sl_cur):
                    R += left * (sl_cur - d * SLIP * cost - E) * d / risk
                    left, reason = 0.0, "sl"
                    break
            else:
                adj = 0.0 if d > 0 else cost             # sell-side exits are bought back at the ask
                lv = {("sl_dn" if d > 0 else "sl_up"): sl_cur - adj}
                if not hit1 and tp1 is not None:
                    lv["tp_up" if d > 0 else "tp_dn"] = tp1 - adj
                elif hit1 and tp2 is not None:
                    lv["tp_up" if d > 0 else "tp_dn"] = tp2 - adj
                start_after_fill = (j == fill and s.kind == "stop")
                seen_fill = not start_after_fill
                if start_after_fill:
                    lv["fill_up" if d > 0 else "fill_dn"] = s.px - (cost if d > 0 else 0.0)
                done = False
                for name, at0 in _conservative(_crossings(o[j], h[j], l_[j], c[j], lv)):
                    if name.startswith("fill"):
                        seen_fill = True
                        continue
                    if not seen_fill:
                        continue
                    if name.startswith("sl"):
                        px = sl_cur - d * SLIP * cost
                        if at0 and j > fill:
                            px = min(sl_cur, o[j]) if d > 0 else max(sl_cur, o[j] + cost)
                        R += left * (px - E) * d / risk
                        reason = "be" if hit1 and abs(sl_cur - E) < 1e-12 else "sl"
                        left, done = 0.0, True
                        break
                    if name.startswith("tp"):
                        if not hit1:
                            part = split if tp2 is not None or x2 is not None else 1.0
                            R += part * (tp1 - E) * d / risk
                            left -= part
                            hit1 = True
                            if left <= 1e-9:
                                reason, done = "tp1", True
                                break
                            if s.be:
                                sl_cur = E                       # active from the next bar
                            break                                # tp2 is looked at from the next bar
                        else:
                            R += left * (tp2 - E) * d / risk
                            left, reason, done = 0.0, "tp2", True
                            break
                if done:
                    break
            if x1 is not None and not hit1 and x1[j] and j > fill:
                px = c[j] if d > 0 else c[j] + cost
                part = split if x2 is not None else 1.0
                R += part * (px - E) * d / risk
                left -= part
                hit1 = True
                if s.be:
                    sl_cur = E
                if left <= 1e-9:
                    reason = "x1"
                    break
            elif x2 is not None and hit1 and left > 1e-9 and x2[j] and j > fill:
                px = c[j] if d > 0 else c[j] + cost
                R += left * (px - E) * d / risk
                left, reason = 0.0, "x2"
                break
            j += 1
        if left > 1e-9:
            j = min(j, j_end)
            px = c[j] if d > 0 else c[j] + sp[j]
            R += left * (px - E) * d / risk
        out.append({"t": int(t[fill]), "d": d, "R": float(R), "why": reason, "bars": int(j - fill), "tag": s.tag})
        busy_until = j
    return out


# -------------------------------------------------------------------------------------------- metrics
def metrics(trades, split_t=None):
    def one(tr):
        if not tr:
            return {"n": 0}
        r = np.array([x["R"] for x in tr])
        eq = np.cumsum(r)
        dd = float(np.max(np.maximum.accumulate(np.insert(eq, 0, 0)) - np.insert(eq, 0, 0)))
        w = r > 0
        ws = ls = cw = cl = 0
        for x in w:
            cw, cl = (cw + 1, 0) if x else (0, cl + 1)
            ws, ls = max(ws, cw), max(ls, cl)
        gl = -r[~w].sum()
        return {"n": len(r), "wr": float(w.mean()), "R": float(r.sum()), "E": float(r.mean()),
                "pf": float(r[w].sum() / gl) if gl > 0 else 99.0, "dd": dd, "ws": ws, "ls": ls,
                "best": float(r.max()), "worst": float(r.min())}
    allm = one(trades)
    if split_t is None:
        return allm
    return allm, one([x for x in trades if x["t"] < split_t]), one([x for x in trades if x["t"] >= split_t])


def compound(trades, risk_pct):
    """Account growth multiple if every trade risked risk_pct of the running balance."""
    b = 1.0
    peak = 1.0
    mdd = 0.0
    for x in trades:
        b *= max(0.0, 1 + risk_pct / 100 * x["R"])
        peak = max(peak, b)
        mdd = max(mdd, 1 - b / peak if peak > 0 else 1)
        if b <= 0:
            break
    return b, mdd


def fmt(m):
    if not m or not m.get("n"):
        return "n   0"
    return (f"n {m['n']:4d} WR {m['wr']:4.0%} R {m['R']:+7.1f} E {m['E']:+.2f} PF {m['pf']:4.2f} "
            f"DD {m['dd']:5.1f}R streaks W{m['ws']}/L{m['ls']}")


# ------------------------------------------------------------------------------------------ order flow
FLOW_FUT = {"XAU": "GC.v.0", "TECH": "NQ.v.0", "NAS": "NQ.v.0", "US100": "NQ.v.0", "WALL": "YM.v.0", "US30": "YM.v.0"}


def flow_for(sym):
    u = sym.upper().replace(" ", "")
    fut = next((v for k, v in FLOW_FUT.items() if k in u), None)
    if not fut:
        return None
    fs = sorted((ROOT / "data" / "flow_windows" / fut).glob("*.parquet"))
    parts = [p for p in (pd.read_parquet(f) for f in fs) if len(p)]
    if not parts:
        return None
    F = pd.concat(parts)
    F = F[~F.index.duplicated(keep="last")].sort_index()
    idx = pd.to_datetime(F.index)
    F.index = ((idx - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)).astype(np.int64)
    return F


def flow_bars(D, F):
    """Per bar of D: total volume, delta (buy - sell), and absorption at the bar's extremes (aggressor share of
    the volume traded in the minute that made the bar's low / high). NaN where no flow minutes fall in the bar."""
    sec = TF_SEC[D["tf"]]
    N = len(D["t"])
    vol = np.full(N, np.nan)
    dl = np.full(N, np.nan)
    sell_at_lo = np.full(N, np.nan)
    buy_at_hi = np.full(N, np.nan)
    if F is None or not len(F):
        return {"vol": vol, "delta": dl, "sell_lo": sell_at_lo, "buy_hi": buy_at_hi}
    ft = F.index.to_numpy()
    b = np.searchsorted(D["t"], ft, side="right") - 1
    ok = (b >= 0) & (ft < D["t"][np.clip(b, 0, N - 1)] + sec)
    G = F[ok].assign(bar=b[ok])
    g = G.groupby("bar")
    v = g["volume"].sum()
    vol[v.index] = v.values
    dd = g["buy"].sum() - g["sell"].sum()
    dl[dd.index] = dd.values
    il = g["low"].idxmin()
    ih = g["high"].idxmax()
    rl = G.loc[il.values]
    rh = G.loc[ih.values]
    with np.errstate(divide="ignore", invalid="ignore"):
        sell_at_lo[il.index] = np.where(rl["vol_lo"] > 0, rl["sell_lo"] / rl["vol_lo"], np.nan)
        buy_at_hi[ih.index] = np.where(rh["vol_hi"] > 0, rh["buy_hi"] / rh["vol_hi"], np.nan)
    return {"vol": vol, "delta": dl, "sell_lo": sell_at_lo, "buy_hi": buy_at_hi}


def flow_ok(FB, i, d, mode):
    """Order-flow filter at signal bar i for direction d.
    'delta':  the bar's delta agrees with d by >= 10% of its volume.
    'absorb': the opposing aggressors did >= 60% of the volume at the bar's adverse extreme (sellers hitting the
              low of a buy-signal bar) - they hit, price held.
    'any':    either. Returns None when the bar has no flow data (the trade is then not counted for that variant)."""
    v = FB["vol"][i]
    if not np.isfinite(v) or v <= 0:
        return None
    dlt = FB["delta"][i] / v
    ab = FB["sell_lo"][i] if d > 0 else FB["buy_hi"][i]
    ok_d = dlt * d >= 0.10
    ok_a = np.isfinite(ab) and ab >= 0.60
    return {"delta": ok_d, "absorb": ok_a, "any": ok_d or ok_a}[mode]
