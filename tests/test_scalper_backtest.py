"""Scalper simulator, the scalper/news backtest on one balance, and the close buttons."""
import asyncio
from types import SimpleNamespace as NS

import numpy as np
import pytest

from backend.scalper import rules as R
from backend.scalper import sim

DAY = 1_790_000_000 - (1_790_000_000 % 86400)        # a UTC midnight


def RR(**kw):
    return R.merge(dict({"levels": 3, "step": 1.0, "first_offset": 1.0, "initial_sl": 2.0, "trail_distance": 2.0,
                         "trail_start": 0.0, "trail_step": 0.1, "session_start_utc": 0, "session_end_utc": 0,
                         "max_spread": 1.0, "daily_loss_pct": 0}, **kw))


def path(mids, t0=DAY + 13 * 3600, dt=1.0, spread=0.2):
    t = np.array([t0 + i * dt for i in range(len(mids))])
    m = np.array(mids, float)
    return t, m - spread / 2, m + spread / 2


def test_trend_up_makes_money_with_trailing_stops():
    t, b, a = path([100 + 0.05 * i for i in range(400)] + [120 - 0.05 * i for i in range(200)])
    res = sim.simulate(t, b, a, RR(), 500, 100, 0.0)
    assert res["trades"] and sum(x[5] for x in res["trades"]) > 0
    assert {x[6] for x in res["trades"]} <= {"trail", "stop", "end"}


def test_reopen_relays_only_the_taken_out_side():
    t, b, a = path([100] * 5 + [100 + 0.25 * i for i in range(40)] + [110 - 0.25 * i for i in range(12)] + [107] * 20)
    res = sim.simulate(t, b, a, RR(), 500, 100, 0.0)
    assert all(x[2] == 0 for x in res["trades"])          # only buys filled: the sells were left where they were
    assert res["grids"] >= 3                               # both sides first, then the buy side again


def test_news_pause_closes_everything_and_lays_nothing():
    t, b, a = path([100 + 0.05 * i for i in range(300)])
    res = sim.simulate(t, b, a, RR(), 500, 100, 0.0, pauses=[(t[100], t[200])])
    news = [x for x in res["trades"] if x[6] == "news"]
    assert news and all(abs(x[1] - t[100]) < 1e-6 for x in news)
    assert not any(t[100] < x[0] < t[200] for x in res["trades"])      # nothing opened during the pause


def test_session_daily_limit_and_ruin():
    # outside the session nothing is laid
    t, b, a = path([100 + 0.05 * i for i in range(300)], t0=DAY + 3 * 3600)
    assert not sim.simulate(t, b, a, RR(session_start_utc=12, session_end_utc=21), 500, 100)["trades"]
    # a straight fall through big buys: the daily limit stops the day
    mids = [100] * 3 + [100 + 0.5 * i for i in range(8)] + [104 - 0.5 * i for i in range(60)]
    t, b, a = path(mids)
    lim = sim.simulate(t, b, a, RR(levels=5, initial_sl=50, trail_distance=50, trail_start=99, daily_loss_pct=10),
                       100, 100, 0.0, None, 0.1)
    assert any(x[6] == "daily limit" for x in lim["trades"])
    blown = sim.simulate(t, b, a, RR(levels=5, initial_sl=50, trail_distance=50, trail_start=99), 10, 100, 0.0, None, 0.1)
    assert blown["blown_at"] is not None and blown["end_balance"] <= 0


def test_stats_and_combine_resize_news_with_the_balance():
    from backend.scalper import backtest as SB

    st = sim.stats([(DAY + 10, 10.0), (DAY + 20, -5.0), (DAY + 86400 + 5, 20.0)], 100)
    assert st["net"] == 25 and st["max_dd"] == 5 and st["trades"] == 3 and st["profit_factor"] == 6.0
    inst = {"sizing": "risk", "risk_pct": 50, "levels": 2, "ladder": "flat", "initial_sl": 2.0, "custom_lots": []}
    spec = {"contract": 100.0, "vol_min": 0.01, "vol_step": 0.01, "vol_max": 100}
    from backend.news import backtest as NB
    b0 = NB._base(inst, 1000, spec, 1)                    # the base lot at the starting balance
    rel = [{"t_end": DAY + 100, "parts": [{"pnl": 100.0, "worst": -20.0, "base": b0, "_inst": inst, "_spec": spec}]},
           {"t_end": DAY + 200, "parts": [{"pnl": 100.0, "worst": -20.0, "base": b0, "_inst": inst, "_spec": spec}]}]
    fixed = SB.combine([], rel, 1000, {"sizing": "fixed"})
    grown = SB.combine([], rel, 1000, {"sizing": "risk", "risk_pct": 50})
    assert fixed["net"] == 200 and grown["net"] >= 200     # the second release is sized from the (bigger) balance


