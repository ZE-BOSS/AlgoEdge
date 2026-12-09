"""Always-on stop grid research (news grid without the news) - run ON THE SERVER, at low priority.

    # 1. ticks from the demo terminal (read-only, throttled)
    cd /opt/algoedge/demo/app && sudo -u algoedge bash -c 'set -a; . ../instance.env; set +a; \
        PYTHONPATH=. nice -n 19 ../venv/bin/python /opt/algoedge/research/r2026/grid/r2026_grid_research.py fetch 75'
    # 2. the research (no MT5 needed)
    ... nice -n 19 ../venv/bin/python .../r2026_grid_research.py run

Distances are in units of A = the median 1-minute bar range of the instrument over the test period, so one set of
settings means the same thing on gold, EURUSD or Volatility 75. Money: a POT (default $500) carved out of a $10,000
fund, profits above the pot swept back to the fund every `harvest`, a blown pot replaced from the fund.
"""
from __future__ import annotations

import itertools
import json
import os
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from r2026_grid_sim import STAT_NAMES, lots_for, run  # noqa: E402

DATA = HERE / "ticks"
OUT = HERE / "out"
FUND = 10_000.0
H = 3600.0

WANT = ["XAUUSD", "US Tech 100", "EURUSD", "GBPUSD", "USDJPY",
        "Volatility 75 Index", "Volatility 75 (1s) Index", "Volatility 100 Index", "Volatility 25 Index",
        "Jump 50 Index", "Jump 100 Index", "Step Index", "Crash 1000 Index", "Boom 1000 Index",
        "Crash 500 Index", "Boom 500 Index"]


# ───────────────────────────────────────────────────────────────── data
def fetch(days: int) -> None:
    import datetime as dt

    import backend  # noqa: F401  MT5 bridge
    import MetaTrader5 as mt5
    if not mt5.initialize():
        raise SystemExit(f"MT5: {mt5.last_error()}")
    DATA.mkdir(parents=True, exist_ok=True)
    names = {s.name.lower(): s.name for s in (mt5.symbols_get() or [])}
    end = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)
    start = end - dt.timedelta(days=days)
    specs = json.loads((DATA / "specs.json").read_text()) if (DATA / "specs.json").exists() else {}
    for want in WANT:
        sym = names.get(want.lower())
        if not sym:
            print("missing", want, flush=True)
            continue
        if sym in specs and (DATA / f"{sym.replace(' ', '_')}.npz").exists():
            continue                                   # already fetched (re-run after an interruption)
        mt5.symbol_select(sym, True)
        si = mt5.symbol_info(sym)
        parts, a = [], start
        while a < end:
            b = min(a + dt.timedelta(hours=6), end)
            r = mt5.copy_ticks_range(sym, a, b, mt5.COPY_TICKS_ALL)
            if r is not None and len(r):
                parts.append(np.column_stack([r["time_msc"] / 1000.0, r["bid"], r["ask"]]))
            a = b
            time.sleep(0.15)
        if not parts:
            print("no ticks", sym, mt5.last_error(), flush=True)
            continue
        x = np.concatenate(parts)
        x = x[(x[:, 1] > 0) & (x[:, 2] >= x[:, 1])]
        _, idx = np.unique(x[:, 0], return_index=True)
        x = x[idx]
        np.savez_compressed(DATA / f"{sym.replace(' ', '_')}.npz", t=x[:, 0], bid=x[:, 1], ask=x[:, 2])
        specs[sym] = {"pv": float(si.trade_tick_value) / float(si.trade_tick_size), "vmin": si.volume_min,
                      "vstep": si.volume_step, "vmax": si.volume_max, "digits": si.digits, "contract": si.trade_contract_size,
                      "ticks": int(len(x)), "from": float(x[0, 0]), "to": float(x[-1, 0])}
        print("ok", sym, len(x), round(specs[sym]["pv"], 4), flush=True)
        (DATA / "specs.json").write_text(json.dumps(specs, indent=1))


def load(sym: str):
    d = np.load(DATA / f"{sym.replace(' ', '_')}.npz")
    t, bid, ask = d["t"].astype(np.float64), d["bid"].astype(np.float64), d["ask"].astype(np.float64)
    return t, bid, ask


