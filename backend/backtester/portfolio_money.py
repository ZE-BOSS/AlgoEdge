"""
backend/backtester/portfolio_money.py - the Portfolio Report in money, sized the way the broker would.

The report's trades carry their result in R. Here each trade gets real lots on one balance:

  * strategies: risk % of the balance / the money one lot loses at the stop, rounded DOWN to the broker's lot step,
    capped at its maximum lot; below the minimum lot the trade is skipped, or raised to the minimum when the
    account trades the minimum lot (Settings -> min_lot_floor). That raise is why a small account really risks more
    than its setting - the report shows the real risk per source
  * copy channels: the signal's risk split over its legs by the channel's weights, each leg rounded on its own
    (each raised to the minimum lot with the floor on), legs that never filled left out
  * notional sources (Dip-Buy): the balance as notional, up to the broker's maximum lot

Three views of the same trades:
  live     each source's risk % of the CURRENT balance (the account's real compounding)
  fixed    each source's risk % of the STARTING balance on every trade: the dollar view the tables use
  scaled   live with every risk % multiplied by `scale` (e.g. 0.1 = a tenth of the settings)

Plus: Monte Carlo (3,000 resamples of the trades, at live and scaled risk), streaks, best/worst trade, day and
week, day of week, month and week by source, real risk per source, the strategies-only and copy-only books.
"""
from __future__ import annotations

import math
import random
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone

UTC = timezone.utc