def test_backtest_run_together(monkeypatch, tmp_path):
    """Scalper and news on one balance, ticks and specs stubbed."""
    from backend.news import backtest as NB
    from backend.news import calendar as C
    from backend.scalper import backtest as SB

    monkeypatch.setattr(SB, "OUT_DIR", tmp_path)
    rel_t = DAY + 14 * 3600
    monkeypatch.setattr(C, "past", lambda kinds=None: [{"kind": "CPI", "title": "CPI m/m", "key": "CPI:x",
                                                         "time": __import__("datetime").datetime.fromtimestamp(rel_t, __import__("datetime").timezone.utc).isoformat(),
                                                         "source": "history"}])

    async def spec(sym):
        return {"contract": 100.0, "vol_min": 0.01, "vol_step": 0.01, "vol_max": 100.0}

    async def nticks(sym, rel, after):
        return [(rel_t - 600 + i * 15, 100.0, 100.16) for i in range(40)] + [(rel_t + k * 15, 100 + min(30, k * 2), 100.3 + min(30, k * 2)) for k in range(100)]
    t, b, a = path([100 + 0.02 * i for i in range(20000)], t0=DAY + 12 * 3600)

    async def ticks(sym, s, e, thr, progress=None):
        return t, b, a
    monkeypatch.setattr(NB, "spec_of", spec)
    monkeypatch.setattr(NB, "ticks_for", nticks)
    monkeypatch.setattr(SB, "ticks", ticks)
    from datetime import datetime, timezone
    s, e = datetime.fromtimestamp(DAY, timezone.utc), datetime.fromtimestamp(DAY + 86399, timezone.utc)
    res = asyncio.run(SB.run("u1", RR(), {"instruments": [{"symbol": "XAUUSD", "enabled": True}], "events": ["ALL"],
                                          "trail_start": 0.0}, s, e, 1000, "together"))
    assert res["news"]["trades"] == 1 and res["scalper"]["trades"] > 0 and res["together"]["trades"] > 1
    assert res["together"]["paused_releases"] == 1
    assert abs(res["together"]["scalper_part"] + res["together"]["news_part"] - res["together"]["net"]) < 0.02
    rid = SB.save("u1", res)
    assert SB.load("u1", rid)["id"] == rid and SB.listing("u1")[0]["id"] == rid and SB.delete("u1", rid)


# ── the close buttons ────────────────────────────────────────────────────────
class _MT5:
    TRADE_ACTION_DEAL, TRADE_ACTION_REMOVE, ORDER_TYPE_BUY, ORDER_TYPE_SELL = 1, 8, 0, 1
    ORDER_FILLING_IOC, ORDER_FILLING_FOK, ORDER_FILLING_RETURN, ORDER_TIME_GTC = 1, 0, 2, 0

    def __init__(self):
        self.ps = [NS(ticket=1, magic=7_700_005, type=0, profit=12.0, volume=0.1, symbol="XAUUSD", price_open=1, sl=0, price_current=2, swap=0, time=1),
                   NS(ticket=2, magic=7_700_005, type=1, profit=-4.0, volume=0.1, symbol="XAUUSD", price_open=1, sl=0, price_current=2, swap=0, time=1),
                   NS(ticket=3, magic=7_800_001, type=0, profit=3.0, volume=0.01, symbol="XAUUSD", price_open=1, sl=0, price_current=2, swap=0, time=1),
                   NS(ticket=4, magic=0, type=0, profit=-9.0, volume=0.01, symbol="XAUUSD", price_open=1, sl=0, price_current=2, swap=0, time=1)]
        self.os = [NS(ticket=50, magic=7_700_005, symbol="XAUUSD"), NS(ticket=51, magic=7_800_001, symbol="XAUUSD")]
        self.sent = []

    def positions_get(self):
        return tuple(self.ps)

    def orders_get(self):
        return tuple(self.os)

    def last_error(self):
        return (1, "ok")

    def symbol_info_tick(self, s):
        return NS(bid=100.0, ask=100.2)

    def order_send(self, req):
        self.sent.append(req)
        if req["action"] == self.TRADE_ACTION_DEAL:
            self.ps = [p for p in self.ps if p.ticket != req["position"]]
        return NS(retcode=10009, comment="done")


@pytest.mark.parametrize("scope,which,closed,left", [
    ("news", "all", 2, {3, 4}), ("news", "profit", 1, {2, 3, 4}), ("bots", "loss", 1, {1, 3, 4}),
    ("account", "all", 4, set()), ("scalper", "buy", 1, {1, 2, 4})])
def test_close_buttons(monkeypatch, scope, which, closed, left):
    from backend.news import closer
    from backend.news import terminal as T

    m = _MT5()

    async def run(fn):
        return fn(m)
    monkeypatch.setattr(T, "run", run)
    res = asyncio.run(closer.close(scope, which, cancel_orders=True))
    assert res["closed"] == closed and res["ok"] and {p.ticket for p in m.ps} == left
    deals = [x for x in m.sent if x["action"] == m.TRADE_ACTION_DEAL]
    assert all(x["comment"] == closer.COMMENT for x in deals)
    if scope == "news" and which == "all":
        assert [x["position"] for x in deals] == [1, 2]   # most profitable first
        assert res["orders_removed"] == 1
    assert closer.is_user_close("AE_USER close") and not closer.is_user_close("[sl 1.2]")