def m1_ranges(t, bid, ask):
    mid = 0.5 * (bid + ask)
    m = (t // 60).astype(np.int64)
    edges = np.flatnonzero(np.diff(m)) + 1
    starts = np.r_[0, edges]
    hi = np.maximum.reduceat(mid, starts)
    lo = np.minimum.reduceat(mid, starts)
    return float(np.median(hi - lo)), float(np.median(ask - bid))


def _blocks(t, span):
    blk = (t // span).astype(np.int64)
    starts = np.r_[0, np.flatnonzero(np.diff(blk)) + 1]
    return blk, starts


def day_regimes(t, bid, ask):
    """Per UTC day: efficiency ratio of 5-minute closes (|net move| / path length) and the day's range."""
    mid = 0.5 * (bid + ask)
    blk, starts = _blocks(t, 86400)
    ends = np.r_[starts[1:], len(t)]
    out = {}
    for a, b in zip(starts, ends):
        if b - a < 500:
            continue
        tt, mm = t[a:b], mid[a:b]
        k = (tt // 300).astype(np.int64)
        e = np.r_[np.flatnonzero(np.diff(k)), len(k) - 1]
        c = mm[e]
        path = np.abs(np.diff(c)).sum()
        out[int(blk[a])] = {"er": float(abs(c[-1] - c[0]) / path) if path > 0 else 0.0, "range": float(mm.max() - mm.min())}
    return out


def zone_mask(t, bid, ask, A, z):
    """1 where the price is within z*A of the previous day's high/low or the previous 4-hour block's high/low
    (levels the market often rejects from); new grids only start there."""
    mid = 0.5 * (bid + ask)
    allow = np.zeros(len(t), np.uint8)
    for span in (86400, 4 * 3600):
        blk, starts = _blocks(t, span)
        hi = np.maximum.reduceat(mid, starts)
        lo = np.minimum.reduceat(mid, starts)
        ids = blk[starts]
        pos = np.searchsorted(ids, blk)            # index of each tick's block
        prev_ok = (pos > 0) & (ids[np.maximum(pos - 1, 0)] == blk - 1)
        ph = np.where(prev_ok, hi[np.maximum(pos - 1, 0)], np.nan)
        pl = np.where(prev_ok, lo[np.maximum(pos - 1, 0)], np.nan)
        near = (np.abs(mid - ph) <= z * A) | (np.abs(mid - pl) <= z * A)
        allow |= near.astype(np.uint8)
    return allow


def hours_mask(t, h0, h1):
    h = ((t % 86400) // 3600).astype(np.int64)
    return ((h >= h0) & (h < h1)).astype(np.uint8) if h0 < h1 else ((h >= h0) | (h < h1)).astype(np.uint8)


# ───────────────────────────────────────────────────────────────── one run
_G = {}


def _init(sym):
    t, bid, ask = load(sym)
    spec = json.loads((DATA / "specs.json").read_text())[sym]
    A, spr = m1_ranges(t, bid, ask)
    _G.update(sym=sym, t=t, bid=bid, ask=ask, spec=spec, A=A, spr=spr, day0=int(t[0] // 86400),
              nd=int(t[-1] // 86400) - int(t[0] // 86400) + 1, allow1=np.ones(len(t), np.uint8), masks={})


def one(c: dict) -> dict:
    g = _G
    A, spec = g["A"], g["spec"]
    step, trd = c["k"] * A, c["m"] * A
    off = 1.2 * step
    trs = step if c.get("ts") else 0.0
    tst = max(0.1 * step, 10 ** -spec["digits"])
    slip = c.get("slipx", 1.0) * 0.25 * g["spr"]
    pot = c.get("pot", 500.0)
    L, side_risk = lots_for(c["lv"], c["lad"], pot, c.get("risk", 0.25), trd, slip, spec["pv"], spec["vmin"],
                            spec["vstep"], spec["vmax"])
    mk = c.get("mask")
    if mk:
        if mk not in g["masks"]:
            kind, a1, a2 = mk.split(":")
            g["masks"][mk] = (zone_mask(g["t"], g["bid"], g["ask"], A, float(a1)) if kind == "zone"
                              else hours_mask(g["t"], int(a1), int(a2)))
        allow = g["masks"][mk]
    else:
        allow = g["allow1"]
    st, daily, curve, bt = run(g["t"], g["bid"], g["ask"], allow, L, step, off, trd, trd, trs, tst, slip, c["mode"],
                               c.get("cool", 0.0), spec["pv"], pot, FUND, c.get("harvest", H), c.get("blow", 0.02),
                               c.get("lock", 0), g["day0"], g["nd"], 4 * 3600.0)
    s = dict(zip(STAT_NAMES, (float(x) for x in st)))
    eq = curve
    dd = float(np.max(np.maximum.accumulate(eq) - eq)) if len(eq) else 0.0
    out = {**{k: v for k, v in c.items()}, "net": round(s["final"] - FUND, 2), "blows": int(s["blows"]),
           "harvests": int(s["harvests"]), "harvested": round(s["harvested"], 2), "injected": round(s["injected"], 2),
           "closes": int(s["closes"]), "win_rate": round(100 * s["wins"] / max(1, s["closes"]), 1),
           "pf": round(s["gross_win"] / s["gross_loss"], 3) if s["gross_loss"] > 0 else None,
           "max_lots": round(s["max_lots"], 2), "fund_dd": round(dd, 2), "base_lot": float(L[0]),
           "side_risk": round(side_risk, 2), "grids": int(s["grids"]), "fills": int(s["fills"]),
           "trade_pnl": round(float(daily.sum()), 2),
           "ruin_day": round((s["ruin_t"] - g["t"][0]) / 86400, 1) if s["ruin_t"] > 0 else None}
    if c.get("keep"):
        out["daily"] = [round(x, 2) for x in daily]
        out["curve"] = [round(x, 1) for x in eq[:: max(1, len(eq) // 90)]]
        out["blow_t"] = [int(x) for x in bt[:400]]
    return out


def sweep(sym: str, configs: list[dict], procs: int = 2) -> list[dict]:
    with Pool(procs, initializer=_init, initargs=(sym,)) as p:
        return p.map(one, configs, chunksize=4)


def score(r):           # money made per unit of fund drawdown, penalising blown pots
    return r["net"] / (r["fund_dd"] + 0.25 * r["blows"] * r.get("pot", 500.0) + 100.0)


def compact(r, extra=()):
    keys = ["k", "m", "lv", "lad", "mode", "ts", "risk", "pot", "harvest", "lock", "cool", "mask", "slipx",
            "net", "blows", "harvests", "harvested", "closes", "win_rate", "pf", "max_lots", "fund_dd", "base_lot",
            "side_risk", "grids", "trade_pnl", "ruin_day"] + list(extra)
    return {k: r[k] for k in keys if k in r}


# ───────────────────────────────────────────────────────────────── stages
def run_all(only: list[str] | None = None) -> None:
    OUT.mkdir(exist_ok=True)
    specs = json.loads((DATA / "specs.json").read_text())
    res = json.loads((OUT / "grid.json").read_text()) if (OUT / "grid.json").exists() else {}

    def save():
        (OUT / "grid.json").write_text(json.dumps(res, default=float))

    gold = next((s for s in specs if s.upper().startswith("XAUUSD")), None)
    # ---------- stage 1: gold, every shape of grid
    if gold and (not only or "gold" in only):
        t0 = time.time()
        _init(gold)
        meta = {"A": _G["A"], "spread": _G["spr"], "ticks": len(_G["t"]), "from": _G["t"][0], "to": _G["t"][-1],
                "regimes": day_regimes(_G["t"], _G["bid"], _G["ask"])}
        grid = [dict(k=k, m=m, lv=lv, lad=lad, mode=mode, ts=ts)
                for k, m, lv, lad, mode, ts in itertools.product((0.25, 0.5, 1.0), (0.5, 1.0, 2.0, 4.0), (3, 5, 10, 15, 20),
                                                                 ("flat", "double_pairs"), (0, 1, 2, 3), (0, 1))]
        s1 = sweep(gold, grid)
        s1.sort(key=score, reverse=True)
        res["gold"] = {"meta": meta, "n1": len(s1), "pos1": sum(r["net"] > 0 for r in s1),
                       "s1_top": [compact(r) for r in s1[:25]], "s1_worst": [compact(r) for r in s1[-5:]],
                       "s1_by": {}}
        for key in ("k", "m", "lv", "lad", "mode", "ts"):
            by = {}
            for r in s1:
                by.setdefault(str(r[key]), []).append(r["net"])
            res["gold"]["s1_by"][key] = {v: [round(float(np.median(x)), 1), round(float(np.mean(np.array(x) > 0)) * 100, 1),
                                             round(float(np.max(x)), 1)] for v, x in by.items()}
        save()
        print("stage1", len(s1), "pos", res["gold"]["pos1"], f"{time.time() - t0:.0f}s", flush=True)
        # ---------- stage 2: the best shapes x money management
        top = [compact(r) for r in s1[:8]]
        shapes = [{k: r[k] for k in ("k", "m", "lv", "lad", "mode", "ts")} for r in top]
        hv = (900.0, 1800.0, 3600.0, 4 * H, 8 * H, 16 * H, 24 * H, 0.0)
        cfg2 = [dict(**sh, harvest=h, pot=p, risk=rk, lock=0) for sh in shapes for h in hv
                for p in (200.0, 500.0, 1000.0) for rk in (0.1, 0.25, 0.5, 1.0)]
        cfg2 += [dict(**shapes[0], harvest=h, pot=500.0, risk=0.25, lock=1) for h in hv]
        s2 = sweep(gold, cfg2)
        res["gold"]["s2"] = [compact(r) for r in s2]
        save()
        print("stage2", len(s2), f"{time.time() - t0:.0f}s", flush=True)
        # ---------- stage 3: levels on the best shape, reopen delay, zones, sessions, slippage; daily P&L kept
        best = shapes[0]
        s3 = []
        for lv in (3, 5, 10, 15, 20):
            for p in (200.0, 500.0, 1000.0):
                s3.append(dict(best, lv=lv, pot=p, tag="levels"))
        for cool in (0.0, 900.0, 3600.0, 4 * H):
            s3.append(dict(best, cool=cool, tag="cool"))
        for mode in (0, 1, 2, 3):
            s3.append(dict(best, mode=mode, tag="mode", keep=True))
        for z in (0.5, 1.0, 2.0):
            s3.append(dict(best, mask=f"zone:{z}:0", tag="zone"))
        for h0, h1 in ((0, 7), (7, 12), (12, 17), (17, 21), (7, 17), (12, 21)):
            s3.append(dict(best, mask=f"hours:{h0}:{h1}", tag="hours"))
        for sx in (1.0, 2.0, 3.0):
            s3.append(dict(best, slipx=sx, tag="slip"))
        for sh in shapes[:5]:
            s3.append(dict(sh, tag="best", keep=True))
        out3 = sweep(gold, s3)
        res["gold"]["s3"] = [compact(r, ("tag", "daily", "curve", "blow_t")) for r in out3]
        save()
        print("stage3", len(out3), f"{time.time() - t0:.0f}s", flush=True)
    # ---------- stage 4: every other market, same settings in A units
    others = [s for s in specs if s != gold]
    res.setdefault("markets", {})
    for sym in others:
        if only and sym not in only and "markets" not in only:
            continue
        t0 = time.time()
        _init(sym)
        meta = {"A": _G["A"], "spread": _G["spr"], "ticks": len(_G["t"]), "from": _G["t"][0], "to": _G["t"][-1],
                "pv": specs[sym]["pv"], "vmin": specs[sym]["vmin"]}
        grid = [dict(k=k, m=m, lv=lv, lad=lad, mode=mode, ts=0)
                for k, m, lv, lad, mode in itertools.product((0.5, 1.0), (1.0, 2.0, 4.0), (3, 5, 10), ("flat", "double_pairs"), (0, 1, 2, 3))]
        rs = sweep(sym, grid)
        rs.sort(key=score, reverse=True)
        bestc = {k: rs[0][k] for k in ("k", "m", "lv", "lad", "mode", "ts")}
        kept = sweep(sym, [dict(bestc, keep=True)])[0]
        res["markets"][sym] = {"meta": meta, "n": len(rs), "pos": sum(r["net"] > 0 for r in rs),
                               "top": [compact(r) for r in rs[:6]], "median_net": float(np.median([r["net"] for r in rs])),
                               "best_daily": kept["daily"], "best_curve": kept["curve"]}
        save()
        print("market", sym, len(rs), "pos", res["markets"][sym]["pos"], "best", rs[0]["net"], f"{time.time() - t0:.0f}s", flush=True)
    print("ALL_DONE", flush=True)


if __name__ == "__main__":
    os.nice(0)
    if sys.argv[1] == "fetch":
        fetch(int(sys.argv[2]) if len(sys.argv) > 2 else 75)
    else:
        run_all(sys.argv[2:] or None)
