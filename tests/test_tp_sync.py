"""Demo -> live take-profit follow (backend/services/tp_sync.py).

A leg both instances hold that fills its take profit on demo is closed on live
(only in profit, only inside the window, only if live was already in it). A
demo stop never closes anything on live.
"""

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services import tp_sync as tps
from backend.services.tp_sync import TpSync, copy_key, strategy_key, target_reached


def _pair(tmp_path: Path):
    demo = TpSync(self_name="demo", follow=[], root=tmp_path, enabled=True)
    live = TpSync(self_name="live", follow=["demo"], root=tmp_path, enabled=True)
    return demo, live


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ── keys and the reach rule ─────────────────────────────────────────────────

def test_keys_and_target_reached():
    assert strategy_key("VWAP_v1", "XAUUSD", "buy", 1767571200.0) == "S|VWAP_v1|XAUUSD|BUY|1767571200"
    assert copy_key(-100123, 55, "sell") == "C|-100123|55|SELL"
    # BUY: a target at or below the filled one was reached
    assert target_reached("BUY", 4010.0, 4010.0, 0.01)
    assert target_reached("BUY", 4005.0, 4010.0, 0.01)
    assert not target_reached("BUY", 4020.0, 4010.0, 0.01)
    # SELL: a target at or above the filled one was reached
    assert target_reached("SELL", 3990.0, 3990.0, 0.01)
    assert target_reached("SELL", 3995.0, 3990.0, 0.01)
    assert not target_reached("SELL", 3980.0, 3990.0, 0.01)
    assert not target_reached("BUY", None, 4010.0, 0.01)


def test_default_roles(monkeypatch):
    monkeypatch.delenv("TP_SYNC_FROM", raising=False)
    monkeypatch.delenv("TP_SYNC", raising=False)
    monkeypatch.setenv("SIGNAL_SYNC_SELF", "live")
    assert TpSync.from_env().follow == ["demo"] and TpSync.from_env().following
    monkeypatch.setenv("SIGNAL_SYNC_SELF", "demo")
    assert TpSync.from_env().follow == [] and not TpSync.from_env().following
    monkeypatch.setenv("TP_SYNC", "0")
    monkeypatch.setenv("SIGNAL_SYNC_SELF", "live")
    assert not TpSync.from_env().enabled and not TpSync.from_env().following
    monkeypatch.delenv("SIGNAL_SYNC_SELF")
    monkeypatch.delenv("TP_SYNC")


# ── transport ───────────────────────────────────────────────────────────────

def test_publish_and_follow_strategy_tp(tmp_path):
    demo, live = _pair(tmp_path)
    demo.publish_strategy_tp(strategy_id="VWAP_v1", symbol="US Tech 100", direction="SELL", bar_time=1767571200,
                             tp_level=1, tp_price=25000.0, ticket=11, deal_time=1767572000)
    demo.publish_strategy_tp(strategy_id="VWAP_v1", symbol="US Tech 100", direction="SELL", bar_time=1767571200,
                             tp_level=2, tp_price=24900.0, ticket=12, deal_time=1767573000)
    assert live.refresh() == 2
    hit = live.strategy_hit("VWAP_v1", "US Tech 100", "SELL", 1767571200)
    assert hit["tp_level"] == 2 and hit["instance"] == "demo"
    assert live.strategy_hit("VWAP_v1", "US Tech 100", "BUY", 1767571200) is None
    assert live.strategy_hit("VWAP_v1", "US Tech 100", "SELL", 1767571500) is None
    # demo follows nobody: it reads nothing
    assert demo.refresh() == 0


def test_old_records_are_ignored(tmp_path):
    demo, live = _pair(tmp_path)
    live.window_s = 600
    p = demo.publish_copy_tp(chat_id=-1, msg_id=7, side="BUY", symbol="XAUUSD", leg=1, tp_price=4010.0,
                             ticket=21, deal_time=None)
    rec = json.loads(p.read_text())
    rec["published_at"] = time.time() - 601
    p.write_text(json.dumps(rec))
    assert live.refresh() == 0
    assert live.copy_hits(-1, 7, "BUY") == []


def test_symbol_map_applies_to_strategy_keys(tmp_path, monkeypatch):
    from backend.services.signal_sync import signal_sync
    monkeypatch.setattr(signal_sync, "symbol_map", {"XAUUSDm": "XAUUSD"})
    demo, live = _pair(tmp_path)
    demo.publish_strategy_tp(strategy_id="X_v1", symbol="XAUUSDm", direction="BUY", bar_time=100,
                             tp_level=1, tp_price=1.0, ticket=1, deal_time=None)
    live.refresh()
    assert live.strategy_hit("X_v1", "XAUUSD", "BUY", 100) is not None


