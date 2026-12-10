"""
backend/news/backtest.py - news trading backtests on the broker's own ticks.

Ticks come from this instance's main MT5 terminal (copy_ticks_range; Deriv keeps about a year of XAUUSD ticks),
cached under data/news_ticks so a release is fetched once. Each release is replayed through backend/news/sim.py
with the page's rules, per instrument; `sweep` also runs a set of variations and ranks them.

Results are kept per user under data/news_backtests/.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from backend.news import calendar, rules as R, sim
from backend.utils.logger import get_logger

logger = get_logger(__name__)
UTC = timezone.utc
TICK_DIR = Path("data/news_ticks")
OUT_DIR = Path("data/news_backtests")


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", s)


async def ticks_for(symbol: str, release_iso: str, after_min: float) -> list[tuple[float, float, float]]:
    """(t, bid, ask) from 12 minutes before to `after_min` + 5 minutes after the release (cached)."""
    import numpy as np

    rel = datetime.fromisoformat(release_iso)
    key = f"{rel:%Y%m%dT%H%M}_{int(after_min)}"
    p = TICK_DIR / _safe(symbol) / f"{key}.npz"
    if p.exists():
        z = np.load(p)
        return list(zip(z["t"].tolist(), z["bid"].tolist(), z["ask"].tolist()))
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
    except ImportError:
        return []
    a = rel - timedelta(minutes=12)
    b = rel + timedelta(minutes=after_min + 5)
    if b > datetime.now(UTC):
        return []
    await run_mt5(mt5.symbol_select, symbol, True)
    r = await run_mt5(mt5.copy_ticks_range, symbol, a, b, mt5.COPY_TICKS_ALL)
    if r is None or len(r) == 0:
        return []
    names = r.dtype.names or ()
    t = (r["time_msc"].astype("float64") / 1000.0) if "time_msc" in names else r["time"].astype("float64")
    bid, ask = r["bid"].astype("float64"), r["ask"].astype("float64")
    m = (bid > 0) & (ask > 0)
    t, bid, ask = t[m], bid[m], ask[m]
    p.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(p, t=t, bid=bid, ask=ask)
    return list(zip(t.tolist(), bid.tolist(), ask.tolist()))


async def spec_of(symbol: str) -> dict:
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5
        i = await run_mt5(mt5.symbol_info, symbol)
    except ImportError:
        i = None
    if i is None:
        return {"contract": 100.0, "vol_min": 0.01, "vol_step": 0.01, "vol_max": 100.0}
    return {"contract": float(getattr(i, "trade_contract_size", 100.0) or 100.0), "vol_min": float(i.volume_min),
            "vol_step": float(i.volume_step), "vol_max": float(i.volume_max)}


def _base(r: dict, balance: float, spec: dict, n_inst: int) -> float:
    if r["sizing"] == "risk":
        rr = dict(r, risk_pct=float(r["risk_pct"]) / max(1, n_inst))
        return R.auto_base_lot(rr, balance, spec["contract"], spec["vol_min"], spec["vol_step"], spec["vol_max"])
    return float(r["base_lot"])


def account_path(per: list[dict], insts: list[dict], specs: dict, rules: dict, balance: float) -> dict | None:
    """Every release on ONE running balance, all instruments together, in time order: with risk sizing each release
    is sized from the balance at that moment (what live does), and a balance that reaches zero stops the test. The
    per-instrument numbers above size every release from the starting balance and never run out of money."""
    from backend.scalper.backtest import combine

    n = max(1, len(insts))
    by_sym = {i["symbol"]: dict(i, risk_pct=float(i.get("risk_pct", rules.get("risk_pct", 100))) / n) for i in insts}
    rel: dict[str, dict] = {}
    for p in per:
        for r in p["rows"]:
            if r.get("pnl") is None:
                continue
            t0 = datetime.fromisoformat(r["time"]).timestamp()
            x = rel.setdefault(r["key"], {"key": r["key"], "time": t0, "t_end": t0, "parts": []})
            x["t_end"] = max(x["t_end"], float(r.get("t_end") or t0))
            x["parts"].append({"pnl": r["pnl"], "worst": r["worst_float"], "base": p["base_lot"],
                               "_inst": by_sym.get(p["symbol"]), "_spec": specs.get(p["symbol"])})
    if not rel:
        return None
    res = combine([], sorted(rel.values(), key=lambda x: x["t_end"]), balance, rules)
    res.pop("curve", None)
    return res


# The sweep: 36 variations per instrument around the page's settings (a few minutes per instrument).
VARIATIONS = {
    "levels": [5, 10, 20],
    "ladder": ["double_pairs", "flat"],
    "trail_x": [0.6, 1.0, 1.6],        # x the instrument's trail_distance (and initial stop)
    "opposite": ["keep", "cancel_first"],
}


async def run(user_id: str, rules: dict, kinds: list[str], balance: float, sweep: bool = False,
              progress: Callable[[str, float], None] | None = None) -> dict:
    rules = R.merge(rules)
    insts = R.enabled_instruments(rules)
    events = calendar.past(kinds or ["ALL"])
    after = float(rules["flat_after_min"]) + 1
    data: dict[str, list] = {}
    specs: dict[str, dict] = {}
    n = len(insts) * len(events)
    k = 0
    for inst in insts:
        sym = inst["symbol"]
        specs[sym] = await spec_of(sym)
        data[sym] = []
        for ev in events:
            k += 1
            if progress:
                progress(f"Ticks {sym} {ev['key']}", 0.6 * k / max(1, n))
            data[sym].append((ev, await ticks_for(sym, ev["time"], after)))
            await asyncio.sleep(0)

    def one(inst_rules: dict, sym: str) -> dict:
        spec = specs[sym]
        base = _base(inst_rules, balance, spec, len(insts))
        rows = []
        for ev, ticks in data[sym]:
            res = sim.simulate(ticks, datetime.fromisoformat(ev["time"]).timestamp(), inst_rules, base, spec["contract"],
                               spec["vol_min"], spec["vol_step"], spec["vol_max"], balance=balance) if ticks else None
            rows.append({"key": ev["key"], "kind": ev["kind"], "time": ev["time"], **(res or {"pnl": None})})
        return {"symbol": sym, "base_lot": base, "rows": rows,
                "summary": sim.summarise([r if r.get("pnl") is not None else None for r in rows], balance),
                "by_kind": {kd: sim.summarise([r for r in rows if r["kind"] == kd and r.get("pnl") is not None], balance)
                            for kd in sorted({r["kind"] for r in rows})}}

    def compute() -> dict:
        per = [one(inst, inst["symbol"]) for inst in insts]
        allrows = sorted((dict(r, symbol=p["symbol"]) for p in per for r in p["rows"] if r.get("pnl") is not None),
                         key=lambda r: r["time"])
        out = {"per_instrument": per, "summary": sim.summarise(allrows, balance), "variations": [],
               "account": account_path(per, insts, specs, rules, balance)}
        if sweep:
            vs = []
            keys = list(VARIATIONS)
            for inst in insts:
                for combo in itertools.product(*VARIATIONS.values()):
                    v = dict(zip(keys, combo))
                    rr = dict(inst, levels=v["levels"], ladder=v["ladder"], opposite=v["opposite"], trail_distance=float(inst["trail_distance"]) * v["trail_x"],
                              initial_sl=float(inst["initial_sl"]) * v["trail_x"])
                    got = one(rr, inst["symbol"])
                    vs.append({"symbol": inst["symbol"], **v, "trail_distance": rr["trail_distance"],
                               "base_lot": got["base_lot"], **got["summary"]})
            vs.sort(key=lambda x: (x["net"] / (abs(x["worst_open_loss"]) + x["max_drawdown"] + 1)), reverse=True)
            out["variations"] = vs[:60]
        return out

    if progress:
        progress("Simulating", 0.7)
    res = await asyncio.to_thread(compute)
    res.update({"rules": rules, "kinds": kinds, "balance": balance, "events": len(events),
                "created_at": datetime.now(UTC).isoformat(), "sweep": sweep,
                "instruments": [i["symbol"] for i in insts]})
    return res


def save(user_id: str, rep: dict) -> str:
    rid = uuid.uuid4().hex[:12]
    d = OUT_DIR / str(user_id)
    d.mkdir(parents=True, exist_ok=True)
    rep["id"] = rid
    (d / f"{rid}.json").write_text(json.dumps(rep, default=str))
    return rid


def load(user_id: str, rid: str) -> dict | None:
    if not rid.isalnum():
        return None
    p = OUT_DIR / str(user_id) / f"{rid}.json"
    return json.loads(p.read_text()) if p.exists() else None


def listing(user_id: str) -> list[dict[str, Any]]:
    d = OUT_DIR / str(user_id)
    out = []
    for p in sorted(d.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True) if d.exists() else []:
        try:
            r = json.loads(p.read_text())
        except ValueError:
            continue
        s = r.get("summary") or {}
        out.append({"id": r.get("id") or p.stem, "created_at": r.get("created_at"), "kinds": r.get("kinds"),
                    "instruments": r.get("instruments"), "net": s.get("net"), "return_pct": s.get("return_pct"),
                    "events": s.get("events"), "sweep": r.get("sweep")})
    return out[:30]


def delete(user_id: str, rid: str) -> bool:
    if not rid.isalnum():
        return False
    p = OUT_DIR / str(user_id) / f"{rid}.json"
    if p.exists():
        p.unlink()
        return True
    return False
