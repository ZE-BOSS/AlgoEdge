"""Telegram copy trading: parser, the open plan, and the service end to end
against a fake MT5 (no Telegram, no broker)."""

import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.copytrade import mt5ops
from backend.copytrade import service as svc_mod
from backend.copytrade.models import CopyTradeChannel, CopyTradeOrder, CopyTradeSettings, CopyTradeSignal
from backend.copytrade.parser import parse_message
from backend.copytrade.rules import (
    DEFAULT_RULES, build_open_plan, legs_to_close, merge_rules, resolve_symbol, split_volume,
)
from backend.data.models import Base

GOLD = {"point": 0.01, "tick_size": 0.01, "tick_value": 1.0, "volume_min": 0.01, "volume_step": 0.01,
        "volume_max": 100, "digits": 2, "stops_level": 0, "trade_mode": 4}


# ── parser ──────────────────────────────────────────────────────────────────

def _locked(x):
    """Breakeven stop at entry 2349 locking +$1 to +$1.00 move (0.01 lot = $1 per 1.00)."""
    return x is not None and 2349.0 < x <= 2350.0 + 1e-9


def test_parse_multi_tp_signal():
    p = parse_message("XAUUSD BUY NOW @ 2350-2347\nSL 2340\nTP1 2355\nTP2 2360\nTP3 2365\nTP4 2370\n"
                      "TP5 2375\nTP6 2380\nTP7 2385\nTP8 2390\nTP9 2395\nTP10 2400")
    assert p.kind == "OPEN" and p.symbol == "XAUUSD" and p.side == "BUY"
    assert p.sl == 2340 and len(p.tps) == 10 and p.tps[0] == 2355 and p.tps[-1] == 2400
    assert (p.entry_low, p.entry_high) == (2347, 2350)


def test_parse_limit_and_follow_ups():
    p = parse_message("GOLD SELL LIMIT 2365\nSL: 2372\nTP 2350 / 2340 / 2330")
    assert (p.kind, p.side, p.order_type, p.entry, p.sl) == ("OPEN", "SELL", "LIMIT", 2365, 2372)
    assert p.tps == [2350, 2340, 2330]
    assert parse_message("Move SL to entry").kind == "BREAKEVEN"
    assert parse_message("SL to BE now").kind == "BREAKEVEN"
    m = parse_message("move SL to 2352")
    assert (m.kind, m.new_price) == ("MOVE_SL", 2352)
    c = parse_message("close half now")
    assert (c.kind, c.close_fraction) == ("CLOSE", 0.5)
    assert parse_message("close all trades").applies_to == "all"
    assert parse_message("cancel the buy limit").kind == "CANCEL"
    i = parse_message("TP2 hit ✅ 50 pips")
    assert (i.kind, i.tp_index) == ("INFO", 2)
    t = parse_message("change TP3 to 2390")
    assert (t.kind, t.tp_index, t.new_price) == ("MOVE_TP", 3, 2390)


def test_parse_synthetic_and_index_names():
    assert parse_message("Boom 1000 BUY\nSL 9800\nTP 10100").symbol == "Boom 1000 Index"
    assert parse_message("V75 sell now sl 410000 tp 400000").symbol == "Volatility 75 Index"
    p = parse_message("#US100 buy @ 21000 SL 20900 TP 21150")
    assert p.symbol == "NAS100" and p.entry == 21000 and p.tps == [21150]


# ── rules ───────────────────────────────────────────────────────────────────

def test_resolve_symbol_deriv_names():
    avail = ["US Tech 100", "XAUUSD", "Wall Street 30", "Boom 1000 Index"]
    r = merge_rules({})
    assert resolve_symbol("NAS100", avail, r) == "US Tech 100"
    assert resolve_symbol("US30", avail, r) == "Wall Street 30"
    assert resolve_symbol("Boom 1000 Index", avail, r) == "Boom 1000 Index"
    assert resolve_symbol("XAUUSD", ["XAUUSD.m", "EURUSD.m"], r) == "XAUUSD.m"
    assert resolve_symbol("NAS100", avail, merge_rules({"symbol_map": {"NAS100": "XAUUSD"}})) == "XAUUSD"


def test_split_volume_weights_and_min_lot():
    assert split_volume(1.0, [40, 30, 20, 10], GOLD) == [0.4, 0.3, 0.2, 0.1]
    # 0.03 lots over 5 legs: only 3 legs fit at 0.01
    assert split_volume(0.03, [1] * 5, GOLD) == [0.01, 0.01, 0.01]
    assert split_volume(0.005, [1, 1], GOLD) == []
    # remainder of the floor goes to leg 1
    assert split_volume(0.10, [1, 1, 1], GOLD) == [0.04, 0.03, 0.03]


def _sig(**kw):
    base = {"side": "BUY", "order_type": "MARKET", "entry": 2350.0, "entry_low": 2347.0, "entry_high": 2350.0,
            "sl": 2340.0, "tps": [2355.0, 2360.0, 2365.0], "tp_open": False}
    base.update(kw)
    return base


