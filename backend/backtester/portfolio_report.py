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
    by_src = defaultdict(lambda: {"trades": 0, "pnl": 0.0})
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
        eq += pnl
        daily[d] += pnl
        by_src[tr["src"]]["trades"] += 1
        by_src[tr["src"]]["pnl"] += pnl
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
            "by_source": {s: {"trades": v["trades"], "pnl": round(v["pnl"], 2),
                              "share_pct": round(v["pnl"] / (eq - balance) * 100, 1) if abs(eq - balance) > 1 else None}
                          for s, v in sorted(by_src.items(), key=lambda kv: -kv[1]["pnl"])},
            "curve": dcurve}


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
        res, prev = {}, float(balance)
        for k in sorted(out):
            res[k] = round((out[k][1] - prev) / prev * 100, 2) if prev else 0.0
            prev = out[k][1]
        return res
    wk = bucket(lambda d: "%d-W%02d" % datetime.fromisoformat(d).isocalendar()[:2])
    mo = bucket(lambda d: d[:7])
    daily = []
    prev = float(balance)
    for d, e, dd in days:
        daily.append(round((e - prev) / prev * 100, 3) if prev else 0.0)
        prev = e
    return {"days": days, "daily_pct": daily, "weeks_pct": wk, "months_pct": mo}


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
LABELS = {"N": "As set, no compounding (risk on the starting balance)",
          "A": "As set (each source at its own risk %)", "B": "Balanced (inverse volatility, all sources)",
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
                        "how": t.get("exit")} for t in trades]}


# ── PDF ─────────────────────────────────────────────────────────────────────
def _txt(s) -> str:
    """Core PDF fonts are latin-1: dashes and quotes to ASCII, emoji and the rest dropped."""
    s = str(s if s is not None else "")
    for a, b in (("–", "-"), ("—", "-"), ("−", "-"), ("’", "'"), ("‘", "'"),
                 ("“", '"'), ("”", '"'), ("·", "-"), ("…", "...")):
        s = s.replace(a, b)
    return s.encode("latin-1", "ignore").decode("latin-1").strip()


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


def _charts(rep: dict) -> dict[str, bytes]:
    import io

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    out = {}
    colors = {"N": "#7f8c8d", "A": "#1f4e9c", "B": "#2f9e62", "C": "#d08a00", "D": "#8a3ab9"}

    def save(fig, name):
        b = io.BytesIO()
        fig.savefig(b, format="png", dpi=150, bbox_inches="tight")
        plt.close(fig)
        out[name] = b.getvalue()

    drawn = {k: v for k, v in rep["versions"].items() if v["series"]["days"]}
    fig, ax = plt.subplots(figsize=(10, 4))
    for k, v in drawn.items():
        ds = [datetime.fromisoformat(d) for d, _, _ in v["series"]["days"]]
        ax.plot(ds, [e for _, e, _ in v["series"]["days"]], label=f"{k}", color=colors.get(k), lw=1.6)
    ax.set_yscale("log")
    ax.set_title("Balance, day by day (log scale)", fontsize=11)
    ax.grid(alpha=.3)
    ax.legend(fontsize=8)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
    save(fig, "equity")

    fig, ax = plt.subplots(figsize=(10, 3))
    for k, v in drawn.items():
        ds = [datetime.fromisoformat(d) for d, _, _ in v["series"]["days"]]
        ax.plot(ds, [-x for _, _, x in v["series"]["days"]], label=k, color=colors.get(k), lw=1.2)
    ax.set_title("Drawdown from the running high (%)", fontsize=11)
    ax.grid(alpha=.3)
    ax.legend(fontsize=8)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
    save(fig, "drawdown")

    vs = [k for k in rep["versions"] if k in drawn]
    months = sorted({m for v in rep["versions"].values() for m in v["series"]["months_pct"]})
    fig, ax = plt.subplots(figsize=(10, 3.4))
    w = 0.8 / max(1, len(vs))
    for i, k in enumerate(vs):
        ys = [rep["versions"][k]["series"]["months_pct"].get(m, 0) for m in months]
        ax.bar([j + i * w for j in range(len(months))], ys, width=w, label=k, color=colors.get(k))
    ax.set_xticks([j + w * (len(vs) - 1) / 2 for j in range(len(months))])
    ax.set_xticklabels([datetime.strptime(m, "%Y-%m").strftime("%b") for m in months], fontsize=8)
    ax.axhline(0, color="#444", lw=.6)
    ax.set_title("Monthly return (%)", fontsize=11)
    ax.grid(axis="y", alpha=.3)
    ax.legend(fontsize=8)
    save(fig, "months")

    srcs = rep["sources"]
    fig, ax = plt.subplots(figsize=(10, max(2.5, 0.32 * len(srcs) + 0.6)))
    names = [_txt(s["source"])[:46] for s in srcs][::-1]
    vals = [s.get("net_r") or 0 for s in srcs][::-1]
    ax.barh(names, vals, color=["#2f9e62" if v >= 0 else "#c0392b" for v in vals])
    ax.axvline(0, color="#444", lw=.6)
    ax.set_title("Net R per source", fontsize=11)
    ax.tick_params(axis="y", labelsize=7)
    ax.grid(axis="x", alpha=.3)
    save(fig, "sources")

    k0 = "B" if "B" in drawn else vs[0]
    dp = rep["versions"][k0]["series"]["daily_pct"]
    ds = [datetime.fromisoformat(d) for d, _, _ in rep["versions"][k0]["series"]["days"]]
    fig, ax = plt.subplots(figsize=(10, 2.8))
    ax.bar(ds, dp, color=["#2f9e62" if x >= 0 else "#c0392b" for x in dp], width=0.9)
    ax.set_title(f"Daily return, version {k0} (%)", fontsize=11)
    ax.grid(axis="y", alpha=.3)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
    save(fig, "daily")
    return out


