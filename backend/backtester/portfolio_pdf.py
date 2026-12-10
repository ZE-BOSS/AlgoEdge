"""
backend/backtester/portfolio_pdf.py - the Portfolio Report as a PDF, laid out like the research report:

  cover KPIs -> what was tested (settings, slots, channels) -> the combined account under three sizings (live,
  fixed, scaled) with balance and drawdown -> monthly and weekly summaries -> where the profit and risk came from ->
  strategies alone / copy alone -> best and worst cases (Monte Carlo) -> streaks, extremes, day of week -> every
  source on its own (monthly and weekly charts, tables, weekly grid) -> copy fills -> notes

Reads a saved report (backend/backtester/portfolio_report_run.run) that has a `money` section
(backend/backtester/portfolio_money.py). fpdf2 + matplotlib, DejaVu fonts (shipped with matplotlib).
"""
from __future__ import annotations

import io
import os
from datetime import datetime

NAVY, INK, MUTED, LINE, SOFT = (20, 50, 92), (31, 41, 51), (97, 110, 124), (217, 226, 236), (240, 244, 248)
GREEN, RED, AMBER, BLUE = (14, 138, 95), (194, 65, 58), (183, 121, 31), (20, 50, 92)
GH, RH, NH, AH = "#0E8A5F", "#C2413A", "#14325C", "#B7791F"


BOOK_NAMES = {"strategies": "Strategies only", "copy": "Copy trading only", "news": "News trading only",
              "scalper": "Scalping bot only", "news_scalper": "News + scalper (news account)"}


def _u(s) -> str:
    return "".join(ch for ch in str(s if s is not None else "") if ord(ch) < 0x2500).strip()


def short(s: str) -> str:
    s = _u(s).replace("COPY | ", "")
    for a, b in (("AV_GoldenEngulfFlip_v1", "Golden Engulf Flip"), ("QL_GoldMacro_v1", "Gold Macro"),
                 ("QL_DipBuy_v1", "Dip-Buy"), ("VWAP_v1", "VWAP"), ("Volatility 90 (1s) Index", "V90 (1s)"), (" | ", " · ")):
        s = s.replace(a, b)
    return s


def money(x, sign=False, d=0) -> str:
    if x is None:
        return "-"
    a = abs(x)
    if a >= 1e9:
        t = f"${a / 1e9:,.1f}B"
    elif a >= 1e6:
        t = f"${a / 1e6:,.2f}M"
    else:
        t = f"${a:,.{d}f}"
    return ("-" + t) if x < 0 else (("+" + t) if sign else t)


def pct(x, sign=True, d=1) -> str:
    if x is None:
        return "-"
    return f"{x:+.{d}f}%" if sign else f"{x:.{d}f}%"


