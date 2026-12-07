"""
scripts/r2026_spider.py - the "Gold Spider" NFP grid from the TikTok video (quantixengine, 4 Dec 2026), tested.

What the video shows (XAUUSD M1, cent account): before the release, 20 buy stops above and 20 sell stops below
the price, $1 apart, the first about $1.2 from the price, lots doubling every second level
(0.01, 0.01, 0.02, 0.02, 0.04 ... 5.12, 5.12). After the spike the filled side carries trailing stops; the
other side's stops stay in place. Exit rules are not shown, so several plausible ones are tested.

Units: P/L in $ per $1 move for a base lot of 0.01 standard lot (the 0.01 orders), so the 5.12 orders
weigh 512. On a cent account divide by 100 for dollars.

    scripts/r.sh demo r2026_spider.py
"""
from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r2026_nfp import NFP, gc_points, release_ts, tick_points  # noqa: E402

S0, WIDE, SLIP_NEWS, SLIP_NORM = 0.16, [3.0, 2.0, 1.5], 0.50, 0.05


def lots(n: int, kind: str) -> list[int]:
    if kind == "flat":
        return [1] * n
    return [2 ** (i // 2) for i in range(n)]          # 1,1,2,2,4,4,...


def sim(pts, t0, c, slip_news=SLIP_NEWS, slip_norm=SLIP_NORM, rnd=None):
    """c may also carry: lag = seconds between the EA's trailing-stop updates (server round trip during news),
    rej = chance a stop order triggering in the release minute is rejected (requote / off quotes)."""
    lag, rej = c.get("lag", 0.0), c.get("rej", 0.0)
    t_place = t0 - c["lead"]
    before = [p for p in pts if p[0] <= t_place]
    if not before:
        return None
    ref = (before[-1][1] + before[-1][2]) / 2
    L = lots(c["n"], c["lots"])
    pend = [("B", ref + c["d0"] + i * c["step"], L[i], i) for i in range(c["n"])] + \
           [("S", ref - c["d0"] - i * c["step"], L[i], i) for i in range(c["n"])]
    pos = []            # [side, entry, lot, stop, last trail update]
    pnl = 0.0
    worst_float = 0.0
    max_lots = 0
    filled = {"B": 0, "S": 0}
    for t, bid, ask in pts:
        if t <= t_place:
            continue
        slip = slip_news if 0 <= t - t0 < 60 else slip_norm
        if t >= t0 + c["hold"]:
            break
        keep = []
        for s, px, lot, i in pend:
            if (s == "B" and ask >= px) or (s == "S" and bid <= px):
                if rej and rnd is not None and 0 <= t - t0 < 60 and rnd.random() < rej:
                    continue
                e = max(px, ask) + slip if s == "B" else min(px, bid) - slip
                pos.append([s, e, lot, None, t])
                filled[s] += 1
            else:
                keep.append((s, px, lot, i))
        pend = keep
        if c["oco"] is not None:
            for s, o in (("B", "S"), ("S", "B")):
                if filled[s] >= c["oco"] and filled[o] == 0:
                    pend = [p for p in pend if p[0] != o]
        still = []
        for p in pos:
            s, e, lot, stp, tu = p
            px = bid if s == "B" else ask
            gain = (px - e) if s == "B" else (e - px)
            if c["trail"] is not None and gain >= c["trail_start"] and t - tu >= lag:
                ns = (px - c["trail"]) if s == "B" else (px + c["trail"])
                if stp is None or (s == "B" and ns > stp) or (s == "S" and ns < stp):
                    p[3] = stp = ns
                    p[4] = t
            if c["sl"] is not None and stp is None:
                stp = e - c["sl"] if s == "B" else e + c["sl"]
                p[3] = stp
            if stp is not None and ((s == "B" and bid <= stp) or (s == "S" and ask >= stp)):
                x = min(stp, bid) - slip if s == "B" else max(stp, ask) + slip
                pnl += ((x - e) if s == "B" else (e - x)) * lot
                continue
            still.append(p)
        pos = still
        flo = sum(((bid - e) if s == "B" else (e - ask)) * lot for s, e, lot, _, _ in pos)
        worst_float = min(worst_float, pnl + flo)
        max_lots = max(max_lots, sum(p[2] for p in pos))
        tot = pnl + flo
        if (c["btp"] is not None and tot >= c["btp"]) or (c["bsl"] is not None and tot <= -c["bsl"]):
            pnl, pos, pend = tot - slip * sum(p[2] for p in pos), [], []
            break
    if pos:
        t, bid, ask = [p for p in pts if p[0] < t0 + c["hold"]][-1]
        pnl += sum(((bid - e) if s == "B" else (e - ask)) * lot for s, e, lot, _, _ in pos)
    return {"pnl": round(pnl, 1), "worst_float": round(worst_float, 1), "max_lots": max_lots, "fills": filled}


def run(events, c, src="gc", **kw):
    out = []
    for d, t0, pts in events:
        r = sim(pts, t0, c, **kw) if pts else None
        out.append(r)
    ok = [r for r in out if r]
    net = sum(r["pnl"] for r in ok)
    eq = pk = dd = 0.0
    for r in ok:
        eq += r["pnl"]
        pk = max(pk, eq)
        dd = max(dd, pk - eq)
    return {"net": round(net, 1), "up": sum(1 for r in ok if r["pnl"] > 0), "n": len(ok), "maxdd": round(dd, 1),
            "worst": min((r["pnl"] for r in ok), default=0), "best": max((r["pnl"] for r in ok), default=0),
            "worst_float": min((r["worst_float"] for r in ok), default=0),
            "max_lots": max((r["max_lots"] for r in ok), default=0),
            "per": [None if r is None else r["pnl"] for r in out]}


def main() -> int:
    gc = []
    for d in NFP:
        t0 = release_ts(d)
        gc.append((d, t0, gc_points(d, t0, S0, WIDE)))
    adv = [(d, t0, gc_points(d, t0, S0, WIDE, adverse=True)) for d, t0, _ in gc]
    tk = [(d, t0, tick_points(d, t0)) for d, t0, _ in gc]
    tk = [x for x in tk if x[2]]
    grid = {"n": [20, 10], "lots": ["double", "flat"], "step": [1.0], "d0": [1.2], "lead": [120],
            "trail": [None, 3.0, 5.0, 8.0, 12.0], "trail_start": [0.0, 3.0], "sl": [None, 5.0],
            "oco": [None, 1, 3], "btp": [None, 50.0, 200.0, 1000.0], "bsl": [None, 300.0, 1500.0], "hold": [600, 1800]}
    res = []
    for combo in itertools.product(*grid.values()):
        c = dict(zip(grid, combo))
        if c["trail"] is None and c["trail_start"]:
            continue
        res.append((c, run(gc, c)))
    pos = [r for r in res if r[1]["net"] > 0]
    print(f"SPIDER configs {len(res)} positive {len(pos)} ({100 * len(pos) / len(res):.1f}%)")
    dbl = [r for r in res if r[0]["lots"] == "double"]
    print(f"doubling-lot configs {len(dbl)} positive {sum(1 for r in dbl if r[1]['net'] > 0)}")

    def cs(c):
        return (f"n{c['n']} {c['lots']} tr{c['trail']}/{c['trail_start']} sl{c['sl']} oco{c['oco']} "
                f"btp{c['btp']} bsl{c['bsl']} h{c['hold']}")

    def show(tag, c, r):
        print(f"{tag} | {cs(c)} | net {r['net']} up {r['up']}/{r['n']} dd {r['maxdd']} worst {r['worst']} best {r['best']} "
              f"wfloat {r['worst_float']} maxlots {r['max_lots']} | {r['per']}")
    # the video's apparent setup: 20 doubling levels, trailing stops, other side kept, no basket stop
    video = {"n": 20, "lots": "double", "step": 1.0, "d0": 1.2, "lead": 120, "trail": 5.0, "trail_start": 3.0,
             "sl": None, "oco": None, "btp": None, "bsl": None, "hold": 1800}
    for tr in (3.0, 5.0, 8.0, 12.0):
        v = dict(video, trail=tr)
        show(f"VIDEO tr{tr}", v, run(gc, v))
    show("VIDEO adverse-path", video, run(adv, video))
    show("VIDEO ticks", video, run(tk, video, slip_news=SLIP_NEWS * 0.5))
    print("TOP by net/dd (doubling):")
    rk = sorted(dbl, key=lambda r: r[1]["net"] / (r[1]["maxdd"] + 50), reverse=True)
    for c, r in rk[:6]:
        show("top", c, r)
    print("TOP by net/dd (all):")
    rk2 = sorted(res, key=lambda r: r[1]["net"] / (r[1]["maxdd"] + 50), reverse=True)
    for c, r in rk2[:4]:
        show("all", c, r)
        show("  ticks", c, run(tk, c, slip_news=SLIP_NEWS * 0.5))
        show("  adverse", c, run(adv, c))
    print("ticks dates", [d for d, _, _ in tk])
    Path("/tmp/r2026_spider.json").write_text(json.dumps([{"cfg": c, **r} for c, r in rk2[:50]], default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
