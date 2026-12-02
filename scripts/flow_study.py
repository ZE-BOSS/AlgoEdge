"""
scripts/flow_study.py - the release and daily-bias ideas again, with order flow: delta confirmation and
absorption entries with the stop just beyond the absorbing minute. Needs scripts/flow_fetch.py first.

    scripts/r.sh demo flow_study.py [--part releases,bias] [--symbols XAUUSD,"US Tech 100","Wall Street 30"]

Order flow comes from the futures (GC, NQ, YM: who hit whom, minute by minute, and how much traded at
each minute's high and low); prices, spreads and fills from the app's Deriv-matched bars.

ABSORPTION at minute j against direction d (d = the side we want to take):
  volume >= v x the hour-before average, the aggressors pushing against us did the work at the extreme
  (for a long: >= 60% of the volume at the minute's low was sellers hitting bids, and that low-volume is
  >= 20% of the minute), yet the minute closed in our half of its range (they hit, price did not go).
  Entry: next minute's open. Stop: beyond the absorbing minute's extreme plus `b` x its range. Target: t x risk.
Each rule is run WITH the flow condition and with the price-only version of the same pattern, so the
difference is what the order flow adds. Fitted on the first 60% of the year, judged on the rest.
"""
from __future__ import annotations

import argparse
import itertools
import sys
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
FW = ROOT / "data" / "flow_windows"
FL = [("ext", 1.5, 0.0), ("ext", 1.0, 0.0), ("delta", 1.0, 0.1), ("delta", 1.0, 0.2), ("delta", 2.0, 0.1)]
FUT = {"XAU": "GC.v.0", "TECH": "NQ.v.0", "NAS": "NQ.v.0", "WALL": "YM.v.0", "US30": "YM.v.0"}


def future_of(sym):
    u = sym.upper().replace(" ", "")
    for k, v in FUT.items():
        if k in u:
            return v
    return None


def load_flow(fut):
    fs = sorted((FW / fut).glob("*.parquet"))
    parts = [pd.read_parquet(f) for f in fs]
    parts = [p for p in parts if len(p)]
    if not parts:
        return None
    df = pd.concat(parts)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    idx = pd.to_datetime(df.index)
    df.index = ((idx - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)).astype(np.int64)
    return df


def deriv(mt5, sym, start, end):
    from macro_bias_study import bars
    df = bars(sym, start, end)
    info = mt5.symbol_info(sym)
    pt = float(info.point) if info else 0.0
    return {"t": df["time"].to_numpy(np.int64), "o": df["open"].to_numpy(float), "h": df["high"].to_numpy(float),
            "l": df["low"].to_numpy(float), "c": df["close"].to_numpy(float),
            "sp": (df["spread"].to_numpy(float) * pt) if "spread" in df.columns else np.zeros(len(df))}


def run_trade(D, j, d, SL, t_mult, end):
    """Market entry at bar j's open in direction d, stop SL, target t_mult x risk (0 = hold to `end`)."""
    o, h, l_, c, sp = D["o"], D["h"], D["l"], D["c"], D["sp"]
    n = len(c)
    if j >= n:
        return None
    E = o[j] + (sp[j] if d > 0 else 0.0)
    risk = (E - SL) * d
    if risk <= 0:
        return None
    TP = E + d * t_mult * risk if t_mult else None
    for k in range(j, min(end, n)):
        cost = sp[k]
        if (d > 0 and l_[k] <= SL) or (d < 0 and h[k] + cost >= SL):
            px = (min(SL, o[k]) if d > 0 else max(SL, o[k] + cost)) if k > j else SL
            return (px - E) * d / risk
        if TP is not None and ((d > 0 and h[k] >= TP) or (d < 0 and l_[k] + cost <= TP)):
            return (TP - E) * d / risk
    k = min(end, n) - 1
    px = c[k] if d > 0 else c[k] + sp[k]
    return (px - E) * d / risk