def test_opened_in_time():
    rec = {"deal_time": 1000.0}
    assert TpSync.opened_in_time(900, rec)
    assert TpSync.opened_in_time(1050, rec)          # within the slack
    assert not TpSync.opened_in_time(1200, rec)      # opened after demo's TP filled
    assert TpSync.opened_in_time(1200, {"deal_time": 0})


# ── strategy legs on live (position_manager) ────────────────────────────────

class _Sess:
    def __init__(self, trade):
        self.trade = trade

    async def get(self, model, key):
        return self.trade


def _pm(monkeypatch, live, bar=1767571200):
    from backend.services import position_manager as pm_mod
    monkeypatch.setattr(tps, "tp_sync", live)
    pm = pm_mod.PositionManager()

    async def _bar(session, trade_id):
        return bar
    monkeypatch.setattr(pm, "_signal_bar_time", _bar)
    closed = []

    async def _close(ticket, deviation_points=20, comment="manual close"):
        closed.append((ticket, comment))
        return True
    from backend.mt5.order_manager import OrderManager
    monkeypatch.setattr(OrderManager, "close_position", staticmethod(_close))
    return pm, closed


TRADE = SimpleNamespace(id=5, strategy_id="VWAP_v1", symbol="US Tech 100", direction="SELL")


def test_live_leg_closed_when_demo_filled_its_tp(tmp_path, monkeypatch):
    demo, live = _pair(tmp_path)
    demo.publish_strategy_tp(strategy_id="VWAP_v1", symbol="US Tech 100", direction="SELL", bar_time=1767571200,
                             tp_level=2, tp_price=24900.0, ticket=12, deal_time=2000)
    live.refresh()
    pm, closed = _pm(monkeypatch, live)
    leg1 = SimpleNamespace(mt5_ticket=901, tp_level=1, parent_trade_id=5)
    leg2 = SimpleNamespace(mt5_ticket=902, tp_level=2, parent_trade_id=5)
    leg3 = SimpleNamespace(mt5_ticket=903, tp_level=3, parent_trade_id=5)
    lp = SimpleNamespace(profit=35.0, time=1500, price_current=24903.0)
    assert run(pm._check_peer_tp(leg1, lp, _Sess(TRADE)))
    assert run(pm._check_peer_tp(leg2, lp, _Sess(TRADE)))
    assert not run(pm._check_peer_tp(leg3, lp, _Sess(TRADE)))     # demo never reached TP3
    assert [c[0] for c in closed] == [901, 902]
    assert all(c[1].startswith(tps.CLOSE_COMMENT) for c in closed)
    assert {901, 902} <= live.closed_tickets
    # never twice
    assert not run(pm._check_peer_tp(leg1, lp, _Sess(TRADE)))


def test_live_leg_kept_when_not_in_profit_or_opened_late(tmp_path, monkeypatch):
    demo, live = _pair(tmp_path)
    demo.publish_strategy_tp(strategy_id="VWAP_v1", symbol="US Tech 100", direction="SELL", bar_time=1767571200,
                             tp_level=1, tp_price=25000.0, ticket=11, deal_time=2000)
    live.refresh()
    pm, closed = _pm(monkeypatch, live)
    leg = SimpleNamespace(mt5_ticket=911, tp_level=1, parent_trade_id=5)
    assert not run(pm._check_peer_tp(leg, SimpleNamespace(profit=-3.0, time=1500), _Sess(TRADE)))
    assert not live.is_done(911)                       # looked at again while the window lasts
    assert run(pm._check_peer_tp(leg, SimpleNamespace(profit=4.0, time=1500), _Sess(TRADE)))
    late = SimpleNamespace(mt5_ticket=912, tp_level=1, parent_trade_id=5)
    assert not run(pm._check_peer_tp(late, SimpleNamespace(profit=9.0, time=5000), _Sess(TRADE)))
    assert live.is_done(912)
    assert [c[0] for c in closed] == [911]


def test_demo_stop_does_nothing_on_live(tmp_path, monkeypatch):
    demo, live = _pair(tmp_path)        # demo publishes take profits only: a stop leaves no record
    live.refresh()
    pm, closed = _pm(monkeypatch, live)
    leg = SimpleNamespace(mt5_ticket=921, tp_level=1, parent_trade_id=5)
    assert not run(pm._check_peer_tp(leg, SimpleNamespace(profit=50.0, time=1), _Sess(TRADE)))
    assert closed == []


