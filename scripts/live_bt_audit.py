"""
scripts/live_bt_audit.py - every enabled slot of this instance, backtested over the days it has traded live, with the
instance's OWN saved strategy settings, on Databento bars (what live uses) and on Deriv MT5 bars; each live trade
lined up with the backtest's; and Databento vs Deriv bars compared. Read-only.

    scripts/r.sh live live_bt_audit.py --start 2026-11-27 [--end now] [--compare-days 7]

Run on live first, then demo: each run saves its MT5 bars under /tmp/lvb_bars/, and the second run also compares
demo's MT5 bars with live's.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import sys
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
BARS = Path("/tmp/lvb_bars")


def inst_name() -> str:
    p = Path.cwd().resolve()
    return p.parent.name if p.name == "app" else "?"


def ep(x) -> int:
    if x is None:
        return 0
    if isinstance(x, (int, float)):
        return int(x)
    t = pd.Timestamp(x)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    return int(t.timestamp())


def hm(e) -> str:
    return datetime.fromtimestamp(int(e), timezone.utc).strftime("%m-%d %H:%M") if e else "-"


async def load_slots_and_trades(start):
    from sqlalchemy import select

    from backend.api.routes.backtest import STRATEGY_PARAM_SECTION
    from backend.core.config_schema import UserConfigV2
    from backend.data.database import async_session
    from backend.data.models import Trade
    from backend.data.models import UserConfigModel
    out = []
    async with async_session() as db:
        for row in (await db.execute(select(UserConfigModel))).scalars():
            cfg = UserConfigV2.from_dict(json.loads(row.config_json))
            for s in cfg.instrument_slots or []:
                if not s.enabled:
                    continue
                sec = STRATEGY_PARAM_SECTION.get(s.strategy_id)
                obj = getattr(cfg, sec, None) if sec else None
                sp = dataclasses.asdict(obj) if obj is not None and dataclasses.is_dataclass(obj) else {}
                out.append((s, sp))
        trades = list((await db.execute(select(Trade).where(Trade.entry_time >= start.replace(tzinfo=None))
                                        .order_by(Trade.entry_time))).scalars())
    return out, trades


def load_dump(path):
    from backend.risk.position_sizer import calculate_risk_dollars
    rows = []
    p = Path(path)
    if not p.exists():
        return rows
    for t in json.loads(p.read_text()):
        stop = t.get("initial_stop_loss") or t.get("original_sl") or t.get("stop_loss")
        try:
            risk = abs(calculate_risk_dollars(float(t.get("volume") or 0), float(t.get("entry_price") or 0),
                                              float(stop or 0), t.get("symbol")))
        except Exception:  # noqa: BLE001
            risk = 0.0
        rows.append({"t": ep(t.get("entry_time")), "x": ep(t.get("exit_time")), "dir": t.get("direction"),
                     "entry": t.get("entry_price"), "sl": stop, "tp": t.get("take_profit"),
                     "why": t.get("exit_reason"), "R": (float(t.get("pnl") or 0) / risk) if risk > 0 else None})
    return rows


async def backtest(slot, sp, start, end, mode, tag):
    from run_app_backtest import run
    from backend.strategies.strategy_defaults import get_strategy_defaults
    os.environ["MARKETDATA_SOURCE"] = mode
    d = get_strategy_defaults(slot.strategy_id) or {}
    tp1 = float(slot.tp1_rr or d.get("tp1_rr") or 3.0)
    dump = f"/tmp/lvb_{tag}_{slot.slot_id}_{mode}.json"
    args = Namespace(strategy=slot.strategy_id, symbol=slot.symbol, start=start.strftime("%Y-%m-%d"),
                     end=end.strftime("%Y-%m-%d %H:%M"), balance=10000.0, risk=1.0, tp1_rr=tp1,
                     min_rr=float(d.get("min_rr", min(tp1, 3.0))), daily_dd=10.0, weekly_dd=30.0,
                     max_positions=10, max_per_symbol=1, max_daily_trades=10, sizing_basis="STATIC",
                     pyramiding=False, fill_model="CONSERVATIVE", strategy_params=json.dumps(sp, default=str),
                     dump=dump, spread_pips=None, commission=None, slippage=None, max_margin_pct=None, terminal=None)
    try:
        out = await run(args)
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"
    return load_dump(dump), out


def match(live_t, rows, tol=1800):
    best = None
    for r in rows:
        if r["dir"] == live_t["dir"] and abs(r["t"] - live_t["t"]) <= tol:
            if best is None or abs(r["t"] - live_t["t"]) < abs(best["t"] - live_t["t"]):
                best = r
    return best


def fmt_r(r):
    if r is None:
        return "no trade"
    R = "?" if r["R"] is None else f"{r['R']:+.2f}R"
    return f"{hm(r['t'])} {r['dir']} in {r['entry']:.2f} sl {r['sl']:.2f} -> {r['why']} {R}"


async def compare_data(symbols, days, tag):
    from backend.marketdata.instruments import lookup
    from backend.mt5.data_fetcher import DataFetcher
    BARS.mkdir(exist_ok=True)
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = end - timedelta(days=days)
    print(f"\n######## Databento (basis-shifted) vs this account's Deriv MT5 bars, {start:%m-%d} -> {end:%m-%d %H:%M}")
    for sym in symbols:
        if lookup(sym) is None:
            print(f"  {sym}: not a Databento market (MT5 only)")
            continue
        for tf in ("M5", "M15"):
            os.environ["MARKETDATA_SOURCE"] = "databento"
            try:
                db = await DataFetcher.get_data_range(sym, tf, start, end)
                mt = await DataFetcher.get_data_range(sym, tf, start, end, _mt5_only=True)
            except Exception as e:  # noqa: BLE001
                print(f"  {sym} {tf}: fetch failed {e}")
                continue
            mt[["time", "open", "high", "low", "close", "tick_volume", "spread"]].to_csv(BARS / f"{tag}_{sym}_{tf}.csv",
                                                                                      index=False)
            src = db.attrs.get("source", "mt5")
            a = db.set_index("time")[["open", "high", "low", "close"]]
            b = mt.set_index("time")[["open", "high", "low", "close"]]
            j = a.join(b, how="inner", lsuffix="_db", rsuffix="_mt")
            if not len(j):
                print(f"  {sym} {tf}: no common bars (databento source={src})")
                continue
            rng = (b["high"] - b["low"]).median()
            dc = (j["close_db"] - j["close_mt"])
            dh, dl = j["high_db"] - j["high_mt"], j["low_db"] - j["low_mt"]
            dir_db = np.sign(j["close_db"] - j["open_db"])
            dir_mt = np.sign(j["close_mt"] - j["open_mt"])
            r_db, r_mt = j["close_db"].diff(), j["close_mt"].diff()
            lags = {k: float(r_db.corr(r_mt.shift(k))) for k in (-2, -1, 0, 1, 2)}
            print(f"  {sym:16s} {tf}: source={src} basis_from={db.attrs.get('basis_from')} bars db {len(a)} mt {len(b)} "
                  f"common {len(j)}; median bar range {rng:.2f}")
            print(f"      close diff (db-mt): median {dc.median():+.2f}, |diff| median {dc.abs().median():.2f} "
                  f"p95 {dc.abs().quantile(.95):.2f} max {dc.abs().max():.2f} = {dc.abs().median() / rng:.0%} of a bar "
                  f"(p95 {dc.abs().quantile(.95) / rng:.0%})")
            print(f"      high diff |med| {dh.abs().median():.2f} p95 {dh.abs().quantile(.95):.2f}; low diff |med| "
                  f"{dl.abs().median():.2f} p95 {dl.abs().quantile(.95):.2f}; candle colour differs on "
                  f"{(dir_db != dir_mt).mean():.0%} of bars; bar-to-bar move correlation by lag "
                  + " ".join(f"{k:+d}:{v:.3f}" for k, v in lags.items()))
            other = "demo" if tag == "live" else "live"
            f = BARS / f"{other}_{sym}_{tf}.csv"
            if f.exists():
                o = pd.read_csv(f).set_index("time")[["open", "high", "low", "close", "tick_volume"]]
                k = b.join(o, how="inner", rsuffix="_o")
                if len(k):
                    d2 = (k["close"] - k["close_o"])
                    print(f"      Deriv {tag} vs Deriv {other} MT5: common {len(k)}, close |diff| median "
                          f"{d2.abs().median():.3f} p95 {d2.abs().quantile(.95):.3f} max {d2.abs().max():.3f}; "
                          f"candle colour differs on {(np.sign(k['close'] - k['open']) != np.sign(k['close_o'] - k['open_o'])).mean():.0%}")


async def main_async(a):
    from dotenv import load_dotenv
    load_dotenv(Path.cwd() / ".env")
    tag = inst_name()
    start = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc)
    end = datetime.now(timezone.utc) if not a.end else datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc)
    slots, trades = await load_slots_and_trades(start)
    print(f"######## {tag}: {len(slots)} enabled slots; live trades since {start:%Y-%m-%d}: {len(trades)}")
    syms = []
    for slot, sp in slots:
        if slot.symbol not in syms:
            syms.append(slot.symbol)
        lt = [{"t": ep(t.entry_time), "dir": t.direction, "entry": t.entry_price, "sl": t.stop_loss,
               "pnl": t.pnl or 0.0, "why": t.exit_reason}
              for t in trades if t.strategy_id == slot.strategy_id and t.symbol == slot.symbol]
        print(f"\n== {slot.strategy_id} {slot.symbol} (slot {slot.slot_id}) settings {json.dumps(sp, default=str)[:300]}")
        res = {}
        for mode in ("databento", "mt5"):
            rows, out = await backtest(slot, sp, start, end, mode, tag)
            if rows is None:
                print(f"  backtest {mode}: FAILED {out}")
                res[mode] = []
                continue
            res[mode] = rows
            tot = sum(r["R"] or 0 for r in rows)
            print(f"  backtest on {mode:9s}: {len(rows)} trades, {sum((r['R'] or 0) > 0 for r in rows)} wins, {tot:+.2f}R")
        for t in lt:
            print(f"  LIVE {hm(t['t'])} {t['dir']} in {t['entry']} sl {t['sl']} -> {t['why']} pnl {t['pnl']:+.2f}")
            print(f"       backtest databento: {fmt_r(match(t, res['databento']))}")
            print(f"       backtest mt5      : {fmt_r(match(t, res['mt5']))}")
        for mode in ("databento", "mt5"):
            extra = [r for r in res[mode] if not any(r["dir"] == t["dir"] and abs(r["t"] - t["t"]) <= 1800 for t in lt)]
            for r in extra:
                print(f"  backtest-only ({mode}): {fmt_r(r)}")
    os.environ["MARKETDATA_SOURCE"] = "databento"
    await compare_data(syms, a.compare_days, tag)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-11-27")
    ap.add_argument("--end", default="")
    ap.add_argument("--compare-days", type=int, default=7)
    a = ap.parse_args()
    import backend  # noqa: F401 - installs the MetaTrader5 bridge module
    import MetaTrader5 as mt5
    mt5.initialize()
    asyncio.run(main_async(a))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
