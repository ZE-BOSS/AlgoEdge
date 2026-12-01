"""
scripts/synth_rules_lab.py - the synthetic-index strategies people publish (YouTube, TikTok, Deriv's
own ebook, MQL5, community forums, cBot listings), written as exact rules and tested on Deriv M1 data
with the spread each entry bar recorded.

    cd /opt/algoedge/demo/app && PYTHONPATH=. ../venv/bin/python scripts/synth_rules_lab.py [--days 120]

Rules (source in brackets; where a source left a number open the choice is stated):
  rsi_extreme     [YouTube "Boom and Crash 99.9% strategy"] M1. Boom: SELL when RSI(14) >= 90; Crash: BUY
                  when RSI(14) <= 10. Target the EMA(10) value at entry; stop 2 x ATR(14) (not given); 30 bars max.
  ema200_rsi      [Deriv community "Boom and Crash scalping"] M1. Boom: BUY when close > EMA(200) and RSI(14)
                  < 30 (catch the spike); Crash: SELL when close < EMA(200) and RSI > 70. Target 2 x ATR, stop
                  1 x ATR, 15 bars max (not given).
  drift_pullback  [chweya.com "trade with the drift"; synthetics.info] M5. Crash: BUY a pullback below EMA(20)
                  while above EMA(200) (the up-grind); Boom: SELL the mirror. Target 1 x ATR, stop 3 x ATR, 24 bars.
  ma_cross_h4     [cTrader "Vix75 Shield" cBot: 4H two-MA trend rider] H4 EMA(6) / EMA(21) cross, always in
                  the market, reversed on the opposite cross (stop 3 x ATR as a crash guard).
  ma_cross_h1     [Deriv ebook (V. Stanzione) "21/6 crossover on Volatility 75 (1s)", hourly version] as above on H1.
  stoch_trend     [Deriv ebook: Stochastic extremes + trend, stop 0.5% from entry] M15. BUY when Stoch(14,3) %K
                  crosses up through 20 with close > EMA(50); exit when %K > 80 (sells mirrored); 48 bars max.
  ema9_21_m1      [TikTok / TradingView "9/21 EMA 1-minute scalping"] M1. EMA(9) crosses EMA(21) in the
                  direction of EMA(200); stop and target 1.5 x ATR(14); 30 bars max.
  drift_switch    [mql5 blog 779132; QL_DriftSwitch_v1] M1 z(15) > 1.5 follow, exit on z flip, stop 2 sigma.

Every trade pays its entry bar's recorded spread once (buy at the ask, sell back at the bid). A bar that
touches both stop and target counts as the stop. Results are in R (1R = the stop distance) net of spread,
split first 70% / last 30% of the period.
"""
from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BOOM = ["Boom 500 Index", "Boom 1000 Index"]
CRASH = ["Crash 500 Index", "Crash 1000 Index"]
VOL = ["Volatility 75 Index", "Volatility 75 (1s) Index", "Volatility 100 (1s) Index", "Volatility 90 (1s) Index",
       "Volatility 25 Index", "Step Index"]
DS = ["Drift Switch Index 10", "Drift Switch Index 20", "Drift Switch Index 30"]


def fetch(mt5, sym, days):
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
    r = r[idx]
    info = mt5.symbol_info(sym)
    df = pd.DataFrame({k: r[k].astype(float) for k in ("open", "high", "low", "close")},
                      index=pd.to_datetime(r["time"], unit="s"))
    df["spread"] = r["spread"].astype(float) * float(info.point)
    return df


def tf(df, rule):
    if rule == "1min":
        return df
    o = df.resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "spread": "first"}).dropna()
    return o


def ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def rsi(c, n=14):
    d = np.diff(c, prepend=c[0])
    up = pd.Series(np.clip(d, 0, None)).ewm(alpha=1 / n, adjust=False).mean()
    dn = pd.Series(np.clip(-d, 0, None)).ewm(alpha=1 / n, adjust=False).mean()
    return (100 - 100 / (1 + up / dn.replace(0, np.nan))).fillna(50).to_numpy()


def atr(h, l_, c, n=14):
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l_, np.maximum(abs(h - pc), abs(l_ - pc)))
    return pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().to_numpy()


def stoch(h, l_, c, n=14, k=3):
    hh = pd.Series(h).rolling(n).max()
    ll = pd.Series(l_).rolling(n).min()
    raw = 100 * (pd.Series(c) - ll) / (hh - ll).replace(0, np.nan)
    return raw.rolling(k).mean().fillna(50).to_numpy()


