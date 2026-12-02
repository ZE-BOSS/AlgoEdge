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
import numpy as np  # noqa: E402
from vs_common import TF_SEC, Sig, atr, fmt, htf_map, load, metrics, simulate, trend_state  # noqa: E402
from vs_strats import s1_qml, s2_jude, s3_zeroloss, s4_smc  # noqa: E402

V10, V75, NAS, EU = "Volatility 10 Index", "Volatility 75 Index", "US Tech 100", "EURUSD"

BTC, GOLD = "BTCUSD", "XAUUSD"
SETUPS = [
    ("qml", s1_qml, EU, "M15", None, dict(n=5, entry="qml", tp=3.0, exp=48)),
    ("qml", s1_qml, BTC, "H1", None, dict(n=3, entry="qml", tp=3.0, exp=48)),
    ("qml", s1_qml, NAS, "H1", None, dict(n=3, entry="qml", tp=3.0, exp=48)),
    ("qml", s1_qml, GOLD, "H1", None, dict(n=3, entry="qml", tp=3.0, exp=48)),
    ("qml", s1_qml, EU, "H1", None, dict(n=3, entry="qml", tp=3.0, exp=48)),
    ("zl", s3_zeroloss, NAS, "H1", None, dict(w=5, lvl=10, ao=100, sl="atr1", tp="ind")),
    ("zl", s3_zeroloss, NAS, "H1", None, dict(w=5, lvl=10, ao=100, sl="atr1", tp="ind90")),
    ("zl", s3_zeroloss, GOLD, "H1", None, dict(w=3, lvl=20, ao=100, sl="swing", tp="ind90")),
    ("zl", s3_zeroloss, BTC, "H1", None, dict(w=3, lvl=20, ao=100, sl="swing", tp="ind90")),
    ("zl", s3_zeroloss, NAS, "H1", None, dict(w=3, lvl=20, ao=100, sl="swing", tp="ind90")),
    ("zl", s3_zeroloss, "GBPUSD", "H1", None, dict(w=3, lvl=20, ao=100, sl="swing", tp="ind90")),
    ("zl", s3_zeroloss, "USDJPY", "H1", None, dict(w=3, lvl=20, ao=100, sl="swing", tp="ind90")),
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


def resample(L, tf):
    """Bars of timeframe tf built from the lower-timeframe bars L (as the app builds them from its window):
    bucket = floor(t / tf_sec); a bucket counts once its last lower bar is in (the bucket's end has passed)."""
    sec, ls = TF_SEC[tf], TF_SEC[L["tf"]]
    b = L["t"] // sec
    cut = np.flatnonzero(np.diff(b)) + 1
    st = np.concatenate([[0], cut])
    en = np.concatenate([cut, [len(b)]]) - 1
    full = np.ones(len(st), dtype=bool)                     # every bucket but the newest is finished
    full[-1] = (L["t"][en[-1]] + ls) >= (b[st[-1]] + 1) * sec
    st, en = st[full], en[full]
    D = {"t": b[st] * sec, "o": L["o"][st],
         "h": np.array([L["h"][a:z + 1].max() for a, z in zip(st, en)]),
         "l": np.array([L["l"][a:z + 1].min() for a, z in zip(st, en)]), "c": L["c"][en], "sp": L["sp"][en],
         "tf": tf, "sym": L["sym"] + "~r"}
    D["atr"] = atr(D, 14)
    return D


def ltf_watch(D, L, sigs):
    """Signals found on D's bars, executed on the lower timeframe L: a limit is watched bar by bar on L from the
    close of its signal bar for its expiry (in D bars); the first L bar that reaches the level (bid) before the
    stop has traded fires a market entry at the next L open. A market signal enters at the first L open after its
    D bar closed. Returns signals indexed on L."""
    sec = TF_SEC[D["tf"]]
    lt, lh, ll, lc = L["t"], L["h"], L["l"], L["c"]
    out = []
    for s in sigs:
        T = int(D["t"][s.i]) + sec                          # the signal bar's close
        k0 = int(np.searchsorted(lt, T))                    # first L bar opening at/after it
        if k0 >= len(lt):
            continue
        if s.kind != "limit":
            if k0 >= 1:
                out.append(Sig(k0 - 1, s.d, "market", sl=s.sl, tp_r=s.tp_r, tp1=s.tp1, max_hold=10 ** 6,
                               tag=s.tag, sl_from_fill=s.sl_from_fill))
            continue
        kend = int(np.searchsorted(lt, T + s.expiry * sec))
        for k in range(k0, min(kend, len(lt) - 1)):
            if (s.d > 0 and ll[k] <= s.sl) or (s.d < 0 and lh[k] >= s.sl):
                break
            if (s.d > 0 and ll[k] <= s.px) or (s.d < 0 and lh[k] >= s.px):
                if (lc[k] - s.sl) * s.d > 0:
                    out.append(Sig(k, s.d, "market", sl=s.sl, tp_r=s.tp_r, tp1=s.tp1, max_hold=10 ** 6,
                                   tag=s.tag + "_ltf"))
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
        lim = any(s.kind == "limit" for s in sigs)
        if lim:
            runs.append(("touch", touchify(D, sigs)))
            L = bars(sym, "M5")
            runs.append(("m5", ltf_watch(D, L, sigs), L))
            R = resample(L, tf)                             # the app's view: everything built from M5 bars
            c2 = {}
            if htf:
                HR = resample(L, htf)
                c2["htf_trend"] = htf_map(R, HR, trend_state(HR, 3))
            sr, _, _ = gen(R, p, c2)
            runs.append(("m5-app", ltf_watch(R, L, sr), L))
            print(f"  resampled {tf}: {len(R['t'])} bars vs broker {len(D['t'])}", flush=True)
        print(f"\n== {name} {sym} {tf} {p}", flush=True)
        for run in runs:
            label, ss = run[0], run[1]
            B = run[2] if len(run) > 2 else D
            tr = [x for x in simulate(B, ss, x1, x2) if x["t"] >= t0]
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
