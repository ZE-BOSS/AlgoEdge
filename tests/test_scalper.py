"""Scalping Bot: rules, the paper book, the engine's passes (paper and a scripted live terminal), news stand-aside."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from backend.scalper import rules as R
from backend.scalper.broker import PaperBroker

UTC = timezone.utc


def test_rules():
    r = R.merge({"levels": 5, "junk": 1})
    assert r["levels"] == 5 and "junk" not in r and R.validate(r) == []
    assert R.validate(R.merge({"mode": "flip", "levels": 0, "step": -1}))
    assert R.in_session(r, 12) and R.in_session(r, 20) and not R.in_session(r, 21) and not R.in_session(r, 3)
    assert R.in_session(dict(r, session_start_utc=22, session_end_utc=2), 23)
    assert R.in_session(dict(r, session_start_utc=0, session_end_utc=0), 5)
    g = R.grid(dict(r, levels=3, step=1.0, first_offset=1.5), 100.0, "S")
    assert g == [98.5, 97.5, 96.5]


def test_paper_book_fills_trails_and_closes():
    async def go():
        b = PaperBroker(100.0)
        await b.place("XAUUSD", [("B", 101.0, 0.01), ("B", 102.0, 0.01)], 2.0, {})
        await b.on_tick(100.0, 100.2)
        assert (await b.snapshot())[0] == []
        await b.on_tick(101.0, 101.2)                      # ask reaches 101: the first buy fills at 101.2
        ps, os_ = await b.snapshot()
        assert len(ps) == 1 and ps[0]["open"] == 101.2 and ps[0]["sl"] == pytest.approx(99.2) and len(os_) == 1
        await b.modify("XAUUSD", [(ps[0]["ticket"], 101.5)])
        await b.on_tick(101.4, 101.6)                      # bid under the trailed stop: closed in profit
        c = b.take_closed()
        assert c[0]["reason"] == "trail" and c[0]["pnl"] == pytest.approx(0.2, abs=0.01)
        await b.on_tick(102.0, 102.2)
        await b.on_tick(99.0, 99.2)                        # straight through the initial stop
        c = b.take_closed()
        assert c[0]["reason"] == "stop" and c[0]["pnl"] < 0
    asyncio.run(go())


@pytest.fixture
def db(monkeypatch, tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import backend.data.database as D
    from backend.data.models import Base
    from backend.scalper import models  # noqa: F401
    from backend.news import models as _nm  # noqa: F401

    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path.as_posix()}/s.db")

    async def mk():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
    asyncio.run(mk())
    sess = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(D, "async_session", sess)
    return sess


def _engine(monkeypatch, prices, news_block=None):
    """A ScalperEngine whose news terminal answers prices from `prices` (one per pass) and nothing else."""
    from backend.news import engine as NE
    from backend.scalper import engine as SE

    eng = SE.ScalperEngine()
    it = iter(prices)
    cur = {"q": None}

    async def call(name, *a, **kw):
        if name == "symbol_info_tick":
            bid = next(it, None)
            cur["q"] = None if bid is None else NS(bid=bid, ask=bid + 0.2)
            return cur["q"]
        return None

    async def run(fn):
        class M:
            def symbol_select(self, *a):
                return True

            def symbol_info(self, s):
                return NS(digits=2, trade_tick_size=0.01, point=0.01, trade_stops_level=0, trade_contract_size=100)
        return fn(M())
    monkeypatch.setattr(SE.T, "call", call)
    monkeypatch.setattr(SE.T, "run", run)
    ne = NE.NewsEngine()
    ne.next_release = {"key": "x", "title": "far away", "time": (datetime.now(UTC) + timedelta(days=3)).isoformat(),
                       "t_place": (datetime.now(UTC) + timedelta(days=3)).isoformat()}
    if news_block:
        ne.active[1] = {}
    monkeypatch.setattr(NE, "news_engine", ne)
    return eng, ne


def _rules(**kw):
    return R.merge(dict({"levels": 3, "step": 1.0, "first_offset": 1.0, "initial_sl": 2.0, "trail_distance": 2.0,
                         "trail_start": 0.0, "trail_step": 0.1, "session_start_utc": 0, "session_end_utc": 0,
                         "max_spread": 1.0, "daily_loss_pct": 0}, **kw))


def test_paper_reopen_relays_only_the_side_that_was_taken_out(monkeypatch, db):
    # quiet, a run up through the buys (fill, trail, stop out in profit), then quiet again
    px = [100.0, 100.0, 101.5, 102.5, 103.5, 106.0, 108.0, 105.5, 105.5]
    eng, _ = _engine(monkeypatch, px)
    row = NS(user_id="u1")
    r = _rules()

    async def go():
        for _ in px:
            await eng.step((row, r))
        return eng.broker
    b = asyncio.run(go())
    lays = [x["what"] for x in eng.log if x["what"].startswith("laid")]
    assert lays[0].startswith("laid 3 buy") and lays[1].startswith("laid 3 sell")
    assert any(w.startswith("laid 3 buy stops from 105.6") for w in lays[2:])        # buys again, at the new price
    assert sum(1 for w in lays if "sell" in w) == 1                                    # the sells were left alone
    from backend.scalper.models import ScalperTrade
    from sqlalchemy import select

    async def rows():
        async with db() as s:
            return (await s.execute(select(ScalperTrade))).scalars().all()
    got = asyncio.run(rows())
    assert got and all(t.mode == "paper" and t.side == "BUY" for t in got) and sum(t.pnl for t in got) > 0
    assert {t.reason for t in got} == {"trail"}
    assert not b.pos


def test_paper_both_mode_moves_the_other_side_too(monkeypatch, db):
    px = [100.0, 100.0, 101.5, 102.5, 103.5, 104.0, 101.5, 101.5]
    eng, _ = _engine(monkeypatch, px)
    r = _rules(mode="both")

    async def go():
        for _ in px:
            await eng.step((NS(user_id="u1"), r))
    asyncio.run(go())
    lays = [x["what"] for x in eng.log if x["what"].startswith("laid")]
    assert sum(1 for w in lays if "sell" in w) == 2


def test_stands_aside_for_news_and_closes_everything(monkeypatch, db):
    px = [100.0, 101.5, 101.6]
    eng, ne = _engine(monkeypatch, px)
    r = _rules()

    async def go():
        await eng.step((NS(user_id="u1"), r))
        await eng.step((NS(user_id="u1"), r))
        assert eng.broker.pos                                # a buy is open
        ne.active[7] = {}                                    # a news release starts
        await eng.step((NS(user_id="u1"), r))
        return eng
    e = asyncio.run(go())
    assert e.state == "paused" and "news" in e.reason and not e.broker.pos and not e.broker.ords
    assert any("news:" in x["what"] and "closed 1/1" in x["what"] for x in e.log)


def test_outside_hours_and_wide_spread_lay_nothing(monkeypatch, db):
    eng, _ = _engine(monkeypatch, [100.0])
    h = datetime.now(UTC).hour
    r = _rules(session_start_utc=(h + 2) % 24, session_end_utc=(h + 3) % 24)
    asyncio.run(eng.step((NS(user_id="u1"), r)))
    assert eng.state == "waiting" and "outside session" in eng.reason and not eng.broker.ords
    eng2, _ = _engine(monkeypatch, [100.0])
    asyncio.run(eng2.step((NS(user_id="u1"), _rules(max_spread=0.1))))
    assert "spread" in eng2.reason and not eng2.broker.ords


def test_daily_loss_limit_stops_the_day(monkeypatch, db):
    from backend.scalper.models import ScalperTrade

    async def seed():
        async with db() as s:
            s.add(ScalperTrade(user_id="u1", mode="paper", symbol="XAUUSD", side="BUY", lots=0.01, open_price=1,
                               close_price=1, open_time=datetime.now(UTC), close_time=datetime.now(UTC), pnl=-150.0,
                               reason="stop"))
            await s.commit()
    asyncio.run(seed())
    eng, _ = _engine(monkeypatch, [100.0])
    eng.day, eng.day_start_balance = datetime.now(UTC).strftime("%Y-%m-%d"), 500.0
    asyncio.run(eng.step((NS(user_id="u1"), _rules(daily_loss_pct=20))))
    assert eng.state == "paused" and "daily loss" in eng.reason and not eng.broker.ords


def test_turned_off_closes_everything(monkeypatch, db):
    eng, _ = _engine(monkeypatch, [100.0, 101.5])
    r = _rules()

    async def go():
        await eng.step((NS(user_id="u1"), r))
        await eng.step((NS(user_id="u1"), r))
        b = eng.broker
        await eng.step(None)
        return b
    b = asyncio.run(go())
    assert eng.state == "off" and eng.broker is None and not b.pos and not b.ords


def test_live_hand_close_pauses_until_resume(monkeypatch, db):
    """A scripted news terminal: a scalper buy is closed on the phone -> the bot removes its orders and waits."""
    from backend.scalper import broker as B
    from backend.scalper import engine as SE

    class M:
        ORDER_TYPE_BUY_STOP, ORDER_TYPE_SELL_STOP, TRADE_ACTION_PENDING, TRADE_ACTION_REMOVE = 4, 5, 5, 8
        TRADE_ACTION_SLTP, ORDER_TIME_GTC, ORDER_FILLING_RETURN = 6, 0, 2

        def __init__(self):
            self.ps, self.os, self.deals, self.n = [], [], {}, 100

        def positions_get(self, **kw):
            return tuple(self.ps)

        def orders_get(self, **kw):
            return tuple(self.os)

        def last_error(self):
            return (1, "ok")

        def symbol_info_tick(self, s):
            return NS(bid=100.0, ask=100.2)

        def symbol_select(self, *a):
            return True

        def symbol_info(self, s):
            return NS(digits=2, trade_tick_size=0.01, point=0.01, trade_stops_level=0, trade_contract_size=100)

        def history_deals_get(self, position=None):
            return self.deals.get(position, ())

        def order_send(self, req):
            self.n += 1
            if req["action"] == self.TRADE_ACTION_PENDING:
                self.os.append(NS(ticket=self.n, type=req["type"], price_open=req["price"], volume_current=req["volume"],
                                  magic=req["magic"], symbol=req["symbol"]))
            if req["action"] == self.TRADE_ACTION_REMOVE:
                self.os = [o for o in self.os if o.ticket != req["order"]]
            return NS(retcode=10009, order=self.n)

        def account_info(self):
            return NS(login=5, server="Deriv-Demo", balance=1000.0, equity=1000.0)
    m = M()

    async def run(fn):
        return fn(m)

    async def call(name, *a, **kw):
        return getattr(m, name)(*a, **kw)

    async def status(*a, **kw):
        return {"connected": True, "main_account": False}
    for mod in (SE.T, B.T):
        monkeypatch.setattr(mod, "run", run)
        monkeypatch.setattr(mod, "call", call)
    monkeypatch.setattr(SE.T, "status", status)
    from backend.news import engine as NE
    ne = NE.NewsEngine()
    ne.next_release = {"key": "x", "title": "far", "time": "2099-01-01T00:00:00+00:00", "t_place": "2099-01-01T00:00:00+00:00"}
    monkeypatch.setattr(NE, "news_engine", ne)
    eng = SE.ScalperEngine()
    r = _rules(live=True, pause_on_hand_close=True)
    row = NS(user_id="u1")

    async def go():
        await eng.step((row, r))                           # lays both sides on the account
        assert len(m.os) == 6 and all(o.magic == B.MAGIC for o in m.os)
        o = m.os.pop(0)                                    # a buy stop fills ...
        m.ps.append(NS(ticket=o.ticket, type=0, price_open=101.2, volume=0.01, sl=99.2, profit=0.0, magic=B.MAGIC,
                       symbol="XAUUSD", time=1_800_000_000))
        await eng.step((row, r))
        m.ps.clear()                                       # ... and is closed on the phone
        m.deals[o.ticket] = (NS(entry=0, reason=3, profit=0.0, commission=0.0, swap=0.0, fee=0.0, price=101.2, time=1_800_000_000),
                             NS(entry=1, reason=1, profit=-0.5, commission=0.0, swap=0.0, fee=0.0, price=101.15, time=1_800_000_060))
        await eng.step((row, r))
        await eng.step((row, r))
        paused = (eng.state, len(m.os))
        eng.resume()
        await eng.step((row, r))
        return paused
    paused = asyncio.run(go())
    assert paused == ("paused", 0)
    assert len(m.os) == 6                                  # laid again after Resume
    from backend.scalper.models import ScalperTrade
    from sqlalchemy import select

    async def rows():
        async with db() as s:
            return (await s.execute(select(ScalperTrade))).scalars().all()
    t = asyncio.run(rows())
    assert len(t) == 1 and t[0].reason == "hand" and t[0].mode == "live" and t[0].pnl == -0.5


def test_presets_are_valid_and_synthetics_skip_the_news_calendar():
    for k, p in R.PRESETS.items():
        r = R.merge(p["rules"])
        assert R.validate(r) == [], k
        assert r["symbol"] == p["rules"]["symbol"]
    assert R.is_synthetic("Volatility 10 (1s) Index") and R.is_synthetic("Jump 50 Index") and R.is_synthetic("Multi Step 4 Index")
    assert not R.is_synthetic("XAUUSD") and not R.is_synthetic("US Tech 100")
    assert R.calendar_aside(R.merge({"symbol": "XAUUSD"})) and not R.calendar_aside(R.merge({"symbol": "Volatility 25 Index"}))
    assert R.calendar_aside(R.merge({"symbol": "Volatility 25 Index", "news_aside": "on"}))
    assert not R.calendar_aside(R.merge({"symbol": "XAUUSD", "news_aside": "off"}))
    assert R.validate(R.merge({"news_aside": "maybe"})) and R.validate(R.merge({"relay_hours": -1}))


def test_relay_moves_the_unfilled_grid_to_the_price(monkeypatch, db):
    from backend.scalper import engine as SE

    px = [100.0, 100.5, 100.5, 100.5]
    eng, _ = _engine(monkeypatch, px)
    clock = {"t": 1_000_000 * 3600.0 + 60}
    monkeypatch.setattr(SE.time, "time", lambda: clock["t"])
    r = _rules(relay_hours=1)

    async def go():
        await eng.step((NS(user_id="u1"), r))            # lays both sides around 100.1
        await eng.step((NS(user_id="u1"), r))            # nothing filled, same hour: nothing new
        clock["t"] += 3600                               # the next hour: the unfilled grids move to the price
        await eng.step((NS(user_id="u1"), r))
        await eng.step((NS(user_id="u1"), r))
    asyncio.run(go())
    lays = [x["what"] for x in eng.log if x["what"].startswith("laid")]
    assert len(lays) == 4 and lays[2].endswith("from 100.60") and lays[3].endswith("from 100.60")
    assert sum(1 for x in eng.log if x["what"].startswith("re-lay")) == 2
    assert len(eng.broker.ords) == 6


def test_synthetic_keeps_trading_through_us_news(monkeypatch, db):
    from backend.news import calendar

    async def upcoming(*a, **kw):
        return [{"time": datetime.now(UTC).isoformat(), "title": "CPI", "kind": "CPI"}]
    monkeypatch.setattr(calendar, "upcoming", upcoming)
    for sym, aside in (("XAUUSD", True), ("Volatility 25 Index", False)):
        eng, ne = _engine(monkeypatch, [100.0])
        ne.next_release = None                           # News Trading off: the calendar decides
        asyncio.run(eng.step((NS(user_id="u1"), _rules(symbol=sym))))
        assert (eng.state == "paused" and "CPI" in eng.reason) is aside, sym
        assert bool(eng.broker.ords) is (not aside)


def test_sim_relay_keeps_a_drifting_market_trading():
    from backend.scalper import sim

    # the price creeps up 0.4 an hour for two days: the sell grid is left behind, the buy grid fills slowly
    t = [i * 60.0 for i in range(48 * 60)]
    mid = [100.0 + 0.4 * (x / 3600.0) + (0.6 if (i // 7) % 2 else -0.6) for i, x in enumerate(t)]
    bid = [m - 0.05 for m in mid]
    ask = [m + 0.05 for m in mid]
    base = _rules(levels=3, step=2.0, first_offset=2.4, initial_sl=4.0, trail_distance=4.0)
    a = sim.simulate(t, bid, ask, base, 1000.0, 1.0)
    b = sim.simulate(t, bid, ask, dict(base, relay_hours=6), 1000.0, 1.0)
    assert b["grids"] > a["grids"]
