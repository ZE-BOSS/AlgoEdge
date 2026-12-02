"""
scripts/video_strats.py - backtest and optimise the five YouTube flipping strategies (task #66).

    scripts/r.sh demo video_strats.py [--only 1a,3] [--start 2026-01-01] [--end 2026-12-02] [--split 2026-07-15]

For every strategy: the assets used in its video plus a common set (gold, US Tech 100, the Dow, EURUSD, BTC and
Deriv synthetics), on the timeframes it is traded on, across a grid of variations. Each run is scored on the
whole period and on the halves before/after --split (pick on the first half, judge on the second). For gold,
US Tech 100 and the Dow the best settings are re-run with order-flow gates (futures delta / absorption at the
entry bar, scripts/flow_fetch.py data) against the same trades without the gate.
Writes data/vs_results.json (every run) and prints the leaders.
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
import time as _time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vs_common import (ROOT, compound, flow_bars, flow_for, flow_ok, fmt, load, metrics, simulate,  # noqa: E402
                       trend_state)
from vs_strats import STRATS, ny_session_mask  # noqa: E402

V75, V75S, V100S, V10 = "Volatility 75 Index", "Volatility 75 (1s) Index", "Volatility 100 (1s) Index", "Volatility 10 Index"
GOLD, NAS, DOW, EU, BTC = "XAUUSD", "US Tech 100", "Wall Street 30", "EURUSD", "BTCUSD"
STEP, STEP200, STEP400 = "Step Index", "Step Index 200", "Step Index 400"
B1000, B900, C1000 = "Boom 1000 Index", "Boom 900 Index", "Crash 1000 Index"


def grid(**kw):
    keys = list(kw)
    for vals in itertools.product(*[kw[k] for k in keys]):
        yield dict(zip(keys, vals))


PLAN = {
    "1a": dict(key="1a PalmBeach flag breakout/retest", tfs=["H1", "M15"],
               assets=[STEP200, STEP400, B1000, B900, V75, V100S, GOLD, NAS, EU, BTC],
               grid=[g for g in grid(pole=[3, 6], k=[2.0, 3.0, 4.0], flag=[6, 12], retr=[0.5],
                                     entry=["break", "retest"], tp=["flag", "pole", "both"], be=[False, True])
                     if not (g["be"] and g["tp"] != "both")]),
    "1b": dict(key="1b PalmBeach quasimodo (QML)", tfs=["M15", "H1"],
               assets=[V100S, V75, V10, STEP, GOLD, NAS, EU, BTC],
               grid=list(grid(n=[3, 5], entry=["qml", "fib50", "confirm"], tp=[1.5, 2.0, 3.0], exp=[48]))),
    "1c": dict(key="1c PalmBeach liquidity grab + trendline break", tfs=["M5", "M15"],
               assets=[V10, V75, V100S, B1000, GOLD, NAS, BTC],
               grid=list(grid(n=[3, 5], tp=[1.5, 2.0, 3.0]))),
    "2": dict(key="2 Jude V75 BOS + supply/demand zone (+70.5% fib/StochRSI)", tfs=["H1", "M15"], htf="H4",
              assets=[V75, V75S, V100S, V10, GOLD, NAS, EU, BTC],
              grid=list(grid(n=[3, 5], entry=["edge", "mid"], tp=[2.0, 3.0, 4.0], strict=[False, True],
                             htf=[False, True], fib=[True], exp=[72]))),
    "3": dict(key="3 Zero-Loss V75 LWMA/RSI(1)/AO", tfs=["M15", "M5", "H1"],
              assets=[V75, V75S, V10, V100S, B1000, GOLD, NAS, EU, BTC],
              grid=list(grid(w=[3, 5], lvl=[10, 20], ao=[10, 100], sl=["swing", "atr1", "atr2"],
                             tp=["ind", "ind50", "r2"]))),
    "4": dict(key="4 HCNFX SMC order block + FVG + liquidity", tfs=["M15", "H1"], htf="H4",
              assets=[GOLD, NAS, DOW, EU, BTC, V75, V100S],
              grid=list(grid(n=[3, 5], strict=[True, False], liq=[True, False], tp=[2.0, 3.0, "swing"], exp=[96]))),
    "5": dict(key="5 Malyarovich 9EMA/20SMA/200SMA", tfs=["M5", "M15", "H1"], session_for_real=True,
              assets=[NAS, DOW, GOLD, BTC, EU, V75, V100S],
              grid=list(grid(setup=["pullback", "base"], smin=[0.05, 0.15], smax=[0.6, 1.5], ext=[0, 3.0],
                             ma200=[True], tp=[2.0, 3.0, "trail"]))),
}
FLOW_ASSETS = {GOLD, NAS, DOW}
REAL = {GOLD, NAS, DOW, EU, BTC}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    ap.add_argument("--split", default="2026-07-15")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--out", default=str(ROOT / "data" / "vs_results.json"))
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    start = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc)
    split_t = int(datetime.fromisoformat(a.split).replace(tzinfo=timezone.utc).timestamp())
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    out_path = Path(a.out)
    results = json.loads(out_path.read_text()) if out_path.exists() else []
    done = {(r["strategy"], r["asset"], r["tf"], json.dumps(r["params"], sort_keys=True), r.get("flow", "-"))
            for r in results}
    cache = {}

    def bars(sym, tf):
        if (sym, tf) not in cache:
            if mt5.symbol_info(sym) is None:
                cache[(sym, tf)] = None
            else:
                mt5.symbol_select(sym, True)
                cache[(sym, tf)] = load(mt5, sym, tf, start - timedelta(days=20), end)
        return cache[(sym, tf)]

    flows = {}
    for code, plan in PLAN.items():
        if only and code not in only:
            continue
        gen = STRATS[plan["key"]]
        print(f"\n################ {plan['key']} - {len(plan['grid'])} variations x {len(plan['assets'])} assets x "
              f"{plan['tfs']}", flush=True)
        for sym in plan["assets"]:
            for tf in plan["tfs"]:
                D = bars(sym, tf)
                if D is None:
                    print(f"  {sym} {tf}: unavailable", flush=True)
                    continue
                ctx = {}
                if plan.get("htf"):
                    H = bars(sym, plan["htf"])
                    if H is not None:
                        from vs_common import htf_map
                        ctx["htf_trend"] = htf_map(D, H, trend_state(H, 3))
                if plan.get("session_for_real") and sym in REAL and sym != BTC:
                    ctx["session"] = ny_session_mask(D)
                t0 = _time.time()
                rows = []
                for p in plan["grid"]:
                    k = (plan["key"], sym, tf, json.dumps(p, sort_keys=True), "-")
                    if k in done:
                        continue
                    sigs, x1, x2 = gen(D, p, ctx)
                    tr = simulate(D, sigs, x1, x2)
                    tr = [x for x in tr if x["t"] >= int(start.timestamp())]
                    m_all, m_tr, m_te = metrics(tr, split_t)
                    row = {"strategy": plan["key"], "asset": sym, "tf": tf, "params": p, "flow": "-",
                           "all": m_all, "train": m_tr, "test": m_te,
                           "x2": compound(tr, 2)[0], "x5": compound(tr, 5)[0], "x10": compound(tr, 10)[0],
                           "dd10": compound(tr, 10)[1],
                           "months": monthly(tr)}
                    rows.append(row)
                    results.append(row)
                ok = [r for r in rows if r["train"].get("n", 0) >= 15]
                ok.sort(key=lambda r: -r["train"].get("E", -9))
                print(f"  {sym} {tf}: {len(rows)} runs in {_time.time() - t0:.0f}s; best on the first half:", flush=True)
                for r in ok[:3]:
                    print(f"    {short(r['params'])}\n      ALL {fmt(r['all'])}\n      1st {fmt(r['train'])} | "
                          f"2nd {fmt(r['test'])}", flush=True)
                # order flow on the leaders
                if sym in FLOW_ASSETS and ok:
                    if sym not in flows:
                        flows[sym] = flow_for(sym)
                    F = flows[sym]
                    if F is None:
                        continue
                    FB = flow_bars(D, F)
                    for r in ok[:a.top]:
                        p = r["params"]
                        for mode in ("cover", "delta", "absorb", "any"):
                            def gate(j, d, mode=mode):
                                if mode == "cover":
                                    v = FB["vol"][j]
                                    return bool(np.isfinite(v) and v > 0)
                                return bool(flow_ok(FB, j, d, mode))
                            c2 = dict(ctx, gate=gate)
                            sigs, x1, x2 = gen(D, p, c2)
                            tr = [x for x in simulate(D, sigs, x1, x2) if x["t"] >= int(start.timestamp())]
                            m_all, m_tr, m_te = metrics(tr, split_t)
                            results.append({"strategy": plan["key"], "asset": sym, "tf": tf, "params": p, "flow": mode,
                                            "all": m_all, "train": m_tr, "test": m_te, "x2": compound(tr, 2)[0],
                                            "x5": compound(tr, 5)[0], "x10": compound(tr, 10)[0],
                                            "dd10": compound(tr, 10)[1], "months": monthly(tr)})
                            print(f"      flow {mode:6s} ALL {fmt(m_all)}", flush=True)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps(results))
    print(f"\nDONE {len(results)} runs -> {out_path}", flush=True)
    return 0


def monthly(tr):
    m = {}
    for x in tr:
        k = datetime.fromtimestamp(x["t"], timezone.utc).strftime("%Y-%m")
        m[k] = m.get(k, 0.0) + x["R"]
    return {k: round(v, 2) for k, v in sorted(m.items())}


def short(p):
    return " ".join(f"{k}={v}" for k, v in p.items())


if __name__ == "__main__":
    raise SystemExit(main())
