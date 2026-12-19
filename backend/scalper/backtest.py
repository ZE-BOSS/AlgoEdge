"""
backend/scalper/backtest.py - Scalping Bot and News Trading backtests, alone and together on one account.

    scalper    the Scalping Bot on the broker's own ticks (backend/scalper/sim.py)
    news       every past release in the period (backend/news/sim.py, the News Trading backtest's simulator)
    together   both on ONE balance, as they run live on the news account: the scalper closes everything and stands
               aside from 2 minutes before each release's grid until that release is over (its trailing exit, its
               loss limit or flat time), then trades again; News Trading sizes each release from the balance at
               that moment (risk sizing) or uses its fixed base lot

Ticks come from this instance's main MT5 terminal (copy_ticks_range), one UTC day at a time, thinned to the moves
the grid can see (sim.decimate) and cached under data/scalper_ticks/<symbol>/<day>.npz. Results are kept per user
under data/scalper_backtests/.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from backend.news import calendar, rules as NR, sim as nsim
from backend.scalper import rules as R, sim
from backend.utils.logger import get_logger

logger = get_logger(__name__)
UTC = timezone.utc
TICK_DIR = Path("data/scalper_ticks")
OUT_DIR = Path("data/scalper_backtests")
PAUSE_BEFORE_S = 120


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", s)


def thr_for(r: dict) -> float:
    return max(0.001, float(r["step"]) / 50.0)


async def day_ticks(symbol: str, day: datetime, thr: float):
    """(t, bid, ask) numpy arrays of one UTC day, thinned; cached. None when MT5 has nothing for it."""
    import numpy as np

    p = TICK_DIR / _safe(symbol) / f"{day:%Y%m%d}.npz"
    if p.exists():
        z = np.load(p)
        if float(z["thr"]) <= thr + 1e-12:
            return z["t"], z["bid"], z["ask"]
    a = day.replace(hour=0, minute=0, second=0, microsecond=0)
    b = a + timedelta(days=1)
    if b > datetime.now(UTC):
        return None
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
    except ImportError:
        return None
    await run_mt5(mt5.symbol_select, symbol, True)
    raw = await run_mt5(mt5.copy_ticks_range, symbol, a, b, mt5.COPY_TICKS_ALL)
    if raw is None or len(raw) == 0:
        return None
    names = raw.dtype.names or ()
    t = (raw["time_msc"].astype("float64") / 1000.0) if "time_msc" in names else raw["time"].astype("float64")
    bid, ask = raw["bid"].astype("float64"), raw["ask"].astype("float64")
    ok = (bid > 0) & (ask >= bid)
    t, bid, ask = await asyncio.to_thread(sim.decimate, t[ok], bid[ok], ask[ok], thr)
    p.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(p, t=t, bid=bid, ask=ask, thr=np.float64(thr))
    return t, bid, ask


async def ticks(symbol: str, start: datetime, end: datetime, thr: float, progress=None):
    import numpy as np

    synth = R.is_synthetic(symbol)               # synthetic indices trade on Saturdays too

    parts = []
    d = start.replace(hour=0, minute=0, second=0, microsecond=0)
    n = max(1, (end - d).days + 1)
    k = 0
    while d <= end:
        k += 1
        if progress:
            progress(f"Ticks {symbol} {d:%d %b}", 0.5 * k / n)
        if synth or d.weekday() != 5:              # Saturday: closed (not synthetics)
            got = await day_ticks(symbol, d, thr)
            if got is not None and len(got[0]):
                parts.append(got)
        d += timedelta(days=1)
        await asyncio.sleep(0)
    if not parts:
        return None
    t = np.concatenate([x[0] for x in parts])
    m = (t >= start.timestamp()) & (t <= end.timestamp())
    return t[m], np.concatenate([x[1] for x in parts])[m], np.concatenate([x[2] for x in parts])[m]


# ── news releases in the period ──────────────────────────────────────────────
async def news_releases(news_rules: dict, start: datetime, end: datetime, balance: float, progress=None) -> list[dict]:
    """Every past release of the selected kinds in [start, end], each instrument simulated at the base lot for
    `balance`. P&L scales with the base lot, so `together` re-sizes it from the balance at the time."""
    from backend.news import backtest as NB

    rules = NR.merge(news_rules)
    insts = NR.enabled_instruments(rules)
    if rules["sizing"] == "risk" and insts:
        for i in insts:
            i["risk_pct"] = float(rules["risk_pct"]) / len(insts)
    evs = [e for e in calendar.past(rules.get("events") or ["ALL"])
           if start.timestamp() <= datetime.fromisoformat(e["time"]).timestamp() <= end.timestamp()]
    after = float(rules["flat_after_min"]) + 1
    out = []
    for k, ev in enumerate(evs):
        if progress:
            progress(f"News {ev['key']}", 0.5 + 0.2 * k / max(1, len(evs)))
        rel = datetime.fromisoformat(ev["time"]).timestamp()
        row = {"key": ev["key"], "kind": ev["kind"], "time": rel, "lead": float(rules["lead_seconds"]),
               "t_end": rel + float(rules["flat_after_min"]) * 60, "parts": []}
        for inst in insts:
            spec = await NB.spec_of(inst["symbol"])
            tk = await NB.ticks_for(inst["symbol"], ev["time"], after)
            if not tk:
                continue
            base = NB._base(inst, balance, spec, 1) if rules["sizing"] == "risk" else float(inst["base_lot"])
            res = await asyncio.to_thread(nsim.simulate, tk, rel, inst, base, spec["contract"], spec["vol_min"],
                                          spec["vol_step"], spec["vol_max"], None, None, 0.0, 0.0, 5, balance)
            if not res:
                continue
            row["parts"].append({"symbol": inst["symbol"], "pnl": res["pnl"], "worst": res["worst_float"],
                                 "base": base, "ended": res.get("ended"), "t_end": res.get("t_end"),
                                 "fills": res["fills_buy"] + res["fills_sell"], "_inst": inst, "_spec": spec})
        if row["parts"]:
            row["t_end"] = max(p["t_end"] or row["t_end"] for p in row["parts"])
            out.append(row)
    return out


def pauses_for(releases: list[dict]) -> list[tuple[float, float]]:
    """News Trading on: the scalper stands aside from 2 minutes before each grid until that release is over."""
    return [(r["time"] - r["lead"] - PAUSE_BEFORE_S, r["t_end"] + 5) for r in releases]


def calendar_pauses(r: dict, start: datetime, end: datetime) -> list[tuple[float, float]]:
    """News Trading off: the scalper stands aside news_before_min .. news_after_min around every high-impact release
    (the past calendar knows NFP, CPI, PPI and FOMC)."""
    b, a = float(r["news_before_min"]) * 60, float(r["news_after_min"]) * 60
    out = []
    for e in calendar.past(["ALL"]):
        t = datetime.fromisoformat(e["time"]).timestamp()
        if start.timestamp() - a <= t <= end.timestamp() + b:
            out.append((t - b, t + a))
    return out


# ── one run ──────────────────────────────────────────────────────────────────
def _scalper_events(res: dict) -> list[tuple[float, float]]:
    return [(tr[1], tr[5]) for tr in res["trades"]]


def combine(scalp_trades: list[tuple], releases: list[dict], balance: float, news_rules: dict) -> dict:
    """Both on one balance in time order; each release re-sized from the balance at its time (risk sizing)."""
    from backend.news import backtest as NB

    risk = NR.merge(news_rules)["sizing"] == "risk"
    ev = [(tr[1], tr[5], None) for tr in scalp_trades]
    for r in releases:
        ev.append((r["t_end"], None, r))
    ev.sort(key=lambda x: x[0])
    eq = float(balance)
    out, intra = [], []
    for tt, p, r in ev:
        if r is None:
            out.append((tt, p))
            eq += p
            continue
        pnl = worst = 0.0
        for x in r["parts"]:
            f = 1.0
            if risk and x.get("_inst") and x["base"] > 0:             # the base lot follows the balance, in lot steps
                f = NB._base(x["_inst"], max(eq, 1e-9), x["_spec"], 1) / x["base"]
            pnl += x["pnl"] * f
            worst += x["worst"] * f
        out.append((tt, pnl))
        intra.append((tt, worst))
        eq += pnl
    return sim.stats(out, balance, intra)


async def run(user_id: str, rules: dict, news_rules: dict, start: datetime, end: datetime, balance: float,
              what: str = "together", lot: float | None = None, slippage: float = 0.05,
              progress: Callable[[str, float], None] | None = None) -> dict:
    """what: scalper | news | together (which also reports each alone)."""
    rules = R.merge(rules)
    sym = rules["symbol"]
    out: dict[str, Any] = {"rules": rules, "balance": balance, "start": start.isoformat(), "end": end.isoformat(),
                           "what": what, "lot": float(lot if lot is not None else rules["lot"]), "slippage": slippage,
                           "created_at": datetime.now(UTC).isoformat()}
    releases: list[dict] = []
    if what in ("news", "together"):
        releases = await news_releases(news_rules, start, end, balance, progress)
        out["news"] = combine([], releases, balance, news_rules)
        out["news"]["releases"] = [{"key": r["key"], "kind": r["kind"],
                                    "pnl_at_start_size": round(sum(x["pnl"] for x in r["parts"]), 2),
                                    "worst_at_start_size": round(sum(x["worst"] for x in r["parts"]), 2),
                                    "parts": [{k: v for k, v in x.items() if not k.startswith("_")} for x in r["parts"]]}
                                   for r in releases]
        out["news_rules"] = NR.merge(news_rules)
    if what in ("scalper", "together"):
        tk = await ticks(sym, start, end, thr_for(rules), progress)
        if tk is None or len(tk[0]) < 10:
            raise RuntimeError(f"no {sym} ticks for that period on this terminal")
        if progress:
            progress("Simulating the scalper", 0.75)
        contract = 100.0
        from backend.news import backtest as NB
        spec = await NB.spec_of(sym)
        contract = float(spec.get("contract") or contract)
        alone = await asyncio.to_thread(sim.simulate, tk[0], tk[1], tk[2], rules, balance, contract, slippage,
                                        calendar_pauses(rules, start, end) if R.calendar_aside(rules) else [], lot)
        out["scalper"] = sim.stats(_scalper_events(alone), balance)
        out["scalper"].update({"max_dd_open": round(alone["max_dd"], 2), "max_dd_open_pct": round(alone["max_dd_pct"], 1),
                               "grids": alone["grids"], "max_open": alone["max_open"],
                               "by_reason": _by_reason(alone["trades"]), "ticks": int(len(tk[0]))})
        if what == "together":
            if progress:
                progress("Simulating both on one account", 0.88)
            paused = await asyncio.to_thread(sim.simulate, tk[0], tk[1], tk[2], rules, balance, contract, slippage,
                                             pauses_for(releases), lot)
            out["together"] = combine(paused["trades"], releases, balance, news_rules)
            out["together"]["scalper_part"] = round(sum(tr[5] for tr in paused["trades"]), 2)
            out["together"]["news_part"] = round(out["together"]["net"] - out["together"]["scalper_part"], 2)
            out["together"]["max_dd_open_scalper"] = round(paused["max_dd"], 2)
            out["together"]["paused_releases"] = len(releases)
    return out


def _by_reason(trades) -> dict:
    out: dict[str, dict] = {}
    for tr in trades:
        x = out.setdefault(tr[6], {"n": 0, "pnl": 0.0})
        x["n"] += 1
        x["pnl"] = round(x["pnl"] + tr[5], 2)
    return out


# ── saved results ────────────────────────────────────────────────────────────
def _dir(user_id: str) -> Path:
    p = OUT_DIR / _safe(user_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def save(user_id: str, res: dict) -> str:
    rid = uuid.uuid4().hex[:10]
    res["id"] = rid
    (_dir(user_id) / f"{rid}.json").write_text(json.dumps(res, default=str))
    return rid


def load(user_id: str, rid: str) -> dict | None:
    p = _dir(user_id) / f"{_safe(rid)}.json"
    return json.loads(p.read_text()) if p.exists() else None


def listing(user_id: str) -> list[dict]:
    out = []
    for p in sorted(_dir(user_id).glob("*.json"), key=lambda x: -x.stat().st_mtime)[:50]:
        try:
            r = json.loads(p.read_text())
        except Exception:  # noqa: BLE001
            continue
        out.append({"id": r.get("id"), "created_at": r.get("created_at"), "what": r.get("what"), "balance": r.get("balance"),
                    "start": r.get("start"), "end": r.get("end"),
                    "net": {k: (r.get(k) or {}).get("net") for k in ("scalper", "news", "together")}})
    return out


def delete(user_id: str, rid: str) -> bool:
    p = _dir(user_id) / f"{_safe(rid)}.json"
    if p.exists():
        p.unlink()
        return True
    return False
