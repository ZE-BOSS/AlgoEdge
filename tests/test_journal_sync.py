"""Every bot's trades in the Journal: copy trading (main account), news trading and the scalper (news account)."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from types import ModuleType, SimpleNamespace as NS

import pytest

from backend.services import journal_sync as J

UTC = timezone.utc
T0 = int(datetime.now(UTC).timestamp()) - 3600


def D(pos, entry, magic, typ, price, t, vol=0.01, profit=0.0, reason=3, comment="", symbol="XAUUSD"):
    return NS(position_id=pos, entry=entry, magic=magic, type=typ, price=price, time=t, volume=vol, profit=profit,
              commission=0.0, swap=0.0, fee=0.0, reason=reason, comment=comment, symbol=symbol)


def test_sources_and_closed_positions():
    assert [J.source_of(x) for x in ("COPY · Gold VIP", "NEWS · FOMC", "SCALPER", "MANUAL_OFFLINE", "DriftJump_v1")] == \
        ["copy", "news", "scalper", "manual", "strategy"]
    deals = [D(1, 0, 7701, 0, 100.0, T0), D(1, 1, 7701, 1, 101.0, T0 + 60, profit=1.0, reason=5),
             D(2, 0, 7701, 0, 100.0, T0, vol=0.02), D(2, 1, 7701, 1, 101.0, T0 + 60, vol=0.01, profit=1.0),   # half open
             D(3, 0, 1011, 0, 100.0, T0), D(3, 1, 1011, 1, 99.0, T0 + 60, profit=-1.0)]                      # a strategy's
    got = J.closed_positions(deals, lambda m: m == 7701)
    assert list(got) == [1] and got[1]["net"] == 1.0 and got[1]["side"] == "BUY" and got[1]["reason"] == 5


@pytest.fixture
def db(monkeypatch, tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import backend.data.database as Dm
    from backend.data.models import Base
    import backend.copytrade.models  # noqa: F401
    import backend.news.models  # noqa: F401
    import backend.scalper.models  # noqa: F401

    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path.as_posix()}/j.db")

    async def mk():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
    asyncio.run(mk())
    sess = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(Dm, "async_session", sess)
    return sess


def _trades(db):
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from backend.data.models import Trade

    async def go():
        async with db() as s:
            return (await s.execute(select(Trade).options(selectinload(Trade.positions)).order_by(Trade.id))).scalars().all()
    return asyncio.run(go())


def test_copy_trades_reach_the_journal_once_per_signal(monkeypatch, db):
    from backend.copytrade.models import CopyTradeChannel, CopyTradeOrder, CopyTradeSettings

    async def seed():
        async with db() as s:
            s.add(CopyTradeSettings(user_id="u1", rules={}))
            s.add(CopyTradeChannel(id=5, user_id="u1", chat_id=-100, title="GOLD VIP"))
            for tk, leg, st in ((11, 1, "CLOSED"), (12, 2, "CLOSED"), (21, 1, "CLOSED"), (22, 2, "OPEN")):
                s.add(CopyTradeOrder(user_id="u1", signal_id=100 if tk < 20 else 200, channel_id=5, leg=leg, ticket=tk,
                                     symbol="XAUUSD", side="BUY", status=st))
            await s.commit()
    asyncio.run(seed())
    deals = [D(11, 0, 7701, 0, 100.0, T0), D(11, 1, 7701, 1, 102.0, T0 + 60, profit=2.0, reason=5),
             D(12, 0, 7701, 0, 100.0, T0), D(12, 1, 7701, 1, 103.0, T0 + 90, profit=3.0, reason=4),
             D(21, 0, 7701, 0, 100.0, T0), D(21, 1, 7701, 1, 99.0, T0 + 60, profit=-1.0, reason=4)]
    fake = ModuleType("MetaTrader5")
    fake.history_deals_get = lambda a, b: tuple(deals)
    fake.account_info = lambda: NS(login=999)
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake)
    import backend.mt5.executor as ex

    async def run_mt5(fn, *a, **kw):
        return fn(*a, **kw)
    monkeypatch.setattr(ex, "run_mt5", run_mt5)
    assert asyncio.run(J.sync_copy(7)) == 1                 # signal 200 still has an open leg: not yet
    assert asyncio.run(J.sync_copy(7)) == 0                 # never twice
    t = _trades(db)
    assert len(t) == 1 and t[0].strategy_id == "COPY · GOLD VIP" and t[0].pnl == 5.0 and t[0].status == "CLOSED"
    assert t[0].mt5_account == 999 and sorted(p.mt5_ticket for p in t[0].positions) == [11, 12]
    assert t[0].exit_reason == "TRAIL" and t[0].balance_before is None


def test_news_and_scalper_reach_the_journal(monkeypatch, db):
    from backend.news import engine as NE
    from backend.news import terminal as T
    from backend.news.models import NewsRun, NewsSettings
    from backend.scalper.broker import MAGIC as SCALP

    now = int(datetime.now(UTC).timestamp())

    async def seed():
        async with db() as s:
            s.add(NewsSettings(user_id="u1", enabled=True, rules={}))
            s.add(NewsRun(id=3, user_id="u1", event_key="FOMC:x", kind="FOMC", title="Federal Funds Rate",
                          release_time=datetime.now(UTC) - timedelta(hours=1), mode="live", status="done",
                          symbol="XAUUSD", rules={}, log=[], orders=[]))
            await s.commit()
    asyncio.run(seed())
    m = NE.magic_for(3)
    deals = [D(31, 0, m, 1, 100.0, T0, comment="AE_NEWS FOMC"), D(31, 1, m, 0, 95.0, T0 + 60, profit=5.0, reason=4),
             D(32, 0, m, 1, 99.7, T0, comment="AE_NEWS FOMC"), D(32, 1, m, 0, 95.2, T0 + 61, profit=4.5, reason=3),
             D(41, 0, SCALP, 0, 100.0, now - 900), D(41, 1, SCALP, 1, 101.0, now - 600, profit=1.0, reason=4),
             D(42, 0, SCALP, 0, 101.0, now - 890), D(42, 1, SCALP, 1, 101.0, now - 590, profit=0.0, reason=4),
             D(43, 0, SCALP, 1, 100.0, now - 100), D(43, 1, SCALP, 0, 99.0, now - 30, profit=1.0, reason=4)]   # too fresh

    class M:
        def history_deals_get(self, a, b):
            return tuple(deals)

        def positions_get(self):
            return ()

        def account_info(self):
            return NS(login=777)

    async def run(fn):
        return fn(M())
    monkeypatch.setattr(T, "run", run)
    monkeypatch.setattr(T, "configured", lambda: True)
    monkeypatch.setattr(NE, "news_engine", NE.NewsEngine())
    got = asyncio.run(J.sync_news_account(7))
    assert got == {"news": 1, "scalper": 1}
    t = _trades(db)
    news = [x for x in t if x.strategy_id.startswith("NEWS")][0]
    assert news.strategy_id == "NEWS · FOMC" and news.direction == "SELL" and news.pnl == 9.5 and news.mt5_account == 777
    assert news.exit_reason == "BOT" and len(news.positions) == 2
    sc = [x for x in t if x.strategy_id == "SCALPER"][0]
    assert sc.pnl == 1.0 and len(sc.positions) == 2
    assert asyncio.run(J.sync_news_account(7)) == {"news": 0, "scalper": 0}
    # a release in progress: the news terminal is left alone
    ne = NE.NewsEngine()
    ne.active[9] = {"magic": 1}
    monkeypatch.setattr(NE, "news_engine", ne)
    assert asyncio.run(J.sync_news_account(7)) == {"news": 0, "scalper": 0}
