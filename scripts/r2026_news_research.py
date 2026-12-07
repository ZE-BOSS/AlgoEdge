"""
scripts/r2026_news_research.py - the best news trading settings, on the broker's own ticks (read-only).

Every NFP, CPI, PPI and FOMC release of the past year (backend/news/calendar.PAST), on XAUUSD, US Tech 100 and
EURUSD, through backend/news/sim.py (the simulator the app's backtester uses):

  stage 1  distances x trail x levels x ladder        (grid 2 min before, both sides kept)
  stage 2  the best of stage 1 x lead time x the other side x when the trail starts
  stress   the best: slow stop updates, triple slippage, rejected orders
  sizing   the best at 0.01 lots against $100 - $1,000 accounts

    scripts/r.sh live r2026_news_research.py --news /tmp/nt --out /opt/algoedge/research/r2026/out/news.json

`--news` is a checkout holding backend/news (the instance's own code may not have it yet).
"""
from __future__ import annotations

import argparse
import importlib.util
import itertools
import json
import sys
import types
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc
CACHE = Path("/opt/algoedge/research/r2026/news_ticks")
INSTR = {
    "XAUUSD": {"steps": [0.3, 0.5, 1.0], "slip": 0.25},
    "US Tech 100": {"steps": [3.0, 5.0, 10.0], "slip": 1.5},
    "EURUSD": {"steps": [0.0001, 0.0002, 0.0004], "slip": 0.00005},
}
DATA: dict = {}
SPEC: dict = {}
N = None   # backend.news modules


def load_news(root: str):
    """backend.news from a checkout, without replacing the instance's own backend package."""
    import backend  # noqa: F401 - the instance's own package (installs the MT5 bridge)

    pkg = types.ModuleType("backend.news")
    pkg.__path__ = [str(Path(root) / "backend/news")]
    sys.modules["backend.news"] = pkg
    mods = {}
    for name in ("rules", "sim", "calendar"):
        spec = importlib.util.spec_from_file_location(f"backend.news.{name}", Path(root) / "backend/news" / f"{name}.py")
        m = importlib.util.module_from_spec(spec)
        sys.modules[f"backend.news.{name}"] = m
        spec.loader.exec_module(m)
        setattr(pkg, name, m)
        mods[name] = m
    return types.SimpleNamespace(**mods)


def fetch(mt5, sym: str, ev: dict):
    import numpy as np

    rel = datetime.fromisoformat(ev["time"])
    p = CACHE / sym.replace(" ", "_") / f"{rel:%Y%m%dT%H%M}.npz"
    if p.exists():
        z = np.load(p)
        return list(zip(z["t"].tolist(), z["bid"].tolist(), z["ask"].tolist()))
    r = mt5.copy_ticks_range(sym, rel - timedelta(minutes=12), rel + timedelta(minutes=36), mt5.COPY_TICKS_ALL)
    if r is None or len(r) == 0:
        return []
    t = r["time_msc"].astype("float64") / 1000.0
    bid, ask = r["bid"].astype("float64"), r["ask"].astype("float64")
    m = (bid > 0) & (ask > 0)
    p.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(p, t=t[m], bid=bid[m], ask=ask[m])
    return list(zip(t[m].tolist(), bid[m].tolist(), ask[m].tolist()))


def run_cfg(args):
    sym, cfg, kw = args
    sp = SPEC[sym]
    out = []
    for ev, ticks in DATA[sym]:
        res = N.sim.simulate(ticks, datetime.fromisoformat(ev["time"]).timestamp(), cfg, sp["vol_min"], sp["contract"],
                             sp["vol_min"], sp["vol_step"], sp["vol_max"], **kw) if len(ticks) > 50 else None
        out.append((ev["kind"], ev["key"], res))
    return sym, cfg, kw, out


def summarise(out, balance=1000.0):
    rows = [r for _, _, r in out if r]
    s = N.sim.summarise(rows, balance)
    s["by_kind"] = {k: N.sim.summarise([r for kk, _, r in out if kk == k and r], balance)["net"]
                    for k in sorted({k for k, _, _ in out})}
    return s


def cfg_of(sym, step, k, levels, ladder, lead=120, opposite="keep", rearm=False, ts=0.0):
    return N.rules.for_instrument(N.rules.merge({}), {
        "symbol": sym, "levels": levels, "step": step, "first_offset": round(step * 1.2, 6), "ladder": ladder,
        "initial_sl": round(step * k, 6), "trail_distance": round(step * k, 6), "trail_start": ts,
        "trail_step": round(step / 10, 7), "max_spread": 1e9, "slippage": INSTR[sym]["slip"]}) | {"lead_seconds": lead, "opposite": opposite,
                                                                  "rearm_after_reversal": rearm}


