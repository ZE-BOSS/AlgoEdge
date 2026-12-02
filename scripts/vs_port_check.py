"""
scripts/vs_port_check.py - the four forward-test setups from the video report, as the study ran them and as the
app can run them.

    scripts/r.sh demo vs_port_check.py [--start 2026-01-01] [--end 2026-12-02] [--split 2026-07-15]

The app's strategies cannot rest a limit order: a signal is a market order filled at the next bar's open. So each
limit setup is also run "on touch": when a bar first reaches the limit level (bid prices, before the stop has
traded), the signal fires at that bar's close and fills at the next open, with the same structural stop and R
target. Zero-Loss is also run with a single indicator exit (all out at blue 50, or at blue 90), since the app
closes whole positions only.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vs_common import Sig, fmt, htf_map, load, metrics, simulate, trend_state  # noqa: E402
from vs_strats import s1_qml, s2_jude, s3_zeroloss, s4_smc  # noqa: E402

V10, V75, NAS, EU = "Volatility 10 Index", "Volatility 75 Index", "US Tech 100", "EURUSD"

SETUPS = [
    ("jude", s2_jude, V10, "M15", "H4", dict(n=5, entry="mid", tp=3.0, strict=True, htf=True, fib=True, exp=72)),
    ("jude", s2_jude, "BTCUSD", "H1", "H4", dict(n=5, entry="mid", tp=3.0, strict=True, htf=False, fib=True, exp=72)),
    ("qml", s1_qml, V75, "H1", None, dict(n=3, entry="qml", tp=3.0, exp=48)),
    ("smc", s4_smc, NAS, "H1", "H4", dict(n=3, strict=False, liq=False, tp=3.0, exp=96)),
    ("zl", s3_zeroloss, EU, "H1", None, dict(w=3, lvl=20, ao=100, sl="swing", tp="ind")),
    ("zl", s3_zeroloss, EU, "H1", None, dict(w=3, lvl=20, ao=100, sl="swing", tp="ind50")),
    ("zl", s3_zeroloss, EU, "H1", None, dict(w=3, lvl=20, ao=100, sl="swing", tp="ind90")),
    ("zl", s3_zeroloss, V10, "H1", None, dict(w=5, lvl=10, ao=100, sl="swing", tp="ind")),
    ("zl", s3_zeroloss, V10, "H1", None, dict(w=5, lvl=10, ao=100, sl="swing", tp="ind50")),
    ("zl", s3_zeroloss, V10, "H1", None, dict(w=5, lvl=10, ao=100, sl="swing", tp="ind90")),
]


def touchify(D, sigs):
    """Limit signals -> market signals on the first bar that reaches the level (bid), unless the stop traded
    first or on that bar. Market signals pass through unchanged."""
    h, l_, c = D["h"], D["l"], D["c"]
    N = len(c)
    out = []
    for s in sigs:
        if s.kind != "limit":
            out.append(s)
            continue
        for j in range(s.i + 1, min(s.i + 1 + s.expiry, N)):
            if (s.d > 0 and l_[j] <= s.sl) or (s.d < 0 and h[j] >= s.sl):
                break
            if (s.d > 0 and l_[j] <= s.px) or (s.d < 0 and h[j] >= s.px):
                if (c[j] - s.sl) * s.d > 0:
                    out.append(Sig(j, s.d, "market", sl=s.sl, tp_r=s.tp_r, tp1=s.tp1, max_hold=s.max_hold,
                                   tag=s.tag + "_touch"))
                break
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    ap.add_argument("--split", default="2026-07-15")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    start = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc)
    split_t = int(datetime.fromisoformat(a.split).replace(tzinfo=timezone.utc).timestamp())
    t0 = int(start.timestamp())
    cache = {}

    def bars(sym, tf):
        if (sym, tf) not in cache:
            mt5.symbol_select(sym, True)
            cache[(sym, tf)] = load(mt5, sym, tf, start - timedelta(days=20), end)
        return cache[(sym, tf)]

    for name, gen, sym, tf, htf, p in SETUPS:
        D = bars(sym, tf)
        if D is None:
            print(f"{name} {sym} {tf}: no data", flush=True)
            continue
        ctx = {}
        if htf:
            H = bars(sym, htf)
            ctx["htf_trend"] = htf_map(D, H, trend_state(H, 3))
        sigs, x1, x2 = gen(D, p, ctx)
        runs = [("study", sigs)]
        if any(s.kind == "limit" for s in sigs):
            runs.append(("touch", touchify(D, sigs)))
        print(f"\n== {name} {sym} {tf} {p}", flush=True)
        for label, ss in runs:
            tr = [x for x in simulate(D, ss, x1, x2) if x["t"] >= t0]
            m_all, m_tr, m_te = metrics(tr, split_t)
            mon = {}
            for x in tr:
                k = datetime.fromtimestamp(x["t"], timezone.utc).strftime("%m")
                mon[k] = mon.get(k, 0.0) + x["R"]
            print(f"  {label:6s} ALL {fmt(m_all)}\n         1st {fmt(m_tr)} | 2nd {fmt(m_te)}\n         months "
                  + " ".join(f"{k}:{v:+.1f}" for k, v in sorted(mon.items())), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
