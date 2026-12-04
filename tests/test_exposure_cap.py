"""Shared per-instrument open-risk cap (4 Dec 2026)."""
import asyncio
from types import SimpleNamespace as NS

from backend.risk import exposure as ex


def test_risk_of_counts_positions_and_pending_orders_to_their_stops():
    # gold: tick 0.01 = $1 per lot -> $100 per 1.00 per lot
    items = [NS(type=0, price_open=3601.4, sl=3587.0, volume=0.12),        # BUY position: 14.4 x 0.12 x 100 = 172.8
             NS(type=3, price_open=3640.0, sl=3647.0, volume=0.2),         # SELL LIMIT order: 7 x 0.2 x 100 = 140
             NS(type=0, price_open=3600.0, sl=3605.0, volume=0.5),         # stop in profit: 0
             NS(type=1, price_open=3600.0, sl=0.0, volume=0.5)]            # no stop: not priced, reported
    risk, no_sl = ex.risk_of(items, 1.0, 0.01)
    assert round(risk, 2) == 312.8 and no_sl == 1


def test_check_room_blocks_past_the_cap_and_allows_under_it():
    ok, why = ex.check_room(open_risk=700, new_risk=250, balance=10_000, cap_pct=10, symbol="XAUUSD")
    assert ok
    ok, why = ex.check_room(open_risk=900, new_risk=500, balance=10_000, cap_pct=10, symbol="XAUUSD")
    assert not ok and "14.0%" in why and "10% per-instrument cap" in why
    assert ex.check_room(5000, 5000, 10_000, 0, "XAUUSD")[0]                       # 0 = off


def test_room_for_reads_mt5_and_fails_open_when_it_cannot(monkeypatch):
    async def fake(symbol):
        return 950.0, 0
    monkeypatch.setattr(ex, "symbol_open_risk", fake)
    assert asyncio.run(ex.room_for("XAUUSD", 500, 10_000, 10))[0] is False
    assert asyncio.run(ex.room_for("XAUUSD", 40, 10_000, 10))[0] is True

    async def broken(symbol):
        raise RuntimeError("bridge down")
    monkeypatch.setattr(ex, "symbol_open_risk", broken)
    assert asyncio.run(ex.room_for("XAUUSD", 5000, 10_000, 10))[0] is True


def test_the_setting_exists_with_a_10pct_default():
    from backend.core.config_schema import UserConfigV2
    assert UserConfigV2.from_dict({}).risk.max_symbol_open_risk_pct == 10.0
    assert UserConfigV2.from_dict({"risk": {"max_symbol_open_risk_pct": 0}}).risk.max_symbol_open_risk_pct == 0