def main() -> int:
    global N
    ap = argparse.ArgumentParser()
    ap.add_argument("--news", required=True)
    ap.add_argument("--out", default="/tmp/news_research.json")
    ap.add_argument("--workers", type=int, default=2)
    a = ap.parse_args()
    N = load_news(a.news)
    import MetaTrader5 as mt5
    mt5.initialize()
    events = N.calendar.past()
    for sym in INSTR:
        mt5.symbol_select(sym, True)
        i = mt5.symbol_info(sym)
        if i is None:
            print("no symbol", sym)
            continue
        SPEC[sym] = {"contract": float(i.trade_contract_size), "vol_min": float(i.volume_min),
                     "vol_step": float(i.volume_step), "vol_max": float(i.volume_max), "digits": int(i.digits)}
        DATA[sym] = [(ev, fetch(mt5, sym, ev)) for ev in events]
        have = sum(1 for _, t in DATA[sym] if len(t) > 50)
        print(f"{sym}: spec {SPEC[sym]} events with ticks {have}/{len(events)}", flush=True)
    results = {"spec": SPEC, "events": [e["key"] for e in events], "stage1": {}, "stage2": {}, "stress": {}, "sizing": {}}
    with ProcessPoolExecutor(a.workers) as pool:
        for sym in SPEC:
            jobs = [(sym, cfg_of(sym, st, k, lv, ld), {}) for st, k, lv, ld in
                    itertools.product(INSTR[sym]["steps"], [3, 5, 8], [5, 10, 20], ["double_pairs", "linear", "flat"])]
            got = []
            for s_, cfg, kw, out in pool.map(run_cfg, jobs, chunksize=2):
                sm = summarise(out)
                got.append({"step": cfg["step"], "trail": cfg["trail_distance"], "levels": cfg["levels"],
                            "ladder": cfg["ladder"], **{k: sm[k] for k in ("net", "in_profit", "events", "profit_factor",
                                                                           "max_drawdown", "worst_open_loss", "max_lots", "by_kind")}})
            got.sort(key=lambda x: x["net"] / (x["max_drawdown"] + abs(x["worst_open_loss"]) + 1), reverse=True)
            results["stage1"][sym] = got
            pos = sum(1 for x in got if x["net"] > 0)
            print(f"S1 {sym}: {pos}/{len(got)} positive; best:", flush=True)
            for x in got[:5]:
                print(f"  {x}", flush=True)
            top = got[:5]
            jobs = []
            for x, lead, (opp, re_), tsk in itertools.product(top, [60, 120, 300], [("keep", False), ("cancel_first", False),
                                                                                       ("cancel_first", True)], [0, 1]):
                jobs.append((sym, cfg_of(sym, x["step"], x["trail"] / x["step"], x["levels"], x["ladder"], lead, opp, re_,
                                         ts=x["step"] * tsk), {}))
            got2 = []
            for s_, cfg, kw, out in pool.map(run_cfg, jobs, chunksize=2):
                sm = summarise(out)
                got2.append({"step": cfg["step"], "trail": cfg["trail_distance"], "levels": cfg["levels"], "ladder": cfg["ladder"],
                             "lead": cfg["lead_seconds"], "opposite": cfg["opposite"], "rearm": cfg["rearm_after_reversal"],
                             "trail_start": cfg["trail_start"],
                             **{k: sm[k] for k in ("net", "in_profit", "events", "profit_factor", "max_drawdown",
                                                   "worst_open_loss", "max_lots", "by_kind")}})
            got2.sort(key=lambda x: x["net"] / (x["max_drawdown"] + abs(x["worst_open_loss"]) + 1), reverse=True)
            results["stage2"][sym] = got2
            print(f"S2 {sym}: {sum(1 for x in got2 if x['net'] > 0)}/{len(got2)} positive; best:", flush=True)
            for x in got2[:5]:
                print(f"  {x}", flush=True)
            best = got2[0]
            bcfg = cfg_of(sym, best["step"], best["trail"] / best["step"], best["levels"], best["ladder"], best["lead"],
                          best["opposite"], best["rearm"], best["trail_start"])
            sl3 = INSTR[sym]["slip"] * 3
            sjobs = [(sym, bcfg, kw) for kw in ({}, {"lag": 1.0}, {"lag": 3.0}, {"slip_news": sl3, "slip_norm": sl3 / 5},
                                                {"reject": 0.15}, {"lag": 2.0, "slip_news": sl3, "slip_norm": sl3 / 5, "reject": 0.15})]
            st = []
            for s_, cfg, kw, out in pool.map(run_cfg, sjobs):
                sm = summarise(out)
                st.append({"stress": kw, "net": sm["net"], "in_profit": sm["in_profit"], "events": sm["events"],
                           "max_drawdown": sm["max_drawdown"], "per_event": [(k, r["pnl"] if r else None) for _, k, r in out]})
            results["stress"][sym] = st
            for x in st:
                print(f"ST {sym} {x['stress']}: net {x['net']} up {x['in_profit']}/{x['events']} dd {x['max_drawdown']}", flush=True)
            base = st[0]
            results["sizing"][sym] = {str(b): {"return_pct": round(100 * base["net"] / b, 1),
                                               "max_dd_pct": round(100 * base["max_drawdown"] / b, 1),
                                               "worst_open_pct": round(100 * abs(best["worst_open_loss"]) / b, 1)}
                                      for b in (100, 200, 500, 1000)}
            print(f"SZ {sym}: {results['sizing'][sym]}", flush=True)
    Path(a.out).write_text(json.dumps(results, default=str))
    print("written", a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