def test_manual_trades_are_never_touched(tmp_path, monkeypatch):
    demo, live = _pair(tmp_path)
    demo.publish_strategy_tp(strategy_id="MANUAL", symbol="US Tech 100", direction="SELL", bar_time=1767571200,
                             tp_level=1, tp_price=1.0, ticket=1, deal_time=None)
    live.refresh()
    pm, closed = _pm(monkeypatch, live)
    t = SimpleNamespace(id=6, strategy_id="MANUAL", symbol="US Tech 100", direction="SELL")
    leg = SimpleNamespace(mt5_ticket=931, tp_level=1, parent_trade_id=6)
    assert not run(pm._check_peer_tp(leg, SimpleNamespace(profit=5.0, time=1), _Sess(t)))
    assert closed == []


def test_sync_close_label():
    from backend.notify.labels import close_reason_label
    assert close_reason_label("TP2_SYNC", 12.0) == "Take Profit 2 Hit on Demo - Closed Here"
    assert close_reason_label("TP2", 12.0) == "Take Profit 2 Hit"


# ── copy legs on live (copytrade service) ───────────────────────────────────

def test_copy_legs_follow_demo_tp(tmp_path, monkeypatch):
    from backend.copytrade import mt5ops
    from backend.copytrade import service as svc_mod
    demo, live = _pair(tmp_path)
    demo.publish_copy_tp(chat_id=-100, msg_id=42, side="BUY", symbol="XAUUSD", leg=2, tp_price=4020.0,
                         ticket=77, deal_time=2000)
    monkeypatch.setattr(tps, "tp_sync", live)
    positions = {
        501: SimpleNamespace(profit=12.0, time=1500),    # leg 1, TP 4010 - reached
        502: SimpleNamespace(profit=20.0, time=1500),    # leg 2, TP 4020 - reached
        503: SimpleNamespace(profit=25.0, time=1500),    # leg 3, TP 4030 - not reached
        504: SimpleNamespace(profit=8.0, time=9000),     # leg 1 add, filled after demo's TP
    }
    closed = []

    async def get_position(t):
        return positions.get(t)

    async def close_volume(t, volume=None, comment="AE_CT close"):
        closed.append((t, comment))
        return True, "ok"
    monkeypatch.setattr(mt5ops, "get_position", get_position)
    monkeypatch.setattr(mt5ops, "close_volume", close_volume)
    svc = svc_mod.CopyTradeService()
    root = SimpleNamespace(id=1, chat_id=-100, msg_id=42)
    rows = [SimpleNamespace(id=i, ticket=t, status="OPEN", side="BUY", tp=tp, leg=leg, entry=4000.0,
                            symbol="XAUUSD", detail="")
            for i, (t, tp, leg) in enumerate([(501, 4010.0, 1), (502, 4020.0, 2), (503, 4030.0, 3),
                                              (504, 4010.0, 1)], start=1)]
    run(svc._tp_sync_round(root, rows, {r.id: "OPEN" for r in rows}))
    assert [c[0] for c in closed] == [501, 502]
    assert [r.status for r in rows] == ["CLOSED", "CLOSED", "OPEN", "OPEN"]
    assert svc._tp_closed[501] and svc._tp_closed[502]
    # another signal / the other side is never matched
    other = SimpleNamespace(id=2, chat_id=-100, msg_id=43)
    run(svc._tp_sync_round(other, [SimpleNamespace(id=9, ticket=601, status="OPEN", side="BUY", tp=4010.0,
                                                   leg=1, entry=4000.0, symbol="XAUUSD", detail="")], {9: "OPEN"}))
    assert [c[0] for c in closed] == [501, 502]


def test_demo_publishes_copy_tp_fills(tmp_path, monkeypatch):
    from backend.copytrade import mt5ops
    from backend.copytrade import service as svc_mod
    demo, live = _pair(tmp_path)
    monkeypatch.setattr(tps, "tp_sync", demo)

    async def closed_by_tp(t):
        return t == 801

    async def closed_deal(t):
        return {"net": 5.0, "price": 4010.0, "reason": "tp", "time": 2000.0}
    monkeypatch.setattr(mt5ops, "closed_by_tp", closed_by_tp)
    monkeypatch.setattr(mt5ops, "closed_deal", closed_deal)
    svc = svc_mod.CopyTradeService()
    root = SimpleNamespace(id=1, chat_id=-100, msg_id=42)
    rows = [SimpleNamespace(id=1, ticket=801, status="CLOSED", side="BUY", tp=4010.0, leg=1, symbol="XAUUSD"),
            SimpleNamespace(id=2, ticket=802, status="CLOSED", side="BUY", tp=4020.0, leg=2, symbol="XAUUSD")]
    run(svc._tp_sync_round(root, rows, {1: "OPEN", 2: "OPEN"}))     # 802 was stopped out
    live.refresh()
    hits = live.copy_hits(-100, 42, "BUY")
    assert [h["tp_price"] for h in hits] == [4010.0]
