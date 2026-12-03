"""
scripts/acct_since.py - what the instance's MT5 account actually did since a date. Read-only.

    scripts/r.sh live acct_since.py [--since 2026-10-01]

Balance and equity now, deposits/withdrawals, closed-trade profit (with swap and commission) since the date,
split by deal comment prefix (copier vs bot) and by symbol, and the worst peak-to-trough of the closed-deal balance.
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-10-01")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    acc = mt5.account_info()
    since = datetime.fromisoformat(a.since).replace(tzinfo=timezone.utc)
    deals = mt5.history_deals_get(int(since.timestamp()), int(datetime.now(timezone.utc).timestamp()) + 86400) or []
    if not deals:
        deals = mt5.history_deals_get(since.replace(tzinfo=None), datetime.utcnow()) or []
    dep = wd = 0.0
    by_kind, by_sym, by_month = defaultdict(lambda: [0, 0.0]), defaultdict(lambda: [0, 0.0]), defaultdict(float)
    seq = []
    for d in deals:
        p = float(d.profit) + float(d.swap) + float(d.commission) + float(getattr(d, "fee", 0) or 0)
        if d.type == mt5.DEAL_TYPE_BALANCE:
            if p >= 0:
                dep += p
            else:
                wd += p
            continue
        if d.entry not in (mt5.DEAL_ENTRY_OUT, mt5.DEAL_ENTRY_INOUT, getattr(mt5, "DEAL_ENTRY_OUT_BY", 3)):
            if p:
                seq.append((d.time, p))
            continue
        c = (d.comment or "").upper()
        kind = "copier" if c.startswith(("CT", "COPY")) else "bot" if c else "manual/none"
        by_kind[kind][0] += 1
        by_kind[kind][1] += p
        by_sym[d.symbol][0] += 1
        by_sym[d.symbol][1] += p
        by_month[datetime.fromtimestamp(d.time, timezone.utc).strftime("%Y-%m")] += p
        seq.append((d.time, p))
    seq.sort()
    eq = peak = dd = 0.0
    for _, p in seq:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    print(f"account {acc.login} {acc.server} {acc.currency}: balance {acc.balance:,.2f} equity {acc.equity:,.2f}")
    print(f"since {a.since}: deposits {dep:,.2f} withdrawals {wd:,.2f} closed P&L {sum(v[1] for v in by_kind.values()):,.2f} "
          f"(worst closed-P&L drawdown {dd:,.2f})")
    print("  by source: " + ", ".join(f"{k} {v[0]} deals {v[1]:+,.2f}" for k, v in by_kind.items()))
    print("  by month: " + ", ".join(f"{k} {v:+,.2f}" for k, v in sorted(by_month.items())))
    print("  by symbol: " + ", ".join(f"{k} {v[0]} {v[1]:+,.2f}" for k, v in sorted(by_sym.items(), key=lambda kv: kv[1][1])))
    comments = defaultdict(int)
    for d in deals:
        comments[(d.comment or "")[:6]] += 1
    print("  comment prefixes: " + ", ".join(f"{k!r} {v}" for k, v in sorted(comments.items(), key=lambda kv: -kv[1])[:12]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