def test_plan_market_inside_zone_risk_split():
    r = merge_rules({"risk_pct": 1.0, "split_weights": [50, 30, 20], "zone_entry": "market"})
    p = build_open_plan(_sig(), {"bid": 2348.8, "ask": 2349.0}, GOLD, 10_000, r, "XAUUSD")
    assert p.ok and p.order_type == "MARKET" and p.entry == 2349.0
    # $100 risk / ($9 per 0.01-unit... ) = 100 / (9.0/0.01*1) = 0.111 lots -> 0.05/0.03/0.02 (+0.01 remainder)
    assert [l["tp"] for l in p.legs] == [2355.0, 2360.0, 2365.0]
    assert sum(l["volume"] for l in p.legs) == pytest.approx(0.11)
    assert p.risk_dollars <= 100.0


def test_plan_price_ran_away_waits_with_a_limit_by_default():
    # "BUY NOW 2350-2347", TP1 2355: 1.2 past (24% of the way) is taken at market; 4.2 past (84%) is not at the
    # zone any more - since 4 Dec 2026 it waits at the zone's near edge with a limit order instead of being skipped
    r = merge_rules({"zone_entry": "market"})
    p = build_open_plan(_sig(now=True), {"bid": 2351.0, "ask": 2351.2}, GOLD, 10_000, r, "XAUUSD")
    assert p.ok and p.order_type == "MARKET"
    p = build_open_plan(_sig(now=True), {"bid": 2354.0, "ask": 2354.2}, GOLD, 10_000,
                        merge_rules({"zone_entry": "market", "late_skip_frac": 0.8}), "XAUUSD")
    assert p.ok and p.order_type == "LIMIT" and p.entry == 2350.0
    # outside_zone = market keeps the old way: a late post is skipped
    p = build_open_plan(_sig(now=True), {"bid": 2354.0, "ask": 2354.2}, GOLD, 10_000,
                        merge_rules({"zone_entry": "market", "late_skip_frac": 0.8, "outside_zone": "market"}), "XAUUSD")
    assert not p.ok and "too late" in p.reason
    p2 = build_open_plan(_sig(), {"bid": 2354.0, "ask": 2354.2}, GOLD, 10_000,
                         merge_rules({"outside_zone": "skip", "zone_entry": "market", "late_skip_frac": 0}), "XAUUSD")
    assert not p2.ok and "ran past" in p2.reason


def test_plan_limit_already_reached_fills_at_market():
    s = _sig(order_type="LIMIT", entry=2350.0, entry_low=2350.0, entry_high=2350.0)
    p = build_open_plan(s, {"bid": 2349.0, "ask": 2349.2}, GOLD, 10_000, merge_rules({}), "XAUUSD")
    assert p.ok and p.order_type == "MARKET"
    p = build_open_plan(s, {"bid": 2352.0, "ask": 2352.2}, GOLD, 10_000, merge_rules({}), "XAUUSD")
    assert p.ok and p.order_type == "LIMIT" and p.entry == 2350.0


def test_layered_zone_like_gold_trader_sunny():
    """His format: zone posted ahead of time, price above it for a buy, 7 TPs."""
    sig = parse_message("Buy Gold 4487 - 4495Stop Loss 4483TP1 4497TP2 4499TP3 4501TP4 Open (4504/4507/4512/4518)").to_dict()
    assert sig["tps"] == [4497, 4499, 4501, 4504, 4507, 4512, 4518]
    r = merge_rules({})
    p = build_open_plan(sig, {"bid": 4505.0, "ask": 4505.3}, GOLD, 10_000, r, "XAUUSD")
    assert p.ok and p.order_type == "LAYER" and len(p.legs) == 7
    assert [l["kind"] for l in p.legs] == ["LIMIT"] * 7
    assert p.legs[0]["entry"] == 4495 and p.legs[-1]["entry"] == 4487       # first fill -> TP1, deepest -> TP7
    assert p.risk_dollars <= 100.0
    # price inside the zone: the levels already reached fill now, the deeper ones wait
    p = build_open_plan(sig, {"bid": 4491.0, "ask": 4491.3}, GOLD, 10_000, r, "XAUUSD")
    assert [l["kind"] for l in p.legs].count("MARKET") == 3 and p.risk_dollars <= 100.0
    # price under the stop: stale
    assert not build_open_plan(sig, {"bid": 4482.0, "ask": 4482.3}, GOLD, 10_000, r, "XAUUSD").ok


def test_his_follow_ups():
    k = lambda t: parse_message(t).kind
    assert k("Cancelling sell limit orders 💡Price tapped 3 pips below my zone") == "CANCEL"
    assert k("Closing buy limit orders. Price came 30 pips from entry and straight up to TP7 ✅") == "CANCEL"
    assert k("Adjusting buy limit orders 💡Update below 👇") == "CANCEL"
    assert k("Price sold just beneath my zone. Closing sell limit orders and will update with new zone") == "CANCEL"
    assert k("Managing risk by moving most stops to BE 💡if we don’t push up from here I’ll exit positions") == "BREAKEVEN"
    assert k("Price is above the zone. Setting all to BE to stay in risk free 🤝") == "BREAKEVEN"
    assert k("Set BE on all positions to stay in risk free 💯") == "BREAKEVEN"
    assert k("As price goes back above zone I’ll close worst entries for BE and partial profits") == "NONE"
    assert k("Over $11,000 USD 🤑TP1 ✅TP2 ✅✅BE 🤝") == "INFO"
    assert k("TP3 HIT ✅✅✅") == "INFO"
    assert k("Still holding my buy limit orders, price is only 20 pips away") == "INFO"
    assert k("Price has tapped me out this setup with SL") == "INFO"
    m = parse_message("US Session is open - adjusting SL to 4372.5 🎯")
    assert (m.kind, m.new_price) == ("MOVE_SL", 4372.5)