def absorbs(F, ep, d, base_vol, v, use_flow, how="ext", q=0.15):
    """Is the futures minute at epoch `ep` an absorption in favour of direction d?
    how='ext':   heavy aggression AT the minute's extreme against d (>= 20% of the minute's volume traded within
                 a tick of that extreme, >= 60% of it by the aggressors against us) and the minute closed in our half.
    how='delta': the whole minute's delta ran against d by >= q of its volume, yet it closed in our half."""
    if ep not in F.index:
        return False
    r = F.loc[ep]
    rng = r["high"] - r["low"]
    if rng <= 0:
        return False
    pos = (r["close"] - r["low"]) / rng
    if (d > 0 and pos < 0.5) or (d < 0 and pos > 0.5):
        return False
    if not use_flow:
        return True
    if r["volume"] < v * base_vol:
        return False
    if how == "delta":
        dl = (r["buy"] - r["sell"]) / r["volume"] if r["volume"] > 0 else 0.0
        return dl <= -q if d > 0 else dl >= q
    if d > 0:
        ext, agg = r["vol_lo"], r["sell_lo"]
    else:
        ext, agg = r["vol_hi"], r["buy_hi"]
    return ext >= 0.2 * r["volume"] and agg >= 0.6 * ext


def sanity(F, name):
    """If 'buy' really is buyer-initiated, minute delta and minute return move together."""
    ret = (F["close"] - F["open"]).to_numpy(float)
    dl = (F["buy"] - F["sell"]).to_numpy(float)
    ok = np.isfinite(ret) & np.isfinite(dl)
    cor = float(np.corrcoef(ret[ok], dl[ok])[0, 1]) if ok.sum() > 10 else float("nan")
    ts = pd.to_datetime(F.index[[0, -1]], unit="s")
    print(f"  flow {name}: {len(F):,} minutes {ts[0]} .. {ts[1]}, corr(delta, minute return) {cor:+.2f}, "
          f"median volume {F['volume'].median():.0f}", flush=True)


def stats(rs):
    if not rs:
        return "n   0"
    w = [x for x in rs if x > 0]
    lo = -sum(x for x in rs if x <= 0)
    return (f"n {len(rs):3d} WR {len(w) / len(rs):4.0%} PF {(sum(w) / lo) if lo > 0 else 99:5.2f} "
            f"E {np.mean(rs):+.3f}R tot {sum(rs):+6.1f}R")


def report(title, res, min_n=20):
    ok = [x for x in res if len(x[1]) >= min_n]
    ok.sort(key=lambda x: -np.mean(x[1]))
    print(f"\n  {title}", flush=True)
    for g, tr, te in ok[:8]:
        print(f"    {str(g):70s} TRAIN {stats(tr)} | TEST {stats(te)}", flush=True)
    hw = sorted([x for x in ok if np.mean([r > 0 for r in x[1]]) >= 0.65], key=lambda x: -np.mean(x[1]))
    for g, tr, te in hw[:3]:
        print(f"    WR65 {str(g):53s} TRAIN {stats(tr)} | TEST {stats(te)}", flush=True)
    both = sum(1 for x in ok if np.mean(x[1]) > 0 and len(x[2]) >= 10 and np.mean(x[2]) > 0)
    pooled = [r for x in ok for r in x[2]]
    print(f"    {len(ok)} settings: {sum(1 for x in ok if np.mean(x[1]) > 0)} positive on train, {both} on both",
          flush=True)


