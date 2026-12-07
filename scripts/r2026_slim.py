"""Slim the export for transfer: integers for weekly/monthly $ maps, NFP essentials only."""
import json, sys
d = json.load(open(sys.argv[1]))
for p in d["per"].values():
    if p.get("wk"):
        p["wk"] = {k[2:].replace("-W", "w"): round(v) for k, v in p["wk"].items()}
    if p.get("m"):
        p["m"] = {k: [round(v[0]), v[1], v[2]] for k, v in p["m"].items()}
    for k in ("best", "worst", "best_day", "worst_day", "best_wk", "worst_wk"):
        if p.get(k):
            p[k] = [p[k][0], round(p[k][1])]
    if p.get("dow"):
        p["dow"] = {k: [v[0], v[1], round(v[2])] for k, v in p["dow"].items()}
d["weeks"] = {k[2:].replace("-W", "w"): [round(v[0]), round(v[1], 1), round(v[2])] for k, v in d["weeks"].items()}
d["months"] = {k: [round(v[0]), round(v[1], 1), round(v[2])] for k, v in d["months"].items()}
d.pop("eqw", None)
for v in d["views"].values():
    v["w"] = [[x[0][2:], round(x[1]), round(x[2], 1)] for x in v["w"]]
n = d.get("nfp")
if n:
    keep = lambda x: {k: x.get(k) for k in ("cfg", "fills", "wr", "net", "pf", "maxdd", "worst_event", "avg_win", "avg_loss", "per_event")}
    d["nfp"] = {"named": {k: keep(v) for k, v in n["named"].items()}, "by_n": {k: keep(v) for k, v in n["by_n"].items()},
                "share_positive": n["share_positive"],
                "stress": [{"cfg": r["cfg"], **{k: r[k]["net"] for k in r if k != "cfg"}} for r in n["stress"]],
                "on_ticks": [{"cfg": r["cfg"], "t": r["ticks"]["net"], "g": r["gc_same_days"]["net"], "pe": r["ticks"]["per_event"]}
                             for r in n["on_ticks"][:4]]}
for c in d["ch"]:
    c.pop("chat_id", None)
d["slots"] = [{k: s[k] for k in ("symbol", "strategy_id", "risk")} for s in d["slots"]]
s = json.dumps(d, separators=(",", ":"), ensure_ascii=True).replace("&", "+").replace("?", "").replace("=", ":")
open(sys.argv[2], "w").write(s)
print(len(s))