def test_whole_public_history_parses():
    rows = [l.rstrip("\n").split("\t") for l in open(Path(__file__).parents[1] / "data/copytrade/goldtradersunny_public.tsv")
            if l.strip() and not l.startswith("#")]
    sigs = [parse_message(r[4]) for r in rows if r[0] == "S"]
    assert len(sigs) == 96 and all(p.kind == "OPEN" and p.sl and len(p.tps) == 7 for p in sigs)
    kinds = [parse_message(r[4]).kind for r in rows if r[0] == "F"]
    assert "OPEN" not in kinds and kinds.count("CANCEL") >= 40 and kinds.count("BREAKEVEN") >= 50


def test_gold_platinum_trader_format():
    p = parse_message("Gold buy now 4394.3 - 4391SL: 4386TP: 4397TP: 4399TP: 4401TP: 4403TP: 4405TP: open")
    assert (p.kind, p.side, p.entry_low, p.entry_high, p.sl) == ("OPEN", "BUY", 4391, 4394.3, 4386)
    assert p.tps == [4397, 4399, 4401, 4403, 4405] and p.tp_open
    p = parse_message("Gold sell now 4325.2 - 4329SL: 4333TP: 4323TP. 4321TP. 4319TP: 4317TP: 4315TP. open")
    assert p.side == "SELL" and len(p.tps) == 5 and p.sl == 4333
    k = lambda t: parse_message(t)
    assert k("SET BREAKEVEN FOR ZERO RISK NOW!!").kind == "BREAKEVEN"
    assert k("SET BREAKEVENNNN NOW ZERO RISK!!").kind == "BREAKEVEN"
    assert k("REDUCE RISK NOW TO ZERO!!!").kind == "BREAKEVEN"
    assert k("Breakeven fully set, zero risk trade now!").kind == "BREAKEVEN"
    assert k("Breakeven hit, OUT of all entries!").kind == "INFO"
    assert k("Some entries hit breakeven, some are still running").kind == "INFO"
    assert k("LETS COUNT THE PROFITSCOUNT ONLY NOT CLOSE").kind in ("NONE", "INFO")
    assert k("TP1 checkk, take some profits & set breakeven now for zero risk ok!").kind == "BREAKEVEN"
    c = k("Closed half Profits & will set breakeven now for zero risk!!")
    assert (c.kind, c.close_fraction, c.also_breakeven) == ("CLOSE", 0.5, True)
    c = k("Close all top entries now and set breakeven on bottom entries ok")
    assert (c.kind, c.close_fraction, c.also_breakeven) == ("CLOSE", 0.5, True)
    assert (k("Setup didnt worked out closing all entries now").close_fraction) == 1.0
    assert (k("Last adjustment for today 3914 ok").kind, k("Last adjustment for today 3914 ok").new_price) == ("MOVE_SL", 3914)
    assert k("Moving SL to 4148 ok cause I closed many entries and my risk is low").kind == "MOVE_SL"
    assert k("I'm not adjusting SL on this last trade.").kind == "NONE"
    assert k("At TP3 I'll close half profits again").kind == "NONE"
    assert k("Once we hit TP1, lets take worst entries and set breakeven ok").kind == "NONE"
    assert k("#GOLD/USDT Closed at stoploss after reaching take profit ⚠Loss: 0.1169%").kind == "INFO"
    assert k("HyperLiquid Futures#GOLD/USDT Closed due to opposite direction signal").kind == "INFO"


def test_whole_gold_platinum_history_parses():
    rows = [l.rstrip("\n").split("\t") for l in open(Path(__file__).parents[1] / "data/copytrade/goldplatinumtrader23_public.tsv", encoding="utf-8")
            if l.strip() and not l.startswith("#")]
    sigs = [parse_message(r[4]) for r in rows if r[0] == "S"]
    assert len(sigs) == 128 and all(p.kind == "OPEN" and p.sl and len(p.tps) >= 3 for p in sigs)
    fk = [parse_message(r[4]).kind for r in rows if r[0] == "F"]
    assert "OPEN" not in fk and fk.count("BREAKEVEN") >= 120 and fk.count("MOVE_SL") >= 35


def test_plan_refusals():
    r = merge_rules({})
    assert "no stop" in build_open_plan(_sig(sl=None), {"bid": 2349, "ask": 2349.2}, GOLD, 1e4, r, "X").reason
    d = build_open_plan(_sig(sl=None), {"bid": 2349, "ask": 2349.2}, GOLD, 1e4,
                        merge_rules({"missing_sl": "default", "default_sl_pct": 0.5}), "X")
    assert d.ok and d.sl < d.entry
    # price below the stop: stale
    assert "stale" in build_open_plan(_sig(order_type="MARKET", entry=None), {"bid": 2339, "ask": 2339.2},
                                      GOLD, 1e4, r, "X").reason
    # tiny account, min_lot_floor off: min lot risks $9.20 > 2% of $100 -> refused
    off = merge_rules({"min_lot_floor": False})
    assert not build_open_plan(_sig(), {"bid": 2349, "ask": 2349.2}, GOLD, 100, off, "X").ok


