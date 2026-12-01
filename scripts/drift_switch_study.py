"""
scripts/drift_switch_study.py - trend-following Deriv's Drift Switch indices (a flip candidate).

    cd /opt/algoedge/demo/app && PYTHONPATH=. ../venv/bin/python scripts/drift_switch_study.py [--bars 300000]

Drift Switch indices switch between an up-drift, a down-drift and no drift; the drift is real (unlike the
volatility indices, which are driftless), so a rule that detects it should earn while it lasts. Published
research (mql5 blog 779132, Nov 2026: 1,578 variants, Holm-corrected, holdout) found exactly this to be the
only synthetic edge that survived; it did not publish its parameters, so this study searches them:

  z     = sum of the last L one-minute log returns / (sigma_1m * sqrt(L)), sigma from the last 1,440 bars
  entry : |z| > k, in the direction of z, one position per symbol
  exit  : z crosses back through 0 (the drift flipped or faded), or after T bars; hard stop at
          `stop` x sigma_1m x sqrt(L) from the entry (reported in R = that distance)
  cost  : the spread recorded on the ENTRY bar (MT5 rates 'spread'), paid on every round trip.
          (Before 1 Dec 2026 the study used today's quote for every trade - on Drift Switch 20 that
          was 0.67 against a 1.74 median bar spread, an under-count of
          the cost by more than half.)

RESULT, 1 Dec 2026 (after fixing the sell-side spread bug, see simulate): with each entry bar's recorded
spread, the 15-minute rule LOSES on all three (DS10 -0.03R, DS20 -0.11R, DS30 -0.15R a trade on 60 days);
the app engine and synth_rules_lab agree. Only a 4-hour lookback on DS10 tested positive (64 trades,
PF 1.66) - too few to trade. QL_DriftSwitch_v1 was removed again.

Parameters are chosen on the first 70% of the bars and judged on the last 30%, per symbol. The flip line
replays the test-period trades on a $100 pot at 10/20% risk (bank at $1,000, bust under $20).
"""
from __future__ import annotations

import argparse
import itertools
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SYMS = ("Drift Switch Index 10", "Drift Switch Index 20", "Drift Switch Index 30")


def simulate(c, h, l_, sig, L, k, T, stop_mult, spread, o=None):
    """spread: one number for every trade, or an array (the spread on each bar).
    o: bar opens - fill at the next bar's open paying that bar's spread (the app engine's fill)."""
    sp = np.broadcast_to(np.asarray(spread, dtype=float), c.shape) if np.ndim(spread) else None
    n = len(c)
    lr = np.diff(np.log(c), prepend=np.log(c[0]))
    cs = np.cumsum(lr)
    out = []
    i = max(L, 1440) + 1
    while i < n - 1:
        z = (cs[i] - cs[i - L]) / (sig[i] * math.sqrt(L)) if sig[i] > 0 else 0.0
        if abs(z) <= k:
            i += 1
            continue
        d = 1 if z > 0 else -1
        risk = stop_mult * sig[i] * math.sqrt(L) * c[i]
        if o is None:
            cost = float(sp[i]) if sp is not None else float(spread)
            e = c[i] + (cost if d > 0 else 0.0)                   # buy at the ask, sell at the bid
            sl = e - d * risk
            j, px = i + 1, None
            stopped = False
        else:
            sl = c[i] - d * risk                                   # the strategy's stop, from the signal close
            i += 1                                                 # filled at the next bar's open
            if i >= n - 1:
                break
            cost = float(sp[i]) if sp is not None else float(spread)
            e = o[i] + (cost if d > 0 else 0.0)
            risk = abs(e - sl)
            px, stopped = None, False
            if (l_[i] - sl <= 0) if d > 0 else (h[i] + cost - sl >= 0):   # the fill bar can already stop it out
                px, stopped = sl, True
            j = i + 1 if px is None else i
        while px is None and j < n and j <= i + T:
            if (l_[j] - sl <= 0) if d > 0 else (h[j] + cost - sl >= 0):     # a sell's stop is hit by the ask
                px, stopped = sl, True
                break
            zj = (cs[j] - cs[j - L]) / (sig[j] * math.sqrt(L)) if sig[j] > 0 else 0.0
            if zj * d <= 0:
                if o is not None and j + 1 < n:          # the engine closes at the next bar's open
                    j += 1
                    px = o[j]
                else:
                    px = c[j]
                break
            j += 1
        if px is None:
            j = min(j, n - 1)
            px = c[j]
        # A sell is bought back at the ASK: px is a bid price, so the spread is ADDED. Until 1 Dec 2026
        # this subtracted it - every sell was CREDITED the spread it should have paid, which is what made
        # Drift Switch look like PF 2.5-3.7. With the spread charged on both sides the edge is gone.
        exit_px = px if stopped else px + (cost if d < 0 else 0.0)   # a stop is already an ask level for a sell
        out.append(((exit_px - e) * d / risk, i, j))
        i = j + 1
    return out


