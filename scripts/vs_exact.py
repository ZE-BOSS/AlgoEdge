"""
scripts/vs_exact.py - the five video strategies (seven rule sets) re-run ONLY on the assets each video trades,
1 Jan 2026 to date, every variation of scripts/video_strats.py's grid plus order flow where futures flow exists.

    scripts/r.sh demo vs_exact.py [--only 3,4] [--start 2026-01-01] [--end 2026-12-03] [--split 2026-07-15]

Per strategy x asset x timeframe it keeps:
  * the video's own setting (vs_report.VIDEO) - "as taught"
  * the walk-forward pick: best R/trade on the first half (>= 15 trades), judged on the second half
  * the best over the whole period (in-sample, for reference only)
  * how many variations were positive in both halves
  * order flow (gold, US Tech 100, Wall Street 30): the video setting and the top 5 first-half picks again with
    each flow gate (cover = only bars that have flow data, delta, absorb, any)
with full stats (trades, win rate, R, R/trade, PF, max DD in R, longest win/loss streak, best/worst trade, monthly
R, growth at 1/2/5% risk) and the trade list (fill time, side, R, exit reason) for the TradingView comparison.
Writes data/vs_exact.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time as _time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from video_strats import BTC, FLOW_ASSETS, PLAN, REAL, monthly  # noqa: E402
from vs_common import (ROOT, compound, flow_bars, flow_for, flow_ok, fmt, htf_map, load, metrics,  # noqa: E402
                       simulate, trend_state)
from vs_report import VIDEO, VIDEO_ASSETS  # noqa: E402
from vs_strats import STRATS, ny_session_mask  # noqa: E402

# the timeframe(s) each video trades on (the study grid also tried others)
VIDEO_TF = {"1a": ["H1", "M15"], "1b": ["H1", "M15"], "1c": ["M5", "M15"], "2": ["M15", "H1"],
            "3": ["M15", "H1", "M5"], "4": ["H1", "M15"], "5": ["M5", "M15"]}


def stats(tr, split_t):
    a, b, c = metrics(tr, split_t)
    g = {f"x{k}": round(compound(tr, k)[0], 3) for k in (1, 2, 5)}
    g.update({f"dd{k}": round(compound(tr, k)[1] * 100, 1) for k in (1, 2, 5)})
    return {"all": a, "train": b, "test": c, "growth": g, "months": monthly(tr)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    ap.add_argument("--split", default="2026-07-15")
    ap.add_argument("--out", default=str(ROOT / "data" / "vs_exact.json"))
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    start = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc) + timedelta(days=1)
    t0s = int(start.timestamp())
    split_t = int(datetime.fromisoformat(a.split).replace(tzinfo=timezone.utc).timestamp())
    only = {x.strip() for x in a.only.split(",") if x.strip()}
    out_path = Path(a.out)
    out = json.loads(out_path.read_text()) if out_path.exists() else {}
    cache, flows = {}, {}

    def bars(sym, tf):
        if (sym, tf) not in cache:
            if mt5.symbol_info(sym) is None:
                cache[(sym, tf)] = None
            else:
                mt5.symbol_select(sym, True)
                cache[(sym, tf)] = load(mt5, sym, tf, start - timedelta(days=30), end)
        return cache[(sym, tf)]

    for code, plan in PLAN.items():
        if only and code not in only:
            continue
        gen = STRATS[plan["key"]]
        grid = list(plan["grid"])
        if VIDEO[code] not in grid:
            grid.append(VIDEO[code])
        for sym in sorted(VIDEO_ASSETS[code]):
            for tf in VIDEO_TF[code]:
                key = f"{code}|{sym}|{tf}"
                D = bars(sym, tf)
                if D is None or len(D["t"]) < 300:
                    print(f"{key}: no data", flush=True)
                    continue
                ctx = {}
                if plan.get("htf"):
                    H = bars(sym, plan["htf"])
                    if H is not None:
                        ctx["htf_trend"] = htf_map(D, H, trend_state(H, 3))
                if plan.get("session_for_real") and sym in REAL and sym != BTC:
                    ctx["session"] = ny_session_mask(D)
                t0 = _time.time()
                rows = []
                for p in grid:
                    sigs, x1, x2 = gen(D, p, ctx)
                    tr = [x for x in simulate(D, sigs, x1, x2) if x["t"] >= t0s]
                    st = stats(tr, split_t)
                    rows.append((p, st, tr))
                vid = next(r for r in rows if r[0] == VIDEO[code])
                elig = [r for r in rows if r[1]["train"].get("n", 0) >= 15]
                wf = max(elig, key=lambda r: r[1]["train"]["E"]) if elig else None
                best = max((r for r in rows if r[1]["all"].get("n", 0) >= 20), key=lambda r: r[1]["all"]["R"],
                           default=None)
                both = [r for r in rows if r[1]["train"].get("n", 0) >= 15 and r[1]["test"].get("n", 0) >= 10
                        and r[1]["train"]["E"] > 0 and r[1]["test"]["E"] > 0]
                nel = sum(1 for r in rows if r[1]["train"].get("n", 0) >= 15 and r[1]["test"].get("n", 0) >= 10)
                rec = {"strategy": plan["key"], "asset": sym, "tf": tf, "bars": len(D["t"]),
                       "from": datetime.fromtimestamp(int(D["t"][0]), timezone.utc).isoformat()[:16],
                       "n_variations": len(rows), "eligible": nel, "pos_both": len(both),
                       "all_R": [round(r[1]["all"].get("R", 0.0), 2) for r in rows],
                       "video": {"params": vid[0], **vid[1], "trades": vid[2]},
                       "wf": ({"params": wf[0], **wf[1], "trades": wf[2]} if wf else None),
                       "best": ({"params": best[0], **best[1]} if best else None), "flow": []}
                print(f"\n{key}: {len(rows)} variations, {len(D['t'])} bars from {rec['from']}, "
                      f"{_time.time() - t0:.0f}s, positive in both halves {len(both)}/{nel}", flush=True)
                print(f"  VIDEO {fmt(vid[1]['all'])} | 2nd half {fmt(vid[1]['test'])}", flush=True)
                if wf:
                    print(f"  WF    {wf[0]}\n        1st {fmt(wf[1]['train'])}\n        2nd {fmt(wf[1]['test'])}",
                          flush=True)
                if best:
                    print(f"  BEST  {best[0]}\n        {fmt(best[1]['all'])}", flush=True)
                if sym in FLOW_ASSETS:
                    if sym not in flows:
                        flows[sym] = flow_for(sym)
                    F = flows[sym]
                    if F is not None:
                        FB = flow_bars(D, F)
                        cand = [vid] + sorted(elig, key=lambda r: -r[1]["train"]["E"])[:5]
                        seen = []
                        for p, _, _ in cand:
                            if p in seen:
                                continue
                            seen.append(p)
                            for mode in ("cover", "delta", "absorb", "any"):
                                def gate(j, d, mode=mode):
                                    if mode == "cover":
                                        v = FB["vol"][j]
                                        return bool(np.isfinite(v) and v > 0)
                                    return bool(flow_ok(FB, j, d, mode))
                                sigs, x1, x2 = gen(D, p, dict(ctx, gate=gate))
                                tr = [x for x in simulate(D, sigs, x1, x2) if x["t"] >= t0s]
                                st = stats(tr, split_t)
                                rec["flow"].append({"params": p, "mode": mode, **st,
                                                    "video": p == VIDEO[code]})
                                print(f"    flow {mode:6s} {'VIDEO ' if p == VIDEO[code] else ''}{fmt(st['all'])}",
                                      flush=True)
                out[key] = rec
                out_path.write_text(json.dumps(out))
    print(f"\nDONE -> {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
