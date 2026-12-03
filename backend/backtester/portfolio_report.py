"""
backend/backtester/portfolio_report.py

One portfolio from many sources - strategy slots and copy-trading channels - on ONE balance, and the report on it:
per source (R), per sizing version (money), day by day, week by week, month by month, and a PDF of all of it.

Pure: trades in, numbers out. A trade is {src, kind, t_in, t_out (epoch seconds), r} - its result in R of the
risk it was opened with. Gathering the trades (the strategy backtester, the copy-trading replay) is in
backend/backtester/portfolio_report_run.py.

Sizing versions, every one on the same trades:
  N  as set, no compounding: each trade risks its % of the STARTING balance (P&L = R x that amount)
  A  as set: each source at its own risk % (the app's settings)
  B  balanced: risk per source in inverse proportion to the volatility of its daily R, all scaled so the worst
     fall over the period is target_dd %
  C  as B with only the sources that made money over the period (chosen after the fact - flatters)
  D  walk-forward: B's weights and scale chosen on the first half of the period only, then traded unchanged
"""
from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone

UTC = timezone.utc


def ep(x) -> float | None:
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x) / (1000 if x > 1e11 else 1)
    try:
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp()


def day(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d")


def r_stats(rows: list[dict]) -> dict:
    """rows: {t_in, t_out, r} in entry order."""
    rows = sorted(rows, key=lambda x: x["t_in"])
    rs = [x["r"] for x in rows]
    if not rs:
        return {"trades": 0}
    eq = peak = dd = 0.0
    ws = ls = bw = bl = 0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        if r > 0.02:
            ws, ls = ws + 1, 0
        elif r < -0.02:
            ls, ws = ls + 1, 0
        else:
            ws = ls = 0
        bw, bl = max(bw, ws), max(bl, ls)
    w = [r for r in rs if r > 0.02]
    lo = [r for r in rs if r < -0.02]
    months = defaultdict(float)
    for x in rows:
        months[day(x["t_out"])[:7]] += x["r"]
    mid = rows[0]["t_in"] + (rows[-1]["t_in"] - rows[0]["t_in"]) / 2
    hold = [(x["t_out"] - x["t_in"]) / 3600 for x in rows if x["t_out"] >= x["t_in"]]
    span_w = max(1.0, (rows[-1]["t_in"] - rows[0]["t_in"]) / 604800)
    return {"trades": len(rs), "wins": len(w), "losses": len(lo), "breakeven": len(rs) - len(w) - len(lo),
            "win_rate": round(100 * len(w) / len(rs), 1), "net_r": round(sum(rs), 2), "avg_r": round(sum(rs) / len(rs), 3),
            "pf": round(sum(w) / -sum(lo), 2) if lo else None, "max_dd_r": round(dd, 2),
            "max_win_streak": bw, "max_loss_streak": bl, "best_r": round(max(rs), 2), "worst_r": round(min(rs), 2),
            "avg_win_r": round(sum(w) / len(w), 2) if w else 0, "avg_loss_r": round(sum(lo) / len(lo), 2) if lo else 0,
            "first_half_r": round(sum(x["r"] for x in rows if x["t_in"] < mid), 2),
            "second_half_r": round(sum(x["r"] for x in rows if x["t_in"] >= mid), 2),
            "months": {k: round(v, 2) for k, v in sorted(months.items())},
            "months_up": sum(1 for v in months.values() if v > 0), "months_n": len(months),
            "avg_hold_h": round(statistics.median(hold), 1) if hold else None,
            "trades_per_week": round(len(rs) / span_w, 1)}


def simulate(trades: list[dict], risk_of: dict[str, float], balance: float, compound: bool = True) -> dict:
    """trades: {src, t_in, t_out, r}. Compounding on one balance."""
    ev = []
    for k, t in enumerate(trades):
        if risk_of.get(t["src"], 0) <= 0:
            continue
        ev.append((t["t_in"], 1, k))
        ev.append((max(t["t_out"], t["t_in"] + 1e-3), 0, k))     # a trade opens before it closes
    ev.sort()
    eq = peak = float(balance)
    dd_pct = dd_usd = 0.0
    dd_start = 0.0
    longest_dd_d = 0.0
    open_risk: dict[int, float] = {}
    by_src = defaultdict(lambda: {"trades": 0, "pnl": 0.0, "log": 0.0})
    daily = defaultdict(float)
    day_open = {}
    curve = []
    max_conc = max_conc_risk = 0.0
    for t, is_open, k in ev:
        tr = trades[k]
        if is_open:
            open_risk[k] = (eq if compound else balance) * risk_of[tr["src"]] / 100.0
            max_conc = max(max_conc, len(open_risk))
            max_conc_risk = max(max_conc_risk, sum(open_risk.values()) / eq * 100)
            continue
        d = day(t)
        day_open.setdefault(d, eq)
        risk = open_risk.pop(k)
        pnl = tr["r"] * risk
        before = eq
        eq += pnl
        daily[d] += pnl
        by_src[tr["src"]]["trades"] += 1
        by_src[tr["src"]]["pnl"] += pnl
        by_src[tr["src"]]["log"] += math.log(max(eq, 1e-9) / max(before, 1e-9))
        if eq >= peak:
            if dd_start:
                longest_dd_d = max(longest_dd_d, (t - dd_start) / 86400)
            peak, dd_start = eq, 0.0
        else:
            dd_start = dd_start or t
            dd_usd = max(dd_usd, peak - eq)
            dd_pct = max(dd_pct, (peak - eq) / peak * 100)
        curve.append((t, eq))
    if dd_start and ev:
        longest_dd_d = max(longest_dd_d, (ev[-1][0] - dd_start) / 86400)
    rets = [daily[d] / day_open[d] * 100 for d in sorted(daily)]
    months = defaultdict(lambda: [None, None])
    for t, e in curve:
        m = day(t)[:7]
        months[m][1] = e
    prev = balance
    mret = {}
    for m in sorted(months):
        end = months[m][1]
        mret[m] = round((end - prev) / prev * 100, 1)
        prev = end
    sd = statistics.pstdev(rets) if len(rets) > 1 else 0
    down = [x for x in rets if x < 0]
    sdd = math.sqrt(sum(x * x for x in down) / len(rets)) if rets else 0
    ret = (eq - balance) / balance * 100
    # one point per day for the chart
    dcurve, last = [], {}
    for t, e in curve:
        last[day(t)] = e
    for d in sorted(last):
        dcurve.append([d, round(last[d], 2)])
    return {"start": balance, "end": round(eq, 2), "return_pct": round(ret, 1), "max_dd_pct": round(dd_pct, 1),
            "max_dd_usd": round(dd_usd, 2), "longest_dd_days": round(longest_dd_d, 1),
            "calmar": round(ret / dd_pct, 2) if dd_pct else None,
            "sharpe_daily_ann": round(statistics.mean(rets) / sd * math.sqrt(252), 2) if sd else None,
            "sortino_daily_ann": round(statistics.mean(rets) / sdd * math.sqrt(252), 2) if sdd else None,
            "best_day_pct": round(max(rets), 1) if rets else None, "worst_day_pct": round(min(rets), 1) if rets else None,
            "trading_days": len(rets), "losing_days": sum(1 for x in rets if x < 0),
            "max_concurrent": int(max_conc), "max_concurrent_risk_pct": round(max_conc_risk, 1),
            "months_pct": mret, "trades": sum(v["trades"] for v in by_src.values()),
            "by_source": _attribute(by_src, balance, eq, compound),
            "curve": dcurve}


def _attribute(by_src: dict, balance: float, end: float, compound: bool) -> dict:
    """Money made per source. Without compounding every trade risks the same dollars, so a source's money is simply the
    sum of its trades' P&L. With compounding that sum is misleading: a source that won early (small balance) and lost
    late (big balance) shows a dollar LOSS on a positive R. So the total profit is split by each source's share of the
    balance's growth in log terms - sum of ln(balance after / balance before) over its trades - which adds up exactly,
    does not depend on when in the year a source traded, and has the same sign as the source's own compounded return."""
    tot_log = sum(v["log"] for v in by_src.values())
    profit = end - balance
    out = {}
    for s, v in by_src.items():
        if compound and abs(tot_log) > 1e-12:
            share = v["log"] / tot_log
            pnl = profit * share
        else:
            pnl = v["pnl"]
            share = v["pnl"] / profit if abs(profit) > 1e-9 else None
        out[s] = {"trades": v["trades"], "pnl": round(pnl, 2), "pnl_in_sequence": round(v["pnl"], 2),
                  "growth_pct": round((math.exp(v["log"]) - 1) * 100, 2),
                  "share_pct": round(share * 100, 1) if share is not None else None}
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["pnl"]))


