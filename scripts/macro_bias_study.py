"""
scripts/macro_bias_study.py - does yesterday's macro picture (real yields, nominal yields, inflation
expectations, the dollar, VIX) call today's direction in gold and the US indices, and can tight
intraday entries in that direction make money after costs?

    scripts/r.sh demo macro_bias_study.py [--symbols XAUUSD,"US Tech 100","Wall Street 30"]

Data:
  * FRED daily series (free, fetched with curl): DFII10 10-year real yield, DGS10 10-year yield,
    T10YIE 10-year breakeven inflation, VIXCLS. The value dated D-1 is the latest one known at the
    start of day D (Treasury/CBOE publish after the close), so day D uses values up to D-1 only.
  * The dollar: EURUSD's own close up to D-1 (dollar weaker = EURUSD up).
  * Prices: the app's backtest bars (Databento futures matched to Deriv, true UTC, Deriv spread).
Session: 09:30-16:00 New York time, every symbol.

Part 1 - predictive power: for each driver and look-back N, the share of sessions whose direction
matched the driver's call, and the average session move in daily-ATR units, first 60% vs the rest.
Part 2 - trades: in the called direction only, entry at the open or on a pullback of p x ATR, stop
s x ATR, target t x ATR or the close; fitted on the first 60% of days, judged on the rest.
"""
from __future__ import annotations

import argparse
import io
import itertools
import subprocess
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ET = ZoneInfo("America/New_York")
CACHE = ROOT / "data" / "fred"

FRED = ["DFII10", "DGS10", "T10YIE", "VIXCLS"]


def fred(series: str, start: str) -> pd.Series:
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"{series}.csv"
    if not f.exists() or (datetime.now().timestamp() - f.stat().st_mtime) > 6 * 3600:
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}"
        txt = subprocess.run(["curl", "-4", "-s", "--max-time", "60", url], capture_output=True, text=True).stdout
        if "DATE" not in txt.upper()[:40]:
            raise SystemExit(f"FRED {series}: unexpected reply: {txt[:200]!r}")
        f.write_text(txt)
    df = pd.read_csv(f)
    df.columns = ["date", "v"]
    df["date"] = pd.to_datetime(df["date"]).dt.date
    df["v"] = pd.to_numeric(df["v"], errors="coerce")
    return df.dropna().set_index("date")["v"]


def bars(sym, start, end):
    import asyncio
    from backend.mt5.data_fetcher import DataFetcher
    df = asyncio.run(DataFetcher.get_data_range(sym, "M1", start, end))
    return df