def _charts(rep: dict) -> dict[str, bytes]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    plt.rcParams.update({"font.size": 8.5, "axes.spines.top": False, "axes.spines.right": False, "text.parse_math": False,
                         "axes.edgecolor": "#9AA5B1", "axes.titleweight": "bold", "axes.titlesize": 9.5})
    m = rep["money"]
    P = m["paths"]
    bal = float(m["balance"])
    out: dict[str, bytes] = {}
    fmt = FuncFormatter(lambda v, _: money(v))

    def save(fig, name):
        b = io.BytesIO()
        fig.savefig(b, format="png", dpi=170, bbox_inches="tight")
        plt.close(fig)
        out[name] = b.getvalue()

    def dt(d):
        return datetime.fromisoformat(d)

    fig, ax = plt.subplots(figsize=(10.5, 3.0))
    for k, c in (("live", AH), ("fixed", NH), ("scaled", GH)):
        w = P[k]["weekly"]
        ax.plot([dt(x[0]) for x in w], [max(x[1], 1e-6) for x in w], color=c, lw=1.6,
                label={"live": "live (compounding)", "fixed": "fixed (starting balance)", "scaled": f"scaled x{m['scale']}"}[k])
    if max(x[1] for x in P["live"]["weekly"]) / max(min(x[1] for x in P["live"]["weekly"]), 1) > 50:
        ax.set_yscale("log")
    ax.axhline(bal, color="#9AA5B1", lw=.8, ls="--")
    ax.yaxis.set_major_formatter(fmt)
    ax.legend(fontsize=7.5, frameon=False)
    ax.set_title("The same trades under three sizings", loc="left")
    save(fig, "views")
    for k, t in (("live", "Live: balance and drawdown"), ("fixed", "Fixed: balance and drawdown")):
        w = P[k]["weekly"]
        xs = [dt(x[0]) for x in w]
        fig, (a1, a2) = plt.subplots(2, 1, figsize=(10.5, 3.6), sharex=True, gridspec_kw={"height_ratios": [2.3, 1]})
        eq = [x[1] for x in w]
        a1.plot(xs, eq, color=NH, lw=1.6)
        a1.fill_between(xs, bal, eq, where=[e >= bal for e in eq], color=GH, alpha=.12, interpolate=True)
        a1.fill_between(xs, bal, eq, where=[e < bal for e in eq], color=RH, alpha=.12, interpolate=True)
        if max(eq) / max(min(eq), 1) > 50:
            a1.set_yscale("log")
        a1.yaxis.set_major_formatter(fmt)
        a1.set_title(t, loc="left")
        a2.fill_between(xs, [-x[2] for x in w], 0, color=RH, alpha=.35)
        a2.set_ylabel("Drawdown (%)")
        fig.tight_layout()
        save(fig, f"eq_{k}")

    def bars(keys, vals, name, title, w=10.5, h=2.4, labels=None, fmtf=None):
        fig, ax = plt.subplots(figsize=(w, h))
        ax.bar(range(len(vals)), vals, color=[GH if v >= 0 else RH for v in vals], width=.7)
        ax.axhline(0, color="#52606D", lw=.6)
        step = max(1, len(keys) // 14)
        ax.set_xticks(range(0, len(keys), step))
        ax.set_xticklabels([(labels or keys)[i] for i in range(0, len(keys), step)], fontsize=7)
        if fmtf:
            ax.yaxis.set_major_formatter(FuncFormatter(fmtf))
        ax.set_title(title, loc="left")
        fig.tight_layout()
        save(fig, name)
    mo = P["fixed"]["months"]
    bars(list(mo), [v[1] for v in mo.values()], "months", "Monthly return (% of the balance at the start of the month)",
         labels=[datetime.strptime(k, "%Y-%m").strftime("%b %y") for k in mo], fmtf=lambda v, _: f"{v:.0f}%")
    wk = P["fixed"]["weeks"]
    bars(list(wk), [v[1] for v in wk.values()], "weeks", "Weekly return (%)", labels=[k[5:] for k in wk], fmtf=lambda v, _: f"{v:.0f}%")
    srcs = sorted(m["sources"].items(), key=lambda kv: kv[1]["net"])
    fig, ax = plt.subplots(figsize=(10.5, 0.33 * len(srcs) + 0.8))
    ax.barh([short(s) for s, _ in srcs], [p["net"] for _, p in srcs], color=[GH if p["net"] >= 0 else RH for _, p in srcs])
    ax.axvline(0, color="#52606D", lw=.6)
    ax.xaxis.set_major_formatter(fmt)
    ax.set_title("Net profit by source (fixed risk)", loc="left")
    fig.tight_layout()
    save(fig, "sources")
    for i, (s, p) in enumerate(sorted(m["sources"].items(), key=lambda kv: -kv[1]["net"])):
        ms = p.get("months") or {}
        ws = p.get("weeks") or {}
        fig, (a1, a2) = plt.subplots(1, 2, figsize=(10.5, 2.0))
        mv = [v[0] for v in ms.values()]
        a1.bar(range(len(mv)), mv, color=[GH if v >= 0 else RH for v in mv], width=.65)
        a1.set_xticks(range(len(mv)))
        a1.set_xticklabels([datetime.strptime(k, "%Y-%m").strftime("%b") for k in ms], fontsize=6.5)
        a1.axhline(0, color="#52606D", lw=.6)
        a1.yaxis.set_major_formatter(fmt)
        a1.set_title("Monthly P/L", loc="left", fontsize=8.5)
        wv = list(ws.values())
        a2.bar(range(len(wv)), wv, color=[GH if v >= 0 else RH for v in wv], width=.8)
        cum, c = [], 0.0
        for v in wv:
            c += v
            cum.append(c)
        ax2 = a2.twinx()
        ax2.plot(range(len(wv)), cum, color=NH, lw=1.1)
        ax2.yaxis.set_major_formatter(fmt)
        a2.axhline(0, color="#52606D", lw=.6)
        a2.set_xticks([])
        a2.yaxis.set_major_formatter(fmt)
        a2.set_title("Weekly P/L and running total", loc="left", fontsize=8.5)
        fig.tight_layout()
        save(fig, f"src{i}")
    return out


def render_money_pdf(rep: dict, include_trades: bool = False) -> bytes:
    import matplotlib
    from fpdf import FPDF

    m = rep["money"]
    charts = _charts(rep)
    ttf = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
    title = _u(rep.get("title") or "Portfolio backtest")

    class Doc(FPDF):
        def header(self):
            if self.page_no() == 1:
                return
            self.set_fill_color(*NAVY)
            self.rect(0, 0, self.w, 8, "F")
            self.set_xy(12, 1.6)
            self.set_font("D", "B", 8)
            self.set_text_color(255, 255, 255)
            self.cell(0, 5, title)
            self.set_xy(-80, 1.6)
            self.cell(68, 5, f"{rep['start']} to {str(rep['end'])[:10]}", align="R")
            self.set_y(13)

        def footer(self):
            self.set_y(-9)
            self.set_font("D", "", 7.5)
            self.set_text_color(*MUTED)
            self.cell(0, 5, "Backtests are estimates, not promises.", align="L")
            self.cell(0, 5, f"Page {self.page_no()}", align="R")

    pdf = Doc(orientation="P", unit="mm", format="A4")
    pdf.add_font("D", "", os.path.join(ttf, "DejaVuSans.ttf"))
    pdf.add_font("D", "B", os.path.join(ttf, "DejaVuSans-Bold.ttf"))
    pdf.set_auto_page_break(True, margin=13)
    pdf.set_margins(12, 13, 12)
    W = pdf.w - 24

    def h1(t):
        pdf.set_font("D", "B", 15)
        pdf.set_text_color(*NAVY)
        pdf.multi_cell(W, 8, _u(t))
        pdf.ln(1)

    def h2(t):
        if pdf.get_y() > pdf.h - 40:
            pdf.add_page()
        pdf.ln(2)
        pdf.set_font("D", "B", 11)
        pdf.set_text_color(*NAVY)
        pdf.multi_cell(W, 6, _u(t))
        pdf.ln(0.5)

    def para(t, size=8.8, color=INK):
        pdf.set_font("D", "", size)
        pdf.set_text_color(*color)
        pdf.multi_cell(W, size * 0.5, _u(t))
        pdf.ln(1)

    def kpis(items):
        n = len(items)
        w = W / n
        y = pdf.get_y()
        pdf.set_fill_color(*SOFT)
        pdf.rect(12, y, W, 17, "F")
        for i, (v, lab, col) in enumerate(items):
            pdf.set_xy(12 + i * w, y + 2)
            pdf.set_font("D", "B", 12.5)
            pdf.set_text_color(*(col or NAVY))
            pdf.cell(w, 7, _u(v), align="C")
            pdf.set_xy(12 + i * w, y + 9.5)
            pdf.set_font("D", "", 7)
            pdf.set_text_color(*MUTED)
            pdf.cell(w, 5, _u(lab), align="C")
        pdf.set_y(y + 19)

    def table(head, rows, widths, size=7.2, colour_cols=()):
        widths = [w * W / sum(widths) for w in widths]
        pdf.set_font("D", "B", size)
        pdf.set_text_color(*INK)
        pdf.set_draw_color(*NAVY)
        x0 = 12
        if head:
            pdf.set_x(x0)
            for h, w in zip(head, widths):
                pdf.cell(w, 5, _u(h), border="B", align="L" if h == head[0] else "R")
            pdf.ln()
        pdf.set_font("D", "", size)
        for ri, r in enumerate(rows):
            if pdf.get_y() > pdf.h - 18:
                pdf.add_page()
            pdf.set_x(x0)
            if ri % 2:
                pdf.set_fill_color(*SOFT)
            for ci, (c, w) in enumerate(zip(r, widths)):
                txt = _u(c)
                col = INK
                if ci in colour_cols and txt and txt not in ("-", ""):
                    col = RED if txt.startswith("-") else GREEN if txt.startswith("+") else INK
                pdf.set_text_color(*col)
                pdf.cell(w, 4.4, txt, fill=bool(ri % 2), align="L" if ci == 0 else "R")
            pdf.ln()
        pdf.ln(1.5)

    def img(name, w=None):
        if name not in charts:
            return
        from PIL import Image
        im = Image.open(io.BytesIO(charts[name]))
        w = w or W
        h = w * im.height / im.width
        if pdf.get_y() + h > pdf.h - 14:
            pdf.add_page()
        pdf.image(io.BytesIO(charts[name]), x=12, w=w)
        pdf.ln(1)

    V, MC, AL = m["views"], m["monte_carlo"], m["all"]
    # cover
    pdf.add_page()
    pdf.set_fill_color(*NAVY)
    pdf.rect(0, 0, pdf.w, 70, "F")
    pdf.set_xy(14, 22)
    pdf.set_font("D", "B", 22)
    pdf.set_text_color(255, 255, 255)
    pdf.cell(0, 10, "Portfolio Report")
    pdf.set_xy(14, 34)
    pdf.set_font("D", "", 13)
    pdf.cell(0, 8, title)
    pdf.set_xy(14, 46)
    pdf.set_font("D", "", 9.5)
    pdf.cell(0, 6, f"{rep['start']} to {str(rep['end'])[:10]} · ${float(m['balance']):,.0f} starting balance · broker lot rules")
    pdf.set_y(78)
    kpis([(f"-{V['live']['max_dd_pct']}%", "max drawdown, live", RED),
          (f"-{MC['live'].get('dd_p50', '-')}%" if MC.get("live") else "-", "typical drawdown, reshuffled", RED),
          (money(AL.get("net"), True), "net at fixed risk", GREEN if (AL.get("net") or 0) >= 0 else RED),
          (str(AL.get("n", 0)), "trades", None), (f"{AL.get('wr', '-')}%", "win rate", None), (str(AL.get("pf") or "-"), "profit factor", None)])
    h2("How to read this report")
    para("Every trade is sized the way the broker would size it: risk % of the balance divided by what one lot loses at the "
         "stop, rounded down to the broker's lot step, capped at its maximum, and raised to the minimum lot where the source "
         "trades the minimum. Copy signals are sized leg by leg. Live = compounding at the settings; fixed = the settings' "
         f"dollars of the starting balance on every trade (the dollar tables); scaled = live at x{m['scale']} of every risk %.")
    for n in rep.get("notes") or []:
        para("· " + n, 8.2, MUTED)
    # the account
    pdf.add_page()
    h1("The combined account")
    labels = {"live": "Live: risk % of the current balance", "fixed": "Fixed: risk % of the starting balance",
              "scaled": f"Scaled: live x{m['scale']}"}
    table(["Sizing", "End balance", "Return", "Max drawdown", "Deepest $ drop", "When", "Most risk open"],
          [[labels[k], money(V[k]["end"]), pct(V[k]["return_pct"], d=0), f"-{V[k]['max_dd_pct']}%", money(-V[k]["max_dd_usd"]),
            f"{V[k]['dd_from'] or 'start'} > {V[k]['dd_to'] or ''}", f"{V[k]['max_open_risk_pct']}%"] for k in ("live", "fixed", "scaled")],
          [52, 18, 14, 16, 16, 30, 14], colour_cols=(2,))
    img("views")
    img("eq_live")
    img("eq_fixed")
    pdf.add_page()
    h1("Monthly summary (fixed risk)")
    img("months")
    mo = m["paths"]["fixed"]["months"]
    table(["Month", "Profit / loss", "Return on the month", "Balance at month end"],
          [[datetime.strptime(k, "%Y-%m").strftime("%B %Y"), money(v[0], True), pct(v[1]), money(v[2])] for k, v in mo.items()],
          [30, 25, 25, 25], colour_cols=(1, 2))
    pdf.add_page()
    h1("Weekly summary (fixed risk)")
    img("weeks")
    wk = list(m["paths"]["fixed"]["weeks"].items())
    third = (len(wk) + 2) // 3
    rows = []
    for i in range(third):
        r = []
        for j in range(3):
            if i + j * third < len(wk):
                k, v = wk[i + j * third]
                r += [k[5:], money(v[0], True), pct(v[1])]
            else:
                r += ["", "", ""]
        rows.append(r)
    table(["Week", "P/L", "Return"] * 3, rows, [10, 15, 12] * 3, size=6.8, colour_cols=(1, 2, 4, 5, 7, 8))
    pdf.add_page()
    h1("Where the profit and the risk came from (fixed risk)")
    img("sources")
    srcs = sorted(m["sources"].items(), key=lambda kv: -kv[1]["net"])
    table(["Source", "Trades", "Win %", "Net", "PF", "Avg win", "Avg loss", "W/L streak", "Risk set", "Real risk"],
          [[short(s), p["n"], f"{p['wr']}%", money(p["net"], True), p["pf"] or "-", money(p["avg_w"]), money(-p["avg_l"]),
            f"{p['ws']} / {p['ls']}", f"{p.get('risk_set')}%", f"{p.get('risk_median')}% (max {p.get('risk_max')}%)"] for s, p in srcs],
          [40, 10, 10, 16, 8, 13, 13, 12, 11, 22], size=6.8, colour_cols=(3,))
    if m.get("books"):
        h2("Each kind of bot alone")
        table(["Book", "Trades", "Fixed: end", "Fixed: max DD", "Live: max DD", "Live: when", "Scaled: end", "Scaled: max DD"],
              [[BOOK_NAMES.get(k, k), b["trades"], money(b["fixed"]["end"]), f"-{b['fixed']['max_dd_pct']}%",
                f"-{b['live']['max_dd_pct']}%", f"{b['live']['dd_from'] or ''} > {b['live']['dd_to'] or ''}", money(b["scaled"]["end"]),
                f"-{b['scaled']['max_dd_pct']}%"] for k, b in m["books"].items()], [26, 10, 16, 14, 14, 30, 16, 14])
    h2("Best case, worst case: the same trades in a different order")
    para("3,000 simulated periods, each drawing the same number of trades at random from the real ones (repeats allowed), "
         "compounded at the risk each trade really carried.", 8.2, MUTED)
    for k, t in (("live", "At the live risk"), ("scaled", f"At x{m['scale']} of it")):
        x = MC.get(k) or {}
        if not x:
            continue
        pdf.set_font("D", "B", 8.5)
        pdf.set_text_color(*INK)
        pdf.cell(0, 5, t, new_x="LMARGIN", new_y="NEXT")
        table(["", "Worst 5%", "Typical", "Best 5%"],
              [["Ending balance", money(x["final_p5"]), money(x["final_p50"]), money(x["final_p95"])],
               ["Max drawdown", f"-{x['dd_p95']}%", f"-{x['dd_p50']}%", f"-{x['dd_p5']}%"],
               ["Chance of a 50%+ drawdown", f"{x['p_dd50']}%", "", ""], ["Chance of ending below the start", f"{x['p_loss']}%", "", ""]],
              [40, 20, 20, 20])
    h2("Streaks and extremes (whole account, fixed risk)")
    table(None, [["Longest winning streak", f"{AL.get('ws')} trades", "Longest losing streak", f"{AL.get('ls')} trades"],
                 ["Best trade", f"{money(AL['best'][1], True)} ({AL['best'][0]})", "Worst trade", f"{money(AL['worst'][1], True)} ({AL['worst'][0]})"],
                 ["Best day", f"{money(AL['best_day'][1], True)} ({AL['best_day'][0]})", "Worst day", f"{money(AL['worst_day'][1], True)} ({AL['worst_day'][0]})"],
                 ["Best week", f"{money(AL['best_week'][1], True)} ({AL['best_week'][0]})", "Worst week", f"{money(AL['worst_week'][1], True)} ({AL['worst_week'][0]})"]]
          if AL.get("n") else [], [30, 35, 30, 35])
    dw = AL.get("dow") or {}
    table(["Day", "Won", "Lost", "Win %", "P/L"], [[d, dw[d][0], dw[d][1], f"{100 * dw[d][0] / max(1, dw[d][0] + dw[d][1]):.1f}%",
                                                  money(dw[d][2], True)] for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun") if d in dw],
          [20, 15, 15, 15, 20], colour_cols=(4,))
    # every source
    pdf.add_page()
    h1("Each strategy and channel on its own (fixed risk)")
    for i, (s, p) in enumerate(srcs):
        if pdf.get_y() > pdf.h - 110:
            pdf.add_page()
        h2(f"{short(s)}  ({p.get('kind', '')}, {p['first']} to {p['last']})")
        kpis([(str(p["n"]), "trades", None), (f"{p['wr']}%", "win rate", None),
              (money(p["net"], True), "net profit", GREEN if p["net"] >= 0 else RED), (str(p["pf"] or "-"), "profit factor", None),
              (f"{p['ws']} / {p['ls']}", "win / loss streak", None), (f"{p.get('risk_median')}%", "real risk / trade", None)])
        img(f"src{i}")
        ms = p.get("months") or {}
        table(["Month", "P/L", "Trades", "Wins", "", ""],
              [[datetime.strptime(k, "%Y-%m").strftime("%b %Y"), money(v[0], True), v[1], v[2], lab, val]
               for (k, v), (lab, val) in zip(ms.items(), [("Best trade", f"{money(p['best'][1], True)} {p['best'][0]}"),
                                                          ("Worst trade", f"{money(p['worst'][1], True)} {p['worst'][0]}"),
                                                          ("Best day", f"{money(p['best_day'][1], True)} {p['best_day'][0]}"),
                                                          ("Worst day", f"{money(p['worst_day'][1], True)} {p['worst_day'][0]}"),
                                                          ("Best week", f"{money(p['best_week'][1], True)} {p['best_week'][0]}"),
                                                          ("Worst week", f"{money(p['worst_week'][1], True)} {p['worst_week'][0]}"),
                                                          ("Avg win / loss", f"{money(p['avg_w'])} / {money(-p['avg_l'])}")] + [("", "")] * 40)],
              [16, 14, 8, 8, 16, 28], size=6.6, colour_cols=(1,))
        wk = list((p.get("weeks") or {}).items())
        if wk:
            per = 12
            rows = []
            for j in range(0, len(wk), per):
                part = wk[j:j + per]
                rows.append([w[0][5:] for w in part] + [""] * (per - len(part)))
                rows.append([money(w[1], True) for w in part] + [""] * (per - len(part)))
            table(None, rows, [1] * per, size=6.2)
    chans = (rep.get("meta") or {}).get("channels") or []
    if chans:
        pdf.add_page()
        h1("Copy trading: what actually got filled")
        para("A signal counts only when the price really reached its entry after the message arrived; targets and stops are "
             "checked on the bars in the order the price moved.", 8.2, MUTED)
        rows = []
        for c in chans:
            st = c.get("status") or {}
            f = st.get("FILLED", 0)
            sk = sum(v for k, v in st.items() if k.startswith("SKIP"))
            rows.append([short(c.get("title")), c.get("signals"), f, st.get("NO_FILL", 0), st.get("PRICE_MISMATCH", 0), sk,
                         f"{100 * f / c['signals']:.0f}%" if c.get("signals") else "-",
                         f"{c.get('max_legs')} ({'/'.join(str(x) for x in c.get('split_weights') or [])})" if c.get("max_legs") else "-",
                         c.get("first_message") or "-"])
        table(["Channel", "Signals", "Filled", "Never filled", "Price mismatch", "Skipped", "Fill rate", "Legs", "First message"],
              rows, [34, 12, 12, 14, 14, 12, 12, 18, 18])
    return bytes(pdf.output())
