"""Tap-to-trade tickets (backend/wickwall/tickets.py, tg_trade.py) and the smart exit rules."""
import asyncio
import time

import pytest


def test_freshness_rules():
    from backend.wickwall.tickets import freshness
    now = 1_000_000
    # BUY at 100, stop 98 (risk 2): fine at 100.5, refused once price ran past +0.5R, refused through the stop
    assert freshness("BUY", 100.0, 98.0, 100.5, now + 60, now) == (True, None)
    ok, why = freshness("BUY", 100.0, 98.0, 101.2, now + 60, now)
    assert not ok and "past the signal" in why
    ok, why = freshness("BUY", 100.0, 98.0, 97.9, now + 60, now)
    assert not ok and "stop" in why
    # SELL mirror
    assert freshness("SELL", 100.0, 102.0, 99.4, now + 60, now)[0]
    assert not freshness("SELL", 100.0, 102.0, 98.8, now + 60, now)[0]
    assert not freshness("SELL", 100.0, 102.0, 102.1, now + 60, now)[0]
    # a pullback against the trade (still above the stop) is a better price, not a reason to refuse
    assert freshness("BUY", 100.0, 98.0, 99.0, now + 60, now)[0]
    # expiry, and no live price (the order path checks the stop itself)
    assert freshness("BUY", 100.0, 98.0, 100.0, now - 1, now) == (False, "this setup has expired")
    assert freshness("BUY", 100.0, 98.0, None, now + 60, now) == (True, None)


def test_smart_exit_rules():
    from backend.wickwall.tickets import closes_on, smart_be_due
    assert smart_be_due("BUY", 100.0, 2.0, 102.0) and not smart_be_due("BUY", 100.0, 2.0, 101.9)
    assert smart_be_due("SELL", 100.0, 2.0, 98.0) and not smart_be_due("SELL", 100.0, 2.0, 99.0)
    assert not smart_be_due("BUY", 100.0, None, 150.0)
    assert closes_on("BUY", "SELL") and closes_on("SELL", "BUY") and not closes_on("BUY", "BUY")


def test_lots_and_defaults():
    from backend.wickwall.tickets import DEFAULT_EXIT, default_exit, lot_choices, saved_lots
    assert lot_choices(0.2) == [0.1, 0.2, 0.4]
    assert lot_choices(None) == [0.05, 0.1, 0.2]
    assert lot_choices(0.01) == [0.01, 0.02]                     # half of the minimum is the minimum: no duplicate
    assert saved_lots({"values": {"lots:XAUUSD": "0.3", "lots": 0.1}, "ts": 1}, "XAUUSD") == 0.3
    assert saved_lots({"values": {"lots": 0.1}}, "US Tech 100") == 0.1
    assert saved_lots(None, "XAUUSD") is None
    assert default_exit("XAUUSD") == DEFAULT_EXIT["XAUUSD"] == ("zone", 1)
    assert default_exit("US Tech 100") == ("smart", 1) and default_exit("EURUSD") == ("plan", 2)


def test_telegram_buttons_and_parsing():
    from backend.wickwall.tg_trade import confirm_buttons, parse, parse_lots, ticket_buttons
    tok = "A" * 16
    rows = ticket_buttons(tok, "BUY", [0.05, 0.1, 0.2]) + confirm_buttons(tok, 0.1)
    for row in rows:
        for b in row:
            assert len(b["callback_data"].encode()) <= 64        # Telegram's limit
    assert parse(f"tt|{tok}|0.1") == ("tt", tok, 0.1)
    assert parse(f"tx|{tok}") == ("tx", tok, None)
    assert parse("tt|x|-1") is None and parse("tt|x|abc") is None and parse("join:1") is None
    assert parse_lots("0.15") == 0.15 and parse_lots("0,2 lots") == 0.2 and parse_lots("buy 1") is None
    assert parse_lots("0") is None


def test_routes_are_registered():
    from backend.api.routes.wickwall import router
    paths = {r.path for r in router.routes}
    assert {"/api/wickwall/tickets/{token}", "/api/wickwall/tickets/{token}/fire", "/api/wickwall/tickets/{token}/skip"} <= paths