def sessions(df, point):
    """One row per New York session: index range into the M1 arrays, open, close, high, low."""
    t = df["time"].to_numpy(np.int64)
    out = []
    days = sorted({datetime.fromtimestamp(x, timezone.utc).astimezone(ET).date() for x in t[:: 60]})
    for d in days:
        if d.weekday() >= 5:
            continue
        a = int(datetime.combine(d, time(9, 30), tzinfo=ET).timestamp())
        b = int(datetime.combine(d, time(16, 0), tzinfo=ET).timestamp())
        i, j = np.searchsorted(t, a), np.searchsorted(t, b)
        if j - i < 300:
            continue
        out.append({"day": d, "i": int(i), "j": int(j)})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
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
    pre = (start - timedelta(days=60)).date().isoformat()

    drv = {s: fred(s, pre) for s in FRED}
    eu = bars("EURUSD", start - timedelta(days=45), end)
    eu_d = eu.assign(day=[datetime.fromtimestamp(x, timezone.utc).astimezone(ET).date() for x in eu["time"]])
    drv["EURUSD"] = eu_d[eu_d["time"].map(lambda x: datetime.fromtimestamp(x, timezone.utc).astimezone(ET).time()
                                         <= time(16, 0))].groupby("day")["close"].last()
    for k, v in drv.items():
        print(f"{k}: {len(v)} days, last {v.index.max()} = {v.iloc[-1]:.4g}", flush=True)

    # sign each driver so that +1 = "risk-on / bullish gold or indices", as theory says per symbol
    #   gold: falling real yields, falling nominal yields, rising breakevens, weaker dollar, rising VIX (haven)
    #   indices: falling yields (real and nominal), weaker dollar, falling VIX
    theory = {
        "gold": {"DFII10": -1, "DGS10": -1, "T10YIE": +1, "EURUSD": +1, "VIXCLS": +1},
        "index": {"DFII10": -1, "DGS10": -1, "T10YIE": +1, "EURUSD": +1, "VIXCLS": -1},
    }

    def call(series, d, n):
        """Change of a driver over the n observations ending before day d (only data known at d's start)."""
        s = series[series.index < d]
        if len(s) <= n:
            return None
        return float(s.iloc[-1] - s.iloc[-1 - n])

    for sym in [x.strip() for x in a.symbols.split(",") if x.strip()]:
        df = bars(sym, start - timedelta(days=30), end)
        info = mt5.symbol_info(sym)
        pt = float(info.point) if info else 0.0
        o, h, l_, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        sp = df["spread"].to_numpy(float) * pt if "spread" in df.columns else np.zeros(len(df))
        S = sessions(df, pt)
        rngs = [h[x["i"]:x["j"]].max() - l_[x["i"]:x["j"]].min() for x in S]
        for k, x in enumerate(S):
            x["atr"] = float(np.mean(rngs[max(0, k - 14):k])) if k >= 5 else None
            x["ret"] = c[x["j"] - 1] - o[x["i"]]
        S = [x for x in S if x["atr"] and x["day"] >= start.date()]
        cut = S[int(len(S) * a.train)]["day"]
        kind = "gold" if "XAU" in sym.upper() else "index"
        print(f"\n######## {sym}: {len(S)} sessions, train before {cut}, median session range "
              f"{np.median([x['atr'] for x in S]):.4g}, median spread {np.median(sp):.3g}", flush=True)

        print("  Part 1 - does the driver call the session? (hit rate, mean session move in ATR)  train | test",
              flush=True)
        signals = {}
        for name in list(theory[kind]):
            for n in (1, 3, 5, 10, 20):
                sig = {}
                for x in S:
                    v = call(drv[name], x["day"], n)
                    if v is not None and v != 0:
                        sig[x["day"]] = int(np.sign(v)) * theory[kind][name]
                signals[(name, n)] = sig
        # combined: majority of the five drivers at the same look-back
        for n in (1, 3, 5, 10, 20):
            sig = {}
            for x in S:
                votes = [signals[(nm, n)].get(x["day"], 0) for nm in theory[kind]]
                s = sum(votes)
                if abs(s) >= 3:
                    sig[x["day"]] = int(np.sign(s))
            signals[("ALL>=3", n)] = sig
        signals[("LONG", 0)] = {x["day"]: 1 for x in S}       # control: buy every session
        signals[("SHORT", 0)] = {x["day"]: -1 for x in S}     # control: sell every session
        p1 = []
        for key, sig in signals.items():
            row = []
            for part in (lambda x: x["day"] < cut, lambda x: x["day"] >= cut):
                xs = [(sig[x["day"]] * x["ret"] / x["atr"]) for x in S if part(x) and x["day"] in sig]
                row.append((len(xs), float(np.mean([v > 0 for v in xs])) if xs else 0,
                            float(np.mean(xs)) if xs else 0))
            p1.append((key, row))
        for key, (tr, te) in p1:
            flag = "  <- holds" if tr[2] > 0.03 and te[2] > 0.03 and tr[0] >= 40 else ""
            sg = signals[key]
            longs = sum(1 for v in sg.values() if v > 0) / max(1, len(sg))
            print(f"  {key[0]:7s} {key[1]:2d}d long {longs:4.0%}  n {tr[0]:3d} hit {tr[1]:4.0%} {tr[2]:+.3f} | "
                  f"n {te[0]:3d} hit {te[1]:4.0%} {te[2]:+.3f}{flag}", flush=True)

        print("  Part 2 - trades in the called direction (signal, entry pullback p, stop s, target t; ATR units)",
              flush=True)
        res = []
        for key, sig in signals.items():
            for p, s_, t_ in itertools.product((0, 0.1, 0.2, 0.3), (0.1, 0.15, 0.25), (0.25, 0.5, 1.0, 0)):
                tr, te = [], []
                for x in S:
                    d = sig.get(x["day"])
                    if not d:
                        continue
                    r = trade(o, h, l_, c, sp, x, d, p, s_, t_)
                    if r is not None:
                        (tr if x["day"] < cut else te).append(r)
                res.append((key, (p, s_, t_), tr, te))
        ok = [x for x in res if len(x[2]) >= 30]
        ok.sort(key=lambda x: -np.mean(x[2]))
        for key, g, tr, te in ok[:12]:
            print(f"  {key[0]:7s}{key[1]:2d}d p{g[0]:.2f} s{g[1]:.2f} t{g[2]:.2f}  TRAIN {st(tr)} | TEST {st(te)}",
                  flush=True)
        hw = [x for x in ok if np.mean([v > 0 for v in x[2]]) >= 0.65]
        hw.sort(key=lambda x: -np.mean(x[2]))
        print("  -- train win rate >= 65%:", flush=True)
        for key, g, tr, te in hw[:6]:
            print(f"  {key[0]:7s}{key[1]:2d}d p{g[0]:.2f} s{g[1]:.2f} t{g[2]:.2f}  TRAIN {st(tr)} | TEST {st(te)}",
                  flush=True)
        both = sum(1 for x in ok if np.mean(x[2]) > 0 and len(x[3]) >= 15 and np.mean(x[3]) > 0)
        print(f"  {len(ok)} settings with 30+ train trades: {sum(1 for x in ok if np.mean(x[2]) > 0)} positive on "
              f"train, {both} positive on both", flush=True)
    return 0