def test_min_lot_floor_trades_every_leg_at_the_min_lot():
    """13 Nov: "if lot size too small, instead of rejecting trade, default to
    minimum lot size on each leg regardless of capital"."""
    r = merge_rules({})
    p = build_open_plan(_sig(), {"bid": 2349, "ask": 2349.2}, GOLD, 100, r, "X")     # $100 account, 1% risk
    assert p.ok and len(p.legs) == 3 and all(l["volume"] == pytest.approx(0.01) for l in p.legs)
    assert any("traded at 0.01" in n for n in p.notes)
    m = build_open_plan(_sig(order_type="MARKET", entry=2349.2, entry_low=None, entry_high=None),
                        {"bid": 2349, "ask": 2349.2}, GOLD, 50, r, "X")                # single entry, 3 TPs
    assert m.ok and [l["volume"] for l in m.legs] == pytest.approx([0.01] * len(m.legs)) and len(m.legs) >= 2
    big = build_open_plan(_sig(), {"bid": 2349, "ask": 2349.2}, GOLD, 1e4, r, "X")      # big enough: unchanged
    assert sum(l["volume"] for l in big.legs) == pytest.approx(
        sum(l["volume"] for l in build_open_plan(_sig(), {"bid": 2349, "ask": 2349.2}, GOLD, 1e4,
                                                 merge_rules({"min_lot_floor": False}), "X").legs))


def test_legs_to_close_nearest_first():
    legs = [{"ticket": 1, "volume": 0.05, "leg": 1}, {"ticket": 2, "volume": 0.03, "leg": 2},
            {"ticket": 3, "volume": 0.02, "leg": 3}]
    assert legs_to_close(legs, 0.5) == [(1, 0.05)]
    assert legs_to_close(legs, 1.0) == [(1, 0.05), (2, 0.03), (3, 0.02)]


# ── service end to end, fake MT5 ────────────────────────────────────────────

class FakeMT5:
    def __init__(self):
        self.bid, self.ask = 2348.8, 2349.0
        self.next = 1000
        self.positions: dict[int, SimpleNamespace] = {}
        self.orders: dict[int, SimpleNamespace] = {}
        self.calls: list[tuple] = []
        self.history: set[int] = set()      # tickets that were positions at some point
        self.down = False                   # terminal disconnected / re-authorising
        self.missing: set[int] = set()      # tickets from another MT5 account (login switched)
        self.refuse_pending_then_ask = None # refuse the next LIMIT/STOP and move the ask here (price ran to it)

    def install(self, mp):
        async def available_symbols():
            return ["XAUUSD", "US Tech 100"]

        async def symbol_spec(sym):
            return dict(GOLD)

        async def quote(sym):
            return {"bid": self.bid, "ask": self.ask}

        async def balance():
            return 10_000.0

        async def place(symbol, side, kind, volume, price, sl, tp, magic, comment, spec, expiry_hours=0):
            if kind != "MARKET" and self.refuse_pending_then_ask is not None:
                self.ask, self.bid = self.refuse_pending_then_ask, self.refuse_pending_then_ask - 0.2
                self.refuse_pending_then_ask = None
                self.calls.append(("refused", kind, volume, tp, comment))
                return False, "10015 Invalid price", None
            self.next += 1
            t = self.next
            ns = SimpleNamespace(ticket=t, symbol=symbol, volume=volume, price_open=price, sl=sl, tp=tp or 0,
                                 magic=magic, type=0 if side == "BUY" else 1)
            (self.positions if kind == "MARKET" else self.orders)[t] = ns
            self.calls.append(("place", kind, volume, tp, comment))
            return True, "10009 done", t

        async def get_position(t):
            return self.positions.get(t)

        async def modify_position(t, sl=None, tp=None, spec=None):
            self.calls.append(("modpos", t, sl, tp))
            p = self.positions[t]
            if sl is not None and ((p.type == 0 and sl >= self.bid) or (p.type == 1 and sl <= self.ask)):
                return False, "10016 Invalid stops"
            p.sl = sl if sl is not None else p.sl
            p.tp = tp if tp is not None else p.tp
            return True, "ok"

        async def modify_order(t, price=None, sl=None, tp=None, spec=None):
            self.calls.append(("modord", t, sl, tp))
            if price is not None:
                self.calls.append(("modord_price", t, price))
                if t in self.orders:
                    self.orders[t].price_open = price
            return True, "ok"

        async def cancel_order(t):
            self.calls.append(("cancel", t))
            self.orders.pop(t, None)
            return True, "ok"

        async def close_volume(t, volume=None):
            self.calls.append(("close", t, volume))
            p = self.positions[t]
            if volume is None or volume >= p.volume:
                self.positions.pop(t)
            else:
                p.volume -= volume
            return True, "ok"

        async def ticket_state(t):
            if self.down:
                return "UNKNOWN"
            if t in self.missing:
                return "MISSING"
            return "PENDING" if t in self.orders else "OPEN" if t in self.positions else "GONE"

        async def live_tickets():
            self.calls.append(("live_tickets",))
            if self.down:
                return None
            return set(self.orders), set(self.positions)

        async def closed_by_tp(t):
            return True

        async def was_filled(t):
            return t in self.history

        for name, fn in list(locals().items()):
            if callable(fn) and hasattr(mt5ops, name):
                mp.setattr(mt5ops, name, fn)


