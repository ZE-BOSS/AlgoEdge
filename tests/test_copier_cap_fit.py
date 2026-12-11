"""11 Dec 2026: per-instrument cap follows the hard cap; a signal that does not fit is taken smaller, not skipped."""
import asyncio

from backend.copytrade import service as svc_mod
from backend.copytrade.rules import OpenPlan
from backend.risk import exposure
from backend.risk.exposure import effective_cap, room_left


def test_effective_cap_never_below_hard_cap():
    assert effective_cap(None, 12, 10.0) == 12          # never saved -> default 10, hard cap 12 wins
    assert effective_cap(15, 12, 10.0) == 15
    assert effective_cap(0, 12, 10.0) == 0               # 0 = off stays off
    assert effective_cap(None, None, 10.0) == 10


def test_room_left():
    assert room_left(95.0, 1000.0, 12.0) == 25.0
    assert room_left(200.0, 1000.0, 12.0) == 0.0


def _plan(risk):
    p = OpenPlan(ok=True, symbol="XAUUSD", side="BUY", entry=4000.0, sl=3990.0,
                 legs=[{"leg": 1, "volume": 0.01, "tp": 4010.0}], risk_dollars=risk)
    return p


def test_fit_to_room_shrinks(monkeypatch):
    svc = svc_mod.CopyTradeService()
    seen = {}

    async def plan_for(pd, rules):
        seen["rules"] = rules
        return _plan(round(1000 * rules["risk_pct"] / 100, 2)), None

    async def open_risk(sym):
        return 95.0, 0

    monkeypatch.setattr(svc, "plan_for", plan_for)
    monkeypatch.setattr(exposure, "symbol_open_risk", open_risk)
    small, note = asyncio.run(svc._fit_to_room({}, {"risk_pct": 10}, _plan(96.0), 1000.0, 12.0))
    assert small is not None and small.risk_dollars <= 25.0
    assert seen["rules"]["min_lot_floor"] is False
    assert "sized down" in note


def test_fit_to_room_skips_when_min_lot_too_big(monkeypatch):
    svc = svc_mod.CopyTradeService()

    async def plan_for(pd, rules):
        return _plan(40.0), None            # the min lot alone risks $40

    async def open_risk(sym):
        return 95.0, 0

    monkeypatch.setattr(svc, "plan_for", plan_for)
    monkeypatch.setattr(exposure, "symbol_open_risk", open_risk)
    small, note = asyncio.run(svc._fit_to_room({}, {"risk_pct": 10}, _plan(96.0), 1000.0, 12.0))
    assert small is None and "does not fit" in note
