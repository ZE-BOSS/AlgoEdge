"""The live exit manager moves a stop only for break-even or a trail - never back to the signal's entry stop over a
stop that was placed or set deliberately (QL_DipBuy's far crash stop, or the user's manual move).

Reproduces 4 Dec 2026: live ticket 9350088765, Volatility 90 (1s) BUY at 25704.335 with its crash stop 23135.98 on
MT5; the Trade row holds the signal's stop 24423.83 (entry 25690.915), so the replay's stop is 24437.25 and the
manager dragged the broker stop up to it every 30-minute bar."""
import asyncio
import sys
import types
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

if "MetaTrader5" not in sys.modules:                       # the bridge client exists only on the server
    sys.modules["MetaTrader5"] = types.SimpleNamespace(POSITION_TYPE_BUY=0, POSITION_TYPE_SELL=1)


def _run(monkeypatch, be=False, trail=False, mt5_sl=23135.98):
    import backend.services.position_manager as pmmod
    from backend.risk import exit_replay, live_risk_config
    from backend.mt5 import data_fetcher
    from backend.strategies import registry, bar_feed

    pm = pmmod.PositionManager()
    trade = NS(id=1, entry_time=pd.Timestamp("2026-12-02 21:00:10"), stop_loss=24423.83, entry_price=25690.915,
               strategy_id="QL_DipBuy_v1", symbol="Volatility 90 (1s) Index", direction="BUY")
    leg = NS(mt5_ticket=9350088765, tp_level=1, exit_time=None, exit_reason=None, stop_loss=mt5_sl,
             be_applied=False, trail_activated=False)
    live = NS(ticket=9350088765, price_open=25704.335, sl=mt5_sl, tp=26958.0)

    class Sess:
        async def get(self, model, pid):
            return trade

    n = 200
    t0 = int(pd.Timestamp("2026-12-02 20:30").timestamp())
    df = pd.DataFrame({"time": [t0 + i * 1800 for i in range(n)], "high": np.full(n, 25900.0),
                       "low": np.full(n, 25500.0), "close": np.full(n, 25750.0)})

    async def hist(*a, **k):
        return df

    monkeypatch.setattr(data_fetcher.DataFetcher, "get_historical_data", staticmethod(hist))
    monkeypatch.setattr(registry, "list_strategies", lambda: ["QL_DipBuy_v1"])
    monkeypatch.setattr(live_risk_config, "build_live_risk_config", lambda cfg, sid: ({"be_mode": "NONE"}, {}))
    import backend.backtester.engine as eng
    monkeypatch.setattr(eng, "resolve_effective_costs", lambda sym, rc: {"spread_pips": 0.0})
    pm._primary_tf_by_strategy["QL_DipBuy_v1"] = "M30"
    target = 25704.335 - (25690.915 - 24423.83)            # 24437.25: the replay's stop with nothing applied
    if be:
        target = 25704.335
    monkeypatch.setattr(exit_replay, "replay_stops",
                        lambda **k: {1: NS(stop_loss=target - (25704.335 - k["entry_price"]) + 0.0,
                                           be_applied=be, trail_applied=trail)})
    moved = []

    async def modify(ticket, symbol, new_sl):
        moved.append(round(new_sl, 3))
        return True

    monkeypatch.setattr(pm, "_modify_sl", modify)
    monkeypatch.setattr(pmmod.mt5, "symbol_info", lambda s: NS(point=0.001), raising=False)
    monkeypatch.setattr(pmmod.mt5, "symbol_info_tick", lambda s: NS(bid=25750.0, ask=25751.0), raising=False)
    cfg = NS(instrument_slots=[], risk=NS(use_strategy_exit_defaults=True))
    asyncio.run(pm._apply_backtest_exits(Sess(), cfg, {1: [leg]}, {9350088765: live}))
    return moved


def test_signal_stop_is_not_reimposed_over_the_crash_stop(monkeypatch):
    assert _run(monkeypatch) == []


def test_users_manual_stop_is_left_alone_too(monkeypatch):
    assert _run(monkeypatch, mt5_sl=23500.0) == []


def test_break_even_still_moves_the_stop(monkeypatch):
    assert _run(monkeypatch, be=True) == [pytest.approx(25704.335)]


def test_a_trail_still_moves_the_stop(monkeypatch):
    assert _run(monkeypatch, trail=True) == [pytest.approx(24437.25)]
