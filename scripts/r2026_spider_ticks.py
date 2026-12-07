"""
scripts/r2026_spider_ticks.py - the Gold Spider grid on the broker's own XAUUSD ticks for every NFP release
the MT5 terminal still has tick history for (read-only: copy_ticks_range only).

    scripts/r.sh live r2026_spider_ticks.py [--extra-slip 1]
"""
from __future__ import annotations

import argparse
import itertools
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backend  # noqa: F401,E402 - installs the MT5 bridge on Linux
import MetaTrader5 as mt5  # noqa: E402
from r2026_nfp import NFP, release_ts  # noqa: E402
from r2026_spider import SLIP_NEWS, SLIP_NORM, sim  # noqa: E402


def fetch(sym: str, d: str):
    t0 = release_ts(d)
    r = mt5.copy_ticks_range(sym, int(t0 - 700), int(t0 + 1900), mt5.COPY_TICKS_ALL)
    if r is None or len(r) == 0:
        return t0, []
    pts = []
    for x in r:
        tm = float(x["time_msc"]) / 1000.0 if "time_msc" in r.dtype.names else float(x["time"])
        b, a = float(x["bid"]), float(x["ask"])
        if b > 0 and a > 0:
            pts.append((tm, b, a))
    return t0, pts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="XAUUSD")
    ap.add_argument("--extra-slip", type=float, default=1.0)
    ap.add_argument("--stress", action="store_true")
    a = ap.parse_args()
    mt5.initialize()
    sym = a.symbol
    try:
        sym = mt5.broker_symbol(a.symbol)
    except Exception:
        pass
    acc = mt5.account_info()
    print("server", getattr(acc, "server", "?"), "symbol", sym, "inst", os.environ.get("ALGOEDGE_INSTANCE", "?"))
    ev = []
    for d in NFP:
        t0, pts = fetch(sym, d)
        rel = [p for p in pts if t0 <= p[0] < t0 + 60]
        sp = sorted(p[2] - p[1] for p in rel)
        print(f"{d} ticks {len(pts)} release-min {len(rel)} spread med {sp[len(sp) // 2] if sp else None} "
              f"max {sp[-1] if sp else None}", flush=True)
        ev.append((d, t0, pts))
    ok = [e for e in ev if len(e[2]) > 200]
    print("events with ticks:", [e[0] for e in ok])
    if not ok:
        return 0
    base = {"n": 20, "lots": "double", "step": 1.0, "d0": 1.2, "lead": 120, "trail": 5.0, "trail_start": 3.0,
            "sl": None, "oco": None, "btp": None, "bsl": None, "hold": 1800}
    sn, sm = SLIP_NEWS * 0.5 * a.extra_slip, SLIP_NORM * a.extra_slip

    import random
    def run(c, k=1.0):
        rnd = random.Random(5)
        rs = [(d, sim(p, t0, c, sn * k, sm * k, rnd)) for d, t0, p in ok]
        rs = [(d, r) for d, r in rs if r]
        net = sum(r["pnl"] for _, r in rs)
        eq = pk = dd = 0.0
        for _, r in rs:
            eq += r["pnl"]
            pk = max(pk, eq)
            dd = max(dd, pk - eq)
        return {"net": round(net, 1), "up": sum(1 for _, r in rs if r["pnl"] > 0), "n": len(rs), "dd": round(dd, 1),
                "wf": min(r["worst_float"] for _, r in rs), "ml": max(r["max_lots"] for _, r in rs),
                "per": [(d[2:], r["pnl"]) for d, r in rs]}

    def cs(c):
        return (f"n{c['n']} {c['lots']} tr{c['trail']}/{c['trail_start']} sl{c['sl']} oco{c['oco']} btp{c['btp']} "
                f"bsl{c['bsl']} h{c['hold']}")
    if a.stress:
        for tr in (5.0, 8.0):
            for lag, k, rej in ((0, 1, 0), (1, 1, 0), (3, 1, 0), (0, 3, 0), (0, 1, .15), (2, 3, .15), (5, 3, .15)):
                c = dict(base, trail=tr, lag=lag, rej=rej)
                r = run(c, k)
                print(f"STRESS tr{tr} lag{lag}s slipx{k} rej{rej} | net {r['net']} up {r['up']}/{r['n']} dd {r['dd']} "
                      f"wf {r['wf']} | " + " ".join(f"{d}:{v:.0f}" for d, v in r["per"]))
        return 0
    for tr in (3.0, 5.0, 8.0, 12.0):
        for ts in (0.0, 3.0):
            c = dict(base, trail=tr, trail_start=ts)
            r = run(c)
            print(f"VIDEO {cs(c)} | net {r['net']} up {r['up']}/{r['n']} dd {r['dd']} wfloat {r['wf']} maxlots {r['ml']} | {r['per']}")
    flat = dict(base, lots="flat")
    r = run(flat)
    print(f"FLAT {cs(flat)} | net {r['net']} up {r['up']}/{r['n']} dd {r['dd']} | {r['per']}")
    grid = {"n": [20], "lots": ["double"], "step": [1.0], "d0": [1.2, 3.0], "lead": [120],
            "trail": [3.0, 5.0, 8.0], "trail_start": [0.0, 3.0], "sl": [None], "oco": [None, 1],
            "btp": [None], "bsl": [None], "hold": [1800]}
    res = []
    for combo in itertools.product(*grid.values()):
        c = dict(zip(grid, combo))
        if c["trail"] is None and c["trail_start"]:
            continue
        res.append((c, run(c)))
    pos = sum(1 for _, r in res if r["net"] > 0)
    print(f"GRID configs {len(res)} positive {pos} ({100 * pos / len(res):.1f}%)")
    allup = sum(1 for _, r in res if r["up"] == r["n"])
    print(f"configs positive on every release: {allup}")
    for c, r in sorted(res, key=lambda x: x[1]["net"] / (x[1]["dd"] + 100), reverse=True)[:5]:
        print(f"TOP {cs(c)} st{c['step']} d0{c['d0']} lead{c['lead']} | net {r['net']} up {r['up']}/{r['n']} dd {r['dd']} "
              f"wfloat {r['wf']} maxlots {r['ml']} | {r['per']}")
    for c, r in sorted(res, key=lambda x: x[1]["net"])[:2]:
        print(f"WORST {cs(c)} st{c['step']} d0{c['d0']} lead{c['lead']} | net {r['net']} | {r['per']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
