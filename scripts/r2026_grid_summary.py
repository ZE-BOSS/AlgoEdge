"""Condense out/grid.json (r2026_grid_research.py) into a small summary for the report."""
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
R = json.loads((HERE / "out" / "grid.json").read_text())
_m = HERE / "out" / "grid_markets.json"
if _m.exists():
    R.setdefault("markets", {}).update(json.loads(_m.read_text()).get("markets", {}))
F = ("k", "m", "lv", "lad", "mode", "ts")


def c(r, keys=("k", "m", "lv", "lad", "mode", "ts", "risk", "pot", "harvest", "lock", "net", "blows", "harvests",
               "harvested", "closes", "win_rate", "pf", "max_lots", "fund_dd", "base_lot", "side_risk")):
    o = {}
    for k in keys:
        if k in r:
            v = r[k]
            o[k] = round(v, 2) if isinstance(v, float) else v
    return o


def regimes(daily, day0, reg):
    """mean P&L per day and % of days in profit, for choppy / mixed / trending days (efficiency-ratio terciles)."""
    ers = sorted(v["er"] for v in reg.values())
    if len(ers) < 9:
        return None
    q1, q2 = ers[len(ers) // 3], ers[2 * len(ers) // 3]
    out = {"chop": [], "mixed": [], "trend": []}
    for i, p in enumerate(daily):
        d = reg.get(str(day0 + i))
        if not d:
            continue
        k = "chop" if d["er"] <= q1 else ("trend" if d["er"] > q2 else "mixed")
        out[k].append(p)
    return {k: [round(float(np.mean(v)), 1), round(100 * float(np.mean(np.array(v) > 0)), 0), len(v)] if v else None
            for k, v in out.items()}


S = {}
g = R.get("gold")
if g:
    m = g["meta"]
    reg = m["regimes"]
    day0 = int(m["from"] // 86400)
    ers = sorted(v["er"] for v in reg.values())
    S["gold_meta"] = {"A": round(m["A"], 3), "spread": round(m["spread"], 3), "ticks": m["ticks"],
                      "days": len(reg), "er_q": [round(ers[len(ers) // 3], 3), round(ers[2 * len(ers) // 3], 3)],
                      "from": int(m["from"]), "to": int(m["to"])}
    S["s1"] = {"n": g["n1"], "pos": g["pos1"], "by": g["s1_by"], "top": [c(r) for r in g["s1_top"][:12]],
               "worst": [c(r) for r in g["s1_worst"][:3]]}
    s2 = g.get("s2", [])
    if s2:
        shapes = []
        for r in s2:
            sh = tuple(r[k] for k in F)
            if sh not in shapes:
                shapes.append(sh)
        S["shapes"] = [dict(zip(F, sh)) for sh in shapes]

        def pick(**kw):
            return [r for r in s2 if all(r.get(k) == v for k, v in kw.items())]
        best = dict(zip(F, shapes[0]))
        tbl = {}
        for r in pick(**best, risk=0.25, lock=0):
            tbl.setdefault(str(int(r["harvest"])), {})[str(int(r["pot"]))] = [round(r["net"]), r["blows"], r["harvests"], round(r["fund_dd"])]
        S["harvest_x_pot"] = tbl
        tbl = {}
        for r in pick(**best, harvest=3600.0, lock=0):
            tbl.setdefault(str(r["risk"]), {})[str(int(r["pot"]))] = [round(r["net"]), r["blows"], round(r["fund_dd"]), r["base_lot"]]
        S["risk_x_pot"] = tbl
        S["lock_vs_skim"] = {str(int(r["harvest"])): [round(r["net"]), r["blows"]] for r in pick(**best, risk=0.25, pot=500.0, lock=1)}
        # every shape: the best money setting and the 1h/$500/25% default
        per = []
        for sh in shapes:
            d = dict(zip(F, sh))
            rows = pick(**d)
            bb = max(rows, key=lambda r: r["net"] / (r["fund_dd"] + 0.25 * r["blows"] * r["pot"] + 100))
            dflt = next((r for r in rows if r["harvest"] == 3600.0 and r["pot"] == 500.0 and r["risk"] == 0.25 and r["lock"] == 0), None)
            per.append({"shape": d, "best": c(bb), "default": c(dflt) if dflt else None,
                        "pos_share": round(100 * np.mean([r["net"] > 0 for r in rows]), 0)})
        S["per_shape"] = per
        S["s2_best_net"] = [c(r) for r in sorted(s2, key=lambda r: -r["net"])[:5]]
        S["s2_n"] = len(s2)
        S["s2_pos"] = sum(r["net"] > 0 for r in s2)
    s3 = g.get("s3", [])
    if s3:
        out = {}
        for r in s3:
            tag = r["tag"]
            row = c(r, ("k", "m", "lv", "lad", "mode", "pot", "cool", "mask", "slipx", "net", "blows", "harvests", "closes",
                        "win_rate", "pf", "max_lots", "fund_dd", "base_lot", "side_risk"))
            if "daily" in r:
                row["reg"] = regimes(r["daily"], day0, reg)
                d = np.array(r["daily"])
                row["days_pos"] = round(100 * float(np.mean(d > 0)), 0)
                row["worst_day"] = round(float(d.min()), 1)
                row["best_day"] = round(float(d.max()), 1)
            if "curve" in r:
                cv = r["curve"]
                row["curve"] = [round(x) for x in cv[:: max(1, len(cv) // 45)]]
            if "blow_t" in r:
                row["blow_days"] = sorted({int(x // 86400) - day0 for x in r["blow_t"]})[:60]
            out.setdefault(tag, []).append(row)
        S["s3"] = out
mk = R.get("markets", {})
if mk:
    S["markets"] = {}
    for sym, v in mk.items():
        m = v["meta"]
        cv = v["best_curve"]
        S["markets"][sym] = {"A": round(m["A"], 5), "spread": round(m["spread"], 5), "ticks": m["ticks"],
                             "days": round((m["to"] - m["from"]) / 86400, 1), "n": v["n"], "pos": v["pos"],
                             "median": round(v["median_net"]), "top": [c(r, ("k", "m", "lv", "lad", "mode", "net", "blows",
                                                                            "harvests", "pf", "win_rate", "fund_dd",
                                                                            "max_lots", "base_lot", "side_risk"))
                                                                      for r in v["top"][:3]],
                             "curve": [round(x) for x in cv[:: max(1, len(cv) // 30)]]}
txt = json.dumps(S, separators=(",", ":"))
(HERE / "out" / "summary.json").write_text(txt)
print(len(txt))
if len(sys.argv) > 1:
    print(txt)