def trade(o, h, l_, c, sp, x, d, p, s_, t_):
    """One session, direction d. Entry at the open (p=0) or a limit p x ATR against d before 12:00 ET;
    stop s x ATR, target t x ATR (0 = hold to the close). Net R incl. spread."""
    i, j, atr = x["i"], x["j"], x["atr"]
    O = o[i]
    if p == 0:
        E, fill = O + (sp[i] if d > 0 else 0.0), i
    else:
        E = O - d * p * atr
        fill = None
        for k in range(i, min(i + 150, j)):
            if (d > 0 and l_[k] + sp[k] <= E) or (d < 0 and h[k] >= E):
                fill = k
                break
        if fill is None:
            return None
    risk = s_ * atr
    SL = E - d * risk
    TP = E + d * t_ * atr if t_ else None
    for k in range(fill, j):
        cost = sp[k]
        if (d > 0 and l_[k] <= SL) or (d < 0 and h[k] + cost >= SL):
            px = (min(SL, o[k]) if d > 0 else max(SL, o[k] + cost)) if k > fill else SL
            return (px - E) * d / risk
        if TP is not None and k > fill and ((d > 0 and h[k] >= TP) or (d < 0 and l_[k] + cost <= TP)):
            return (TP - E) * d / risk
    px = c[j - 1] if d > 0 else c[j - 1] + sp[j - 1]
    return (px - E) * d / risk


def st(rs):
    if not rs:
        return "n   0"
    w = [v for v in rs if v > 0]
    lo = -sum(v for v in rs if v <= 0)
    return (f"n {len(rs):3d} WR {len(w) / len(rs):4.0%} PF {(sum(w) / lo) if lo > 0 else 99:5.2f} "
            f"E {np.mean(rs):+.3f}R tot {sum(rs):+6.1f}R")


if __name__ == "__main__":
    raise SystemExit(main())