def series(trades, risk_of, balance, start, end, compound: bool = True):
    """Day by day: closing balance, drawdown from the running high (trade by trade), P&L; plus weeks and months."""
    ev = []
    for k, t in enumerate(trades):
        if risk_of.get(t["src"], 0) > 0:
            ev.append((t["t_in"], 1, k))
            ev.append((max(t["t_out"], t["t_in"] + 1e-3), 0, k))
    ev.sort()
    eq = peak = float(balance)
    open_risk, close_by_day, dd_by_day = {}, {}, {}
    for t, is_open, k in ev:
        if is_open:
            open_risk[k] = (eq if compound else balance) * risk_of[trades[k]["src"]] / 100.0
            continue
        eq += trades[k]["r"] * open_risk.pop(k)
        peak = max(peak, eq)
        d = day(t)
        close_by_day[d] = eq
        dd_by_day[d] = max(dd_by_day.get(d, 0.0), (peak - eq) / peak * 100)
    days, cur, last = [], start, float(balance)
    hi = float(balance)
    while cur.date() <= end.date():
        d = cur.strftime("%Y-%m-%d")
        if d in close_by_day:
            last = close_by_day[d]
        hi = max(hi, last)
        days.append([d, round(last, 2), round(max(dd_by_day.get(d, 0.0), (hi - last) / hi * 100), 2)])
        cur += timedelta(days=1)
    def bucket(keyf):
        out, prev_end = {}, float(balance)
        for d, e, _ in days:
            out.setdefault(keyf(d), [prev_end, e])
            out[keyf(d)][1] = e
        res, usd, prev = {}, {}, float(balance)
        for k in sorted(out):
            res[k] = round((out[k][1] - prev) / prev * 100, 2) if prev else 0.0
            usd[k] = round(out[k][1] - prev, 2)
            prev = out[k][1]
        return res, usd
    wk, wk_usd = bucket(lambda d: "%d-W%02d" % datetime.fromisoformat(d).isocalendar()[:2])
    mo, mo_usd = bucket(lambda d: d[:7])
    daily, daily_usd = [], []
    prev = float(balance)
    for d, e, dd in days:
        daily.append(round((e - prev) / prev * 100, 3) if prev else 0.0)
        daily_usd.append(round(e - prev, 2))
        prev = e
    return {"days": days, "daily_pct": daily, "daily_usd": daily_usd, "weeks_pct": wk, "weeks_usd": wk_usd,
            "months_pct": mo, "months_usd": mo_usd}


def walk_forward(trades, sources, balance, target_dd, start, end, split):
    """Weights and scale chosen on trades BEFORE split only, then traded unchanged on the whole period."""
    first = [t for t in trades if t["t_in"] < split.timestamp()]
    act = [s for s in sources if any(t["src"] == s for t in first)]
    _, risk = balanced(first, act, balance, target_dd, start, split)
    if not risk:
        return None, {}, None
    full = simulate(trades, risk, balance)
    oos = simulate([t for t in trades if t["t_in"] >= split.timestamp()], risk, balance)
    return full, risk, oos


def balanced(trades, sources, balance, target_dd, start, end):
    """Inverse daily-R volatility weights, scaled so the worst drawdown is target_dd %."""
    days = []
    d = start
    while d <= end:
        days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    w = {}
    for s in sources:
        per = defaultdict(float)
        for t in trades:
            if t["src"] == s:
                per[day(t["t_out"])] += t["r"]
        xs = [per.get(x, 0.0) for x in days]
        sd = statistics.pstdev(xs) if len(xs) > 1 else 0
        w[s] = 1 / sd if sd > 0 else 0
    tot = sum(w.values())
    if not tot:
        return None, {}
    w = {s: v / tot * len([x for x in w.values() if x]) for s, v in w.items()}      # mean weight 1
    lo, hi = 0.01, 20.0
    for _ in range(40):
        k = (lo + hi) / 2
        res = simulate(trades, {s: k * w[s] for s in w}, balance)
        if res["max_dd_pct"] > target_dd:
            hi = k
        else:
            lo = k
    risk = {s: round(lo * w[s], 3) for s in w}
    return simulate(trades, risk, balance), risk




# ── the whole report ────────────────────────────────────────────────────────
LABELS = {"N": "As set, fixed dollars (risk % of the STARTING balance on every trade)",
          "A": "As set, compounding (risk % of the CURRENT balance - theoretical at these sizes)", "B": "Balanced (inverse volatility, all sources)",
          "C": "Balanced, profitable sources only (chosen after the fact)",
          "D": "Walk-forward (weights from the first half, then unchanged)"}


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d %H:%M")


