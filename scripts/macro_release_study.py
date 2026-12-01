"""
scripts/macro_release_study.py - trade the priced surprise of US data releases, entering on the pullback.

    scripts/r.sh demo macro_release_study.py [--symbols XAUUSD,"US Tech 100"] [--start 2026-01-01] [--end 2026-11-30]

Rule (all prices from Deriv M1 bars; the release calendar is backend/strategies/macro/calendar.py):
  1. At a release minute T, the IMPULSE is the first `w` minutes: origin O = open of T, direction d = sign of
     close(T+w-1) - O, extreme X = the furthest price reached in those minutes, size = |X - O|.
  2. Trade only a real surprise: size >= k x the average 1-minute range of the hour before.
  3. ENTRY: a limit at the pullback E = X - d * r * size (r of the impulse given back), live for `m` minutes.
  4. STOP at the `s` retracement (X - d * s * size, s > r), so the stop is (s - r) x size - far tighter than
     a stop beyond the whole impulse.
  5. TARGET: back to the extreme X, or n x the stop distance; anything open after `H` minutes is closed.
Costs: the spread each bar recorded is paid (buys fill at the ask, sells exit at the ask); a stop that the
bar opens beyond fills at the open; a bar that touches both stop and target counts as the stop.
Fitted on the first 60% of the events, judged on the rest.
"""
from __future__ import annotations

import argparse
import itertools
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load(mt5, sym, start, end):
    """The app's own backtest data path: Databento futures minutes (basis-adjusted to the broker's price,
    the broker's recorded spread mapped on) where the symbol is mapped, else MT5; times in true UTC."""
    import asyncio
    from backend.mt5.data_fetcher import DataFetcher
    df = asyncio.run(DataFetcher.get_data_range(sym, "M1", start, end))
    if df is None or not len(df):
        return None
    info = mt5.symbol_info(sym)
    pt = float(info.point) if info else 0.0
    sp = df["spread"].astype(float).to_numpy() * pt if "spread" in df.columns else np.zeros(len(df))
    return {"t": df["time"].astype(np.int64).to_numpy(), "o": df["open"].astype(float).to_numpy(),
            "h": df["high"].astype(float).to_numpy(), "l": df["low"].astype(float).to_numpy(),
            "c": df["close"].astype(float).to_numpy(), "sp": sp}


def one(D, i0, w, k, r, s, tp, m, H):
    """One event, one setting -> R (net) or None (no trade)."""
    o, h, l_, c, sp, t = D["o"], D["h"], D["l"], D["c"], D["sp"], D["t"]
    n = len(c)
    if i0 < 60 or i0 + w + m + 2 >= n:
        return None
    pre = np.mean(h[i0 - 60:i0] - l_[i0 - 60:i0])
    O = o[i0]
    last = i0 + w - 1
    d = 1.0 if c[last] > O else -1.0
    X = h[i0:last + 1].max() if d > 0 else l_[i0:last + 1].min()
    size = abs(X - O)
    if pre <= 0 or size < k * pre:
        return None
    E = X - d * r * size
    SL = X - d * s * size
    risk = abs(E - SL)
    if risk <= 0:
        return None
    TP = X if tp == "X" else E + d * tp * risk
    if (TP - E) * d <= 0:
        return None
    fill = None
    for j in range(last + 1, min(last + 1 + m, n)):
        if d > 0 and l_[j] + sp[j] <= E:
            fill = j
            break
        if d < 0 and h[j] >= E:
            fill = j
            break
        # the move ran on to the target without a pullback: no trade
        if (d > 0 and h[j] >= TP) or (d < 0 and l_[j] + sp[j] <= TP):
            return None
    if fill is None:
        return None
    for j in range(fill, min(fill + H, n)):
        cost = sp[j]
        hit_s = (l_[j] <= SL) if d > 0 else (h[j] + cost >= SL)
        hit_t = (h[j] >= TP) if d > 0 else (l_[j] + cost <= TP)
        if hit_s:
            px = min(SL, o[j]) if (d > 0 and j > fill) else (max(SL, o[j] + cost) if (d < 0 and j > fill) else SL)
            return (px - E) * d / risk
        if hit_t and j > fill:
            return (TP - E) * d / risk
    j = min(fill + H, n) - 1
    px = c[j] if d > 0 else c[j] + sp[j]
    return (px - E) * d / risk