def render_pdf(rep: dict, include_trades: bool = True) -> bytes:
    import io

    from fpdf import FPDF

    charts = _charts(rep)
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(True, margin=12)
    pdf.set_title("Portfolio backtest report")
    NAVY = (31, 42, 68)

    def h1(t):
        pdf.set_font("Helvetica", "B", 16)
        pdf.set_text_color(*NAVY)
        pdf.cell(0, 9, _txt(t), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)

    def h2(t):
        pdf.ln(2)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(*NAVY)
        pdf.cell(0, 7, _txt(t), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)

    def para(t, size=9):
        pdf.set_font("Helvetica", "", size)
        pdf.multi_cell(0, 4.6, _txt(t), new_x="LMARGIN", new_y="NEXT")

    def table(head, rows, widths, size=7.5, signs=None):
        pdf.set_font("Helvetica", "B", size)
        pdf.set_fill_color(*NAVY)
        pdf.set_text_color(255, 255, 255)

        def header():
            pdf.set_font("Helvetica", "B", size)
            pdf.set_fill_color(*NAVY)
            pdf.set_text_color(255, 255, 255)
            for h, w in zip(head, widths):
                pdf.cell(w, 5.4, _txt(h), border=1, align="C", fill=True)
            pdf.ln()
            pdf.set_text_color(0, 0, 0)
            pdf.set_font("Helvetica", "", size)
        header()
        for i, r in enumerate(rows):
            if pdf.get_y() > pdf.h - 18:
                pdf.add_page()
                header()
            pdf.set_fill_color(*((246, 247, 250) if i % 2 else (255, 255, 255)))
            for j, (c, w) in enumerate(zip(r, widths)):
                sg = signs[i][j] if signs else None
                pdf.set_text_color(*((31, 130, 74) if sg and sg > 0 else (192, 57, 43) if sg and sg < 0 else (0, 0, 0)))
                pdf.cell(w, 4.8, _txt(c), border=1, align="L" if j == 0 else "R", fill=True)
            pdf.ln()
        pdf.set_text_color(0, 0, 0)

    def img(name, w=270):
        if name in charts:
            pdf.image(io.BytesIO(charts[name]), w=w)

    V = rep["versions"]
    # 1 summary
    pdf.add_page()
    h1(rep.get("title") or "Portfolio backtest report")
    para(f"{rep['start']} to {rep['end']} UTC - start balance ${rep['balance']:,.0f} - {len(rep['sources'])} sources, "
         f"{rep['all'].get('trades', 0)} trades, net {rep['all'].get('net_r', 0):+.2f}R, win rate {rep['all'].get('win_rate', 0)}%, "
         f"profit factor {rep['all'].get('pf')}")
    for n in rep.get("notes") or []:
        para("- " + n, 8.5)
    h2("Sizing versions")
    head = ["Version", "End balance", "Return", "Worst fall", "Fall $", "Days under", "Best day", "Worst day",
            "Losing days", "Calmar", "Sharpe", "Sortino", "Max open", "Peak risk", "Trades"]
    rows, sg = [], []
    for k, v in V.items():
        m = v["metrics"]
        rows.append([f"{k} - {v['label'][:38]}", _m(m["end"]), (f"{m['return_pct'] / 1e6:+,.1f}M%" if abs(m["return_pct"]) >= 1e6 else
                     f"{m['return_pct']:+,.0f}%" if abs(m["return_pct"]) >= 1e4 else f"{m['return_pct']:+,.1f}%"), f"{m['max_dd_pct']:.1f}%", _m(m["max_dd_usd"]), _f(m["longest_dd_days"], "{:.1f}"), _f(m["best_day_pct"], "{:+.1f}%"),
                     _f(m["worst_day_pct"], "{:+.1f}%"), f"{m['losing_days']}/{m['trading_days']}", ("n/m" if (m["calmar"] or 0) >= 1e5 else _f(m["calmar"], "{:,.0f}" if (m["calmar"] or 0) >= 1000 else "{:.2f}")),
                     _f(m["sharpe_daily_ann"], "{:.2f}"), _f(m["sortino_daily_ann"], "{:.2f}"), str(m["max_concurrent"]),
                     f"{m['max_concurrent_risk_pct']:.1f}%", str(m["trades"])])
        sg.append([None, None, m["return_pct"]] + [None] * 12)
    table(head, rows, [62, 20, 18, 15, 19, 20, 15, 15, 16, 13, 13, 13, 13, 15, 12], signs=sg)
    if "D" in V and V["D"].get("after_split"):
        a = V["D"]["after_split"]
        para(f"Version D after {rep['split']} (sizing fixed before it - the honest test): return {a['return_pct']:+.1f}%, "
             f"worst fall {a['max_dd_pct']}%, {a['trades']} trades.", 8.5)
    img("equity")
    pdf.add_page()
    img("drawdown")
    img("daily")
    # 2 months
    pdf.add_page()
    h2("Monthly returns (% of the balance at the start of the month)")
    months = sorted({m for v in V.values() for m in v["series"]["months_pct"]})
    rows = [[datetime.strptime(m, "%Y-%m").strftime("%B %Y")] + [_f(V[k]["series"]["months_pct"].get(m), "{:+,.1f}%") for k in V]
            for m in months]
    sg = [[None] + [V[k]["series"]["months_pct"].get(m) for k in V] for m in months]
    table(["Month"] + [f"Version {k}" for k in V], rows, [40] + [36] * len(V), signs=sg)
    img("months", 250)
    # 3 weeks
    pdf.add_page()
    h2("Weekly returns (%)")
    wks = sorted({w for v in V.values() for w in v["series"]["weeks_pct"]})
    rows = [[w] + [_f(V[k]["series"]["weeks_pct"].get(w), "{:+,.1f}%") for k in V] for w in wks]
    sg = [[None] + [V[k]["series"]["weeks_pct"].get(w) for k in V] for w in wks]
    table(["ISO week"] + [f"Version {k}" for k in V], rows, [30] + [30] * len(V), size=7, signs=sg)
    # 4 sources
    pdf.add_page()
    h2("Every source")
    img("sources", 230)
    pdf.add_page()
    head = ["Source", "Type", "Trades", "Win %", "Net R", "R/trade", "PF", "Worst fall R", "Win str.", "Loss str.", "Best", "Worst",
            "1st half", "2nd half", "Trades/wk", "Hold h"]
    rows, sg = [], []
    for s in rep["sources"]:
        if not s.get("trades"):
            rows.append([s["source"][:44], s["kind"], "0"] + ["-"] * 13)
            sg.append([None] * 16)
            continue
        rows.append([s["source"][:44], s["kind"], str(s["trades"]), f"{s['win_rate']:.1f}", f"{s['net_r']:+.2f}",
                     f"{s['avg_r']:+.3f}", _f(s["pf"], "{:.2f}", "no loss"), f"{s['max_dd_r']:.2f}", str(s["max_win_streak"]),
                     str(s["max_loss_streak"]), f"{s['best_r']:+.2f}", f"{s['worst_r']:+.2f}", f"{s['first_half_r']:+.2f}",
                     f"{s['second_half_r']:+.2f}", f"{s['trades_per_week']:.1f}", _f(s["avg_hold_h"], "{:.1f}")])
        sg.append([None, None, None, None, s["net_r"], s["avg_r"]] + [None] * 6 + [s["first_half_r"], s["second_half_r"], None, None])
    table(head, rows, [66, 20, 12, 12, 15, 14, 13, 16, 12, 12, 13, 13, 15, 15, 14, 11], size=7, signs=sg)
    h2("Risk per trade and money made, per version")
    head = ["Source"] + [f"{k} risk" for k in V] + [f"{k} $" for k in V]
    rows, sg = [], []
    for s in rep["sources"]:
        rows.append([s["source"][:44]] + [_f(s["risk"].get(k), "{:.2f}%", "out") for k in V]
                    + [_m(s["pnl"].get(k), signed=True) for k in V])
        sg.append([None] + [None] * len(V) + [s["pnl"].get(k) for k in V])
    table(head, rows, [66] + [22] * len(V) + [26] * len(V), signs=sg)
    pdf.add_page()
    h2("Net R per source, month by month")
    rows = [[s["source"][:44]] + [_f(s["month_r"].get(m), "{:+.2f}") for m in months] + [_f(s.get("net_r"), "{:+.2f}")]
            for s in rep["sources"]]
    sg = [[None] + [s["month_r"].get(m) for m in months] + [s.get("net_r")] for s in rep["sources"]]
    mw = max(12, min(18, (270 - 66 - 16) / max(1, len(months))))
    table(["Source"] + [datetime.strptime(m, "%Y-%m").strftime("%b") for m in months] + ["Total"], rows,
          [66] + [mw] * len(months) + [16], size=7, signs=sg)
    h2("Trades and wins per source, month by month")
    rows = [[s["source"][:44]] + [f"{s['month_wins'].get(m, 0)}/{s['month_trades'].get(m, 0)}" if s["month_trades"].get(m) else "-"
                                  for m in months] for s in rep["sources"]]
    table(["Source (wins/trades)"] + [datetime.strptime(m, "%Y-%m").strftime("%b") for m in months], rows,
          [66] + [mw] * len(months), size=7)
    # 5 daily
    pdf.add_page()
    h2("Day by day")
    vk = [k for k in ("N", "B") if k in V and V[k]["series"]["days"]]
    dd = {k: {d: (e, x) for d, e, x in V[k]["series"]["days"]} for k in vk}
    dp = {k: dict(zip([d for d, _, _ in V[k]["series"]["days"]], V[k]["series"]["daily_pct"])) for k in vk}
    head = ["Date", "Trades", "Wins", "Losses", "Net R"] + sum([[f"{k} day %", f"{k} balance", f"{k} fall %"] for k in vk], [])
    rows, sg = [], []
    for r in rep["daily"]:
        d = r["date"]
        rows.append([d, str(r["trades"]), str(r["wins"]), str(r["losses"]), f"{r['r']:+.2f}"]
                    + sum([[_f(dp[k].get(d), "{:+.2f}%"), _m((dd[k].get(d) or (None,))[0]),
                            _f((dd[k].get(d) or (None, None))[1], "{:.1f}%")] for k in vk], []))
        sg.append([None, None, None, None, r["r"]] + sum([[dp[k].get(d), None, None] for k in vk], []))
    table(head, rows, [24, 14, 12, 14, 16] + [22, 28, 18] * len(vk), size=7, signs=sg)
    if include_trades and rep.get("trades"):
        pdf.add_page()
        h2(f"Every trade ({len(rep['trades'])})")
        rows = [[t["source"][:44], t.get("symbol") or "", t.get("side") or "", t["entry"], t["exit"], f"{t['r']:+.3f}",
                 _txt(t.get("how") or "")[:22]] for t in rep["trades"]]
        sg = [[None] * 5 + [t["r"], None] for t in rep["trades"]]
        table(["Source", "Symbol", "Side", "Entry (UTC)", "Exit (UTC)", "R", "Exit"], rows, [70, 36, 14, 30, 30, 16, 40], size=7,
              signs=sg)
    return bytes(pdf.output())


