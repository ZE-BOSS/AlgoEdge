"""
scripts/r2026_export.py - the numbers the 2026 report needs, from r2026_research.py's and r2026_nfp.py's output,
as one small JSON (rounded, weekly equity points). Prints its size.

    python3 scripts/r2026_export.py OUT_DIR/r2026.json OUT_DIR/nfp.json OUT_DIR/export.json
"""
import json
import sys
from datetime import datetime


def rnd(x, n=2):
    if isinstance(x, float):
        return round(x, n)
    if isinstance(x, list):
        return [rnd(v, n) for v in x]
    if isinstance(x, dict):
        return {k: rnd(v, n) for k, v in x.items()}
    return x


r = json.load(open(sys.argv[1]))
n = json.load(open(sys.argv[2])) if len(sys.argv) > 3 else None
out_p = sys.argv[-1]
curve = r["curve"]
dd = r["dd_curve"]
# one point per ISO week (the week's last day) + the first day
pts, seen = [], {}
for k, (d, e) in enumerate(curve):
    w = "%d-%02d" % datetime.fromisoformat(d).isocalendar()[:2]
    seen[w] = (d, e, dd[k])
wk = [list(v) for v in seen.values()]
# the deepest drawdown day must be present
mx = max(range(len(dd)), key=lambda i: dd[i])
wk.append([curve[mx][0], curve[mx][1], dd[mx]])
wk.sort()
per = {}
for s, p in r["per"].items():
    if not p.get("n"):
        per[s] = {"n": 0}
        continue
    q = {k: p[k] for k in ("n", "w", "l", "wr", "net", "net_r", "pf", "avg_w", "avg_l", "ws", "ls", "best", "worst",
                           "best_day", "worst_day", "best_wk", "worst_wk", "first", "last", "dow")}
    q["m"] = p["m"]
    q["wk"] = p.get("w_")
    per[s] = q
ex = {"from": r["from"], "to": r["to"][:16], "bal": r["balance"], "inst": r["instance"], "acct": r["account_risk"],
      "slots": r["slots"], "eng": {k: r["engine"].get(k) for k in ("trades", "win_rate", "profit_factor", "max_dd_pct",
                                                                    "final_balance", "return_pct", "request", "blocked")},
      "ch": r["channels"], "risk_of": r["risk_of"], "eff": r["eff_risk"], "end": r["end"], "ret": r["ret"], "dd": r["dd"],
      "dd_usd": r["dd_usd"], "dd_from": r["dd_from"], "dd_to": r["dd_to"], "mor": r["max_open_risk"],
      "all": {k: r["all"].get(k) for k in ("n", "w", "l", "wr", "net", "pf", "avg_w", "avg_l", "ws", "ls", "best", "worst",
                                           "best_day", "worst_day", "best_wk", "worst_wk", "dow")},
      "per": per, "sub": r["sub"], "mc": r["mc"], "mc_tenth": r.get("mc_tenth"), "months": r["months"], "weeks": r["weeks"], "eqw": wk,
      "views": {k: {**{kk: vv for kk, vv in v.items() if kk not in ("curve", "dd_curve")},
                    "w": [[v["curve"][i][0], v["curve"][i][1], v["dd_curve"][i]] for i in range(len(v["curve"]))
                          if i % 7 == 6 or i == len(v["curve"]) - 1 or v["dd_curve"][i] == max(v["dd_curve"])]}
                for k, v in (r.get("views") or {}).items()},
      "t1": r["t1"], "t2": r["t2"]}
if n:
    ex["nfp"] = {"events": [{k: e.get(k) for k in ("date", "move_gc", "deriv_spread")} for e in n["events"]],
                 "named": n["named"], "top": n["top"][:6], "by_n": n["by_n"], "share_positive": n["share_positive"],
                 "stress": n["stress"][:3] + n["stress"][-2:], "on_ticks": n["on_ticks"], "assumptions": n["assumptions"],
                 "worst": n["worst"][:2]}
s = json.dumps(rnd(ex), separators=(",", ":"), ensure_ascii=True, default=str)
s = s.replace("&", "+").replace("?", "")
open(out_p, "w").write(s)
print(len(s))
