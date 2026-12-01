"""
scripts/flip_synth_scan.py - our strategies on Deriv synthetics, for the flip account.

    cd /opt/algoedge/demo/app && PYTHONPATH=. ../venv/bin/python scripts/flip_synth_scan.py \
        [--start 2026-01-01 --end 2026-11-30] [--strategies A,B] [--symbols "Volatility 90 (1s) Index,..."]

Every strategy x symbol goes through the Backtester page's own code (scripts/run_app_backtest.py run()),
with the trades dumped, and is scored the way a flip account needs it:
  trades, win rate, PF, expectancy (R), longest losing streak, max DD at 5% risk,
  and the FLIP test: start a $100 pot, risk `--flip-risk` % per trade (compounding), bank it at $1,000
  and start a new $100 pot; a pot that falls under $20 is BUST. Reported: pots banked, pots bust, trades
  per banked pot. First 70% / last 30% expectancy shows whether an edge held.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

DEF_STRATS = "QL_DipBuy_v1,RQ_NQPrecision_v1,RQ_SigmaBreakout_v1,VWAP_v1"
DEF_SYMS = ("Volatility 90 (1s) Index,Volatility 75 (1s) Index,Volatility 100 (1s) Index,Volatility 50 (1s) Index,"
            "Volatility 25 (1s) Index,Volatility 75 Index,Step Index,Drift Switch Index 20")


def r_of(t) -> float | None:
    try:
        risk = abs(float(t["entry_price"]) - float(t.get("initial_stop_loss") or t.get("original_sl") or t["stop_loss"]))
        if risk <= 0:
            return None
        s = 1 if str(t["direction"]).upper() == "BUY" else -1
        return (float(t["exit_price"]) - float(t["entry_price"])) * s / risk
    except (TypeError, ValueError, KeyError):
        return None


def flip(rs: list[float], risk: float, start=100.0, target=1000.0, bust=20.0):
    pot, banked, busted, n_in, lens = start, 0, 0, 0, []
    for r in rs:
        pot *= 1 + risk / 100.0 * r
        n_in += 1
        if pot >= target:
            banked += 1
            lens.append(n_in)
            pot, n_in = start, 0
        elif pot < bust:
            busted += 1
            pot, n_in = start, 0
    return banked, busted, (sum(lens) / len(lens) if lens else None), pot


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default="2026-11-30")
    ap.add_argument("--strategies", default=DEF_STRATS)
    ap.add_argument("--symbols", default=DEF_SYMS)
    ap.add_argument("--flip-risk", type=float, default=20.0)
    ap.add_argument("--tp1-rr", type=float, default=0.0,
                    help="0 = the strategy's STRATEGY_DEFAULTS tp1_rr (40 for one that exits on its own rule, else 3)")
    ap.add_argument("--params", default="{}", help="strategy_params JSON")
    ap.add_argument("--risk", type=float, default=5.0)
    ap.add_argument("--jsonl", default="", help="append one JSON line per run here")
    a = ap.parse_args()
    import backend  # noqa: F401  (installs the MT5 bridge on Linux)
    import MetaTrader5 as mt5
    mt5.initialize()
    import run_app_backtest as RA

    print(f"== window {a.start}..{a.end}; flip: $100 pot, {a.flip_risk:.0f}% risk per trade, bank at $1,000, bust under $20", flush=True)
    print(f"{'strategy':22s} {'symbol':26s} {'n':>4s} {'WR':>4s} {'PF':>5s} {'netR':>6s} {'grsR':>6s} {'Lstk':>4s} "
          f"{'ret':>8s} {'DD':>6s} {'E 70%':>6s} {'E 30%':>6s} | {'bank':>4s} {'bust':>4s} {'tr/bank':>7s}  (all R net of costs)",
          flush=True)
    for strat in [x.strip() for x in a.strategies.split(",") if x.strip()]:
        for sym in [x.strip() for x in a.symbols.split(",") if x.strip()]:
            dump = Path(tempfile.gettempdir()) / f"fss_{abs(hash((strat, sym)))}.json"
            from backend.strategies.strategy_defaults import NO_MEASURED_TARGET, STRATEGY_DEFAULTS
            dflt = STRATEGY_DEFAULTS.get(strat) or {}
            # the strategy's own measured target (NQ Precision: 0.3/2.2 ATR = 0.136R) - a flat 3R
            # here turned a 94%-win scalper into a 41%-win breakout on 1 Dec 2026
            tp = a.tp1_rr or float(dflt.get("tp1_rr") or (40.0 if strat in NO_MEASURED_TARGET else 3.0))
            ns = argparse.Namespace(strategy=strat, symbol=sym, start=a.start, end=a.end, balance=10000.0, risk=a.risk,
                                    tp1_rr=tp, min_rr=float(dflt.get("min_rr") or min(tp, 3.0)), daily_dd=50.0, weekly_dd=90.0, max_positions=5,
                                    max_per_symbol=1, max_daily_trades=50, sizing_basis="BALANCE", pyramiding=False,
                                    fill_model="CONSERVATIVE", strategy_params=a.params, dump=str(dump), spread_pips=None,
                                    commission=None, slippage=None, max_margin_pct=None, terminal=None)
            dump.unlink(missing_ok=True)                      # never read an earlier run's trades
            try:
                out = await RA.run(ns)
            except Exception as e:  # noqa: BLE001
                print(f"{strat[:22]:22s} {sym[:26]:26s} failed: {type(e).__name__}: {str(e)[:90]}", flush=True)
                continue
            trades = json.loads(dump.read_text()) if dump.exists() else []
            trades.sort(key=lambda t: str(t.get("exit_time")))
            # NET R: the trade's money result over the money it risked (risk % of the balance it opened
            # on) - spread, commission, slippage and swap included. The price-only R (gross) ignored the
            # spread, which on the 1s and Drift Switch indices is most of the result (1 Dec 2026).
            rs, gross = [], []
            for t in trades:
                bb = float(t.get("balance_before") or 0)
                if bb > 0 and t.get("pnl") is not None:
                    rs.append(float(t["pnl"]) / (bb * a.risk / 100.0))
                    g = r_of(t)
                    gross.append(g if g is not None else 0.0)
            if not rs:
                print(f"{strat[:22]:22s} {sym[:26]:26s} {0:4d}   no trades", flush=True)
                if a.jsonl:
                    with open(a.jsonl, "a") as fh:
                        fh.write(json.dumps({"strategy": strat, "symbol": sym, "n": 0}) + "\n")
                continue
            w = [r for r in rs if r > 0]
            lo = [r for r in rs if r < 0]
            ls = cur = 0
            for r in rs:
                cur = cur + 1 if r < 0 else 0
                ls = max(ls, cur)
            cut = int(len(rs) * 0.7)
            e70 = sum(rs[:cut]) / max(1, cut)
            e30 = sum(rs[cut:]) / max(1, len(rs) - cut)
            bal = [float(t.get("balance_after") or 0) for t in trades if t.get("balance_after") is not None]
            pk, dd = 10000.0, 0.0
            for v in bal:
                pk = max(pk, v)
                dd = max(dd, (pk - v) / pk if pk > 0 else 0)
            ret = (bal[-1] / 10000.0 - 1) * 100 if bal else 0.0
            b, bu, tl, _ = flip(rs, a.flip_risk)
            pf = (sum(w) / -sum(lo)) if lo else 99.0
            row = {"strategy": strat, "symbol": sym, "n": len(rs), "wr": len(w) / len(rs), "pf": pf,
                   "e_net": sum(rs) / len(rs), "e_gross": sum(gross) / len(gross), "lstk": ls, "ret_pct": ret,
                   "dd_pct": dd * 100, "e70": e70, "e30": e30, "bank": b, "bust": bu, "tr_per_bank": tl,
                   "days": a.start + ".." + a.end}
            if a.jsonl:
                with open(a.jsonl, "a") as fh:
                    fh.write(json.dumps(row) + "\n")
            print(f"{strat[:22]:22s} {sym[:26]:26s} {len(rs):4d} {len(w) / len(rs):4.0%} {pf:5.2f} "
                  f"{row['e_net']:+6.2f} {row['e_gross']:+6.2f} {ls:4d} {ret:+7.1f}% {dd * 100:5.1f}% "
                  f"{e70:+6.2f} {e30:+6.2f} | {b:4d} {bu:4d} {tl if tl is not None else 0:7.1f}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