def compact(rep: dict, extra: dict | None = None) -> dict:
    """The report without its trade list, series as plain arrays - small enough to move by hand."""
    vs = {}
    for k, v in rep["versions"].items():
        days = v["series"]["days"]
        vs[k] = {"label": v["label"], "risk": v["risk"], "metrics": v["metrics"], "after_split": v.get("after_split"),
                 "d0": days[0][0] if days else None, "eq": [round(e) for _, e, _ in days], "dd": [round(x, 1) for _, _, x in days],
                 "weeks_pct": v["series"]["weeks_pct"],
                 "months_pct": v["series"]["months_pct"]}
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
        prev, dp = c["balance"], []
        for e in v["eq"]:
            dp.append(round((e - prev) / prev * 100, 3) if prev else 0.0)
            prev = e
        vs[k] = {"label": v["label"], "risk": v["risk"], "metrics": v["metrics"],
                 "series": {"days": days, "daily_pct": dp, "weeks_pct": v["weeks_pct"], "months_pct": v["months_pct"]}}
        if v.get("after_split"):
            vs[k]["after_split"] = v["after_split"]
    return {"start": c["start"], "end": c["end"], "balance": c["balance"], "target_dd": c["target_dd"], "split": c["split"],
            "notes": c.get("notes") or [], "all": c["all"], "versions": vs, "sources": c["sources"],
            "daily": [{"date": d, "trades": n, "wins": w, "losses": lo, "r": r} for d, n, w, lo, r in c["daily"]], "trades": []}