WORST_STOP = False


def simulate(d, entries, exit_fn=None):
    """entries: list of (i, dir, stop_dist, target_dist or None, max_bars). Enter at bar i close + spread for
    buys; one position at a time. exit_fn(j, dir) -> True closes at bar j's close."""
    o, h, l_, c, sp = (d[k].to_numpy() for k in ("open", "high", "low", "close", "spread"))
    n = len(c)
    out = []
    busy = -1
    for i, di, sd, td, mx in entries:
        if i < busy or i >= n - 1 or not (sd > 0):
            continue
        cost = sp[i]
        e = c[i] + (cost if di > 0 else 0.0)
        stop = e - di * sd
        tgt = (e + di * td) if td else None
        px, j = None, i + 1
        while j < n and j <= i + mx:
            hit_s = (l_[j] <= stop) if di > 0 else (h[j] + cost >= stop)
            hit_t = tgt is not None and ((h[j] >= tgt) if di > 0 else (l_[j] + cost <= tgt))
            if hit_s:
                if WORST_STOP:          # a spike jumps through the stop: filled at the bar's extreme
                    px = l_[j] if di > 0 else h[j] + cost
                else:
                    px = min(stop, o[j]) if di > 0 else max(stop, o[j] + cost)     # a gap fills worse
                break
            if hit_t:
                px = tgt
                break
            if exit_fn is not None and exit_fn(j, di):
                px = c[j] if di > 0 else c[j] + cost
                break
            j += 1
        if px is None:
            j = min(j, n - 1)
            px = c[j] if di > 0 else c[j] + cost
        out.append(((px - e) * di / sd, i))
        busy = j
    return out


def rules_for(sym):
    names = ["ema9_21_m1", "ma_cross_h1", "ma_cross_h4", "stoch_trend"]
    if sym in BOOM or sym in CRASH:
        names = ["rsi_extreme", "ema200_rsi", "drift_pullback"] + names
    if sym in DS:
        names = ["drift_switch"] + names
    return names


def run_rule(name, df, sym):
    boom = sym in BOOM
    crash = sym in CRASH
    if name in ("rsi_extreme", "ema200_rsi", "ema9_21_m1", "drift_switch"):
        d = df
    elif name == "drift_pullback":
        d = tf(df, "5min")
    elif name == "stoch_trend":
        d = tf(df, "15min")
    elif name == "ma_cross_h1":
        d = tf(df, "1h")
    else:
        d = tf(df, "4h")
    h, l_, c = (d[k].to_numpy() for k in ("high", "low", "close"))
    a = atr(h, l_, c)
    ent = []
    exit_fn = None
    if name == "rsi_extreme":
        r = rsi(c)
        e10 = ema(c, 10)
        for i in range(200, len(c)):
            if boom and r[i] >= 90 and r[i - 1] < 90:
                ent.append((i, -1, 2 * a[i], max(c[i] - e10[i], 0) or None, 30))
            if crash and r[i] <= 10 and r[i - 1] > 10:
                ent.append((i, 1, 2 * a[i], max(e10[i] - c[i], 0) or None, 30))
    elif name == "ema200_rsi":
        r = rsi(c)
        e200 = ema(c, 200)
        for i in range(200, len(c)):
            if boom and c[i] > e200[i] and r[i] < 30 <= r[i - 1]:
                ent.append((i, 1, a[i], 2 * a[i], 15))
            if crash and c[i] < e200[i] and r[i] > 70 >= r[i - 1]:
                ent.append((i, -1, a[i], 2 * a[i], 15))
    elif name == "drift_pullback":
        e20, e200 = ema(c, 20), ema(c, 200)
        for i in range(200, len(c)):
            if crash and c[i] > e200[i] and c[i] < e20[i] and c[i - 1] >= e20[i - 1]:
                ent.append((i, 1, 3 * a[i], a[i], 24))
            if boom and c[i] < e200[i] and c[i] > e20[i] and c[i - 1] <= e20[i - 1]:
                ent.append((i, -1, 3 * a[i], a[i], 24))
    elif name in ("ma_cross_h1", "ma_cross_h4"):
        f, s = ema(c, 6), ema(c, 21)
        sign = np.sign(f - s)
        for i in range(30, len(c)):
            if sign[i] != sign[i - 1] and sign[i] != 0:
                ent.append((i, int(sign[i]), 3 * a[i], None, 10 ** 6))
        exit_fn = lambda j, di: np.sign(f[j] - s[j]) == -di                           # noqa: E731
    elif name == "stoch_trend":
        k = stoch(h, l_, c)
        e50 = ema(c, 50)
        for i in range(60, len(c)):
            if k[i - 1] < 20 <= k[i] and c[i] > e50[i]:
                ent.append((i, 1, 0.005 * c[i], None, 48))
            if k[i - 1] > 80 >= k[i] and c[i] < e50[i]:
                ent.append((i, -1, 0.005 * c[i], None, 48))
        exit_fn = lambda j, di: (k[j] > 80) if di > 0 else (k[j] < 20)               # noqa: E731
    elif name == "ema9_21_m1":
        e9, e21, e200 = ema(c, 9), ema(c, 21), ema(c, 200)
        for i in range(200, len(c)):
            up = e9[i] > e21[i] and e9[i - 1] <= e21[i - 1]
            dn = e9[i] < e21[i] and e9[i - 1] >= e21[i - 1]
            if up and c[i] > e200[i]:
                ent.append((i, 1, 1.5 * a[i], 1.5 * a[i], 30))
            if dn and c[i] < e200[i]:
                ent.append((i, -1, 1.5 * a[i], 1.5 * a[i], 30))
    elif name == "drift_switch":
        lr = np.diff(np.log(c), prepend=np.log(c[0]))
        cs = np.cumsum(lr)
        sig = np.sqrt(pd.Series(lr ** 2).rolling(1440, min_periods=1440).mean().to_numpy())
        z = np.full(len(c), np.nan)
        z[15:] = (cs[15:] - cs[:-15]) / (sig[15:] * math.sqrt(15))
        for i in range(1441, len(c)):
            if np.isfinite(z[i]) and abs(z[i]) > 1.5:
                ent.append((i, 1 if z[i] > 0 else -1, 2 * sig[i] * math.sqrt(15) * c[i], None, 240))
        exit_fn = lambda j, di: np.isfinite(z[j]) and z[j] * di <= 0                   # noqa: E731
    return simulate(d, ent, exit_fn), len(d)


