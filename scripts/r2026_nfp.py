"""
scripts/r2026_nfp.py - the TikTok NFP pending-order grid on gold, reconstructed and tested (read-only).

Before each Non-Farm Payrolls release (08:30 New York) N buy stops are placed above the price and N sell stops
below it, `d0` away and `step` apart. A filled order takes profit `tp` dollars away (quick close), has a stop
`sl` dollars away (or none), and everything is flat `hold` seconds after the release. With `oco` the other
side's pending orders are cancelled at the first fill.

Prices: CME gold futures 1-minute bars (shared/marketdata/GC.v.0, from Oct 2025: every NFP since) walked as
open -> nearer extreme -> farther extreme -> close, with a CFD spread that widens at the release; where the
Deriv XAUUSD tick files cover the day the same rules are also run on the real bid/ask ticks, and those ticks
measure the spread Deriv actually showed around the release. Stop orders fill with slippage (more in the first
minute). Results are per 0.01 lot per order ($1 per $1 move).

    scripts/r.sh demo r2026_nfp.py --out /tmp/r2026_nfp.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import random
import statistics
import sys
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
GC_DIR = Path("/opt/algoedge/shared/marketdata/GC.v.0")
TICK_DIR = Path("/opt/algoedge/ticks/Deriv.com/XAUUSD")
# BLS Employment Situation releases (08:30 ET) covered by the stored data; Oct 2025 was not published
# (shutdown) and Sep 2025's report came out on 20 Nov 2025.
NFP = ["2025-11-20", "2025-12-16", "2026-01-09", "2026-02-11", "2026-03-06", "2026-04-03", "2026-05-08",
       "2026-06-05", "2026-07-02", "2026-08-07", "2026-09-04", "2026-10-02", "2026-11-06", "2026-12-04"]


def release_ts(d: str) -> float:
    y, m, dd = map(int, d.split("-"))
    return datetime.combine(date(y, m, dd), dtime(8, 30), NY).timestamp()


def gc_points(d: str, t0: float, s0: float, wide: list[float], adverse: bool = False) -> list[tuple]:
    """1-minute GC bars from 10 min before to 30 min after the release, as (t, bid, ask) points."""
    import pandas as pd
    p = GC_DIR / f"{d}.parquet"
    if not p.exists():
        return []
    df = pd.read_parquet(p)
    idx = pd.to_datetime(df.index)
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    ts = idx.astype("int64") // 10**9
    pts = []
    for t, o, h, l, c in zip(ts, df["open"], df["high"], df["low"], df["close"]):
        t = float(t)
        if t < t0 - 600 or t > t0 + 1800:
            continue
        sp = spread_at(t, t0, s0, wide)
        if adverse:
            path = [o, h, l, c] if c >= o else [o, l, h, c]       # the far extreme first
        else:
            path = [o, l, h, c] if c >= o else [o, h, l, c]       # down-then-up bar, up-then-down bar
        for k, px in enumerate(path):
            pts.append((t + k * 15, float(px), float(px) + sp))
    return pts


def spread_at(t: float, t0: float, s0: float, wide: list[float]) -> float:
    """CFD spread: wide[0] x normal in the release minute, wide[1] x in the next, wide[2] x up to 5 min."""
    dt = t - t0
    if 0 <= dt < 60:
        return s0 * wide[0]
    if 60 <= dt < 120:
        return s0 * wide[1]
    if 120 <= dt < 300:
        return s0 * wide[2]
    if -60 <= dt < 0:
        return s0 * 1.5
    return s0


def tick_points(d: str, t0: float) -> list[tuple]:
    import numpy as np
    p = TICK_DIR / f"{d}.npz"
    if not p.exists():
        return []
    z = np.load(p)
    keys = z.files
    tk = next((k for k in keys if "time" in k.lower()), keys[0])
    bk = next((k for k in keys if "bid" in k.lower()), None)
    ak = next((k for k in keys if "ask" in k.lower()), None)
    if bk is None or ak is None:
        return []
    t = z[tk].astype("float64")
    if t.max() > 1e11:
        t = t / 1000.0
    m = (t >= t0 - 600) & (t <= t0 + 1800)
    return [(float(a), float(b), float(c)) for a, b, c in zip(t[m], z[bk][m], z[ak][m])]


def simulate(pts: list[tuple], t0: float, cfg: dict, slip_news: float, slip_norm: float, reject_p: float = 0.0,
             rnd: random.Random | None = None) -> dict:
    N, step, d0, tp, sl, oco, hold = (cfg[k] for k in ("N", "step", "d0", "tp", "sl", "oco", "hold"))
    t_place = t0 - cfg.get("lead", 120)
    before = [p for p in pts if p[0] <= t_place]
    if not before:
        return {"ok": False}
    ref = (before[-1][1] + before[-1][2]) / 2
    pend = [("B", ref + d0 + i * step) for i in range(N)] + [("S", ref - d0 - i * step) for i in range(N)]
    open_, closed = [], []
    max_open = 0
    side_filled = None
    for t, bid, ask in pts:
        if t <= t_place:
            continue
        slip = slip_news if 0 <= t - t0 < 60 else slip_norm
        if t >= t0 + hold:
            for s, e, tpx, slx in open_:
                closed.append((s, e, bid if s == "B" else ask, "time"))
            open_, pend = [], []
            break
        keep = []
        for s, px in pend:
            hit = (s == "B" and ask >= px) or (s == "S" and bid <= px)
            if not hit:
                keep.append((s, px))
                continue
            if rnd is not None and reject_p and 0 <= t - t0 < 60 and rnd.random() < reject_p:
                continue                                  # rejected / requote: the order is gone
            if s == "B":
                e = max(px, ask) + slip
                open_.append(("B", e, e + tp, e - sl if sl else None))
            else:
                e = min(px, bid) - slip
                open_.append(("S", e, e - tp, e + sl if sl else None))
            side_filled = side_filled or s
        pend = keep
        if oco and side_filled:
            pend = [o for o in pend if o[0] == side_filled]
        still = []
        for s, e, tpx, slx in open_:
            if s == "B":
                if bid >= tpx:
                    closed.append((s, e, tpx, "tp"))
                    continue
                if slx is not None and bid <= slx:
                    closed.append((s, e, min(slx, bid) - slip, "sl"))
                    continue
            else:
                if ask <= tpx:
                    closed.append((s, e, tpx, "tp"))
                    continue
                if slx is not None and ask >= slx:
                    closed.append((s, e, max(slx, ask) + slip, "sl"))
                    continue
            still.append((s, e, tpx, slx))
        open_ = still
        max_open = max(max_open, len(open_))
    if open_:
        t, bid, ask = pts[-1]
        for s, e, tpx, slx in open_:
            closed.append((s, e, bid if s == "B" else ask, "end"))
    pnl = [(x - e) if s == "B" else (e - x) for s, e, x, _ in closed]
    return {"ok": True, "fills": len(closed), "pnl": round(sum(pnl), 2), "wins": sum(1 for p in pnl if p > 0),
            "losses": sum(1 for p in pnl if p < 0), "gw": sum(p for p in pnl if p > 0), "gl": -sum(p for p in pnl if p < 0),
            "max_open": max_open, "tp": sum(1 for c in closed if c[3] == "tp"), "sl": sum(1 for c in closed if c[3] == "sl"),
            "trade_pnls": [round(p, 2) for p in pnl]}


def move_profile(pts, t0):
    """How the release moved: biggest up and down from the pre-release mid in 10 minutes, and a whipsaw flag."""
    before = [p for p in pts if p[0] <= t0 - 120]
    if not before:
        return None
    ref = (before[-1][1] + before[-1][2]) / 2
    win = [p for p in pts if t0 <= p[0] <= t0 + 600]
    if not win:
        return None
    hi = max(p[1] for p in win) - ref
    lo = ref - min(p[1] for p in win)
    first_up = next((p[0] for p in win if p[1] - ref >= 4), None)
    first_dn = next((p[0] for p in win if ref - p[1] >= 4), None)
    whip = bool(first_up and first_dn and hi >= 6 and lo >= 6)
    return {"up": round(hi, 1), "down": round(lo, 1), "whipsaw": whip,
            "first": "up" if first_up and (not first_dn or first_up < first_dn) else ("down" if first_dn else "none")}


def agg(res: list[dict]) -> dict:
    ok = [r for r in res if r.get("ok")]
    fills = sum(r["fills"] for r in ok)
    gw, gl = sum(r["gw"] for r in ok), sum(r["gl"] for r in ok)
    ev = [r["pnl"] for r in ok]
    eq = pk = dd = 0.0
    for p in ev:
        eq += p
        pk = max(pk, eq)
        dd = max(dd, pk - eq)
    trades = [p for r in ok for p in r["trade_pnls"]]
    losses = [p for p in trades if p < 0]
    wins = [p for p in trades if p > 0]
    return {"events": len(ok), "fills": fills, "wr": round(100 * len(wins) / len(trades), 1) if trades else None,
            "net": round(sum(ev), 2), "pf": round(gw / gl, 2) if gl else None, "maxdd": round(dd, 2),
            "worst_event": round(min(ev), 2) if ev else None, "best_event": round(max(ev), 2) if ev else None,
            "avg_trade": round(sum(trades) / len(trades), 2) if trades else None,
            "avg_win": round(statistics.mean(wins), 2) if wins else None,
            "avg_loss": round(statistics.mean(losses), 2) if losses else None,
            "worst_trade": round(min(trades), 2) if trades else None,
            "events_up": sum(1 for p in ev if p > 0), "max_open": max((r["max_open"] for r in ok), default=0),
            "per_event": [r.get("pnl") for r in res]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/r2026_nfp.json")
    ap.add_argument("--s0", type=float, default=0.30, help="normal gold CFD spread in $")
    ap.add_argument("--wide", default="5,3,1.5", help="spread multiples: release minute, next minute, to 5 min")
    ap.add_argument("--slip-news", type=float, default=0.50)
    ap.add_argument("--slip-norm", type=float, default=0.05)
    a = ap.parse_args()
    wide = [float(x) for x in a.wide.split(",")]
    events = []
    for d in NFP:
        t0 = release_ts(d)
        gp = gc_points(d, t0, a.s0, wide)
        tp_ = tick_points(d, t0)
        info = {"date": d, "t0": t0, "gc_points": len(gp), "tick_points": len(tp_)}
        if gp:
            info["move_gc"] = move_profile(gp, t0)
            # where the biggest 1-minute range was (a check on the bars' clock)
            rng = {}
            for t, b, _ in gp:
                m = int(t // 60 * 60)
                lo, hi = rng.get(m, (b, b))
                rng[m] = (min(lo, b), max(hi, b))
            mx = max(rng.items(), key=lambda kv: kv[1][1] - kv[1][0])
            info["gc_biggest_minute_vs_release_s"] = mx[0] - t0
            info["gc_biggest_minute_range"] = round(mx[1][1] - mx[1][0], 1)
        if tp_:
            sp_norm = [b - a_ for (t, a_, b) in tp_ if t < t0 - 300]
            sp_rel = [b - a_ for (t, a_, b) in tp_ if t0 <= t < t0 + 60]
            sp_2 = [b - a_ for (t, a_, b) in tp_ if t0 + 60 <= t < t0 + 300]
            info["deriv_spread"] = {"normal_median": round(statistics.median(sp_norm), 3) if sp_norm else None,
                                    "release_min_median": round(statistics.median(sp_rel), 3) if sp_rel else None,
                                    "release_min_max": round(max(sp_rel), 3) if sp_rel else None,
                                    "next_4min_median": round(statistics.median(sp_2), 3) if sp_2 else None,
                                    "ticks_release_min": len(sp_rel)}
            info["move_ticks"] = move_profile(tp_, t0)
        events.append(info)
        print(f"{d} gc {len(gp)} ticks {len(tp_)} move {info.get('move_gc')} biggest-min@{info.get('gc_biggest_minute_vs_release_s')}s "
              f"spread {info.get('deriv_spread')}", flush=True)

    pts_gc = {e["date"]: gc_points(e["date"], e["t0"], a.s0, wide) for e in events if e["gc_points"]}
    grid = {"N": [1, 3, 5, 10], "step": [0.5, 1.0, 2.0], "d0": [0.5, 1.5, 3.0], "tp": [1.0, 2.0, 4.0],
            "sl": [3.0, 6.0, None], "oco": [False, True], "hold": [120, 600], "lead": [120, 15]}
    keys = list(grid)
    results = []
    for combo in itertools.product(*grid.values()):
        cfg = dict(zip(keys, combo))
        if cfg["N"] == 1 and cfg["step"] != 1.0:
            continue
        res = [simulate(pts_gc[d], e["t0"], cfg, a.slip_news, a.slip_norm) if d in pts_gc else {"ok": False}
               for e in events for d in [e["date"]]]
        results.append((cfg, agg(res)))
    print(f"configs: {len(results)}", flush=True)

    def score(x):
        s = x[1]
        return (s["net"] / (s["maxdd"] + 5)) if s["fills"] >= 10 else -1e9
    ranked = sorted(results, key=score, reverse=True)
    tiktok = {"N": 10, "step": 1.0, "d0": 1.5, "tp": 2.0, "sl": None, "oco": False, "hold": 600, "lead": 120}
    straddle = {"N": 1, "step": 1.0, "d0": 1.5, "tp": 4.0, "sl": 6.0, "oco": True, "hold": 600, "lead": 120}
    find = lambda c: next((r for r in results if r[0] == c), None)  # noqa: E731
    named = {"TikTok-style (10+10, $1 apart, TP $2, no stop, both sides kept, 10 min)": find(tiktok),
             "Baseline: one buy stop + one sell stop, OCO, TP $4, SL $6": find(straddle)}
    # by layer count: the best config for each N
    by_n = {}
    for n in grid["N"]:
        best = next((r for r in ranked if r[0]["N"] == n), None)
        if best:
            by_n[n] = best
    # stress the top 5 + the named ones: wider spread, more slippage, adverse bar path, rejections
    stress = []
    rnd = random.Random(11)
    to_stress = [r[0] for r in ranked[:5]] + [tiktok, straddle]
    for cfg in to_stress:
        row = {"cfg": cfg}
        for name, kw in (("base", {}), ("spread x2", {"s0": a.s0 * 2}), ("slippage x3", {"slip": 3}),
                         ("adverse bar path", {"adverse": True}), ("15% rejected in 1st minute", {"rej": 0.15})):
            res = []
            for e in events:
                if not e["gc_points"]:
                    continue
                pts = gc_points(e["date"], e["t0"], kw.get("s0", a.s0), wide, kw.get("adverse", False))
                res.append(simulate(pts, e["t0"], cfg, a.slip_news * kw.get("slip", 1), a.slip_norm * kw.get("slip", 1),
                                    kw.get("rej", 0.0), rnd))
            g = agg(res)
            row[name] = {k: g[k] for k in ("net", "pf", "maxdd", "wr", "fills", "worst_event")}
        stress.append(row)
    # the same configs on Deriv's real ticks where they exist
    on_ticks = []
    for cfg in to_stress:
        res, dates = [], []
        for e in events:
            if e["tick_points"]:
                pts = tick_points(e["date"], e["t0"])
                res.append(simulate(pts, e["t0"], cfg, a.slip_news * 0.5, a.slip_norm))
                dates.append(e["date"])
        if res:
            g = agg(res)
            gcres = [simulate(pts_gc[d], release_ts(d), cfg, a.slip_news, a.slip_norm) for d in dates if d in pts_gc]
            on_ticks.append({"cfg": cfg, "dates": dates, "ticks": {k: g[k] for k in ("net", "pf", "wr", "fills", "per_event")},
                             "gc_same_days": {k: agg(gcres)[k] for k in ("net", "pf", "wr", "fills", "per_event")}})
    out = {"events": events, "assumptions": {"s0": a.s0, "wide": wide, "slip_news": a.slip_news, "slip_norm": a.slip_norm,
                                             "grid": {k: [str(x) for x in v] for k, v in grid.items()}},
           "top": [{"cfg": c, **s} for c, s in ranked[:15]],
           "worst": [{"cfg": c, **s} for c, s in sorted(results, key=lambda x: x[1]["net"])[:5]],
           "named": {k: ({"cfg": v[0], **v[1]} if v else None) for k, v in named.items()},
           "by_n": {str(n): {"cfg": v[0], **v[1]} for n, v in by_n.items()},
           "share_positive": round(100 * sum(1 for _, s in results if s["net"] > 0) / len(results), 1),
           "stress": stress, "on_ticks": on_ticks}
    Path(a.out).write_text(json.dumps(out, default=str))
    print(json.dumps({"named": out["named"], "top3": out["top"][:3], "share_positive": out["share_positive"]},
                     default=str)[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