def _day(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d")


def _week(t: float) -> str:
    y, w, _ = datetime.fromtimestamp(t, UTC).isocalendar()
    return f"{y}-W{w:02d}"


def loss_per_lot(spec: dict, dist: float) -> float:
    ts, tv = float(spec.get("tick_size") or 0), float(spec.get("tick_value") or 0)
    return abs(dist) / ts * tv if ts > 0 and tv > 0 else 0.0


def _floor(v: float, step: float) -> float:
    return math.floor(v / step + 1e-9) * step if step > 0 else v


def trade_money(t: dict, eq: float, risk_pct: float, spec: dict | None, floor_on: bool, notional: bool = False
                ) -> tuple[float, float]:
    """(money at risk, P&L) of one trade at balance `eq`."""
    budget = eq * risk_pct / 100.0
    if notional and t.get("entry") and t.get("exit_px"):
        side = 1 if str(t.get("side") or "").upper() in ("BUY", "LONG") else -1
        ret = (float(t["exit_px"]) - float(t["entry"])) / float(t["entry"]) * side
        notion = eq
        if spec and spec.get("volume_max") and spec.get("tick_size") and spec.get("tick_value"):
            per_lot = float(t["entry"]) / float(spec["tick_size"]) * float(spec["tick_value"])
            notion = min(eq, float(spec["volume_max"]) * per_lot)
        return notion * 0.10, notion * ret                # 1x balance, its far crash stop ~10% away
    if not spec:
        return budget, float(t["r"]) * budget
    vmin = float(spec.get("volume_min") or 0.01)
    step = float(spec.get("volume_step") or vmin)
    vmax = float(spec.get("volume_max") or 0) or 1e9
    if t.get("legs"):                                      # copy signal: per leg
        loss1 = loss_per_lot(spec, float(t.get("risk_px") or 0))
        if loss1 <= 0:
            return budget, float(t["r"]) * budget
        legs = t["legs"]                                   # [(weight, r, filled)]
        tot = budget / loss1
        wsum = sum(w for w, _, _ in legs) or 1.0
        risk = pnl = 0.0
        for w, r, filled in legs:
            if not filled:
                continue
            v = min(_floor(tot * w / wsum, step), vmax)
            if v < vmin:
                if not floor_on:
                    continue
                v = vmin
            risk += v * loss1
            pnl += v * loss1 * r
        return risk, pnl
    dist = abs(float(t["entry"]) - float(t["sl"])) if t.get("entry") and t.get("sl") else 0.0
    loss1 = loss_per_lot(spec, dist)
    if loss1 <= 0:
        return budget, float(t["r"]) * budget
    v = min(_floor(budget / loss1, step), vmax)
    if v < vmin:
        if not floor_on:
            return 0.0, 0.0
        v = vmin
    return v * loss1, v * loss1 * float(t["r"])


def simulate(trades: list[dict], risk_of: dict, specs: dict, balance: float, floor_of: dict, notional: set,
             compound: bool = True, scale: float = 1.0) -> dict:
    """One balance, trades opened and closed in time order. Returns per-trade money and the account path."""
    ev = []
    for k, t in enumerate(trades):
        if (risk_of.get(t["src"]) or 0) > 0:
            ev.append((t["t_in"], 1, k))
            ev.append((max(t["t_out"], t["t_in"] + 1e-3), 0, k))
    ev.sort()
    eq = peak = float(balance)
    dd_pct = dd_usd = 0.0
    dd_from = dd_to = pk_day = None
    open_: dict[int, tuple[float, float]] = {}
    res: dict[int, tuple[float, float, float]] = {}
    curve = []
    mor = 0.0
    for t, is_open, k in ev:
        tr = trades[k]
        if is_open:
            rk, pn = trade_money(tr, eq if compound else float(balance), float(risk_of[tr["src"]]) * scale,
                                 specs.get(tr.get("symbol")), floor_of.get(tr["src"], True), tr["src"] in notional)
            open_[k] = (rk, pn)
            if eq > 0:
                mor = max(mor, sum(v[0] for v in open_.values()) / eq * 100)
            continue
        rk, pn = open_.pop(k)
        eq += pn
        res[k] = (rk, pn, eq)
        if eq >= peak:
            peak, pk_day = eq, _day(t)
        elif peak > 0 and (peak - eq) / peak * 100 > dd_pct:
            dd_pct, dd_usd = (peak - eq) / peak * 100, peak - eq
            dd_from, dd_to = pk_day, _day(t)
        curve.append((t, eq))
    return {"end": eq, "dd_pct": dd_pct, "dd_usd": dd_usd, "dd_from": dd_from, "dd_to": dd_to, "res": res,
            "curve": curve, "mor": mor}


def _summary(m: dict, balance: float) -> dict:
    return {"end": round(m["end"], 2), "return_pct": round((m["end"] - balance) / balance * 100, 1),
            "max_dd_pct": round(m["dd_pct"], 1), "max_dd_usd": round(m["dd_usd"], 2), "dd_from": m["dd_from"],
            "dd_to": m["dd_to"], "max_open_risk_pct": round(m["mor"], 1)}


def path_tables(m: dict, balance: float, start: datetime, end: datetime) -> dict:
    """Weekly closes with drawdown, and month / week P&L with % of the opening balance."""
    by_day, last, hi = {}, float(balance), float(balance)
    for t, e in m["curve"]:
        by_day[_day(t)] = e
    days, cur = [], start
    while cur.date() <= end.date():
        d = cur.strftime("%Y-%m-%d")
        last = by_day.get(d, last)
        hi = max(hi, last)
        days.append((d, last, (hi - last) / hi * 100 if hi > 0 else 0.0))
        cur += timedelta(days=1)

    def bucket(keyf):
        out, prev = {}, float(balance)
        for d, e, _ in days:
            k = keyf(d)
            out.setdefault(k, [prev, e])
            out[k][1] = e
            prev = e
        return {k: [round(b - a, 2), round((b - a) / a * 100, 1) if a else 0.0, round(b, 2)] for k, (a, b) in sorted(out.items())}
    weekly, seen = [], set()
    for d, e, dd in days:
        w = "%d-W%02d" % datetime.fromisoformat(d).isocalendar()[:2]
        if w in seen:
            weekly[-1] = [d, round(e, 2), round(max(weekly[-1][2], dd), 1)]
        else:
            seen.add(w)
            weekly.append([d, round(e, 2), round(dd, 1)])
    return {"weekly": weekly, "months": bucket(lambda d: d[:7]),
            "weeks": bucket(lambda d: "%d-W%02d" % datetime.fromisoformat(d).isocalendar()[:2])}


def source_stats(rows: list[dict]) -> dict:
    """rows: {t_in, t_out, pnl, risk} in close order, for one source (or the whole account)."""
    rows = sorted(rows, key=lambda x: x["t_out"])
    if not rows:
        return {"n": 0}
    pn = [x["pnl"] for x in rows]
    wins = [x for x in rows if x["pnl"] > 0.005]
    loss = [x for x in rows if x["pnl"] < -0.005]
    ws = ls = bw = bl = 0
    for p in pn:
        if p > 0.005:
            ws, ls = ws + 1, 0
        elif p < -0.005:
            ls, ws = ls + 1, 0
        bw, bl = max(bw, ws), max(bl, ls)
    byd, byw = defaultdict(float), defaultdict(float)
    bym = defaultdict(lambda: [0.0, 0, 0])
    dow = defaultdict(lambda: [0, 0, 0.0])
    for x in rows:
        d = _day(x["t_out"])
        byd[d] += x["pnl"]
        byw[_week(x["t_out"])] += x["pnl"]
        m = bym[d[:7]]
        m[0] += x["pnl"]
        m[1] += 1
        m[2] += 1 if x["pnl"] > 0.005 else 0
        wd = datetime.fromtimestamp(x["t_in"], UTC).strftime("%a")
        dow[wd][0 if x["pnl"] > 0.005 else 1] += 1
        dow[wd][2] += x["pnl"]
    gw, gl = sum(x["pnl"] for x in wins), -sum(x["pnl"] for x in loss)
    best, worst = max(rows, key=lambda x: x["pnl"]), min(rows, key=lambda x: x["pnl"])
    bd, wd_ = max(byd.items(), key=lambda kv: kv[1]), min(byd.items(), key=lambda kv: kv[1])
    bwk, wwk = max(byw.items(), key=lambda kv: kv[1]), min(byw.items(), key=lambda kv: kv[1])
    risks = [x["risk"] for x in rows if x.get("risk")]
    return {"n": len(rows), "w": len(wins), "l": len(loss), "be": len(rows) - len(wins) - len(loss),
            "wr": round(100 * len(wins) / len(rows), 1), "net": round(sum(pn), 2),
            "pf": round(gw / gl, 2) if gl else None, "avg_w": round(gw / len(wins), 2) if wins else 0,
            "avg_l": round(-gl / len(loss), 2) if loss else 0, "ws": bw, "ls": bl,
            "best": [_day(best["t_out"]), round(best["pnl"], 2)], "worst": [_day(worst["t_out"]), round(worst["pnl"], 2)],
            "best_day": [bd[0], round(bd[1], 2)], "worst_day": [wd_[0], round(wd_[1], 2)],
            "best_week": [bwk[0], round(bwk[1], 2)], "worst_week": [wwk[0], round(wwk[1], 2)],
            "first": _day(rows[0]["t_in"]), "last": _day(rows[-1]["t_out"]),
            "months": {k: [round(v[0], 2), v[1], v[2]] for k, v in sorted(bym.items())},
            "weeks": {k: round(v, 2) for k, v in sorted(byw.items())},
            "dow": {k: [v[0], v[1], round(v[2], 2)] for k, v in dow.items()},
            "risk_median": round(statistics.median(risks), 2) if risks else None,
            "risk_max": round(max(risks), 2) if risks else None}


def monte_carlo(seq: list[tuple[float, float]], balance: float, runs: int = 3000, seed: int = 7) -> dict:
    """seq: (result in R of the money risked, % of the balance risked) per trade. Resampled with replacement and
    compounded at the same % risk: how much of the outcome was the luck of the order."""
    if not seq:
        return {}
    rnd = random.Random(seed)
    finals, dds = [], []
    n = len(seq)
    for _ in range(runs):
        eq = pk = balance
        dd = 0.0
        for _k in range(n):
            r, rp = seq[rnd.randrange(n)]
            eq += eq * rp / 100.0 * r
            if eq <= 0:
                eq, dd = 0.0, 100.0
                break
            pk = max(pk, eq)
            dd = max(dd, (pk - eq) / pk * 100)
        finals.append(eq)
        dds.append(dd)
    finals.sort()
    dds.sort()
    q = lambda xs, p: xs[min(len(xs) - 1, int(p * len(xs)))]  # noqa: E731
    return {"final_p5": round(q(finals, .05), 2), "final_p50": round(q(finals, .5), 2), "final_p95": round(q(finals, .95), 2),
            "dd_p5": round(q(dds, .05), 1), "dd_p50": round(q(dds, .5), 1), "dd_p95": round(q(dds, .95), 1),
            "p_dd50": round(100 * sum(1 for d in dds if d >= 50) / runs, 1),
            "p_loss": round(100 * sum(1 for f in finals if f < balance) / runs, 1)}


def build(trades: list[dict], risk_of: dict, specs: dict, balance: float, start: datetime, end: datetime,
          floor_of: dict | None = None, notional: set | None = None, scale: float = 0.1,
          overrides: dict | None = None, exclude: list | None = None, mc_runs: int = 3000) -> dict:
    """Everything the Portfolio Report draws in money. `overrides` = {source: risk %}; `exclude` = sources left out."""
    floor_of = floor_of or {}
    notional = set(notional or ())
    risk = {s: float(v) for s, v in risk_of.items()}
    for s, v in (overrides or {}).items():
        if v is not None:
            risk[s] = float(v)
    for s in exclude or []:
        risk[s] = 0.0
    trades = sorted([t for t in trades if (risk.get(t["src"]) or 0) > 0], key=lambda t: t["t_in"])
    views, paths = {}, {}
    sims = {"live": simulate(trades, risk, specs, balance, floor_of, notional, True, 1.0),
            "fixed": simulate(trades, risk, specs, balance, floor_of, notional, False, 1.0),
            "scaled": simulate(trades, risk, specs, balance, floor_of, notional, True, scale)}
    for k, m in sims.items():
        views[k] = _summary(m, balance)
        paths[k] = path_tables(m, balance, start, end)
    F = sims["fixed"]["res"]
    rows = [{"src": trades[k]["src"], "kind": trades[k].get("kind"), "t_in": trades[k]["t_in"], "t_out": trades[k]["t_out"],
             "pnl": F[k][1], "risk": F[k][0] / balance * 100} for k in sorted(F)]
    per = {}
    for s in sorted({r["src"] for r in rows}):
        per[s] = source_stats([r for r in rows if r["src"] == s])
        per[s]["kind"] = next((r["kind"] for r in rows if r["src"] == s), "")
        per[s]["risk_set"] = risk.get(s)
    allst = source_stats(rows)
    seq = [(F[k][1] / F[k][0], F[k][0] / balance * 100) for k in sorted(F) if F[k][0] > 0]
    mc = {"live": monte_carlo(seq, balance, mc_runs), "scaled": monte_carlo([(r, p * scale) for r, p in seq], balance, mc_runs)}
    books = {}
    for name, test in (("strategies", lambda t: t.get("kind") == "Strategy"),
                       ("copy", lambda t: t.get("kind") not in ("Strategy", "News", "Scalper")),
                       ("news", lambda t: t.get("kind") == "News"),
                       ("scalper", lambda t: t.get("kind") == "Scalper"),
                       ("news_scalper", lambda t: t.get("kind") in ("News", "Scalper"))):
        sub = [t for t in trades if test(t)]
        if not sub:
            continue
        books[name] = {"trades": len(sub)}
        for k, comp, sc in (("live", True, 1.0), ("fixed", False, 1.0), ("scaled", True, scale)):
            books[name][k] = _summary(simulate(sub, risk, specs, balance, floor_of, notional, comp, sc), balance)
    return {"balance": balance, "scale": scale, "risk": risk, "overrides": overrides or {}, "exclude": list(exclude or []),
            "views": views, "paths": paths, "all": allst, "sources": per, "monte_carlo": mc, "books": books,
            "floor": {s: bool(v) for s, v in floor_of.items()}, "notional": sorted(notional)}