def stats(rs):
    if not rs:
        return "   0"
    w = [r for r in rs if r > 0]
    lo = [r for r in rs if r < 0]
    pf = sum(w) / -sum(lo) if lo else 99.0
    ls = cur = 0
    for r in rs:
        cur = cur + 1 if r < 0 else 0
        ls = max(ls, cur)
    t = (np.mean(rs) / (np.std(rs) / math.sqrt(len(rs)))) if len(rs) > 2 and np.std(rs) > 0 else 0.0
    cut = int(len(rs) * 0.7)
    e1 = np.mean(rs[:cut]) if cut else 0.0
    e2 = np.mean(rs[cut:]) if len(rs) > cut else 0.0
    return (f"{len(rs):4d} {len(w) / len(rs):4.0%} {pf:5.2f} {np.mean(rs):+6.3f} {t:+5.1f} {ls:4d} "
            f"{e1:+6.3f} {e2:+6.3f}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=120)
    ap.add_argument("--symbols", default="")
    ap.add_argument("--rules", default="", help="only these rules")
    ap.add_argument("--worst-stop", action="store_true", help="a stop fills at the bar's extreme (spike through)")
    a = ap.parse_args()
    global WORST_STOP
    WORST_STOP = a.worst_stop
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    syms = [s.strip() for s in a.symbols.split(",") if s.strip()] or (BOOM + CRASH + VOL + DS)
    print(f"== published synthetic rules, last {a.days} days of Deriv M1, spread paid; R net of spread", flush=True)
    print(f"{'rule':15s} {'symbol':26s} {'n':>4s} {'WR':>4s} {'PF':>5s} {'E(R)':>6s} {'t':>5s} {'Lstk':>4s} "
          f"{'E 70%':>6s} {'E 30%':>6s}", flush=True)
    for s in syms:
        mt5.symbol_select(s, True)
        df = fetch(mt5, s, a.days)
        if df is None or len(df) < 20000:
            print(f"{'-':15s} {s[:26]:26s} no data", flush=True)
            continue
        for name in [r for r in rules_for(s) if not a.rules or r in a.rules.split(",")]:
            try:
                tr, _ = run_rule(name, df, s)
            except Exception as e:  # noqa: BLE001
                print(f"{name:15s} {s[:26]:26s} failed {type(e).__name__}: {e}", flush=True)
                continue
            print(f"{name:15s} {s[:26]:26s} {stats([r for r, _ in tr])}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