@pytest.fixture
def env(monkeypatch):
    tmp = tempfile.mkdtemp()
    engine = create_async_engine(f"sqlite+aiosqlite:///{Path(tmp).as_posix()}/ct.db")
    Session = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        async with Session() as s:
            s.add(CopyTradeSettings(user_id="u1", enabled=True, dry_run=False,
                                    rules={"split_weights": [50, 30, 20], "zone_entry": "market"}))
            ch = CopyTradeChannel(user_id="u1", chat_id=-1001, title="Gold VIP", enabled=True, rules={})
            s.add(ch)
            await s.commit()
            return ch.id

    ch_id = asyncio.run(setup())
    monkeypatch.setattr(svc_mod, "async_session", Session)
    fake = FakeMT5()
    fake.install(monkeypatch)
    service = svc_mod.CopyTradeService()
    return SimpleNamespace(service=service, fake=fake, ch=ch_id, Session=Session)


def _run(coro):
    return asyncio.run(coro)


def test_open_then_breakeven_by_reply(env):
    r = _run(env.service.handle_message("u1", env.ch, 10, "XAUUSD BUY NOW @ 2350-2347\nSL 2340\nTP1 2355\nTP2 2360\nTP3 2365"))
    assert r["status"] == "EXECUTED", r
    places = [c for c in env.fake.calls if c[0] == "place"]
    assert [c[3] for c in places] == [2355.0, 2360.0, 2365.0]
    assert places[0][2] >= places[1][2] >= places[2][2]        # 50/30/20 weights
    assert all(c[4].startswith("AE_CT") for c in places)
    env.fake.bid, env.fake.ask = 2351.0, 2351.2
    r = _run(env.service.handle_message("u1", env.ch, 11, "move SL to entry", reply_to=10))
    assert r["status"] == "EXECUTED"
    mods = [c for c in env.fake.calls if c[0] == "modpos"]
    assert len(mods) == 3 and all(_locked(c[2]) for c in mods)


def test_breakeven_while_price_is_behind_entry_waits_until_it_fits(env):
    _run(env.service.handle_message("u1", env.ch, 12, "XAUUSD BUY NOW\nSL 2340\nTP1 2355\nTP2 2360"))
    env.fake.bid, env.fake.ask = 2347.0, 2347.2          # under the 2349 entry: MT5 would refuse it
    r = _run(env.service.handle_message("u1", env.ch, 13, "set breakeven", reply_to=12))
    assert r["status"] == "EXECUTED"
    assert all(p.sl == 2340 for p in env.fake.positions.values())
    env.fake.bid, env.fake.ask = 2350.0, 2350.2
    _run(env.service.monitor_once())
    assert all(_locked(p.sl) for p in env.fake.positions.values())


def test_follow_up_without_reply_uses_latest_signal_and_widen_rule(env):
    _run(env.service.handle_message("u1", env.ch, 20, "GOLD BUY now\nSL 2340\nTP 2360 / 2370"))
    r = _run(env.service.handle_message("u1", env.ch, 21, "new SL 2335"))      # wider
    assert r["status"] == "EXECUTED"
    assert sum(1 for c in env.fake.calls if c[0] == "modpos" and c[2] == 2335) == 2


def test_partial_and_full_close(env):
    _run(env.service.handle_message("u1", env.ch, 30, "XAUUSD BUY\nSL 2340\nTP1 2355\nTP2 2360\nTP3 2365"))
    _run(env.service.handle_message("u1", env.ch, 31, "close half", reply_to=30))
    closes = [c for c in env.fake.calls if c[0] == "close"]
    # 0.11 lots open (0.06/0.03/0.02): half = 0.055, taken from leg 1 (nearest TP) first
    assert len(closes) == 1 and closes[0][2] == pytest.approx(0.055)
    _run(env.service.handle_message("u1", env.ch, 32, "close all now", reply_to=30))
    assert not env.fake.positions


def test_pending_cancel(env):
    env.fake.bid, env.fake.ask = 2369.0, 2369.2
    r = _run(env.service.handle_message("u1", env.ch, 40, "GOLD SELL LIMIT 2375\nSL 2382\nTP 2365 / 2355"))
    assert r["status"] == "EXECUTED" and len(env.fake.orders) == 2
    r = _run(env.service.handle_message("u1", env.ch, 41, "cancel the sell limit", reply_to=40))
    assert r["status"] == "EXECUTED" and not env.fake.orders


def test_dry_run_places_nothing_and_simulates(env):
    async def to_dry():
        async with env.Session() as s:
            st = await s.get(CopyTradeSettings, "u1")
            st.dry_run = True
            await s.commit()
    _run(to_dry())
    r = _run(env.service.handle_message("u1", env.ch, 50, "XAUUSD BUY\nSL 2340\nTP1 2355\nTP2 2360"))
    assert r["status"] == "DRY_RUN"
    assert not any(c[0] == "place" for c in env.fake.calls)
    env.fake.bid, env.fake.ask = 2356.0, 2356.2                 # TP1 reached
    _run(env.service.monitor_once())

    async def legs():
        async with env.Session() as s:
            from sqlalchemy import select
            return (await s.execute(select(CopyTradeOrder).order_by(CopyTradeOrder.leg))).scalars().all()
    rows = _run(legs())
    assert rows[0].status == "CLOSED" and "paper TP" in rows[0].detail and rows[1].status == "PAPER"