def build_report(trades: list[dict], risk_as_set: dict[str, float], balance: float, start: datetime, end: datetime,
                 target_dd: float = 20.0, kinds: dict[str, str] | None = None, notes: list[str] | None = None) -> dict:
    """trades: {src, t_in, t_out, r, [kind, side, symbol, exit]}; risk_as_set: source -> risk % per trade."""
    trades = sorted([t for t in trades if start.timestamp() <= t["t_in"] <= end.timestamp() + 86400],
                    key=lambda t: t["t_in"])
    kinds = dict(kinds or {})
    for t in trades:
        kinds.setdefault(t["src"], t.get("kind") or "")
    sources = sorted({t["src"] for t in trades} | set(risk_as_set))
    per = {s: r_stats([t for t in trades if t["src"] == s]) for s in sources}
    winners = [s for s in sources if (per[s].get("net_r") or 0) > 0]
    traded = [s for s in sources if per[s].get("trades")]
    split = start + (end - start) / 2
    B, riskB = balanced(trades, traded, balance, target_dd, start, end)
    C, riskC = balanced([t for t in trades if t["src"] in winners], winners, balance, target_dd, start, end)
    D, riskD, D_oos = walk_forward(trades, traded, balance, target_dd, start, end, split)
    risk_a = {s: float(risk_as_set.get(s) or 0) for s in sources}
    versions = {}
    for k, res, rk in (("N", simulate(trades, risk_a, balance, compound=False), risk_a),
                       ("A", simulate(trades, risk_a, balance), risk_a), ("B", B, riskB), ("C", C, riskC), ("D", D, riskD)):
        if not res:
            continue
        if k == "C" and set(winners) == set(traded):
            continue                                     # every source made money: C is B
        ser = series(trades, rk, balance, start, end, compound=(k != "N"))
        versions[k] = {"label": LABELS[k], "risk": rk, "metrics": {x: y for x, y in res.items() if x != "curve"},
                       "series": ser}
    if D_oos and "D" in versions:
        versions["D"]["after_split"] = {x: y for x, y in D_oos.items() if x not in ("curve", "by_source")}
    months, weeks = defaultdict(lambda: defaultdict(float)), defaultdict(lambda: defaultdict(float))
    m_n, m_w = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
    daily = defaultdict(lambda: {"trades": 0, "wins": 0, "losses": 0, "r": 0.0})
    for t in trades:
        d = datetime.fromtimestamp(t["t_out"], UTC)
        mk, wk = d.strftime("%Y-%m"), "%d-W%02d" % d.isocalendar()[:2]
        months[t["src"]][mk] += t["r"]
        weeks[t["src"]][wk] += t["r"]
        m_n[t["src"]][mk] += 1
        m_w[t["src"]][mk] += 1 if t["r"] > 0.02 else 0
        x = daily[d.strftime("%Y-%m-%d")]
        x["trades"] += 1
        x["wins"] += 1 if t["r"] > 0.02 else 0
        x["losses"] += 1 if t["r"] < -0.02 else 0
        x["r"] += t["r"]
    src_rows = []
    for s in sources:
        src_rows.append({"source": s, "kind": kinds.get(s, ""), **per[s],
                         "risk": {k: v["risk"].get(s) for k, v in versions.items()},
                         "pnl": {k: (v["metrics"]["by_source"].get(s) or {}).get("pnl") for k, v in versions.items()},
                         "month_r": {k: round(v, 2) for k, v in sorted(months[s].items())},
                         "week_r": {k: round(v, 2) for k, v in sorted(weeks[s].items())},
                         "month_trades": dict(sorted(m_n[s].items())), "month_wins": dict(sorted(m_w[s].items()))})
    src_rows.sort(key=lambda r: -(r.get("net_r") or -1e9))
    return {"start": start.strftime("%Y-%m-%d"), "end": end.strftime("%Y-%m-%d %H:%M"), "balance": balance,
            "target_dd": target_dd, "split": split.strftime("%Y-%m-%d"), "notes": notes or [],
            "all": r_stats(trades), "sources": src_rows, "versions": versions,
            "daily": [{"date": k, **{a: (round(b, 3) if isinstance(b, float) else b) for a, b in v.items()}}
                      for k, v in sorted(daily.items())],
            "trades": [{"source": t["src"], "kind": kinds.get(t["src"], ""), "symbol": t.get("symbol"), "side": t.get("side"),
                        "entry": _iso(t["t_in"]), "exit": _iso(t["t_out"]), "r": round(t["r"], 3),
                        "risk_usd": round(balance * risk_a.get(t["src"], 0) / 100, 2),
                        "pnl_usd": round(t["r"] * balance * risk_a.get(t["src"], 0) / 100, 2),
                        "how": t.get("exit")} for t in trades]}


# ── PDF ─────────────────────────────────────────────────────────────────────
PAL = {"N": "#2563eb", "A": "#94a3b8", "B": "#059669", "C": "#d97706", "D": "#7c3aed"}
GREEN, RED, INK, MUTED, GRID = "#059669", "#dc2626", "#0f172a", "#64748b", "#e2e8f0"
SHORT = {"N": "N - fixed $ risk", "A": "A - compounding", "B": "B - balanced", "C": "C - balanced, winners only",
         "D": "D - walk-forward"}


def _u(s) -> str:
    """Text for the PDF: DejaVu covers latin and punctuation; emoji and other astral characters are dropped."""
    return "".join(ch for ch in str(s if s is not None else "") if ord(ch) < 0x2500 or ch in "✓✗").strip()


def _txt(s) -> str:
    return _u(s)


def _f(v, fmt="{:,.2f}", none="-"):
    return none if v is None else fmt.format(v)


def _m(v, signed=False, none="-"):
    """Money that fits a table cell: $16.6B, $1.65M, $27,391."""
    if v is None:
        return none
    a, sg = abs(v), ("-" if v < 0 else "+" if signed else "")
    if a >= 1e9:
        return f"{sg}${a / 1e9:,.1f}B"
    if a >= 1e7:
        return f"{sg}${a / 1e6:,.1f}M"
    if a >= 1e6:
        return f"{sg}${a / 1e6:,.2f}M"
    return f"{sg}${a:,.0f}"


def _pct(v, signed=True, none="-"):
    if v is None:
        return none
    if abs(v) >= 1e6:
        return f"{v / 1e6:+,.1f} million %"
    if abs(v) >= 1000:
        return f"{v:+,.0f}%" if signed else f"{v:,.0f}%"
    return f"{v:+,.1f}%" if signed else f"{v:,.1f}%"


def _month_rows(rep: dict, k: str) -> list[dict]:
    """Per month for version k: start and end balance, $ and %, deepest fall, and the month's trades from the daily log."""
    v = rep["versions"][k]["series"]
    days = v["days"]
    agg = defaultdict(lambda: {"trades": 0, "wins": 0, "losses": 0, "r": 0.0})
    for d in rep.get("daily") or []:
        a = agg[d["date"][:7]]
        for x in ("trades", "wins", "losses", "r"):
            a[x] += d[x]
    out, prev = [], float(rep["balance"])
    by_m = defaultdict(list)
    for d, e, x in days:
        by_m[d[:7]].append((e, x))
    for m in sorted(by_m):
        end = by_m[m][-1][0]
        a = agg.get(m, {"trades": 0, "wins": 0, "losses": 0, "r": 0.0})
        out.append({"month": m, "start": prev, "end": end, "usd": end - prev, "pct": (end - prev) / prev * 100 if prev else 0,
                    "fall": max(x for _, x in by_m[m]), "trades": a["trades"], "wins": a["wins"], "r": a["r"]})
        prev = end
    return out


def _ensure_usd(rep: dict) -> None:
    """Older saved reports carry % only: derive the dollar series from the daily balances."""
    bal = float(rep["balance"])
    for v in rep["versions"].values():
        s = v["series"]
        if s.get("daily_usd") and s.get("months_usd") and s.get("weeks_usd"):
            continue
        prev, du, mo, wk = bal, [], {}, {}
        for d, e, _ in s["days"]:
            du.append(round(e - prev, 2))
            mo[d[:7]] = mo.get(d[:7], 0.0) + e - prev
            w = "%d-W%02d" % datetime.fromisoformat(d).isocalendar()[:2]
            wk[w] = wk.get(w, 0.0) + e - prev
            prev = e
        s.setdefault("daily_usd", du)
        s["months_usd"] = s.get("months_usd") or {k: round(x, 2) for k, x in mo.items()}
        s["weeks_usd"] = s.get("weeks_usd") or {k: round(x, 2) for k, x in wk.items()}