@pytest.fixture
def db(monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import backend.data.database as DBM
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(DBM, "async_session", sf)

    async def setup():
        from backend.data.database import Base
        import backend.wickwall.models  # noqa: F401
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
    asyncio.run(setup())
    return sf


def _stub_market(monkeypatch, price):
    from backend.wickwall import live as L

    async def tick(sym):
        return {"bid": price, "ask": price}
    monkeypatch.setattr(L, "tick", tick)


def test_ticket_fires_once_through_the_order_path(db, monkeypatch):
    from backend.api.routes import wickwall as R
    from backend.wickwall import tickets as TK
    _stub_market(monkeypatch, 3700.4)
    calls = []

    async def place_order(user_id, body):
        calls.append((user_id, body))
        return {"ok": True, "tickets": [55], "legs": [], "warnings": []}
    monkeypatch.setattr(R, "place_order", place_order)

    async def run():
        tok = await TK.create("u1", "XAUUSD", {"side": "BUY", "grade": "A", "entry": 3700.0, "sl": 3695.0, "tp1": 3702.5, "tp2": 3712.0})
        assert tok and len(tok) == 16
        assert (await TK.fire(tok, 0.0, "u1"))["ok"] is False                  # lots must be > 0
        assert (await TK.fire(tok, 0.1, "someone-else"))["error"] == "no such setup"
        out = await TK.fire(tok, 0.1, "u1", via="telegram")
        assert out["ok"] and out["exit_mode"] == "zone" and out["n_tps"] == 1    # gold's tested default
        uid, body = calls[0]
        assert uid == "u1" and body.symbol == "XAUUSD" and body.side == "BUY" and body.sl == 3695.0 and body.lots == 0.1
        assert body.exit_mode == "zone" and "Tap-to-trade from telegram" in body.entry_reason
        again = await TK.fire(tok, 0.1, "u1")
        assert not again["ok"] and "already fired" in again["error"] and len(calls) == 1   # never twice
        t = await TK.get(tok)
        assert t.status == "fired" and t.fired_from == "telegram" and t.result["tickets"] == [55]
    asyncio.run(run())


def test_refused_order_reopens_the_ticket(db, monkeypatch):
    from fastapi import HTTPException

    from backend.api.routes import wickwall as R
    from backend.wickwall import tickets as TK
    _stub_market(monkeypatch, 3700.0)

    async def refused(user_id, body):
        raise HTTPException(423, "Your rules say no trade now: 2 losses today")
    monkeypatch.setattr(R, "place_order", refused)

    async def run():
        tok = await TK.create("u1", "XAUUSD", {"side": "BUY", "entry": 3700.0, "sl": 3695.0})
        out = await TK.fire(tok, 0.1, "u1")
        assert not out["ok"] and "rules" in out["error"]
        assert (await TK.get(tok)).status == "open"
    asyncio.run(run())


def test_stale_and_expired_tickets_are_refused(db, monkeypatch):
    from backend.api.routes import wickwall as R
    from backend.wickwall import tickets as TK

    async def never(user_id, body):
        raise AssertionError("must not place")
    monkeypatch.setattr(R, "place_order", never)

    async def run():
        _stub_market(monkeypatch, 3704.0)        # ran +0.8R past a 3700 entry with a 5-point stop
        tok = await TK.create("u1", "XAUUSD", {"side": "BUY", "entry": 3700.0, "sl": 3695.0})
        out = await TK.fire(tok, 0.1, "u1")
        assert not out["ok"] and "past the signal" in out["error"]
        _stub_market(monkeypatch, 3700.0)
        t = await TK.get(tok)
        from backend.data.database import async_session
        async with async_session() as s:
            row = await s.get(type(t), t.id)
            row.expires_at = int(time.time()) - 1
            await s.commit()
        out = await TK.fire(tok, 0.1, "u1")
        assert out["error"] == "this setup has expired" and (await TK.get(tok)).status == "expired"
        assert await TK.skip(tok) is False      # nothing to skip any more
    asyncio.run(run())


def test_telegram_flow_confirms_before_placing(db, monkeypatch):
    from backend.wickwall import tickets as TK
    from backend.wickwall.tg_trade import TapTradeBot
    import backend.services.telegram as T
    _stub_market(monkeypatch, 3700.0)

    class TG:
        configured = True
        bot_token = "alerts-token"
        chat_ids = ["42"]
    monkeypatch.setattr(T, "telegram_service", TG())
    fired = []

    async def fake_fire(token, lots, user_id=None, n_tps=None, exit_mode=None, via="site"):
        fired.append((token, lots, via))
        return {"ok": True, "tickets": [7], "exit_mode": "zone", "warnings": []}

    class API:
        token = "alerts-token"

        def __init__(self):
            self.log = []

        async def answer_callback(self, cid, text=""):
            self.log.append(("answer", text))

        async def edit(self, chat, mid, text, buttons=None):
            self.log.append(("edit", text, buttons))

        async def send(self, chat, text, reply_to=None, buttons=None, silent=False):
            self.log.append(("send", text, buttons))

    async def run():
        tok = await TK.create("u1", "XAUUSD", {"side": "SELL", "entry": 3700.0, "sl": 3705.0})
        bot = TapTradeBot()
        bot.api = API()
        monkeypatch.setattr(TK, "fire", fake_fire)
        msg = {"message_id": 5, "chat": {"id": 42}, "text": "WICKWALL A: Gold SELL"}
        await bot.on_callback({"id": "1", "data": f"tt|{tok}|0.2", "message": msg})
        assert not fired and "Confirm" in bot.api.log[-1][1]                  # a lot button only asks to confirm
        await bot.on_callback({"id": "2", "data": f"tc|{tok}|0.2", "message": msg})
        assert fired == [(tok, 0.2, "telegram")] and "placed" in bot.api.log[-1][1]
        # another chat cannot use the buttons
        await bot.on_callback({"id": "3", "data": f"tc|{tok}|0.2", "message": {"message_id": 6, "chat": {"id": 99}}})
        assert len(fired) == 1 and bot.api.log[-1] == ("answer", "Not allowed from this chat.")
        # other lots: typed reply, then a confirm card
        await bot.on_callback({"id": "4", "data": f"to|{tok}", "message": msg})
        await bot.on_message({"chat": {"id": 42}, "text": "0.15"})
        assert bot.api.log[-1][0] == "send" and "0.15 lots" in bot.api.log[-1][1] and len(fired) == 1
    asyncio.run(run())