def test_edit_updates_stop_and_duplicate_ignored(env):
    _run(env.service.handle_message("u1", env.ch, 60, "XAUUSD BUY\nSL 2340\nTP1 2355"))
    r = _run(env.service.handle_message("u1", env.ch, 60, "XAUUSD BUY\nSL 2340\nTP1 2355"))
    assert r["status"] == "IGNORED"
    r = _run(env.service.handle_message("u1", env.ch, 60, "XAUUSD BUY\nSL 2342\nTP1 2355", edited=True))
    assert r["status"] == "EXECUTED"
    assert any(c[0] == "modpos" and c[2] == 2342 for c in env.fake.calls)


def test_max_open_signals_and_chatter(env):
    r = _run(env.service.handle_message("u1", env.ch, 70, "Good morning traders! Big week ahead"))
    assert r["status"] == "IGNORED"
    r = _run(env.service.handle_message("u1", env.ch, 71, "move SL to entry"))
    assert r["status"] == "IGNORED" and "no open signal" in r["detail"]


def test_layered_signal_end_to_end(env):
    async def to_layer():
        async with env.Session() as s:
            st = await s.get(CopyTradeSettings, "u1")
            st.rules = {**st.rules, "zone_entry": "layer"}
            await s.commit()
    _run(to_layer())
    env.fake.bid, env.fake.ask = 4505.0, 4505.3
    r = _run(env.service.handle_message("u1", env.ch, 80, "Buy Gold 4487 - 4495\nStop Loss 4483\nTP1 4497\nTP2 4499\n"
                                        "TP3 4501\nTP4 Open (4504/4507/4512/4518)"))
    assert r["status"] == "EXECUTED" and len(env.fake.orders) == 7 and not env.fake.positions
    r = _run(env.service.handle_message("u1", env.ch, 81, "Cancelling buy limit orders 💡", reply_to=80))
    assert r["status"] == "EXECUTED" and not env.fake.orders


def test_close_half_and_breakeven_and_typo_stop(env):
    _run(env.service.handle_message("u1", env.ch, 90, "XAUUSD BUY\nSL 2340\nTP1 2355\nTP2 2360\nTP3 2365"))
    r = _run(env.service.handle_message("u1", env.ch, 91, "Closed half Profits & will set breakeven now for zero risk!!", reply_to=90))
    assert r["status"] == "EXECUTED"
    assert any(c[0] == "close" for c in env.fake.calls)
    assert any(c[0] == "modpos" and _locked(c[2]) for c in env.fake.calls)
    n = len(env.fake.calls)
    r = _run(env.service.handle_message("u1", env.ch, 92, "Move SL to 2049", reply_to=90))     # typo for 2349
    assert "typo" in r["detail"] and len(env.fake.calls) == n
    r = _run(env.service.handle_message("u1", env.ch, 93, "Move SL to 2352", reply_to=90))     # above the bid: wrong side
    assert "wrong side" in r["detail"]


def test_defaults_cover_every_rule_key():
    assert set(merge_rules({"bogus": 1})) == set(DEFAULT_RULES)
    assert DEFAULT_RULES["magic"] > 1101           # outside the bot's magic range


def test_gts_vip_imminent_actions():
    # "I'm going to ..." is what he is doing now, unless the clause says when
    assert parse_message("I’m going to close my entries for this setup 🎯").kind == "CLOSE"
    p = parse_message("GTS VIP, news is just over an hour away. I’m going to cancel my limit orders "
                      "as we could start seeing volatility")
    assert p.kind == "CANCEL"
    assert parse_message("I’m going to close half at TP3").kind != "CLOSE"
    assert parse_message("We’re going to close if we break 3300").kind != "CLOSE"
    assert parse_message("I closed my positions after TP4 as I’m not with my usual set up").kind != "CLOSE"
    assert parse_message("I will update on this signal before the market closes").kind in ("NONE", "INFO")


def test_latency_breakdown():
    from datetime import datetime, timezone
    posted = datetime.fromtimestamp(1000, timezone.utc)
    lat = svc_mod.latency_breakdown(posted, 1001.5, 1001.6, 1001.9, 1002.7)
    assert lat == {"waited_for_lock_s": 0.3, "processing_s": 0.8, "handler_s": 0.1,
                   "telegram_delivery_s": 1.5, "total_s": 2.7}


def test_monitor_reads_all_tickets_once_per_round(env):
    _run(env.service.handle_message("u1", env.ch, 20, "XAUUSD BUY LIMIT 2340\nSL 2330\nTP1 2355\nTP2 2360"))
    _run(env.service.handle_message("u1", env.ch, 21, "XAUUSD SELL LIMIT 2370\nSL 2380\nTP1 2360"))
    env.fake.calls.clear()
    _run(env.service.monitor_once())
    assert env.fake.calls.count(("live_tickets",)) == 1


