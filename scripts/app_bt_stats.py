"""
scripts/app_bt_stats.py - R statistics of a trade dump from scripts/run_app_backtest.py --dump.

    scripts/r.sh demo app_bt_stats.py /tmp/x.json [--split 2026-07-15]

R per trade = pnl / the dollars at risk at the initial stop (as run_app_backtest computes expectancy_r).
Prints trades, win rate, total R, R per trade, max drawdown in R, longest win/loss streaks, both halves and months.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _epoch(x) -> int:
    if isinstance(x, (int, float)):
        return int(x)
    s = str(x).replace("Z", "+00:00")
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return int(d.timestamp())


def stats(rs):
    if not rs:
        return "n 0"
    eq = peak = dd = 0.0
    w = l_ = bw = bl = 0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        if r > 0:
            w, l_ = w + 1, 0
        else:
            w, l_ = 0, l_ + 1
        bw, bl = max(bw, w), max(bl, l_)
    return (f"n {len(rs)} WR {100 * sum(r > 0 for r in rs) / len(rs):.0f}% R {sum(rs):+.1f} "
            f"E {sum(rs) / len(rs):+.2f} DD {dd:.1f}R streaks W{bw}/L{bl}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dump")
    ap.add_argument("--split", default="2026-07-15")
    a = ap.parse_args()
    from backend.risk.position_sizer import calculate_risk_dollars
    tr = json.loads(Path(a.dump).read_text())
    tr = tr.get("trades", tr) if isinstance(tr, dict) else tr
    split = _epoch(a.split + "T00:00:00+00:00")
    rows = []
    for t in tr:
        stop = t.get("initial_stop_loss") or t.get("original_sl") or t.get("stop_loss")
        risk = abs(calculate_risk_dollars(float(t.get("volume") or 0), float(t.get("entry_price") or 0),
                                          float(stop or 0), t.get("symbol")))
        if risk <= 0:
            continue
        rows.append((_epoch(t["entry_time"]), float(t.get("pnl") or 0) / risk, t.get("exit_reason")))
    rows.sort()
    rs = [r for _, r, _ in rows]
    print("ALL ", stats(rs))
    print("1st ", stats([r for e, r, _ in rows if e < split]), "| 2nd", stats([r for e, r, _ in rows if e >= split]))
    mon = {}
    why = {}
    for e, r, x in rows:
        k = datetime.fromtimestamp(e, timezone.utc).strftime("%m")
        mon[k] = mon.get(k, 0.0) + r
        why[x] = why.get(x, 0) + 1
    print("months", " ".join(f"{k}:{v:+.1f}" for k, v in sorted(mon.items())))
    print("exits ", why)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
