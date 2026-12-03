"""
scripts/vs_exact_report.py - compact text summary of data/vs_exact.json (scripts/vs_exact.py) for the report.

    scripts/r.sh demo vs_exact_report.py [--only 3] [--months]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def m(x):
    if not x or not x.get("n"):
        return "n0"
    return (f"n{x['n']} wr{x['wr'] * 100:.0f} R{x['R']:+.1f} E{x['E']:+.2f} pf{x['pf']:.2f} dd{x['dd']:.1f} "
            f"W{x['ws']}/L{x['ls']} b{x['best']:+.1f}/w{x['worst']:+.1f}")


def p(d):
    return ",".join(f"{k}={v}" for k, v in d.items() if k not in ("exp", "fib", "retr", "ma200"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(ROOT / "data" / "vs_exact.json"))
    ap.add_argument("--only", default="")
    ap.add_argument("--months", action="store_true")
    a = ap.parse_args()
    J = json.loads(Path(a.file).read_text())
    only = {x for x in a.only.split(",") if x}
    for key in sorted(J):
        r = J[key]
        code = key.split("|")[0]
        if only and code not in only:
            continue
        v, w, b = r["video"], r["wf"], r["best"]
        print(f"## {key} bars{r['bars']} from {r['from'][:10]} var{r['n_variations']} pos_both {r['pos_both']}/{r['eligible']}"
              f" allR>0 {sum(1 for x in r['all_R'] if x > 0)}/{len(r['all_R'])}")
        g = v["growth"]
        print(f" V {m(v['all'])} | h1 E{v['train'].get('E', 0):+.2f} h2 E{v['test'].get('E', 0):+.2f} | "
              f"x1 {g['x1']:.2f} dd{g['dd1']} x2 {g['x2']:.2f} dd{g['dd2']}")
        if w:
            gw = w["growth"]
            print(f" W [{p(w['params'])}] {m(w['all'])} | h1 E{w['train']['E']:+.2f} n{w['train']['n']} h2 {m(w['test'])}"
                  f" | x2 {gw['x2']:.2f} dd{gw['dd2']}")
        if b:
            print(f" B [{p(b['params'])}] {m(b['all'])} | h2 E{b['test'].get('E', 0):+.2f}")
        if r["flow"]:
            vf = [f for f in r["flow"] if f["video"]]
            of = [f for f in r["flow"] if not f["video"]]
            for lab, fl in (("FV", vf), ("FW", of[:4])):
                for f in fl:
                    print(f" {lab} {f['mode']:6s} {m(f['all'])} | h2 E{f['test'].get('E', 0):+.2f}")
        if a.months:
            print(" Vm " + " ".join(f"{k[5:]}:{x:+.1f}" for k, x in v["months"].items()))
            if w:
                print(" Wm " + " ".join(f"{k[5:]}:{x:+.1f}" for k, x in w["months"].items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