# ── edited signals ──────────────────────────────────────────────────────────
def _set_rules(env, **rules):
    async def go():
        async with env.Session() as s:
            ch = await s.get(CopyTradeChannel, env.ch)
            ch.rules = dict(ch.rules or {}, **rules)
            await s.commit()
    _run(go())


def test_edit_that_widens_the_stop_is_applied(env):
    """A corrected stop is the signal itself, not a 'move SL' message: allow_widen_sl must not block it."""
    _set_rules(env, allow_widen_sl=False)
    _run(env.service.handle_message("u1", env.ch, 80, "XAUUSD BUY\nSL 2340\nTP1 2355"))
    r = _run(env.service.handle_message("u1", env.ch, 80, "XAUUSD BUY\nSL 2335\nTP1 2355", edited=True))
    assert r["status"] == "EXECUTED", r
    assert any(c[0] == "modpos" and c[2] == 2335 for c in env.fake.calls)
    assert any("risk" in a for a in r["actions"])


def test_instruction_added_to_the_signal_by_edit(env):
    """'TP1 HIT ✅ SL to entry' written into the signal moves the stop to breakeven."""
    text = "XAUUSD BUY\nSL 2340\nTP1 2355\nTP2 2360"
    _run(env.service.handle_message("u1", env.ch, 81, text))
    env.fake.bid, env.fake.ask = 2352.0, 2352.2
    r = _run(env.service.handle_message("u1", env.ch, 81, text + "\n\nTP1 HIT ✅ SL to entry", edited=True))
    assert r["status"] == "EXECUTED", r
    assert any("breakeven" in a for a in r["actions"]), r["actions"]
    assert any(c[0] == "modpos" and c[2] is not None and c[2] > 2348 for c in env.fake.calls)


def test_close_written_into_the_signal_by_edit(env):
    text = "XAUUSD BUY\nSL 2340\nTP1 2355"
    _run(env.service.handle_message("u1", env.ch, 82, text))
    r = _run(env.service.handle_message("u1", env.ch, 82, text + "\nClose now", edited=True))
    assert r["status"] == "EXECUTED", r
    assert any(c[0] == "close" for c in env.fake.calls)


def test_edited_entry_moves_waiting_orders(env):
    _run(env.service.handle_message("u1", env.ch, 83, "XAUUSD BUY LIMIT 2340\nSL 2330\nTP1 2355\nTP2 2360"))
    r = _run(env.service.handle_message("u1", env.ch, 83, "XAUUSD BUY LIMIT 2338\nSL 2330\nTP1 2355\nTP2 2360",
                                        edited=True))
    assert r["status"] == "EXECUTED", r
    moves = [c for c in env.fake.calls if c[0] == "modord_price"]
    assert moves and all(c[2] == 2338 for c in moves)


def test_edited_direction_replaces_the_trade(env):
    """SELL posted by mistake, edited to BUY: the SELL is closed and the BUY taken."""
    _run(env.service.handle_message("u1", env.ch, 84, "XAUUSD SELL\nSL 2360\nTP1 2340"))
    assert env.fake.positions
    old = set(env.fake.positions)
    r = _run(env.service.handle_message("u1", env.ch, 84, "XAUUSD BUY\nSL 2340\nTP1 2360", edited=True))
    assert r["status"] == "EXECUTED", r
    assert "replaced" in r["detail"]
    assert all(t not in env.fake.positions for t in old)
    assert any(p.type == 0 for p in env.fake.positions.values())


def test_skipped_signal_corrected_by_edit_is_taken(env):
    """A typo stop (4777 on a 2349 market) is skipped; the corrected edit is taken."""
    r = _run(env.service.handle_message("u1", env.ch, 85, "XAUUSD SELL\nSL 2300\nTP1 2340"))
    assert r["status"] == "SKIPPED", r
    r = _run(env.service.handle_message("u1", env.ch, 85, "XAUUSD SELL\nSL 2360\nTP1 2340", edited=True))
    assert r["status"] == "EXECUTED", r


def test_cosmetic_edit_changes_nothing(env):
    _run(env.service.handle_message("u1", env.ch, 86, "XAUUSD BUY\nSL 2340\nTP1 2355"))
    n = len(env.fake.calls)
    r = _run(env.service.handle_message("u1", env.ch, 86, "🔥 XAUUSD BUY 🔥\nSL 2340\nTP1 2355", edited=True))
    assert r["status"] == "IGNORED" and len(env.fake.calls) == n


def test_second_edit_after_an_edit_was_taken(env):
    """Skipped, then taken from its edit: a further edit must still reach the trade
    (it used to find the SUPERSEDED row and say 'not open')."""
    r = _run(env.service.handle_message("u1", env.ch, 87, "XAUUSD SELL\nSL 2300\nTP1 2340"))
    assert r["status"] == "SKIPPED"
    r = _run(env.service.handle_message("u1", env.ch, 87, "XAUUSD SELL\nSL 2360\nTP1 2340", edited=True))
    assert r["status"] == "EXECUTED", r
    r = _run(env.service.handle_message("u1", env.ch, 87, "XAUUSD SELL\nSL 2358\nTP1 2340", edited=True))
    assert r["status"] == "EXECUTED", r
    assert any(c[0] == "modpos" and c[2] == 2358 for c in env.fake.calls)