def test_news_engine_counts_a_platform_close_as_a_hand_close(monkeypatch):
    from backend.news import engine as E

    deals = (NS(entry=0, reason=3, profit=0.0, commission=0, swap=0, fee=0, price=1.0, comment="AE_NEWS FOMC"),
             NS(entry=1, reason=3, profit=5.0, commission=0, swap=0, fee=0, price=2.0, comment="AE_USER close"))

    async def run(fn):
        return fn(NS(history_deals_get=lambda position=None: deals))
    monkeypatch.setattr(E.T, "run", run)
    got = asyncio.run(E.NewsEngine()._closed_how([9]))
    assert got[9]["reason"] == 0 and got[9]["net"] == 5.0


def test_paper_scalper_close_buttons():
    from backend.scalper.broker import PaperBroker
    from backend.scalper.engine import ScalperEngine

    eng = ScalperEngine()
    b = PaperBroker(100)

    async def go():
        await b.place("XAUUSD", [("B", 100.5, 0.01), ("S", 99.5, 0.01)], 2.0, {})
        await b.on_tick(100.6, 100.8)                       # buy fills
        await b.on_tick(99.3, 99.4)                         # sell fills (buy now losing)
        await b.on_tick(99.0, 99.1)                         # the sell is in profit
        eng.broker = b
        return await eng.close_positions("profit")
    res = asyncio.run(go())
    assert res["closed"] == 1 and len(b.pos) == 1
    c = b.take_closed()
    assert c[0]["reason"] == "hand"


def test_portfolio_report_gets_news_and_scalper_trades(monkeypatch, tmp_path):
    from datetime import datetime, timezone

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import backend.data.database as Dm
    from backend.backtester import portfolio_report_run as PR
    from backend.backtester.portfolio_money import build
    from backend.data.models import Base
    from backend.news import backtest as NB
    from backend.news import calendar as C
    import backend.news.models  # noqa: F401
    import backend.scalper.models  # noqa: F401
    from backend.scalper import backtest as SB

    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path.as_posix()}/p.db")

    async def mk():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
    asyncio.run(mk())
    monkeypatch.setattr(Dm, "async_session", async_sessionmaker(eng, expire_on_commit=False))
    rel_t = DAY + 14 * 3600
    monkeypatch.setattr(C, "past", lambda kinds=None: [{"kind": "CPI", "title": "CPI m/m", "key": "CPI:x", "source": "history",
                                                         "time": datetime.fromtimestamp(rel_t, timezone.utc).isoformat()}])

    async def spec(sym):
        return {"contract": 100.0, "vol_min": 0.01, "vol_step": 0.01, "vol_max": 100.0}

    async def nticks(sym, rel, after):
        return [(rel_t - 600 + i * 15, 100.0, 100.16) for i in range(40)] + [(rel_t + k * 15, 100 + min(30, k * 2), 100.3 + min(30, k * 2)) for k in range(100)]
    t, b, a = path([100 + 0.02 * i for i in range(20000)], t0=DAY + 12 * 3600)

    async def ticks(sym, s, e, thr, progress=None):
        return t, b, a
    monkeypatch.setattr(NB, "spec_of", spec)
    monkeypatch.setattr(NB, "ticks_for", nticks)
    monkeypatch.setattr(SB, "ticks", ticks)
    s, e = datetime.fromtimestamp(DAY, timezone.utc), datetime.fromtimestamp(DAY + 86399, timezone.utc)
    trades, risk_of, info = asyncio.run(PR.news_and_scalper("u1", s, e, 1000, True, True))
    kinds = {x["kind"] for x in trades}
    assert kinds == {"News", "Scalper"} and set(risk_of) == {"NEWS | XAUUSD", "SCALPER | XAUUSD"}
    assert info["scalper"]["stands_aside_for_news"] and info["news"]["releases"] == 1
    m = build(trades, risk_of, {}, 1000, s, e, mc_runs=50)
    assert {"news", "scalper", "news_scalper"} <= set(m["books"]) and m["views"]["fixed"]["end"] > 0


def test_adverts_with_links_are_not_signals():
    from backend.copytrade.backtest import messages_to_signals
    from backend.copytrade.parser import has_link, parse_message

    ad = "XAUUSD BUY NOW 2650\nSL 2640\nTP 2670\nJoin our VIP: t.me/+AbCdEf123"
    real = "XAUUSD BUY NOW 2650\nSL 2640\nTP 2670"
    assert parse_message(ad).kind == "OPEN" and has_link(ad) and not has_link(real)
    assert has_link("𝐁𝐔𝐘 https://example.com") and has_link("telegram.me/x") and not has_link("TP1 2670 hit")
    msgs = [{"id": 1, "date": "2026-12-10T08:00:00+00:00", "text": ad}, {"id": 2, "date": "2026-12-10T09:00:00+00:00", "text": real}]
    assert [s.msg_id for s in messages_to_signals(msgs)] == [2]
    assert len(messages_to_signals(msgs, skip_links=False)) == 2
