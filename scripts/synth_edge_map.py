"""
scripts/synth_edge_map.py - is there ANY structure in a Deriv synthetic index that a rule could use?

    cd /opt/algoedge/demo/app && PYTHONPATH=. ../venv/bin/python scripts/synth_edge_map.py [--days 60] [--match Skew]

For every synthetic symbol on the terminal (or those matching --match), from M1 bars:
  drift      mean one-minute log return (bp/min) and its t-statistic; per-day drift in bp
  ac1/ac5    autocorrelation of 1-minute returns at lag 1 and of 5-minute returns at lag 1
             (> 0: momentum, < 0: mean reversion; |t| = ac * sqrt(n))
  VR15/VR60  variance ratio of 15- and 60-minute returns to 15/60 x the 1-minute variance
             (1 = random walk; > 1 trends persist; < 1 they revert)
  spread     median recorded spread, bp of price - what any rule must beat per round trip
  1h move    typical |60-minute return| in bp, to set against the spread
A symbol is worth building rules for only if drift, ac or VR differ from a random walk by more than
noise AND the typical move is many spreads wide.
"""
from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WORDS = ("Volatility", "Boom", "Crash", "Jump", "Step", "Range Break", "DEX", "Drift Switch", "Skew",
         "Vol over", "Daily Reset", "Multi Step", "Hybrid", "Trek", "Gain", "Spike", "Bull", "Bear")


def m1(mt5, sym, days):
    end = datetime.now(timezone.utc)
    parts = []
    for back in range(0, days, 20):
        r = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, end - timedelta(days=min(back + 20, days)), end - timedelta(days=back))
        if r is not None and len(r):
            parts.append(r)
    if not parts:
        return None
    r = np.concatenate(parts)
    _, idx = np.unique(r["time"], return_index=True)
    return r[idx]


def vr(lr, q):
    n = len(lr) // q * q
    if n < q * 50:
        return float("nan")
    agg = lr[:n].reshape(-1, q).sum(axis=1)
    return float(agg.var() / (q * lr.var())) if lr.var() > 0 else float("nan")


def ac(x):
    if len(x) < 50:
        return float("nan")
    a, b = x[:-1] - x[:-1].mean(), x[1:] - x[1:].mean()
    d = math.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / d) if d > 0 else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--match", default="")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    names = sorted({s.name for s in (mt5.symbols_get() or []) if any(w.lower() in s.name.lower() for w in WORDS)})
    if a.match:
        names = [n for n in names if a.match.lower() in n.lower()]
    print(f"== {len(names)} synthetic symbols, last {a.days} days of M1")
    print(f"{'symbol':30s} {'bars':>7s} {'drift bp/d':>10s} {'t':>6s} {'ac1':>7s} {'t':>6s} {'ac5m':>7s} {'t':>6s} "
          f"{'VR15':>5s} {'VR60':>5s} {'spr bp':>6s} {'1h bp':>6s} {'1h/spr':>6s}", flush=True)
    for s in names:
        mt5.symbol_select(s, True)
        info = mt5.symbol_info(s)
        r = m1(mt5, s, a.days)
        if r is None or len(r) < 5000 or info is None:
            print(f"{s[:30]:30s} no data", flush=True)
            continue
        c = r["close"].astype(float)
        if np.any(c <= 0):
            print(f"{s[:30]:30s} non-positive prices", flush=True)
            continue
        lr = np.diff(np.log(c))
        lr = lr[np.isfinite(lr)]
        n = len(lr)
        mu, sd = lr.mean(), lr.std()
        t_mu = mu / (sd / math.sqrt(n)) if sd > 0 else 0.0
        a1 = ac(lr)
        r5 = lr[: n // 5 * 5].reshape(-1, 5).sum(axis=1)
        a5 = ac(r5)
        spr = float(np.median(r["spread"].astype(float) * info.point / c)) * 1e4
        h1 = lr[: n // 60 * 60].reshape(-1, 60).sum(axis=1)
        mv = float(np.median(np.abs(h1))) * 1e4
        print(f"{s[:30]:30s} {n:7d} {mu * 1440 * 1e4:+10.1f} {t_mu:+6.1f} {a1:+7.3f} {a1 * math.sqrt(n):+6.1f} "
              f"{a5:+7.3f} {a5 * math.sqrt(len(r5)):+6.1f} {vr(lr, 15):5.2f} {vr(lr, 60):5.2f} {spr:6.1f} {mv:6.1f} "
              f"{(mv / spr) if spr > 0 else float('inf'):6.1f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
