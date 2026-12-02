"""
scripts/gold_macro_study.py - gold macro-bias strategy, final optimisation (task #67).

    scripts/r.sh demo gold_macro_study.py [--start 2026-01-01] [--end 2026-12-02] [--split 2026-07-15] [--lag 1]

The day's side comes from the previous day(s) of macro data (only values dated BEFORE the trading day):
  DFII10 10-year real yield (down = gold up), DGS10 10-year yield (down = up), T10YIE breakeven inflation
  (up = up), VIXCLS (up = up, haven), EURUSD's 16:00 ET close (up = weaker dollar = up).
  --lag 1 uses the value dated D-1 (Treasury and CBOE publish it the same evening, so it is known before D's
  session); --lag 2 uses D-2 only (what FRED alone would have by the morning) as a robustness check.
Entry inside the trading window: a pullback of p x the 14-day average session range (ATRd) from the window's
opening price, entered the way the live engine can - the first M5 bar whose low (high) reaches the level, filled
at the next bar's open - or at the window open (p = 0). Stop s x ATRd from the fill, target t x ATRd or the
window's end. Controls: the same entries with buy-every-day / sell-every-day sides.
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vs_common import ROOT, Sig, fmt, load, metrics, simulate, compound  # noqa: E402

ET = ZoneInfo("America/New_York")
THEORY = {"DFII10": -1, "DGS10": -1, "T10YIE": +1, "VIXCLS": +1, "EURUSD": +1}
WINDOWS = {"ny": (time(9, 30), time(16, 0)), "us_am": (time(8, 0), time(12, 0)), "london_ny": (time(3, 0), time(16, 0))}


def fred(series, start):
    from macro_bias_study import fred as _f
    return _f(series, start)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    ap.add_argument("--split", default="2026-07-15")
    ap.add_argument("--lag", type=int, default=1)
    ap.add_argument("--symbol", default="XAUUSD")
    ap.add_argument("--out", default=str(ROOT / "data" / "gold_macro_results.json"))
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    start = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc)
    split_t = int(datetime.fromisoformat(a.split).replace(tzinfo=timezone.utc).timestamp())

    D = load(mt5, a.symbol, "M5", start - timedelta(days=40), end)
    E = load(mt5, "EURUSD", "M5", start - timedelta(days=60), end)
    drv = {s: fred(s, (start - timedelta(days=90)).date().isoformat()) for s in ("DFII10", "DGS10", "T10YIE", "VIXCLS")}
    et_e = pd.to_datetime(E["t"], unit="s", utc=True).tz_convert(ET)
    eu = pd.Series(E["c"], index=et_e)
    eu = eu[(eu.index.hour * 60 + eu.index.minute) < 16 * 60]
    drv["EURUSD"] = eu.groupby(eu.index.date).last()
    for k, v in drv.items():
        print(f"{k}: {len(v)} days, last {v.index.max()}", flush=True)

    t_et = pd.to_datetime(D["t"], unit="s", utc=True).tz_convert(ET)
    day_of = np.array(t_et.date)
    mins = np.asarray(t_et.hour * 60 + t_et.minute)
    days = sorted({d for d in day_of if d.weekday() < 5 and start.date() <= d})

    def change(name, d, n):
        s = drv[name]
        s = s[s.index < d]
        if a.lag > 1:
            s = s.iloc[:-(a.lag - 1)] if len(s) > a.lag - 1 else s.iloc[:0]
        if len(s) <= n:
            return None
        return float(s.iloc[-1] - s.iloc[-1 - n])

    # ---- daily sides for every signal
    signals = {}
    for n in (1, 3, 5, 10):
        votes = {}
        for d in days:
            v = {}
            for nm, sg in THEORY.items():
                c_ = change(nm, d, n)
                v[nm] = int(np.sign(c_)) * sg if c_ else 0
            votes[d] = v
        for k in (3, 4):
            signals[(f"ALL>={k}", n)] = {d: int(np.sign(sum(v.values()))) if abs(sum(v.values())) >= k else 0
                                         for d, v in votes.items()}
        for nm in THEORY:
            signals[(nm, n)] = {d: v[nm] for d, v in votes.items()}
        signals[("YIELDS+USD", n)] = {d: (v["DFII10"] if v["DFII10"] == v["EURUSD"] else 0) for d, v in votes.items()}
        signals[("FRED>=3", n)] = {d: (int(np.sign(s)) if abs(s := v["DFII10"] + v["DGS10"] + v["T10YIE"] + v["VIXCLS"]) >= 3
                                       else 0) for d, v in votes.items()}
    signals[("LONG", 0)] = {d: 1 for d in days}
    signals[("SHORT", 0)] = {d: -1 for d in days}

    # ---- per-day window index ranges and the 14-day average window range
    win_idx = {}
    for wname, (wa, wb) in WINDOWS.items():
        A, B = wa.hour * 60 + wa.minute, wb.hour * 60 + wb.minute
        rows = {}
        for d in days:
            m = (day_of == d) & (mins >= A) & (mins < B)
            ii = np.where(m)[0]
            if len(ii) >= 12:
                rows[d] = (int(ii[0]), int(ii[-1]))
        rng = {d: D["h"][i:j + 1].max() - D["l"][i:j + 1].min() for d, (i, j) in rows.items()}
        ds = sorted(rows)
        atrd = {}
        for k_, d in enumerate(ds):
            prev = [rng[x] for x in ds[max(0, k_ - 14):k_]]
            if len(prev) >= 5:
                atrd[d] = float(np.mean(prev))
        win_idx[wname] = (rows, atrd)

    o, h, l_, sp = D["o"], D["h"], D["l"], D["sp"]

    touch_cache = {}

    def touch_bar(wname, d, dd, p, valid_h):
        """First M5 bar of day d's window (before valid_h o'clock, if set) whose low (high) reaches the pullback
        level; None if never. Independent of stop/target, so cached."""
        key = (wname, d, dd, p, valid_h)
        if key in touch_cache:
            return touch_cache[key]
        rows, atrd = win_idx[wname]
        i, j = rows[d]
        last_entry = j
        if valid_h:
            ii = np.where((day_of == d) & (mins < valid_h * 60))[0]
            last_entry = min(j, int(ii[-1])) if len(ii) else j
        lvl = o[i] - dd * p * atrd[d]
        hit = None
        for k_ in range(i, last_entry + 1):
            if (dd > 0 and l_[k_] + sp[k_] <= lvl) or (dd < 0 and h[k_] >= lvl):
                hit = k_
                break
        touch_cache[key] = hit
        return hit

    def sigs_for(side, wname, p, s, t, entry, valid_h):
        rows, atrd = win_idx[wname]
        out = []
        tp_r = (t / s,) if t else None
        for d, (i, j) in rows.items():
            dd = side.get(d, 0)
            if not dd or d not in atrd:
                continue
            A_ = atrd[d]
            if p == 0:
                out.append(Sig(i - 1, dd, "market", sl_from_fill=s * A_, tp_r=tp_r, max_hold=j - i, tag=str(d)))
                continue
            k_ = touch_bar(wname, d, dd, p, valid_h)
            if k_ is not None and k_ + 1 <= j:
                out.append(Sig(k_, dd, "market", sl_from_fill=s * A_, tp_r=tp_r, max_hold=j - k_ - 1, tag=str(d)))
        return out

    results = []
    keys = [k for k in signals if k[0] in ("ALL>=3", "ALL>=4", "EURUSD", "DFII10", "YIELDS+USD", "FRED>=3", "LONG", "SHORT")
            or (k[0] in ("DGS10", "T10YIE", "VIXCLS") and k[1] in (1, 3))]
    grid = list(itertools.product(WINDOWS, (0, 0.1, 0.2, 0.3, 0.5), (0.25, 0.4, 0.6, 1.0),
                                  (0.5, 1.0, 1.5, 0), ("touch",), (12, 0)))
    grid = [g for g in grid if not (g[1] == 0 and g[5])]
    print(f"{len(keys)} signals x {len(grid)} entry/exit settings, lag {a.lag}", flush=True)
    for key in keys:
        side = signals[key]
        for wname, p, s, t, entry, vh in grid:
            tr = simulate(D, sigs_for(side, wname, p, s, t, entry, vh))
            m_all, m_tr, m_te = metrics(tr, split_t)
            results.append({"signal": key, "window": wname, "p": p, "s": s, "t": t, "entry": entry, "valid_to": vh,
                            "all": m_all, "train": m_tr, "test": m_te, "x1": compound(tr, 1), "x2": compound(tr, 2),
                            "x5": compound(tr, 5)})
    # limit-fill reference for the leaders
    Path(a.out).write_text(json.dumps([dict(r, signal=list(r["signal"])) for r in results]))

    def show(rows, title, k=12):
        print(f"\n== {title}", flush=True)
        for r in rows[:k]:
            print(f"  {r['signal'][0]:10s}{r['signal'][1]:2d}d {r['window']:9s} p{r['p']:.2f} s{r['s']:.2f} t{r['t']:.2f} "
                  f"valid<{r['valid_to'] or 'end'}\n    ALL {fmt(r['all'])}\n    1st {fmt(r['train'])}\n    2nd {fmt(r['test'])}",
                  flush=True)

    ok = [r for r in results if r["train"].get("n", 0) >= 40 and r["signal"][0] not in ("LONG", "SHORT")]
    show(sorted(ok, key=lambda r: -r["train"]["E"]), "best expectancy on the first half")
    show(sorted(ok, key=lambda r: -r["train"]["R"]), "best total R on the first half")
    hw = [r for r in ok if r["train"]["wr"] >= 0.6]
    show(sorted(hw, key=lambda r: -r["train"]["E"]), "win rate >= 60% on the first half")
    both = [r for r in ok if r["train"]["E"] > 0 and r["test"].get("n", 0) >= 25 and r["test"]["E"] > 0]
    print(f"\n{len(both)} of {len(ok)} settings positive in both halves", flush=True)
    show(sorted(both, key=lambda r: -min(r["train"]["E"], r["test"]["E"])), "best worst-half expectancy (robust)", 15)
    ctl = [r for r in results if r["signal"][0] in ("LONG", "SHORT") and r["train"].get("n", 0) >= 40]
    show(sorted(ctl, key=lambda r: -min(r["train"]["E"], r["test"].get("E", -9))), "controls (buy / sell every day)", 6)
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
