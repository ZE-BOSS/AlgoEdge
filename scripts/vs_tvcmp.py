"""
scripts/vs_tvcmp.py - one video strategy on one market, for the trade-by-trade TradingView comparison.

    scripts/r.sh demo vs_tvcmp.py 3 "Volatility 75 Index" M15 --from 2026-07-31 [--params '{"w":3}'] [--nocost]
        [--tv /tmp/tv_trades.txt]

Runs the video setting (or --params) with AlgoEdge's simulator, prints the stats from --from and the trade list
(fill time UTC, side, R, exit). --nocost: no spread or slippage, as TradingView's tester (commission/slippage 0).
--tv: a file of TradingView trades, one per line "YYYY-MM-DD HH:MM L|S R" (entry time UTC); prints how many
AlgoEdge trades TradingView also took within one bar, same side, and the R of each pair.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vs_common  # noqa: E402
from video_strats import BTC, PLAN, REAL  # noqa: E402
from vs_common import TF_SEC, fmt, htf_map, load, metrics, simulate, trend_state  # noqa: E402
from vs_report import VIDEO  # noqa: E402
from vs_strats import STRATS, ny_session_mask  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("sym")
    ap.add_argument("tf")
    ap.add_argument("--from", dest="frm", required=True)
    ap.add_argument("--params", default="")
    ap.add_argument("--nocost", action="store_true")
    ap.add_argument("--tv", default="")
    ap.add_argument("--list", type=int, default=0, help="print the first N trades")
    ap.add_argument("--bars", default="", help="comma-separated 'YYYY-MM-DD HH:MM' (UTC): print those bars' OHLC")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    mt5.symbol_select(a.sym, True)
    plan = PLAN[a.code]
    p = dict(VIDEO[a.code])
    if a.params:
        p.update(json.loads(a.params))
    t0 = datetime.fromisoformat(a.frm).replace(tzinfo=timezone.utc)
    start = datetime(2025, 12, 2, tzinfo=timezone.utc)
    end = datetime.now(timezone.utc) + timedelta(days=1)
    D = load(mt5, a.sym, a.tf, start, end)
    if a.nocost:
        D["sp"] = np.zeros(len(D["sp"]))
        vs_common.SLIP = 0.0
    ctx = {}
    if plan.get("htf"):
        H = load(mt5, a.sym, plan["htf"], start, end)
        ctx["htf_trend"] = htf_map(D, H, trend_state(H, 3))
    if plan.get("session_for_real") and a.sym in REAL and a.sym != BTC:
        ctx["session"] = ny_session_mask(D)
    for ts in filter(None, a.bars.split(",")):
        t = int(datetime.strptime(ts.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())
        j = int(np.searchsorted(D["t"], t))
        if j < len(D["t"]) and D["t"][j] == t:
            print(f"  bar {ts.strip()}: O {D['o'][j]:.2f} H {D['h'][j]:.2f} L {D['l'][j]:.2f} C {D['c'][j]:.2f}")
        else:
            print(f"  bar {ts.strip()}: not found")
    sigs, x1, x2 = STRATS[plan["key"]](D, p, ctx)
    # TradingView only trades from its own first loaded bar: drop signals before the window
    sigs = [s for s in sigs if D["t"][s.i] >= int(t0.timestamp())]
    tr = simulate(D, sigs, x1, x2)
    print(f"{plan['key']} | {a.sym} {a.tf} | {p} | from {a.frm} | {'NO COSTS' if a.nocost else 'with costs'}")
    print("  " + fmt(metrics(tr)))
    sec = TF_SEC[a.tf]
    fmt_t = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M")  # noqa: E731
    for x in tr[:a.list]:
        print(f"  {fmt_t(x['t'])} {'L' if x['d'] > 0 else 'S'} {x['R']:+.2f} {x['why']}")
    if a.tv:
        tv = []
        for ln in Path(a.tv).read_text().splitlines():
            s = ln.split()
            if len(s) >= 3:
                t = int(datetime.strptime(s[0] + " " + s[1], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())
                tv.append((t, 1 if s[2].upper().startswith("L") else -1, float(s[3]) if len(s) > 3 else None))
        used = set()
        pairs = []
        for x in tr:
            best = None
            for k, (t, d, r) in enumerate(tv):
                if k in used or d != x["d"]:
                    continue
                if abs(t - x["t"]) <= sec:
                    best = k
                    break
            if best is not None:
                used.add(best)
                pairs.append((x, tv[best]))
        n_ae, n_tv = len(tr), len(tv)
        print(f"  match: {len(pairs)} of {n_ae} AlgoEdge trades and {n_tv} TradingView trades "
              f"(same side, entry within one bar) = {len(pairs) / max(1, n_ae):.0%} / {len(pairs) / max(1, n_tv):.0%}")
        same_sign = sum(1 for x, (t, d, r) in pairs if r is not None and (r > 0) == (x["R"] > 0))
        rd = [abs(x["R"] - r) for x, (t, d, r) in pairs if r is not None]
        if rd:
            print(f"  matched pairs: same win/loss {same_sign}/{len(rd)}, median |R gap| {float(np.median(rd)):.2f}")
        only_ae = [x for x in tr if all(x is not y for y, _ in pairs)]
        only_tv = [tv[k] for k in range(len(tv)) if k not in used]
        print("  only AlgoEdge: " + ", ".join(f"{fmt_t(x['t'])}{'L' if x['d'] > 0 else 'S'}" for x in only_ae[:12]))
        print("  only TradingView: " + ", ".join(f"{fmt_t(t)}{'L' if d > 0 else 'S'}" for t, d, r in only_tv[:12]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
