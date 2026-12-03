"""
scripts/portfolio_rerun.py - re-run a SAVED portfolio backtest with exactly its saved request, up to a new end date,
through the Backtester page's own portfolio route; compare it with the saved run per strategy x symbol (in R), and
save the re-run under a new title so it shows in the Backtester's saved runs.

    scripts/r.sh demo portfolio_rerun.py <run id or prefix> [--end now] [--title "..."] [--no-save]

Runs in this process only (Redis off here), so it does not touch the page's own backtest status.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
SPLIT = datetime(2026, 7, 15, tzinfo=timezone.utc).timestamp()


def ep(x) -> float | None:
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x) / (1000 if x > 1e11 else 1)
    s = str(x).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def stats(rs):
    if not rs:
        return "n   0"
    eq = peak = dd = 0.0
    cl = bl = 0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        cl = cl + 1 if r < 0 else 0
        bl = max(bl, cl)
    w = [r for r in rs if r > 0]
    l_ = [r for r in rs if r < 0]
    pf = sum(w) / -sum(l_) if l_ else math.inf
    return (f"n {len(rs):3d} win {100 * len(w) / len(rs):3.0f}% R {sum(rs):+7.1f} per-trade {sum(rs) / len(rs):+.2f} "
            f"PF {pf:4.2f} DD {dd:4.1f}R maxL {bl:2d}")


def table(rows, cut_new):
    """rows: (strategy, symbol, t_entry, R). Prints per slot: all, 1st half, 2nd half, and from cut_new."""
    by = defaultdict(list)
    for s, sym, t, r in rows:
        by[(s, sym)].append((t, r))
    allr = []
    for k in sorted(by):
        v = sorted(by[k])
        rs = [r for _, r in v]
        allr += v
        a = [r for t, r in v if t < SPLIT]
        b = [r for t, r in v if SPLIT <= t < cut_new]
        c = [r for t, r in v if t >= cut_new]
        print(f"  {k[0]:24s} {k[1]:24s} {stats(rs)}")
        print(f"  {'':49s} 1st half: {stats(a)}")
        print(f"  {'':49s} 2nd half: {stats(b)}")
        if c:
            print(f"  {'':49s} since {datetime.fromtimestamp(cut_new, timezone.utc):%d %b}: {stats(c)}  "
                  + " ".join(f"{r:+.2f}" for r in c))
    allr.sort()
    print(f"  {'PORTFOLIO':49s} {stats([r for _, r in allr])}")


async def main_async(a):
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    from sqlalchemy import select

    import backend.api.routes.backtest as bt
    from backend.data.database import async_session
    from backend.data.models import BacktestRun, BacktestTrade, User

    async with async_session() as db:
        run = (await db.execute(select(BacktestRun).where(BacktestRun.id.like(a.run + "%")))).scalars().first()
        if run is None:
            print("no such run")
            return
        user = (await db.execute(select(User).where(User.id == run.user_id))).scalars().first()
        old = list((await db.execute(select(BacktestTrade).where(BacktestTrade.backtest_id == run.id))).scalars())
    snap = json.loads(run.params_snapshot or "{}")
    print(f"######## saved run {run.id} '{run.title}' {run.start_date:%Y-%m-%d}..{run.end_date:%Y-%m-%d}, "
          f"saved {run.created_at:%m-%d %H:%M}")
    keys = ("risk_per_trade_pct", "sizing_basis", "max_daily_drawdown_pct", "max_weekly_drawdown_pct",
            "max_concurrent_positions", "max_positions_per_symbol", "max_daily_trades", "initial_balance",
            "use_strategy_exit_defaults", "tp_count", "tp1_rr", "min_rr", "be_mode", "trail_mode",
            "max_risk_hard_cap_pct", "start_date", "end_date", "candle_count")
    print("  settings: " + ", ".join(f"{k}={snap.get(k)!r}" for k in keys))
    for s in snap.get("symbols", []):
        print(f"  row: {s.get('strategy_id')} {s.get('symbol')} measured={s.get('use_measured_params')} "
              f"tp1_rr={s.get('tp1_rr')} risk={json.dumps(s.get('risk') or {})[:120]} "
              f"params={json.dumps(s.get('strategy_params') or {})[:140]}")
    print(f"  saved result: {run.total_trades} trades, win {run.win_rate}, PF {run.profit_factor}, "
          f"max DD {run.max_drawdown_pct}%, P&L ${run.total_pnl:,.0f}")
    old_rows = [(t.strategy_id, t.symbol, t.entry_time.replace(tzinfo=timezone.utc).timestamp() if t.entry_time else 0,
                 float(t.pnl_r or 0)) for t in old]
    cut_new = ep(str(run.end_date))
    print("\n######## SAVED RUN, per strategy x symbol (R)")
    table(old_rows, cut_new + 1e12)

    # ── the re-run ──
    end = a.end or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    fields = bt.PortfolioBacktestRequest.model_fields
    req = bt.PortfolioBacktestRequest(**{k: v for k, v in snap.items() if k in fields})
    req.end_date = end
    req.replay_enabled = False
    bt.HAS_REDIS = False

    class _BG:
        def __init__(self):
            self.tasks = []

        def add_task(self, fn, *aa, **kw):
            self.tasks.append((fn, aa, kw))

    bg = _BG()
    print(f"\n######## RE-RUN {req.start_date} .. {end} (same request; replay animation off)", flush=True)
    bt.USER_BACKTEST_STATE.pop(user.id, None)
    await bt.run_portfolio_backtest_endpoint(req, bg, current_user=user)
    for fn, aa, kw in bg.tasks:
        await fn(*aa, **kw)
    st = bt.USER_BACKTEST_STATE.get(user.id) or {}
    res = st.get("result") or {}
    if st.get("status") != "complete" or not res:
        print("re-run failed:", st.get("status"), str(st.get("error") or st.get("message") or "")[:500])
        return
    trades = res.get("grouped_trades") or res.get("trades") or []
    if trades:
        print("  trade fields:", sorted(trades[0].keys())[:40])
    rows = []
    for t in trades:
        r = t.get("pnl_r")
        if r is None:
            r = t.get("realized_rr") or 0.0
        rows.append((t.get("strategy_id") or "?", t.get("symbol") or "?",
                     ep(t.get("entry_time_iso") or t.get("entry_time")) or 0, float(r or 0)))
    rep = res.get("report") or {}
    print(f"  re-run result: {len(trades)} trades, win {rep.get('win_rate')}, PF {rep.get('profit_factor')}, "
          f"max DD {rep.get('max_drawdown_pct')}%, final balance {res.get('final_balance')}")
    print("\n######## RE-RUN, per strategy x symbol (R); 'since' = the days after the saved run ended")
    table(rows, cut_new)
    if a.save:
        class _Req:
            async def json(self_inner):
                return {"backtest_data": {"title": a.title}, "save_mode": "SERVER"}
        async with async_session() as db:
            out = await bt.save_backtest_from_client(res.get("backtest_id"), _Req(), current_user=user, db=db)
        print(f"\n  saved as '{a.title}': {out}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--end", default="")
    ap.add_argument("--title", default="RE-RUN of BEST 2 to 3 Dec (Claude)")
    ap.add_argument("--no-save", dest="save", action="store_false")
    a = ap.parse_args()
    import backend  # noqa: F401
    import MetaTrader5 as mt5
    mt5.initialize()
    asyncio.run(main_async(a))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