def stats(rs):
    if not rs:
        return {"n": 0, "wr": 0, "pf": 0, "e": 0, "ls": 0, "sum": 0}
    w = [r for r in rs if r > 0]
    lo = [r for r in rs if r < 0]
    ls = cur = 0
    for r in rs:
        cur = cur + 1 if r < 0 else 0
        ls = max(ls, cur)
    return {"n": len(rs), "wr": len(w) / len(rs), "pf": sum(w) / -sum(lo) if lo else 99.0,
            "e": sum(rs) / len(rs), "ls": ls, "sum": sum(rs)}


def flip(rs, risk, start=100.0, target=1000.0, bust=20.0):
    pot, banked, busted = start, 0, 0
    for r in rs:
        pot *= 1 + risk / 100.0 * max(r, -1.5)
        if pot >= target:
            banked, pot = banked + 1, start
        elif pot < bust:
            busted, pot = busted + 1, start
    return banked, busted, pot


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bars", type=int, default=345600, help="about this many M1 bars (240 days)")
    ap.add_argument("--quote-spread", action="store_true", help="old behaviour: today's quote as every trade's cost")
    ap.add_argument("--engine-fill", action="store_true",
                    help="fill at the next bar's open paying that bar's spread, stop checked on the fill bar (the app engine)")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    names = [s.name for s in (mt5.symbols_get() or [])]
    syms = [s for s in SYMS if s in names] or [s for s in names if "drift" in s.lower()]
    print(f"== Drift Switch study: {syms}")
    for sym in syms:
        mt5.symbol_select(sym, True)
        from datetime import datetime, timedelta, timezone
        end = datetime.now(timezone.utc)
        chunks = []
        for back in range(0, int(a.bars / 1440) + 1, 20):         # 20-day windows, newest first
            hi, lo = end - timedelta(days=back), end - timedelta(days=back + 20)
            part = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, lo, hi)
            if part is None or not len(part):
                if back and chunks:
                    break
                continue
            chunks.append(part)
        if chunks:
            rates = np.concatenate(chunks[::-1])
            _, idx = np.unique(rates["time"], return_index=True)
            rates = rates[idx]
        else:
            rates = None
        if rates is None or len(rates) < 20000:
            print(f"{sym}: not enough M1 bars ({0 if rates is None else len(rates)})")
            continue
        info = mt5.symbol_info(sym)
        quote = float(info.spread) * float(info.point)
        spread = rates["spread"].astype(float) * float(info.point) if not a.quote_spread else quote
        c, h, l_ = (np.asarray(rates[k], dtype=float) for k in ("close", "high", "low"))
        op = np.asarray(rates["open"], dtype=float) if a.engine_fill else None
        lr = np.diff(np.log(c), prepend=np.log(c[0]))
        sig = np.sqrt(np.convolve(lr ** 2, np.ones(1440) / 1440, mode="full")[:len(lr)])
        cut = int(len(c) * 0.7)
        days = len(c) / 1440
        med = float(np.median(spread)) if np.ndim(spread) else spread
        print(f"\n######## {sym}: {len(c):,} M1 bars (~{days:.0f} days), spread now {quote:g}, cost used "
              f"{'per bar, median ' if np.ndim(spread) else ''}{med:g} ({med / c[-1] * 1e4:.1f} bp of price)")
        rows = []
        for L, k, T, sm in itertools.product((15, 30, 60, 120, 240), (1.5, 2.0, 2.5, 3.0), (60, 240, 720, 1440), (2.0, 3.0)):
            tr = simulate(c[:cut], h[:cut], l_[:cut], sig[:cut], L, k, T, sm, spread[:cut] if np.ndim(spread) else spread,
                          o=op[:cut] if op is not None else None)
            st = stats([r for r, _, _ in tr])
            if st["n"] >= 40:
                rows.append(((L, k, T, sm), st))
        if not rows:
            print("  no setting traded enough in the first 70%")
            continue
        rows.sort(key=lambda x: -(x[1]["e"] * math.sqrt(x[1]["n"])))      # t-stat-like: mean x sqrt(n)
        print("  best 5 on the first 70% (L bars, k, time stop bars, stop x):")
        for p, st in rows[:5]:
            print(f"    L {p[0]:3d} k {p[1]:.1f} T {p[2]:3d} stop {p[3]:.0f} | n {st['n']:4d} WR {st['wr']:4.0%} "
                  f"PF {st['pf']:5.2f} E {st['e']:+.3f}R Lstk {st['ls']}")
        for p, st0 in rows[:3]:
            te = simulate(c[cut - 1500:], h[cut - 1500:], l_[cut - 1500:], sig[cut - 1500:], *p,
                          spread[cut - 1500:] if np.ndim(spread) else spread,
                          o=op[cut - 1500:] if op is not None else None)
            te = [r for r, i, _ in te if i >= 1500]
            st = stats(te)
            f10, f20 = flip(te, 10), flip(te, 20)
            print(f"  TEST last 30% L {p[0]} k {p[1]} T {p[2]} stop {p[3]:.0f}: n {st['n']} WR {st['wr']:.0%} PF {st['pf']:.2f} "
                  f"E {st['e']:+.3f}R sum {st['sum']:+.1f}R Lstk {st['ls']} | flip 10%: bank {f10[0]} bust {f10[1]} "
                  f"pot {f10[2]:.0f} | 20%: bank {f20[0]} bust {f20[1]} pot {f20[2]:.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