def summarize(rs):
    if not rs:
        return dict(n=0, wr=0, pf=0, e=0, tot=0, ls=0)
    w = [x for x in rs if x > 0]
    lo = [x for x in rs if x <= 0]
    ls = cur = 0
    for x in rs:
        cur = cur + 1 if x <= 0 else 0
        ls = max(ls, cur)
    return dict(n=len(rs), wr=len(w) / len(rs), pf=(sum(w) / -sum(lo)) if lo and sum(lo) < 0 else 99.0,
                e=float(np.mean(rs)), tot=float(sum(rs)), ls=ls)


def fmt(x):
    return (f"n {x['n']:3d} WR {x['wr']:4.0%} PF {x['pf']:5.2f} E {x['e']:+.3f}R tot {x['tot']:+6.1f}R "
            f"Lstk {x['ls']}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="XAUUSD,US Tech 100,Wall Street 30")
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default="2026-12-01")
    ap.add_argument("--train", type=float, default=0.6)
    ap.add_argument("--top", type=int, default=12)
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    from backend.strategies.macro.calendar import events
    mt5.initialize()
    start = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc)
    ev = events(start, end)
    cut_t = ev[int(len(ev) * a.train)]["epoch"] if ev else 0
    print(f"== {len(ev)} release minutes {a.start}..{a.end}; train before "
          f"{datetime.fromtimestamp(cut_t, timezone.utc):%Y-%m-%d}, test after", flush=True)
    data = {}
    for s in [x.strip() for x in a.symbols.split(",") if x.strip()]:
        mt5.symbol_select(s, True)
        D = load(mt5, s, start - timedelta(days=1), end)
        if D is None:
            print(f"{s}: no data", flush=True)
            continue
        idx = {}
        for e in ev:
            i = int(np.searchsorted(D["t"], e["epoch"]))
            if i < len(D["t"]) and D["t"][i] == e["epoch"]:
                idx[e["epoch"]] = i
        data[s] = (D, idx)
        print(f"{s}: {len(D['t']):,} bars, {len(idx)} of {len(ev)} release minutes present, median spread "
              f"{np.median(D['sp']):.3g}", flush=True)

    grid = list(itertools.product((1, 2, 3), (3.0, 5.0, 8.0), (0.236, 0.382, 0.5), (0.618, 0.786, 1.0),
                                  ("X", 1.0, 2.0, 3.0), (15, 45), (60, 240)))
    grid = [g for g in grid if g[3] > g[2]]
    for s, (D, idx) in data.items():
        res = []
        for g in grid:
            tr, te = [], []
            for e in ev:
                i0 = idx.get(e["epoch"])
                if i0 is None:
                    continue
                x = one(D, i0, *g)
                if x is not None:
                    (tr if e["epoch"] < cut_t else te).append(x)
            res.append((g, summarize(tr), summarize(te)))
        ok = [x for x in res if x[1]["n"] >= 12]
        ok.sort(key=lambda x: -x[1]["e"])
        print(f"\n######## {s}: best {a.top} on the first {a.train:.0%} of releases (w min, k, r, stop, target, wait, hold)",
              flush=True)
        for g, trn, tst in ok[:a.top]:
            print(f"  {str(g):40s} TRAIN {fmt(trn)} | TEST {fmt(tst)}", flush=True)
        hw = [x for x in ok if x[1]["wr"] >= 0.65]
        hw.sort(key=lambda x: -x[1]["e"])
        print(f"  -- high win rate (train WR >= 65%):", flush=True)
        for g, trn, tst in hw[:6]:
            print(f"  {str(g):40s} TRAIN {fmt(trn)} | TEST {fmt(tst)}", flush=True)
        pos = sum(1 for x in ok if x[1]["e"] > 0)
        both = sum(1 for x in ok if x[1]["e"] > 0 and x[2]["e"] > 0 and x[2]["n"] >= 5)
        print(f"  {len(ok)} settings with 12+ train trades: {pos} positive on train, {both} positive on both", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