def _charts(rep: dict) -> dict[str, bytes]:
    import io

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10.5, "axes.edgecolor": "#cbd5e1",
                         "axes.labelcolor": INK, "xtick.color": MUTED, "ytick.color": MUTED, "axes.spines.top": False,
                         "axes.spines.right": False, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8,
                         "axes.titleweight": "bold", "axes.titlesize": 13, "axes.titlelocation": "left",
                         "axes.titlepad": 12, "legend.frameon": False, "legend.fontsize": 10})
    out = {}
    money = FuncFormatter(lambda x, _: _m(x))

    def save(fig, name):
        b = io.BytesIO()
        fig.savefig(b, format="png", dpi=170, bbox_inches="tight", facecolor="white")
        plt.close(fig)
        out[name] = b.getvalue()

    V = rep["versions"]
    drawn = {k: v for k, v in V.items() if v["series"]["days"]}
    head = "N" if "N" in drawn else next(iter(drawn), None)
    if head is None:
        return out
    dt = lambda d: datetime.fromisoformat(d)                    # noqa: E731

    # headline balance, linear dollars
    ser = drawn[head]["series"]["days"]
    ds, eq = [dt(d) for d, _, _ in ser], [e for _, e, _ in ser]
    fig, ax = plt.subplots(figsize=(11, 4.2))
    ax.fill_between(ds, rep["balance"], eq, color=PAL[head], alpha=.10)
    ax.plot(ds, eq, color=PAL[head], lw=2.2)
    ax.axhline(rep["balance"], color=MUTED, lw=.8, ls="--")
    ax.yaxis.set_major_formatter(money)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
    ax.set_title(f"Balance day by day - {SHORT.get(head, head)}")
    ax.annotate(_m(eq[-1]), (ds[-1], eq[-1]), xytext=(-6, 8), textcoords="offset points", ha="right",
                fontsize=12, fontweight="bold", color=PAL[head])
    save(fig, "equity_head")

    # every version, log scale
    fig, ax = plt.subplots(figsize=(11, 3.3))
    for k, v in drawn.items():
        s2 = v["series"]["days"]
        ax.plot([dt(d) for d, _, _ in s2], [e for _, e, _ in s2], color=PAL.get(k), lw=2.4 if k == head else 1.6,
                label=f"{SHORT.get(k, k)}  ({_m(s2[-1][1])})")
    ax.set_yscale("log")
    ax.yaxis.set_major_formatter(money)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
    ax.set_title("Every sizing version on the same trades (log scale: equal steps = equal % growth)")
    ax.legend(loc="upper left")
    save(fig, "equity_all")

    # underwater
    fig, ax = plt.subplots(figsize=(11, 3.2))
    for k, v in drawn.items():
        s2 = v["series"]["days"]
        xs, ys = [dt(d) for d, _, _ in s2], [-x for _, _, x in s2]
        if k == head:
            ax.fill_between(xs, 0, ys, color=RED, alpha=.18)
        ax.plot(xs, ys, color=PAL.get(k), lw=2 if k == head else 1.1, label=SHORT.get(k, k))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:.0f}%"))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
    ax.set_title("Drawdown - how far the balance sat below its last high")
    ax.legend(loc="upper center", bbox_to_anchor=(.5, -.12), ncol=len(drawn))
    save(fig, "drawdown")

    # monthly $ for the headline version, labelled
    mr = _month_rows(rep, head)
    fig, ax = plt.subplots(figsize=(11, 3.8))
    lab = [datetime.strptime(x["month"], "%Y-%m").strftime("%b") for x in mr]
    vals = [x["usd"] for x in mr]
    bars = ax.bar(lab, vals, color=[GREEN if x >= 0 else RED for x in vals], width=.65)
    for bb, x, row in zip(bars, vals, mr):
        ax.annotate(f"{_m(x, True)}\n{row['pct']:+.1f}%", (bb.get_x() + bb.get_width() / 2, x), ha="center",
                    va="bottom" if x >= 0 else "top", fontsize=8.5, color=INK, xytext=(0, 3 if x >= 0 else -3),
                    textcoords="offset points")
    ax.axhline(0, color=MUTED, lw=.8)
    ax.yaxis.set_major_formatter(money)
    ax.margins(y=.22)
    ax.set_title(f"Money made each month - {SHORT.get(head, head)}")
    save(fig, "months_head")

    # monthly % every version
    months = sorted({m for v in V.values() for m in v["series"]["months_pct"]})
    vs = [k for k in drawn if k != "A"] or list(drawn)          # A's compounding would flatten every other bar
    fig, ax = plt.subplots(figsize=(11, 3.6))
    w = 0.8 / max(1, len(vs))
    for i, k in enumerate(vs):
        ys = [V[k]["series"]["months_pct"].get(m, 0) for m in months]
        ax.bar([j + i * w for j in range(len(months))], ys, width=w, label=SHORT.get(k, k), color=PAL.get(k))
    ax.set_xticks([j + w * (len(vs) - 1) / 2 for j in range(len(months))])
    ax.set_xticklabels([datetime.strptime(m, "%Y-%m").strftime("%b") for m in months])
    ax.axhline(0, color=MUTED, lw=.8)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:.0f}%"))
    ax.set_title("Monthly return in % of the month's opening balance" + (" (A left out: its scale dwarfs the rest)" if "A" in drawn else ""))
    ax.legend(ncol=len(vs), loc="upper right")
    save(fig, "months_all")

    # weekly $ headline
    wk = drawn[head]["series"].get("weeks_usd") or {}
    if wk:
        fig, ax = plt.subplots(figsize=(11, 3.2))
        ks = list(wk)
        ax.bar(range(len(ks)), [wk[x] for x in ks], color=[GREEN if wk[x] >= 0 else RED for x in ks], width=.75)
        ax.set_xticks(range(0, len(ks), max(1, len(ks) // 12)))
        ax.set_xticklabels([ks[i][5:] for i in range(0, len(ks), max(1, len(ks) // 12))])
        ax.axhline(0, color=MUTED, lw=.8)
        ax.yaxis.set_major_formatter(money)
        ax.set_title(f"Money made each week - {SHORT.get(head, head)}")
        save(fig, "weeks_head")

    # calendar heat map of daily $ (headline)
    du = drawn[head]["series"].get("daily_usd") or []
    if du:
        import numpy as np
        from matplotlib.colors import TwoSlopeNorm
        dd = {d: x for (d, _, _), x in zip(ser, du)}
        ms = sorted({d[:7] for d in dd})
        grid = np.full((len(ms), 31), np.nan)
        for d, x in dd.items():
            grid[ms.index(d[:7]), int(d[8:]) - 1] = x if x != 0 else np.nan
        lim = max(1.0, np.nanpercentile(np.abs(grid), 95)) if np.isfinite(grid).any() else 1.0
        fig, ax = plt.subplots(figsize=(11, 0.42 * len(ms) + 1.2))
        im = ax.imshow(grid, aspect="auto", cmap="RdYlGn", norm=TwoSlopeNorm(0, -lim, lim))
        ax.set_yticks(range(len(ms)))
        ax.set_yticklabels([datetime.strptime(m, "%Y-%m").strftime("%b") for m in ms])
        ax.set_xticks(range(0, 31, 2))
        ax.set_xticklabels([str(i + 1) for i in range(0, 31, 2)])
        ax.grid(False)
        ax.set_title(f"Every trading day at a glance - green made money, red lost ({SHORT.get(head, head)}; blank = no closed trade)")
        cb = fig.colorbar(im, ax=ax, fraction=.025, pad=.01)
        cb.ax.yaxis.set_major_formatter(money)
        save(fig, "calendar")

    # sources: net R and $ (headline)
    srcs = rep["sources"]
    names = [_u(s["source"])[:44] for s in srcs][::-1]
    vals = [s.get("net_r") or 0 for s in srcs][::-1]
    usd = [(s.get("pnl") or {}).get(head) or 0 for s in srcs][::-1]
    fig, ax = plt.subplots(figsize=(11, max(3, 0.36 * len(srcs) + 0.8)))
    bars = ax.barh(names, vals, color=[GREEN if v >= 0 else RED for v in vals], height=.62)
    for bb, v, u in zip(bars, vals, usd):
        ax.annotate(f" {v:+.1f}R  ({_m(u, True)})", (v, bb.get_y() + bb.get_height() / 2), va="center",
                    ha="left" if v >= 0 else "right", fontsize=9, color=INK)
    ax.axvline(0, color=MUTED, lw=.8)
    ax.margins(x=.25)
    ax.tick_params(axis="y", labelsize=9.5)
    ax.set_title(f"What each source contributed - net R and dollars under {SHORT.get(head, head)}")
    save(fig, "sources")

    # source x month heat map (R)
    import numpy as np
    from matplotlib.colors import TwoSlopeNorm
    mat = np.array([[s["month_r"].get(m, np.nan) for m in months] for s in srcs], dtype=float)
    if np.isfinite(mat).any():
        lim = max(1.0, np.nanmax(np.abs(mat)))
        fig, ax = plt.subplots(figsize=(11, 0.38 * len(srcs) + 1.3))
        ax.imshow(mat, aspect="auto", cmap="RdYlGn", norm=TwoSlopeNorm(0, -lim, lim))
        for i in range(mat.shape[0]):
            for j in range(mat.shape[1]):
                if np.isfinite(mat[i, j]):
                    ax.text(j, i, f"{mat[i, j]:+.1f}", ha="center", va="center", fontsize=8, color=INK)
        ax.set_yticks(range(len(srcs)))
        ax.set_yticklabels([_u(s["source"])[:40] for s in srcs], fontsize=9)
        ax.set_xticks(range(len(months)))
        ax.set_xticklabels([datetime.strptime(m, "%Y-%m").strftime("%b") for m in months])
        ax.grid(False)
        ax.set_title("Net R per source, month by month (blank = no trades that month)")
        save(fig, "src_months")

    # distribution of trade results
    tr = rep.get("trades") or []
    hist, hrs = defaultdict(int), defaultdict(float)
    for t in tr:
        hist[round(max(-2, min(6, t["r"])) * 4) / 4] += 1
        hrs[int(t["entry"][11:13])] += t["r"]
    if not tr and rep.get("dist"):
        hist.update({float(a): b for a, b in rep["dist"]["hist"]})
        hrs.update({int(a): b for a, b in rep["dist"]["hour"].items()})
    if hist:
        fig, axs = plt.subplots(1, 2, figsize=(11, 3.4))
        xs = sorted(hist)
        axs[0].bar(xs, [hist[x] for x in xs], width=.23, color=[GREEN if x > 0 else RED if x < 0 else MUTED for x in xs])
        axs[0].axvline(0, color=MUTED, lw=.8)
        axs[0].set_title("How trades ended (count by R)")
        axs[0].set_xlabel("R per trade, in quarter-R steps (capped at -2 and +6)")
        hh = list(range(24))
        axs[1].bar(hh, [hrs.get(h, 0) for h in hh], color=[GREEN if hrs.get(h, 0) >= 0 else RED for h in hh])
        axs[1].set_title("Net R by entry hour (UTC)")
        axs[1].set_xticks(range(0, 24, 3))
        save(fig, "dist")
    return out


def render_pdf(rep: dict, include_trades: bool = True) -> bytes:
    import io
    import os

    import matplotlib
    from fpdf import FPDF

    _ensure_usd(rep)
    charts = _charts(rep)
    ttf = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
    NAVY, BLUE, SOFT = (15, 23, 42), (37, 99, 235), (241, 245, 249)
    GR, RD, MU = (5, 150, 105), (220, 38, 38), (100, 116, 139)
    V = rep["versions"]
    head = "N" if "N" in V else next(iter(V), None)
    bal = float(rep["balance"])

    class Doc(FPDF):
        def footer(self):
            self.set_y(-10)
            self.set_font("D", "", 8)
            self.set_text_color(*MU)
            self.cell(0, 5, _u(f"{rep.get('title') or 'Portfolio backtest'}   |   page {self.page_no()}"), align="R")

    pdf = Doc(orientation="L", unit="mm", format="A4")
    pdf.add_font("D", "", os.path.join(ttf, "DejaVuSans.ttf"))
    pdf.add_font("D", "B", os.path.join(ttf, "DejaVuSans-Bold.ttf"))
    pdf.set_auto_page_break(True, margin=14)
    pdf.set_margins(14, 12, 14)
    pdf.set_title(_u(rep.get("title") or "Portfolio backtest report"))
    W = pdf.w - 28

    def band(title, sub=None):
        pdf.add_page()
        pdf.set_fill_color(*NAVY)
        pdf.rect(0, 0, pdf.w, 22, "F")
        pdf.set_xy(14, 5)
        pdf.set_font("D", "B", 17)
        pdf.set_text_color(255, 255, 255)
        pdf.cell(0, 8, _u(title))
        if sub:
            pdf.set_xy(14, 13.5)
            pdf.set_font("D", "", 10)
            pdf.set_text_color(203, 213, 225)
            pdf.cell(0, 6, _u(sub))
        pdf.set_text_color(*NAVY)
        pdf.set_y(28)

    def h2(t):
        if pdf.get_y() > pdf.h - 40:
            pdf.add_page()
        pdf.ln(2)
        pdf.set_font("D", "B", 13)
        pdf.set_text_color(*NAVY)
        pdf.cell(0, 7, _u(t), new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(*BLUE)
        pdf.set_line_width(.6)
        pdf.line(14, pdf.get_y(), 14 + 22, pdf.get_y())
        pdf.ln(2.5)

    def para(t, size=10.5, color=(30, 41, 59)):
        pdf.set_font("D", "", size)
        pdf.set_text_color(*color)
        pdf.multi_cell(0, size * 0.5, _u(t), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1.2)

    def bullets(items, size=10):
        for t in items:
            pdf.set_font("D", "B", size)
            pdf.set_text_color(*BLUE)
            pdf.cell(5, size * 0.5, "•")
            pdf.set_font("D", "", size)
            pdf.set_text_color(30, 41, 59)
            pdf.multi_cell(0, size * 0.5, _u(t), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(.8)

    def callout(t, title="How to read this"):
        pdf.set_fill_color(239, 246, 255)
        pdf.set_draw_color(191, 219, 254)
        y0 = pdf.get_y()
        pdf.set_font("D", "", 10)
        lines = pdf.multi_cell(W - 10, 5.2, _u(t), dry_run=True, output="LINES")
        h = 8 + 5.2 * len(lines) + 3
        if y0 + h > pdf.h - 16:
            pdf.add_page()
            y0 = pdf.get_y()
        pdf.rect(14, y0, W, h, "DF")
        pdf.set_fill_color(*BLUE)
        pdf.rect(14, y0, 1.6, h, "F")
        pdf.set_xy(19, y0 + 2.5)
        pdf.set_font("D", "B", 10)
        pdf.set_text_color(*BLUE)
        pdf.cell(0, 5, _u(title), new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(19)
        pdf.set_font("D", "", 10)
        pdf.set_text_color(30, 41, 59)
        pdf.multi_cell(W - 10, 5.2, _u(t), new_x="LMARGIN", new_y="NEXT")
        pdf.set_y(y0 + h + 3)

    def cards(items, per_row=6, h=21):
        w = (W - (per_row - 1) * 4) / per_row
        for i, (label, value, tone, sub) in enumerate(items):
            col = i % per_row
            if col == 0:
                y = pdf.get_y() if i == 0 else y + h + 4
            x = 14 + col * (w + 4)
            pdf.set_fill_color(*SOFT)
            pdf.set_draw_color(226, 232, 240)
            pdf.rect(x, y, w, h, "DF")
            pdf.set_xy(x + 3, y + 2.5)
            pdf.set_font("D", "", 8.5)
            pdf.set_text_color(*MU)
            pdf.cell(w - 6, 4, _u(label).upper())
            pdf.set_xy(x + 3, y + 7.5)
            fs = 15
            pdf.set_font("D", "B", fs)
            while pdf.get_string_width(_u(value)) > w - 6 and fs > 9:
                fs -= .5
                pdf.set_font("D", "B", fs)
            pdf.set_text_color(*(GR if tone == 1 else RD if tone == -1 else NAVY))
            pdf.cell(w - 6, 7, _u(value))
            if sub:
                pdf.set_xy(x + 3, y + 15)
                fs = 8
                pdf.set_font("D", "", fs)
                while pdf.get_string_width(_u(sub)) > w - 6 and fs > 6:
                    fs -= .25
                    pdf.set_font("D", "", fs)
                pdf.set_text_color(*MU)
                pdf.cell(w - 6, 4, _u(sub))
        pdf.set_y(y + h + 5)

    def table(head_, rows, widths, size=9, signs=None, bold_first=True, row_h=None):
        rh = row_h or size * 0.62
        widths = [w * W / sum(widths) for w in widths]
        if pdf.get_y() + (rh + 1.4) + rh * min(3, len(rows)) > pdf.h - 16:
            pdf.add_page()                                   # never leave a header alone at the foot of a page

        def header():
            pdf.set_font("D", "B", size - .5)
            pdf.set_fill_color(*NAVY)
            pdf.set_text_color(255, 255, 255)
            pdf.set_draw_color(*NAVY)
            for j, (h_, w) in enumerate(zip(head_, widths)):
                pdf.cell(w, rh + 1.4, _u(h_), border=0, align="L" if j == 0 else "R", fill=True)
            pdf.ln()
        header()
        pdf.set_draw_color(226, 232, 240)
        for i, r in enumerate(rows):
            if pdf.get_y() + rh > pdf.h - 16:
                pdf.add_page()
                header()
                pdf.set_draw_color(226, 232, 240)
            pdf.set_fill_color(*((248, 250, 252) if i % 2 else (255, 255, 255)))
            for j, (c, w) in enumerate(zip(r, widths)):
                sg = signs[i][j] if signs else None
                pdf.set_font("D", "B" if (j == 0 and bold_first) else "", size)
                pdf.set_text_color(*(GR if sg and sg > 0 else RD if sg and sg < 0 else (30, 41, 59)))
                pdf.cell(w, rh, _u(c), border="B", align="L" if j == 0 else "R", fill=True)
            pdf.ln()
        pdf.set_text_color(30, 41, 59)
        pdf.ln(3)

    def img(name, w=None):
        if name not in charts:
            return
        from PIL import Image
        im = Image.open(io.BytesIO(charts[name]))
        w = w or W
        h = w * im.height / im.width
        room = pdf.h - 14 - pdf.get_y()
        if h > room:
            if room >= 0.8 * h:
                w, h = room * im.width / im.height, room          # shrink a little rather than leave a half-empty page
            else:
                pdf.add_page()
        pdf.image(io.BytesIO(charts[name]), x=14 + (W - w) / 2, w=w)
        pdf.ln(3)

    al = rep["all"]
    hm = V[head]["metrics"] if head else {}
    mr = _month_rows(rep, head) if head else []
    risks = sorted({round(x, 2) for x in (V.get("N", {}).get("risk") or {}).values() if x})
    risk_txt = (f"{risks[0]:g}%" if len(risks) == 1 else f"{risks[0]:g}-{risks[-1]:g}%") if risks else "as set"

    # ── 1 cover ──
    band(rep.get("title") or "Portfolio backtest report",
         f"{rep['start']} to {rep['end'][:10]}   |   start balance {_m(bal)}   |   {len(rep['sources'])} sources on one balance")
    para("The headline is version N: every trade risks its set % of the STARTING balance, so each trade's dollars are "
         f"simply its R x the fixed amount ({risk_txt} of {_m(bal)}). That is the figure to plan with; the other versions "
         "re-size the very same trades and are explained on the next page.", 11)
    up = sum(1 for x in mr if x["usd"] > 0)
    best = max(mr, key=lambda x: x["usd"]) if mr else None
    worst = min(mr, key=lambda x: x["usd"]) if mr else None
    profit = hm.get("end", bal) - bal
    cards([
        ("End balance", _m(hm.get("end")), 0, f"from {_m(bal)}"),
        ("Net profit", _m(profit, True), 1 if profit > 0 else -1, f"{_pct(hm.get('return_pct'))} return"),
        ("Worst fall", f"{hm.get('max_dd_pct', 0):.1f}%", -1, f"largest $ fall {_m(hm.get('max_dd_usd'))}"),
        ("Win rate", f"{al.get('win_rate', 0):.1f}%", 0, f"{al.get('wins', 0)} of {al.get('trades', 0)} trades"),
        ("Profit factor", _f(al.get("pf"), "{:.2f}"), 0, "gross won / gross lost"),
        ("Net R", f"{al.get('net_r', 0):+.1f}R", 1 if al.get("net_r", 0) > 0 else -1, f"{al.get('avg_r', 0):+.3f}R a trade"),
        ("Months up", f"{up} of {len(mr)}", 0, "months that made money"),
        ("Best month", _m(best["usd"], True) if best else "-", 1, best and datetime.strptime(best["month"], "%Y-%m").strftime("%B")),
        ("Worst month", _m(worst["usd"], True) if worst else "-", 1 if worst and worst["usd"] > 0 else -1,
         worst and datetime.strptime(worst["month"], "%Y-%m").strftime("%B")),
        ("Avg per trade", _m(profit / max(1, hm.get("trades", 1)), True), 0, "dollars, version N"),
        ("Best / worst day", f"{_f(hm.get('best_day_pct'), '{:+.1f}%')} / {_f(hm.get('worst_day_pct'), '{:+.1f}%')}", 0,
         f"{hm.get('losing_days', 0)} losing of {hm.get('trading_days', 0)} days"),
        ("Most open at once", str(hm.get("max_concurrent", "-")), 0, f"peak risk open {hm.get('max_concurrent_risk_pct', 0):.1f}%"),
    ])
    img("equity_head")

    # ── 2 the sizing versions ──
    band("Five ways of sizing the same trades", "same entries, exits and R - only the dollars at risk per trade change")
    expl = {"N": f"Each trade risks its source's set % of the starting {_m(bal)} - fixed dollars, no compounding. "
                 "Dollars = R x that amount, so every figure can be checked by hand.",
            "A": "The same % of the CURRENT balance on every trade, i.e. compounding (the app's balance sizing). Over this "
                 "many trades the arithmetic explodes to sizes no broker would fill - read it as theory, not a forecast.",
            "B": f"Each source sized by how steady its daily results are (steadier = more), all scaled so the worst fall is "
                 f"{rep['target_dd']:g}%. Compounds. Chosen with hindsight of the whole period.",
            "C": "B with only the sources that made money - picked after the fact, so it flatters.",
            "D": f"B's sizing worked out on the first half only (to {rep['split']}), then used unchanged - the honest test "
                 "of whether the balancing holds up on data it never saw."}
    rows, sg = [], []
    for k, v in V.items():
        m = v["metrics"]
        rows.append([SHORT.get(k, k), _m(m["end"]), _m(m["end"] - bal, True), _pct(m["return_pct"]), f"{m['max_dd_pct']:.1f}%",
                     _m(m["max_dd_usd"]), _f(m["longest_dd_days"], "{:.0f}"), _f(m["sharpe_daily_ann"], "{:.2f}"), str(m["trades"])])
        sg.append([None, None, m["end"] - bal, m["return_pct"], None, None, None, None, None])
    table(["Version", "End balance", "Profit", "Return", "Worst fall", "Worst fall $", "Days under high",
           "Sharpe", "Trades"], rows, [44, 18, 18, 22, 14, 18, 22, 12, 11], size=9.5, signs=sg)
    for k in V:
        pdf.set_font("D", "B", 10)
        pdf.set_text_color(*BLUE)
        pdf.cell(48, 5.2, _u(SHORT.get(k, k)))
        pdf.set_font("D", "", 10)
        pdf.set_text_color(30, 41, 59)
        pdf.multi_cell(0, 5.2, _u(expl.get(k, V[k]["label"])), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1)
    if "D" in V and V["D"].get("after_split"):
        a = V["D"]["after_split"]
        callout(f"From {rep['split']} on, with sizing fixed beforehand, version D returned {_pct(a['return_pct'])} with a worst "
                f"fall of {a['max_dd_pct']}% over {a['trades']} trades.", "The honest test")
    img("equity_all", W * 0.82)

    # ── 3 month by month ──
    band("Month by month", f"{SHORT.get(head, head)} - dollars, % and trades each month")
    rows, sg = [], []
    for x in mr:
        rows.append([datetime.strptime(x["month"], "%Y-%m").strftime("%B %Y"), _m(x["start"]), _m(x["usd"], True),
                     f"{x['pct']:+.1f}%", _m(x["end"]), f"{x['fall']:.1f}%", str(x["trades"]),
                     f"{100 * x['wins'] / x['trades']:.0f}%" if x["trades"] else "-", f"{x['r']:+.1f}"])
        sg.append([None, None, x["usd"], x["pct"], None, None, None, None, x["r"]])
    if mr:
        tot = mr[-1]["end"] - bal
        rows.append(["Whole period", _m(bal), _m(tot, True), _pct(tot / bal * 100), _m(mr[-1]["end"]),
                     f"{hm.get('max_dd_pct', 0):.1f}%", str(al.get("trades", 0)), f"{al.get('win_rate', 0):.0f}%", f"{al.get('net_r', 0):+.1f}"])
        sg.append([None, None, tot, tot, None, None, None, None, al.get("net_r")])
    table(["Month", "Opening balance", "Profit", "Return", "Closing balance", "Deepest fall", "Trades", "Win rate", "Net R"],
          rows, [30, 20, 18, 14, 20, 15, 12, 12, 12], size=9.5, signs=sg)
    callout("Profit is closing minus opening balance. Return is that profit as a % of the month's opening balance - in "
            "version N the dollars at risk stay fixed while the balance grows, so the same R gives a smaller % later in "
            "the year. Deepest fall is how far below its previous high the balance got at any point that month.")
    img("months_head")
    SV = [k for k in V if V[k]["series"]["days"]]             # versions with a day-by-day path
    h2("Monthly return, every version")
    months = sorted({m for v in V.values() for m in v["series"]["months_pct"]})
    rows = [[datetime.strptime(m, "%Y-%m").strftime("%B %Y")] + sum([[_m(V[k]["series"].get("months_usd", {}).get(m), True),
            _f(V[k]["series"]["months_pct"].get(m), "{:+,.1f}%")] for k in SV], []) for m in months]
    sg = [[None] + sum([[V[k]["series"].get("months_usd", {}).get(m)] * 2 for k in SV], []) for m in months]
    table(["Month"] + sum([[f"{k} $", f"{k} %"] for k in SV], []), rows, [26] + [14, 11] * len(SV), size=9, signs=sg)
    img("months_all")

    # ── 4 weeks ──
    band("Week by week", "ISO weeks (Monday to Sunday)")
    img("weeks_head")
    wks = sorted({w for v in V.values() for w in v["series"]["weeks_pct"]})
    rows = [[w] + sum([[_m(V[k]["series"].get("weeks_usd", {}).get(w), True), _f(V[k]["series"]["weeks_pct"].get(w), "{:+,.1f}%")]
                       for k in SV], []) for w in wks]
    sg = [[None] + sum([[V[k]["series"].get("weeks_usd", {}).get(w)] * 2 for k in SV], []) for w in wks]
    up_w = sum(1 for w in wks if (V[head]["series"].get("weeks_usd", {}).get(w) or 0) > 0)
    para(f"{up_w} of {len(wks)} weeks made money in {SHORT.get(head, head)}.", 10.5)
    table(["Week"] + sum([[f"{k} $", f"{k} %"] for k in SV], []), rows, [20] + [14, 11] * len(SV), size=8.8, signs=sg)

    # ── 5 drawdown and days ──
    band("Risk: drawdowns and daily swings")
    callout("A drawdown is the distance between the balance and its highest point so far. It is the number that decides "
            "whether you can live with a system: a 20% fall means a $10,000 high dropped to $8,000 before recovering.")
    img("drawdown")
    img("calendar")
    img("dist")

    # ── 6 sources ──
    band("Every source", "strategies and copy channels side by side")
    img("sources")
    para("R is the result in units of the amount risked: +2R means the trade made twice what it put at risk, -1R means "
         "it lost the full amount. Dollars here are version N (R x the fixed dollar risk); for compounding versions the "
         "next table splits the total profit by each source's share of the balance's growth.", 10)
    rows, sg = [], []
    for s in rep["sources"]:
        if not s.get("trades"):
            rows.append([s["source"][:42], s["kind"], "0"] + ["-"] * 10)
            sg.append([None] * 13)
            continue
        rows.append([s["source"][:42], s["kind"], str(s["trades"]), f"{s['win_rate']:.1f}%", f"{s['net_r']:+.2f}",
                     f"{s['avg_r']:+.3f}", _f(s["pf"], "{:.2f}", "no loss"), f"{s['max_dd_r']:.1f}",
                     f"{s['max_win_streak']}/{s['max_loss_streak']}", f"{s['first_half_r']:+.1f}", f"{s['second_half_r']:+.1f}",
                     f"{s['trades_per_week']:.1f}", _f(s["avg_hold_h"], "{:.1f}")])
        sg.append([None, None, None, None, s["net_r"], s["avg_r"], None, None, None, s["first_half_r"], s["second_half_r"], None, None])
    para("PF = profit factor (gross won / gross lost). Max DD = the deepest fall in R. Streaks = longest run of wins / "
         "losses. H1 / H2 = net R in the first and second half of the source's own dates.", 9)
    table(["Source", "Type", "Trades", "Win %", "Net R", "R/trade", "PF", "Max DD R", "Streaks", "H1 R", "H2 R",
           "Per wk", "Hold h"], rows, [58, 18, 11, 12, 12, 12, 11, 13, 12, 12, 12, 11, 11],
          size=8.6, signs=sg)
    h2("Risk per trade and money made, per version")
    para("Version N's dollars are exact (each trade's R x its fixed dollar risk). In the compounding versions a "
         "source that won early, on a small balance, and lost late, on a large one, would show a dollar loss on a positive "
         "R if trades were simply added up - so there the total profit is split by each source's share of the balance's "
         "growth (sum of the log changes its trades caused). The split adds up to the version's total profit exactly.", 9.5)
    rows, sg = [], []
    for s in rep["sources"]:
        rows.append([s["source"][:42]] + [_f(s["risk"].get(k), "{:.2f}%", "off") for k in V]
                    + [_m(s["pnl"].get(k), signed=True) for k in V])
        sg.append([None] + [None] * len(V) + [s["pnl"].get(k) for k in V])
    rows.append(["Total"] + [""] * len(V) + [_m(V[k]["metrics"]["end"] - bal, True) for k in V])
    sg.append([None] + [None] * len(V) + [V[k]["metrics"]["end"] - bal for k in V])
    table(["Source"] + [f"{k} risk" for k in V] + [f"{k} $" for k in V], rows, [58] + [13] * len(V) + [18] * len(V),
          size=8.8, signs=sg)
    img("src_months")
    h2("Wins / trades per source, month by month")
    rows = [[s["source"][:42]] + [f"{s['month_wins'].get(m, 0)}/{s['month_trades'].get(m, 0)}" if s["month_trades"].get(m) else "-"
                                  for m in months] for s in rep["sources"]]
    table(["Source"] + [datetime.strptime(m, "%Y-%m").strftime("%b") for m in months], rows, [58] + [10] * len(months), size=8.6)

    # ── 7 day by day ──
    band("Day by day", f"every day with a closed trade - {SHORT.get(head, head)} dollars")
    sh = V[head]["series"]
    dmap = {d: (e, x, u, p) for (d, e, x), u, p in zip(sh["days"], sh.get("daily_usd") or [0] * len(sh["days"]), sh["daily_pct"])}
    rows, sg = [], []
    for r in rep["daily"]:
        e, x, u, p = dmap.get(r["date"], (None, None, None, None))
        rows.append([datetime.fromisoformat(r["date"]).strftime("%a %d %b %Y"), str(r["trades"]), f"{r['wins']}/{r['losses']}",
                     f"{r['r']:+.2f}", _m(u, True), _f(p, "{:+.2f}%"), _m(e), _f(x, "{:.1f}%")])
        sg.append([None, None, None, r["r"], u, p, None, None])
    table(["Day", "Trades", "Won/lost", "Net R", "Profit", "Day %", "Closing balance", "Below high"], rows,
          [30, 12, 14, 14, 18, 14, 20, 14], size=9, signs=sg)

    # ── 8 trades ──
    if include_trades and rep.get("trades"):
        band(f"Every trade ({len(rep['trades'])})", f"dollars at {SHORT.get(head, head)}: risk = set % of {_m(bal)}, profit = R x risk")
        rows = [[t["source"][:40], t.get("symbol") or "", t.get("side") or "", t["entry"], t["exit"], f"{t['r']:+.2f}",
                 _m(t.get("risk_usd")), _m(t.get("pnl_usd"), True), _u(t.get("how") or "")[:18]] for t in rep["trades"]]
        sg = [[None] * 5 + [t["r"], None, t.get("pnl_usd"), None] for t in rep["trades"]]
        table(["Source", "Symbol", "Side", "Entry (UTC)", "Exit (UTC)", "R", "Risk", "Profit", "Exit"], rows,
              [52, 24, 10, 24, 24, 11, 12, 14, 20], size=8.2, signs=sg, bold_first=False)

    # ── 9 method ──
    band("How this was worked out")
    bullets(rep.get("notes") or [])
    return bytes(pdf.output())


def compact(rep: dict, extra: dict | None = None) -> dict:
    """The report without its trade list, series as plain arrays - small enough to move by hand."""
    vs = {}
    for k, v in rep["versions"].items():
        days = v["series"]["days"]
        vs[k] = {"label": v["label"], "risk": v["risk"], "metrics": v["metrics"], "after_split": v.get("after_split"),
                 "d0": days[0][0] if days else None, "eq": [round(e) for _, e, _ in days], "dd": [round(x, 1) for _, _, x in days],
                 "weeks_pct": v["series"]["weeks_pct"], "weeks_usd": v["series"].get("weeks_usd"),
                 "months_pct": v["series"]["months_pct"], "months_usd": v["series"].get("months_usd")}
    srcs = [{k: v for k, v in s.items() if k != "months"} for s in rep["sources"]]
    return {"start": rep["start"], "end": rep["end"], "balance": rep["balance"], "target_dd": rep["target_dd"],
            "split": rep["split"], "notes": rep["notes"], "all": {k: v for k, v in rep["all"].items() if k != "months"},
            "versions": vs, "sources": srcs, "daily": [[d["date"], d["trades"], d["wins"], d["losses"], d["r"]] for d in rep["daily"]],
            "n_trades": len(rep.get("trades") or []), **(extra or {})}


def expand(c: dict) -> dict:
    """compact() back to a report render_pdf() can draw (without the trade list)."""
    vs = {}
    for k, v in c["versions"].items():
        d0 = datetime.fromisoformat(v["d0"])
        days = [[(d0 + timedelta(days=i)).strftime("%Y-%m-%d"), e, x] for i, (e, x) in enumerate(zip(v["eq"], v["dd"]))]
        prev, dp, du = c["balance"], [], []
        for e in v["eq"]:
            dp.append(round((e - prev) / prev * 100, 3) if prev else 0.0)
            du.append(round(e - prev, 2))
            prev = e
        vs[k] = {"label": v["label"], "risk": v["risk"], "metrics": v["metrics"],
                 "series": {"days": days, "daily_pct": dp, "daily_usd": du, "weeks_pct": v["weeks_pct"],
                            "weeks_usd": v.get("weeks_usd") or {}, "months_pct": v["months_pct"],
                            "months_usd": v.get("months_usd") or {}}}
        if v.get("after_split"):
            vs[k]["after_split"] = v["after_split"]
    return {"start": c["start"], "end": c["end"], "balance": c["balance"], "target_dd": c["target_dd"], "split": c["split"],
            "notes": c.get("notes") or [], "all": c["all"], "versions": vs, "sources": c["sources"],
            "daily": [{"date": d, "trades": n, "wins": w, "losses": lo, "r": r} for d, n, w, lo, r in c["daily"]], "trades": []}