def test_edit_adds_targets_to_a_signal_posted_without_them(env):
    """Posted on entry with a stop only, targets edited in: every leg gets a TP,
    the last one the farthest."""
    r = _run(env.service.handle_message("u1", env.ch, 88, "XAUUSD BUY\nSL 2340"))
    assert r["status"] == "EXECUTED", r
    r = _run(env.service.handle_message("u1", env.ch, 88, "XAUUSD BUY\nSL 2340\nTP1 2355\nTP2 2360\nTP3 2365",
                                        edited=True))
    assert r["status"] == "EXECUTED", r
    tps = [c[3] for c in env.fake.calls if c[0] == "modpos"]
    assert tps and tps[-1] == 2365


def test_edit_targets_helper():
    class O:
        def __init__(self, leg, tp, status="OPEN", detail=""):
            self.leg, self.tp, self.status, self.detail, self.id = leg, tp, status, detail, leg
    legs = [O(1, 2355.0), O(2, None), O(3, None, detail="stack at TP1: 0.02 lots")]
    out = {o.leg: t for o, t in svc_mod.edit_targets(legs, [2356.0, 2360.0, 2370.0], "BUY")}
    assert out == {1: 2356.0, 2: 2370.0}          # last real leg -> farthest, the stack keeps none
    out = {o.leg: t for o, t in svc_mod.edit_targets([O(1, None), O(2, None), O(3, None), O(4, None)],
                                                     [2340.0, 2330.0], "SELL")}
    assert out == {1: 2340.0, 2: 2330.0, 3: 2330.0, 4: 2330.0}


def test_added_lines_helper():
    assert svc_mod.added_lines("A\nSL 2340", "A\nSL 2340 ✅\nmove SL to entry") == ["move SL to entry"]
    assert svc_mod.remap_entry(2345.0, {"entry_low": 2340, "entry_high": 2350}, {"entry_low": 2330, "entry_high": 2340}) == 2335.0
    assert svc_mod.remap_entry(2340.0, {"entry": 2340}, {"entry": 2338}) == 2338.0


def test_edit_sends_an_edit_alert(env, monkeypatch):
    from backend.copytrade import notify
    posted = []
    monkeypatch.setattr(notify.alerts, "post", lambda text: text and posted.append(text))   # post() drops None
    _run(env.service.handle_message("u1", env.ch, 90, "XAUUSD BUY\nSL 2340\nTP1 2355"))
    assert "Copy trade placed" in posted[-1]
    _run(env.service.handle_message("u1", env.ch, 90, "XAUUSD BUY\nSL 2342\nTP1 2355", edited=True))
    assert "Signal edited - trade updated" in posted[-1] and "2342" in posted[-1]
    n = len(posted)
    _run(env.service.handle_message("u1", env.ch, 90, "🔥 XAUUSD BUY\nSL 2342\nTP1 2355", edited=True))
    assert len(posted) == n, posted[n:]          # cosmetic edit: no buzz


def test_reply_after_the_signal_was_edited_reaches_the_trade(env):
    """1 Dec 2026: a cosmetic edit ("TP1 ✅" added to the post) is stored under the same
    msg_id; a later "set breakeven" replying to the post must find the copied signal,
    not the edit row."""
    _run(env.service.handle_message("u1", env.ch, 90, "XAUUSD BUY NOW\nSL 2340\nTP1 2355\nTP2 2360"))
    _run(env.service.handle_message("u1", env.ch, 90, "XAUUSD BUY NOW\nSL 2340\nTP1 2355 ✅\nTP2 2360", edited=True))

    async def age_the_post():                 # the edit comes minutes later in real life
        from datetime import datetime, timedelta
        from sqlalchemy import select
        async with env.Session() as s:
            rows = (await s.execute(select(CopyTradeSignal).where(CopyTradeSignal.msg_id == 90))).scalars().all()
            assert len(rows) == 2
            for row in rows:
                row.created_at = datetime(2026, 11, 10, 9, 0) + timedelta(minutes=5 if row.edited else 0)
            await s.commit()
    _run(age_the_post())
    env.fake.bid, env.fake.ask = 2352.0, 2352.2
    r = _run(env.service.handle_message("u1", env.ch, 91, "TP1 check🤑 Set breakeven now fast for zero risk!!", reply_to=90))
    assert r["status"] == "EXECUTED", r
    assert all(_locked(p.sl) for p in env.fake.positions.values())


def test_admin_flat_report_closes_and_promo_never_acts(env):
    env.fake.bid, env.fake.ask = 2369.0, 2369.2
    _run(env.service.handle_message("u1", env.ch, 92, "GOLD SELL LIMIT 2375\nSL 2382\nTP 2365 / 2355"))
    n = len(env.fake.orders)
    r = _run(env.service.handle_message("u1", env.ch, 93, "Delete it soon join free 👆👆"))
    assert r["kind"] != "CANCEL" and len(env.fake.orders) == n
    _run(env.service.handle_message("u1", env.ch, 94, "XAUUSD BUY NOW\nSL 2340\nTP1 2380\nTP2 2390"))
    assert env.fake.positions
    r = _run(env.service.handle_message("u1", env.ch, 95, "CLOSED ALL TRADES !!!"))
    assert r["kind"] == "CLOSE" and r["status"] == "EXECUTED", r
    assert not env.fake.positions
