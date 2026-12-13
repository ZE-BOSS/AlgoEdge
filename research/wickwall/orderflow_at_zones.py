"""
Does order flow at the zone make WICKWALL v2 better? (13 Dec 2026)

Runs WICKWALL v2 unchanged on the CME futures bars (GC for gold, NQ for US Tech 100) from the shared store, Feb-Dec 2026
(the months with aggressor flow), and tags every trade with what the order flow said at the 15m confirmation:

    for      a flow flag in the trade's direction on the confirmation bar or the two before it
             (absorption, delta divergence, momentum fade, large traders turning: backend/wickwall/flow.py)
    against  a flag pointing the other way and none for it
    none     no flag
    state    the 8-bar state at confirmation agrees with the trade (sellers fading for a buy, ...)

and compares win rate, average R, profit factor and drawdown for each group, overall and Aug-Dec only.

    cd /opt/algoedge/live/app && ../venv/bin/python research/wickwall/orderflow_at_zones.py
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from backend.marketdata import source, store
from backend.wickwall import flow as F
from backend.wickwall import strategy as S

UTC = timezone.utc
START, END = datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 12, 12, tzinfo=UTC)
OOS = datetime(2026, 8, 1, tzinfo=UTC).timestamp()
TF = {300: "M5", 900: "M15", 3600: "H1", 14400: "H4", 86400: "D1"}


def frames_and_flow(future: str):
    m = store.read_range(future, START, END, live=False)
    fr = {}
    for g, tf in TF.items():
        b = source.resample(m, tf)
        fr[g] = pd.DataFrame({"t": b["time"].to_numpy("int64"), "o": b["open"].to_numpy(float), "h": b["high"].to_numpy(float),
                              "l": b["low"].to_numpy(float), "c": b["close"].to_numpy(float)})
    b15 = source.resample(m, "M15")
    start = m.index.floor("15min")
    sums = m[["buy", "sell"]].groupby(start).sum(min_count=1)
    b15["buy"], b15["sell"] = sums["buy"].reindex(b15.index), sums["sell"].reindex(b15.index)
    return fr, b15.reset_index(drop=True)


def stats(R: np.ndarray) -> dict:
    if not len(R):
        return {"n": 0}
    eq = R.cumsum()
    w, lo = R[R > 0].sum(), -R[R < 0].sum()
    return {"n": int(len(R)), "win": round(float((R > 0).mean()), 3), "avg_r": round(float(R.mean()), 3),
            "total_r": round(float(R.sum()), 1), "pf": round(float(w / lo), 2) if lo else None,
            "max_dd": round(float((np.maximum.accumulate(eq) - eq).max()), 1)}


def dollar_15m() -> pd.DataFrame:
    """The USDX composite (CME FX futures, DXY weights) on 15m: close and dollar delta ($M bought - sold)."""
    m = F.usdx_minutes(START, END)
    b = source.resample(m, "M15")
    start = m.index.floor("15min")
    sums = m[["buy", "sell"]].groupby(start).sum(min_count=1)
    b["usd_delta"] = (sums["buy"] - sums["sell"]).reindex(b.index)
    return pd.DataFrame({"time": b["time"].to_numpy("int64"), "close": b["close"].to_numpy(float),
                         "usd_delta": b["usd_delta"].fillna(0).to_numpy(float)})


def main() -> None:
    out = []
    usd = dollar_15m()
    ut, uc, ud = usd["time"].to_numpy(), usd["close"].to_numpy(), usd["usd_delta"].to_numpy()
    for name, future, key in (("Gold", "GC.v.0", "XAUUSD"), ("US Tech 100", "NQ.v.0", "US Tech 100")):
        fr, b15 = frames_and_flow(future)
        prof = dict(S.PROFILES[key])
        trades = S.backtest(fr, prof)
        an = F.analyse(b15)
        rows = an["bars"]
        times = np.array([r["time"] for r in rows])
        tagged = []
        for t in trades:
            bar = int((t["t"] - 1) // 900 * 900) - 900          # the 15m confirmation bar (entry at its close)
            i = int(np.searchsorted(times, bar))
            if i >= len(times) or times[i] != bar:
                continue
            want = F.BULL if t["s"] == 1 else F.BEAR
            flags = {f for r in rows[max(0, i - 2):i + 1] for f in r["flags"]}
            pro, con = flags & want, flags - want
            st = F.state(b15.iloc[:i + 1], rows[:i + 1])
            st_ok = bool(st and st["bias"] == ("bull" if t["s"] == 1 else "bear"))
            s_ = t["s"]
            dl = b15["delta"].to_numpy(float)
            h2 = b15["delta_h2"].to_numpy(float)
            bb, bs = b15["big_buy"].fillna(0).to_numpy(float), b15["big_sell"].fillna(0).to_numpy(float)
            vol = b15["of_vol"].to_numpy(float)
            vavg = float(np.nanmean(vol[max(0, i - 20):i])) if i > 5 else np.nan
            approach = float(np.nansum(dl[max(0, i - 4):i])) * s_
            extra = {"conf_with": dl[i] * s_ > 0, "conf_against": dl[i] * s_ < 0, "h2_with": h2[i] * s_ > 0,
                     "approach_against": approach < 0, "approach_with": approach > 0,
                     "big_with": (bb[i] - bs[i]) * s_ > 0, "heavy": bool(np.isfinite(vavg) and vol[i] >= 1.5 * vavg)}
            j = int(np.searchsorted(ut, bar, side="right")) - 1     # last dollar bar closed by the confirmation
            if j >= 96:
                # a falling dollar is "with" a buy (gold up, risk-on Nasdaq), a rising dollar with a sell
                d4 = uc[j] - uc[j - 16]
                d24 = uc[j] - uc[j - 96]
                f4 = float(np.sum(ud[j - 15:j + 1]))
                extra.update({"usd4_with": d4 * s_ < 0, "usd4_against": d4 * s_ > 0,
                              "usd24_with": d24 * s_ < 0, "usd24_against": d24 * s_ > 0,
                              "usdflow_with": f4 * s_ < 0, "usdflow_against": f4 * s_ > 0})
            else:
                extra.update({k: False for k in ("usd4_with", "usd4_against", "usd24_with", "usd24_against",
                                                 "usdflow_with", "usdflow_against")})
            tagged.append({**extra, "t": t["t"], "R": t["R"], "s": t["s"], "group": "for" if pro else "against" if con else "none",
                           "state_ok": st_ok, "absorb": bool({"absorb_bull", "absorb_bear"} & pro),
                           "div": bool({"div_bull", "div_bear"} & pro), "fade": bool({"fade_bull", "fade_bear"} & pro),
                           "big": bool({"big_buy_in", "big_sell_in"} & pro)})
        T = pd.DataFrame(tagged)
        if T.empty:
            print(name, "no trades with flow")
            continue
        R = T["R"].to_numpy()
        g_ = T["group"]
        groups = {"all trades": T, "flow FOR the trade": T[g_ == "for"], "no flow sign": T[g_ == "none"],
                  "flow AGAINST": T[g_ == "against"], "skip the AGAINST ones": T[g_ != "against"],
                  "state agrees": T[T["state_ok"]], "state disagrees": T[~T["state_ok"]],
                  "for: absorption": T[T["absorb"]], "for: divergence": T[T["div"]], "for: fade": T[T["fade"]],
                  "for: large traders": T[T["big"]],
                  "rejection bar delta WITH the trade": T[T["conf_with"]],
                  "rejection bar delta AGAINST the trade": T[T["conf_against"]],
                  "2nd half of rejection bar WITH": T[T["h2_with"]],
                  "approach flow pushed INTO the zone": T[T["approach_against"]],
                  "approach flow already WITH the trade": T[T["approach_with"]],
                  "big trades on the bar WITH": T[T["big_with"]],
                  "heavy volume on the rejection bar": T[T["heavy"]],
                  "heavy + delta AGAINST (absorbed)": T[T["heavy"] & T["conf_against"]],
                  "heavy + delta WITH": T[T["heavy"] & T["conf_with"]],
                  "dollar 4h move WITH the trade": T[T["usd4_with"]],
                  "dollar 4h move AGAINST": T[T["usd4_against"]],
                  "dollar 24h trend WITH": T[T["usd24_with"]],
                  "dollar 24h trend AGAINST": T[T["usd24_against"]],
                  "dollar order flow (4h) WITH": T[T["usdflow_with"]],
                  "dollar order flow (4h) AGAINST": T[T["usdflow_against"]],
                  "rejection delta WITH + dollar 4h WITH": T[T["conf_with"] & T["usd4_with"]]}
        for label, g in groups.items():
            r = {"market": name, "group": label, **stats(g["R"].to_numpy())}
            oos = g[g["t"] >= OOS]["R"].to_numpy()
            r["aug_dec_avg_r"] = round(float(oos.mean()), 3) if len(oos) else None
            r["aug_dec_n"] = int(len(oos))
            out.append(r)
        print(f"{name}: {len(R)} trades with flow data ({len(trades)} in total)", file=sys.stderr)
    df = pd.DataFrame(out)
    pd.set_option("display.width", 200)
    print(df.to_string(index=False))
    df.to_csv("/tmp/wickwall_orderflow_research.csv", index=False)


if __name__ == "__main__":
    main()