def part_releases(mt5, syms, start, end, cut_frac):
    from backend.strategies.macro.calendar import events
    ev = events(start, end)
    cut = ev[int(len(ev) * cut_frac)]["epoch"]
    for sym in syms:
        F = load_flow(future_of(sym))
        if F is None:
            print(f"{sym}: no flow on disk - run flow_fetch.py", flush=True)
            continue
        D = deriv(mt5, sym, start - timedelta(days=1), end)
        t = D["t"]
        sanity(F, future_of(sym))
        print(f"\n######## releases, {sym}: {len(F):,} flow minutes, train before "
              f"{datetime.fromtimestamp(cut, timezone.utc):%Y-%m-%d}", flush=True)
        res = {"absorb": [], "price-only": [], "cont+delta": [], "cont, no delta": []}
        for w, k, v, b, tm, mode in itertools.product((1, 2, 3), (3.0, 5.0), FL, (0.0, 0.25),
                                                      (1.0, 2.0, 3.0, 0), ("fade", "cont")):
            for use_flow in ((True, False) if v == FL[0] else (True,)):
                tr, te = [], []
                for e in ev:
                    T = e["epoch"]
                    i0 = int(np.searchsorted(t, T))
                    if i0 < 60 or i0 >= len(t) or t[i0] != T:
                        continue
                    pre_rng = float(np.mean(D["h"][i0 - 60:i0] - D["l"][i0 - 60:i0]))
                    last = i0 + w - 1
                    di = 1.0 if D["c"][last] > D["o"][i0] else -1.0
                    size = (D["h"][i0:last + 1].max() - D["o"][i0]) if di > 0 else (D["o"][i0] - D["l"][i0:last + 1].min())
                    if pre_rng <= 0 or size < k * pre_rng:
                        continue
                    pre = F.loc[(F.index >= T - 3600) & (F.index < T)]
                    base = float(pre["volume"].mean()) if len(pre) else 0.0
                    if base <= 0:
                        continue
                    d = -di if mode == "fade" else di
                    r = None
                    for j in range(last + 1, min(last + 31, len(t) - 1)):
                        if mode == "cont" and ((di > 0 and D["l"][j] > D["l"][j - 1]) or
                                               (di < 0 and D["h"][j] < D["h"][j - 1])):
                            continue            # continuation: only a minute that pulled back
                        if mode == "fade" and ((di > 0 and D["h"][j] < D["h"][i0:j].max()) or
                                               (di < 0 and D["l"][j] > D["l"][i0:j].min())):
                            continue            # fade: only a minute that retested the extreme
                        if absorbs(F, int(t[j]), d, base, v[1], use_flow, v[0], v[2]):
                            mr = D["h"][j] - D["l"][j]
                            SL = (D["l"][j] - b * mr) if d > 0 else (D["h"][j] + D["sp"][j] + b * mr)
                            r = run_trade(D, j + 1, d, SL, tm, j + 1 + 240)
                            break
                    if r is not None:
                        (tr if T < cut else te).append(r)
                key = ("absorb" if use_flow else "price-only") if mode == "fade" else \
                      ("cont+delta" if use_flow else "cont, no delta")
                res[key].append(((w, k, v, b, tm), tr, te))
        report("FADE the spike on ABSORPTION at the extreme (w, k, v, buffer b, target t)", res["absorb"], 8)
        report("  same pattern, price only", res["price-only"], 8)
        report("WITH the move, enter on ABSORPTION in the pullback", res["cont+delta"], 8)
        report("  same pattern, price only", res["cont, no delta"], 8)


