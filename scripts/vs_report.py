"""
scripts/vs_report.py - compact text summary of data/vs_results.json (scripts/video_strats.py).

    scripts/r.sh demo vs_report.py [--file data/vs_results.json] > /tmp/vsr.txt

Per strategy and market/timeframe: the video's own setting, the best setting picked on the first half (with its
second-half result), how many settings were positive in both halves, and the order-flow comparison.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

VIDEO = {   # the setting closest to what each video describes
    "1a": dict(pole=6, k=3.0, flag=12, retr=0.5, entry="retest", tp="flag", be=False),
    "1b": dict(n=5, entry="confirm", tp=2.0, exp=48),
    "1c": dict(n=5, tp=2.0),
    "2": dict(n=5, entry="edge", tp=3.0, strict=False, htf=True, fib=True, exp=72),
    "3": dict(w=3, lvl=10, ao=10, sl="swing", tp="ind"),
    "4": dict(n=5, strict=True, liq=True, tp=3.0, exp=96),
    "5": dict(setup="pullback", smin=0.05, smax=0.6, ext=3.0, ma200=True, tp=2.0),
}
VIDEO_ASSETS = {"1a": {"Step Index 200", "Step Index 400", "Boom 1000 Index", "Boom 900 Index"},
                "1b": {"Volatility 100 (1s) Index"}, "1c": {"Volatility 10 Index"},
                "2": {"Volatility 75 Index"}, "3": {"Volatility 75 Index", "Volatility 75 (1s) Index"},
                "4": {"XAUUSD"}, "5": {"US Tech 100", "Wall Street 30", "XAUUSD", "BTCUSD"}}


def m(x):
    if not x or not x.get("n"):
        return "n0"
    return (f"n{x['n']} wr{x['wr']:.0%} R{x['R']:+.1f} E{x['E']:+.2f} pf{x['pf']:.2f} dd{x['dd']:.1f} "
            f"W{x['ws']}/L{x['ls']}")


def slim(x):
    if not x or not x.get("n"):
        return {"n": 0}
    return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in x.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(ROOT / "data" / "vs_results.json"))
    a = ap.parse_args()
    rows = json.loads(Path(a.file).read_text())
    by = {}
    for r in rows:
        code = r["strategy"].split(" ")[0]
        by.setdefault(code, []).append(r)
    for code in sorted(by):
        rs = by[code]
        base = [r for r in rs if r["flow"] == "-"]
        name = rs[0]["strategy"]
        pos_both = [r for r in base if r["train"].get("n", 0) >= 15 and r["test"].get("n", 0) >= 10
                    and r["train"]["E"] > 0 and r["test"]["E"] > 0]
        elig = [r for r in base if r["train"].get("n", 0) >= 15 and r["test"].get("n", 0) >= 10]
        print(f"\n##### {name}: {len(base)} runs, {len(pos_both)}/{len(elig)} positive in both halves", flush=True)
        cells = sorted({(r["asset"], r["tf"]) for r in base})
        for asset, tf in cells:
            cr = [r for r in base if r["asset"] == asset and r["tf"] == tf]
            vid = next((r for r in cr if all(r["params"].get(k) == v for k, v in VIDEO[code].items())), None)
            ok = [r for r in cr if r["train"].get("n", 0) >= 15]
            best = max(ok, key=lambda r: r["train"]["E"]) if ok else None
            nb = sum(1 for r in ok if r["train"]["E"] > 0 and r["test"].get("n", 0) >= 10 and r["test"]["E"] > 0)
            star = "*" if asset in VIDEO_ASSETS.get(code, ()) else " "
            print(f"{star}{asset} {tf}: {nb}/{len(ok)} both+", flush=True)
            if vid:
                print(f"   video : ALL {m(vid['all'])} | 1st E{vid['train'].get('E', 0):+.2f} 2nd E{vid['test'].get('E', 0):+.2f}"
                      f" | x5 {vid['x5']:.2f}", flush=True)
            if best:
                p = " ".join(f"{k}={v}" for k, v in best["params"].items())
                print(f"   best1st [{p}]\n      ALL {m(best['all'])}\n      1st {m(best['train'])}\n      2nd {m(best['test'])}"
                      f" | x5 {best['x5']:.2f} x10 {best['x10']:.2f}", flush=True)
        # robust leaders across all markets
        lead = sorted(pos_both, key=lambda r: -min(r["train"]["E"], r["test"]["E"]))[:5]
        for r in lead:
            p = " ".join(f"{k}={v}" for k, v in r["params"].items())
            print(f"   ROBUST {r['asset']} {r['tf']} [{p}] ALL {m(r['all'])} | 1st E{r['train']['E']:+.2f} "
                  f"2nd E{r['test']['E']:+.2f} | x5 {r['x5']:.2f}", flush=True)
            mo = " ".join(f"{k[5:]}:{v:+.1f}" for k, v in (r.get("months") or {}).items())
            print(f"      months {mo}", flush=True)
        # order flow
        fl = [r for r in rs if r["flow"] != "-"]
        if fl:
            agg = {}
            for r in fl:
                k = (r["asset"], r["tf"], json.dumps(r["params"], sort_keys=True))
                agg.setdefault(k, {})[r["flow"]] = r["all"]
            sums = {f: [0, 0.0, 0] for f in ("cover", "delta", "absorb", "any")}
            better = {f: 0 for f in ("delta", "absorb", "any")}
            cmp_n = 0
            for k, d in agg.items():
                if "cover" not in d or not d["cover"].get("n"):
                    continue
                cmp_n += 1
                for f in sums:
                    x = d.get(f, {})
                    if x.get("n"):
                        sums[f][0] += x["n"]
                        sums[f][1] += x["R"]
                        sums[f][2] += sum(1 for _ in [0] if x["wr"])
                for f in better:
                    x = d.get(f, {})
                    if x.get("n", 0) >= 5 and x["E"] > d["cover"]["E"]:
                        better[f] += 1
            line = " ".join(f"{f}: n{s[0]} R{s[1]:+.1f} E{(s[1] / s[0]) if s[0] else 0:+.2f}" for f, s in sums.items())
            print(f"   FLOW ({cmp_n} leader settings on gold/NAS/Dow, flow-covered hours only) {line} | "
                  f"beats no-filter: " + " ".join(f"{f} {v}/{cmp_n}" for f, v in better.items()), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
