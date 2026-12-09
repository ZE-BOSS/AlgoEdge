"""Pack out/summary.json into the compact data the report needs (rounded, short keys)."""
import json
from pathlib import Path
HERE = Path(__file__).resolve().parent
S = json.loads((HERE / "out" / "summary.json").read_text())
L = {"flat": 0, "double_pairs": 1}


def r0(x):
    return None if x is None else (round(x) if abs(x) >= 100 else round(x, 2))


P = {"meta": {**S["gold_meta"], "n1": S["s1"]["n"], "p1": S["s1"]["pos"], "n2": S["s2_n"], "p2": S["s2_pos"]},
     "by": {k: {kk: [round(vv[0]), vv[1], round(vv[2])] for kk, vv in v.items()} for k, v in S["s1"]["by"].items()},
     "top": [[t["k"], t["m"], t["lv"], L[t["lad"]], t["mode"], t["ts"], r0(t["net"]), t["blows"], t["pf"], t["win_rate"],
              r0(t["fund_dd"]), t["max_lots"], t["closes"]] for t in S["s1"]["top"][:12]],
     "hxp": S["harvest_x_pot"], "rxp": S["risk_x_pot"], "lock": S["lock_vs_skim"],
     "shape": [[x["shape"]["k"], x["shape"]["m"], x["shape"]["lv"], L[x["shape"]["lad"]], x["shape"]["mode"], x["shape"]["ts"],
                x["best"]["risk"], x["best"]["pot"], x["best"]["harvest"], r0(x["best"]["net"]), x["best"]["blows"],
                r0(x["best"]["fund_dd"]), x["best"]["pf"],
                r0(x["default"]["net"]) if x["default"] else None, x["default"]["blows"] if x["default"] else None,
                r0(x["default"]["fund_dd"]) if x["default"] else None, x["pos_share"]] for x in S["per_shape"]]}
s3 = S["s3"]
P["lev"] = [[x["lv"], x["pot"], r0(x["net"]), x["blows"], x["pf"], r0(x["fund_dd"]), x["max_lots"], x["base_lot"]] for x in s3["levels"]]
for tag, key in (("cool", "cool"), ("zone", "mask"), ("hours", "mask"), ("slip", "slipx")):
    P[tag] = [[x.get(key), r0(x["net"]), x["blows"], x["pf"], x["closes"], r0(x["fund_dd"])] for x in s3.get(tag, [])]
for tag in ("mode", "best"):
    P[tag] = [{"sh": [x["k"], x["m"], x["lv"], L[x["lad"]], x["mode"]], "net": r0(x["net"]), "bl": x["blows"], "pf": x["pf"],
               "wr": x["win_rate"], "dd": r0(x["fund_dd"]), "cl": x["closes"], "reg": x.get("reg"), "dp": x.get("days_pos"),
               "wd": x.get("worst_day"), "bd": x.get("best_day"), "cv": [round(v) for v in x.get("curve", [])][::2]}
              for x in s3.get(tag, [])]
P["mk"] = {}
for sym, v in S.get("markets", {}).items():
    t = v["top"][0]
    P["mk"][sym] = [round(v["A"], 5), round(v["spread"], 5), v["n"], v["pos"], v["median"], t["k"], t["m"], t["lv"], L[t["lad"]],
                    t["mode"], r0(t["net"]), t["blows"], t["pf"], r0(t["fund_dd"]), t["max_lots"], [round(c) for c in v["curve"]][::2]]
txt = json.dumps(P, separators=(",", ":"))
(HERE / "out" / "pack.json").write_text(txt)
print(len(txt))