def part_bias(mt5, syms, start, end, cut_frac):
    from macro_bias_study import FRED, fred, bars
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
    pre = (start - timedelta(days=60)).date().isoformat()
    drv = {s: fred(s, pre) for s in FRED}
    eu = bars("EURUSD", start - timedelta(days=45), end)
    eud = eu.assign(day=[datetime.fromtimestamp(x, timezone.utc).astimezone(ET).date() for x in eu["time"]])
    drv["EURUSD"] = eud.groupby("day")["close"].last()
    theory = {"gold": {"DFII10": -1, "DGS10": -1, "T10YIE": +1, "EURUSD": +1, "VIXCLS": +1},
              "index": {"DFII10": -1, "DGS10": -1, "T10YIE": +1, "EURUSD": +1, "VIXCLS": -1}}

    def chg(series, d, n):
        s = series[series.index < d]
        return float(s.iloc[-1] - s.iloc[-1 - n]) if len(s) > n else None

    for sym in syms:
        F = load_flow(future_of(sym))
        if F is None:
            print(f"{sym}: no flow on disk - run flow_fetch.py", flush=True)
            continue
        D = deriv(mt5, sym, start - timedelta(days=1), end)
        t = D["t"]
        sanity(F, future_of(sym))
        kind = "gold" if "XAU" in sym.upper() else "index"
        days = sorted({datetime.fromtimestamp(x, timezone.utc).astimezone(ET).date() for x in t[::60]})
        days = [d for d in days if d.weekday() < 5 and d >= start.date()]
        cut = days[int(len(days) * cut_frac)]
        sig = {}
        for n in (3, 5, 10, 20):
            for d in days:
                votes = []
                for nm, sgn in theory[kind].items():
                    c_ = chg(drv[nm], d, n)
                    votes.append(int(np.sign(c_)) * sgn if c_ else 0)
                s = sum(votes)
                sig.setdefault(("ALL>=3", n), {})[d] = int(np.sign(s)) if abs(s) >= 3 else 0
                for nm in ("DFII10", "EURUSD", "T10YIE", "VIXCLS"):
                    c_ = chg(drv[nm], d, n)
                    sig.setdefault((nm, n), {})[d] = int(np.sign(c_)) * theory[kind][nm] if c_ else 0
        sig[("ALWAYS LONG", 0)] = {d: 1 for d in days}
        print(f"\n######## daily bias + morning absorption, {sym}: {len(days)} days, train before {cut}", flush=True)
        for key, sg in sig.items():
            res_f, res_p = [], []
            for v, b, tm in itertools.product(FL, (0.0, 0.25), (1.0, 2.0, 3.0, 0)):
                for use_flow in ((True, False) if v == FL[0] else (True,)):
                    tr, te = [], []
                    for day in days:
                        d = sg.get(day, 0)
                        if not d:
                            continue
                        a = int(datetime.combine(day, time(9, 35), tzinfo=ET).timestamp())
                        z = int(datetime.combine(day, time(11, 30), tzinfo=ET).timestamp())
                        cl = int(datetime.combine(day, time(16, 0), tzinfo=ET).timestamp())
                        i, j_end, i_cl = (int(np.searchsorted(t, x)) for x in (a, z, cl))
                        if j_end - i < 60:
                            continue
                        win = F.loc[(F.index >= a - 1800) & (F.index < a)]
                        base = float(win["volume"].mean()) if len(win) else 0.0
                        if base <= 0:
                            continue
                        r = None
                        for j in range(i + 15, j_end):
                            # a pullback minute: a new 15-minute extreme against our direction
                            if d > 0 and D["l"][j] > D["l"][j - 15:j].min():
                                continue
                            if d < 0 and D["h"][j] < D["h"][j - 15:j].max():
                                continue
                            if absorbs(F, int(t[j]), d, base, v[1], use_flow, v[0], v[2]):
                                mr = D["h"][j] - D["l"][j]
                                SL = (D["l"][j] - b * mr) if d > 0 else (D["h"][j] + D["sp"][j] + b * mr)
                                r = run_trade(D, j + 1, d, SL, tm, i_cl)
                                break
                        if r is not None:
                            (tr if day < cut else te).append(r)
                    (res_f if use_flow else res_p).append(((key, v, b, tm), tr, te))
            if key[0] in ("ALL>=3", "ALWAYS LONG") or key[1] in (3, 20):
                report(f"{key[0]} {key[1]}d bias, absorption entry", res_f, 10)
                report(f"{key[0]} {key[1]}d bias, price-only entry", res_p, 10)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", default="releases,bias")
    ap.add_argument("--symbols", default="XAUUSD,US Tech 100,Wall Street 30")
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default="2026-12-01")
    ap.add_argument("--train", type=float, default=0.6)
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    start = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc)
    syms = [x.strip() for x in a.symbols.split(",") if x.strip()]
    parts = {x.strip() for x in a.part.split(",")}
    if "releases" in parts:
        part_releases(mt5, syms, start, end, a.train)
    if "bias" in parts:
        part_bias(mt5, syms, start, end, a.train)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
