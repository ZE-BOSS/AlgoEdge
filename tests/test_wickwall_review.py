"""Manual Trading, December 14: 1-3 take-profits with your own lot split, the journal's reasons, the daily debrief,
and the tick clock for the live chart."""
import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.wickwall import orders as O
from backend.wickwall import review as RV
from backend.wickwall import strategy as S


def test_split_weights_runner_takes_the_rest_and_minimum_lot():
    assert O.split_weights(0.10, [0.3, 0.7]) == ([0.03, 0.07], None)
    assert O.split_weights(0.05, [0.25, 0.25, 0.5]) == ([0.01, 0.01, 0.03], None)
    vols, note = O.split_weights(0.01, [0.3, 0.7])
    assert vols == [0.01, 0.01] and "minimum" in note
    assert O.split_n(0.3, 3) == ([0.1, 0.1, 0.1], None)
    assert O.split_lots(0.03) == (0.01, 0.02, None)


LV = {"ok": True, "side": "BUY", "entry": 100.0, "sl": 98.0, "tp1": 101.0, "tp2": 106.0, "risk_price": 2.0}


def test_tp_plan_defaults_follow_the_tested_plans():
    from backend.api.routes.wickwall import _tp_plan
    p = _tp_plan(LV, 2, None, None, 0.10, 0.01, 0.01)
    assert [x["tp"] for x in p["legs"]] == [101.0, 106.0] and [x["lots"] for x in p["legs"]] == [0.03, 0.07]
    p = _tp_plan(LV, 3, None, None, 0.20, 0.01, 0.01)
    assert [x["tp"] for x in p["legs"]] == [101.0, 103.5, 106.0]
    assert [x["lots"] for x in p["legs"]] == [0.05, 0.05, 0.1] and [x["leg"] for x in p["legs"]] == ["tp1", "tp2", "runner"]
    p = _tp_plan(LV, 1, None, None, 0.10, 0.01, 0.01)
    assert p["legs"][0]["tp"] == 106.0 and p["legs"][0]["lots"] == 0.1 and p["legs"][0]["leg"] is None


def test_tp_plan_your_prices_and_lots():
    from backend.api.routes.wickwall import _tp_plan
    # your second target, your TP1 lots; the blank trades share what is left
    p = _tp_plan(LV, 3, [None, 104.0, None], [0.04, None, None], 0.10, 0.01, 0.01)
    assert [x["tp"] for x in p["legs"]] == [101.0, 104.0, 106.0]
    assert p["legs"][0]["lots"] == 0.04 and round(sum(x["lots"] for x in p["legs"]), 8) == 0.1
    assert p["legs"][1]["r"] == 2.0
    # a target on the losing side is refused
    assert _tp_plan(LV, 2, [99.0, None], None, 0.1, 0.01, 0.01)["errors"]
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        _tp_plan(LV, 4, None, None, 0.1, 0.01, 0.01)


def test_outcome_names_for_each_target(monkeypatch):
    from backend.wickwall.engine import target_name
    assert target_name("tp2", 3) == "TP2" and target_name("runner", 3) == "TP3"
    assert target_name("runner", 2) == "TP2" and target_name(None, 1) == "TP"


def test_exit_checks_name_the_target(gold):
    m5 = gold[300]
    t0, t1 = int(m5.t.values[-50]), int(m5.t.values[-10])
    e = float(m5.c.values[-50])
    _, out = RV.exit_checks(gold, "BUY", e, e - 2.0, e + 1.0, e + 6.0, t0, t1, e + 6.0, True, leg="runner",
                            target_name="TP3")
    assert out == "TP3"
    chk, out = RV.exit_checks(gold, "BUY", e, e - 2.0, None, e + 6.0, t0, t1, e - 2.0, False, leg=None,
                              target_name="TP")
    assert out == "SL" and all("TP1" not in c["rule"] for c in chk)      # a one-target trade has no TP1 rule


@pytest.fixture
def gold():
    import numpy as np
    import pandas as pd
    n = 400
    t = 1_765_000_000 + np.arange(n) * 300
    c = 4000 + np.cumsum(np.random.default_rng(1).normal(0, 1, n))
    m5 = pd.DataFrame({"t": t, "o": c, "h": c + 0.5, "l": c - 0.5, "c": c})
    return {300: m5}


def test_tick_clock_offset_from_the_forming_bar():
    from backend.wickwall.ticks import offset_from_bar
    now = 1_765_000_000 + 7 * 60                     # 7 minutes past a 5-minute boundary... in UTC
    utc_bar = now - now % 300
    assert offset_from_bar(utc_bar, now) == 0
    assert offset_from_bar(utc_bar + 7200, now) == 7200        # bars on server time UTC+2
    assert offset_from_bar(utc_bar - 3 * 86400, now) is None   # market closed: the last bar is days old


def _row(i, g, leg, lots, r, **k):
    base = dict(id=i, group_id=g, leg=leg, lots=lots, r_result=r, status="CLOSED", symbol="XAUUSD", side="BUY",
                source="platform", open_time=datetime(2026, 12, 14, 9, tzinfo=UTC),
                close_time=datetime(2026, 12, 14, 10, tzinfo=UTC), entry=100.0, sl=98.0, n_tps=2, grade="A",
                zone=None, confirmations=["Pin bar", "Engulfing"], rules_followed=True, checks=[], exit_review=[],
                tp2=None, outcome="TP1", pnl=5.0, exit_price=101.0, entry_reason=None, exit_reason=None,
                key_confirmation=None, weak_confirmation=None, loss_reason=None, notes=None)
    base.update(k)
    return SimpleNamespace(**base)


def test_debrief_groups_an_order_and_counts_the_day():
    from backend.wickwall import debrief as DB
    rows = [_row(1, 7, "tp1", 0.03, 0.5, entry_reason="clean rejection at the 4H zone"),
            _row(2, 7, "runner", 0.07, 2.0, outcome="TP2", pnl=20.0),
            _row(3, None, None, 0.1, -1.0, outcome="SL", pnl=-10.0, rules_followed=False,
                 checks=[{"rule": "Gold: no entries 07:00-13:00 UTC", "ok": False}], loss_reason="entered in the London window")]
    o = DB.orders(rows)
    assert len(o) == 2
    first = next(x for x in o if x["group_id"] == 7)
    assert first["r"] == round((0.03 * 0.5 + 0.07 * 2.0) / 0.1, 2) and first["outcome"] == "TP1 + TP2"
    assert first["entry_reason"] == "clean rejection at the 4H zone" and first["n_confirmations"] == 2
    second = next(x for x in o if x["group_id"] is None)
    assert second["rules_missed"] == ["Gold: no entries 07:00-13:00 UTC"]
    sm = DB.summary(o)
    assert sm["orders"] == 2 and sm["wins"] == 1 and sm["losses"] == 1 and sm["rules_broken"] == 1
    assert sm["total_r"] == round(first["r"] - 1.0, 2) and sm["pnl"] == 15.0


def test_debrief_and_journal_reasons_end_to_end(monkeypatch):
    import backend.data.database as D
    from backend.api.routes import wickwall as R
    from backend.data.database import Base
    from backend.wickwall import debrief as DB
    from backend.wickwall.models import WickwallTrade

    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(D, "async_session", sf)
    monkeypatch.setattr(R, "async_session", sf)
    asked = []

    async def claude(user_id, prompt, system, max_tokens, search):
        asked.append((prompt, search))
        return "## The day in numbers\n1 trade, +0.95R"

    async def no_market(day):
        return [{"symbol": "XAUUSD", "change_pct": 0.4}]

    async def no_news(day):
        return [{"time": "13:30", "title": "CPI m/m"}]

    monkeypatch.setattr(DB, "_claude", claude)
    monkeypatch.setattr(DB, "market", no_market)
    monkeypatch.setattr(DB, "news", no_news)
    user = SimpleNamespace(id="u1")
    day = datetime.now(UTC).date().isoformat()
    now = datetime.now(UTC)

    async def run():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        async with sf() as s:
            for i, (leg, lots, r) in enumerate([("tp1", 0.03, 0.5), ("runner", 0.07, 1.14)]):
                s.add(WickwallTrade(id=100 + i, user_id="u1", ticket=500 + i, source="platform", group_id=9, leg=leg,
                                    n_tps=2, symbol="XAUUSD", side="SELL", lots=lots, entry=4300.0, sl=4305.0,
                                    open_time=now, close_time=now, status="CLOSED", r_result=r, pnl=10.0,
                                    outcome="TP1" if leg == "tp1" else "TP2", confirmations=["Pin bar"]))
            await s.commit()
        # your reasons, written once, land on both trades of the order
        out = await R.journal_edit(100, R.JournalEdit(entry_reason="sellers absorbed at 4300", key_confirmation="Pin bar",
                                                      weak_confirmation="Engulfing"), user=user)
        assert out["entry_reason"] == "sellers absorbed at 4300"
        j = await R.journal(user=user)
        assert {t["entry_reason"] for t in j["trades"]} == {"sellers absorbed at 4300"}
        assert {t["key_confirmation"] for t in j["trades"]} == {"Pin bar"}
        await R.debrief_notes(R.DayNotesIn(day=day, notes="I waited for the 15m close this time"), user=user)
        w = await R.debrief_write(R.DayIn(day=day), user=user)
        assert w["summary"]["orders"] == 1 and w["summary"]["wins"] == 1
        prompt, search = asked[-1]
        assert search and "sellers absorbed at 4300" in prompt and "I waited for the 15m close" in prompt and "CPI" in prompt
        d = await R.debrief(day=day, user=user)
        assert d["review"].startswith("## The day") and d["trader_notes"].startswith("I waited")
        assert d["orders"][0]["outcome"] == "TP1 + TP2"
        r = await R.debrief_thread(R.DayCommentIn(day=day, body="Was the runner target too far?"), user=user)
        assert r["reply"]
        d = await R.debrief(day=day, user=user)
        assert [m["author"] for m in d["thread"]] == ["trader", "claude"]
        days = await R.debrief_days(user=user)
        assert days[0]["day"] == day and days[0]["reviewed"] and days[0]["orders"] == 1

    asyncio.run(run())


def test_review_is_written_once_after_the_close(monkeypatch):
    import backend.data.database as D
    from backend.data.database import Base
    from backend.wickwall import debrief as DB
    from backend.wickwall import engine as E
    from backend.wickwall.models import WickwallSettings

    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(D, "async_session", sf)
    written, sent = [], []

    async def rows(user_id, day):
        return [1]

    async def write(user_id, day):
        written.append(day)
        return {"summary": {"orders": 1, "wins": 1, "losses": 0, "total_r": 0.9}}

    async def send(user_id, kind, title, body="", level="info", data=None, telegram=True):
        sent.append(f"{title}: {body}")

    monkeypatch.setattr(DB, "day_rows", rows)
    monkeypatch.setattr(DB, "write", write)
    monkeypatch.setattr(E.N, "notify", send)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 14, 21, 45, tzinfo=UTC)      # a Monday, after 21:30 UTC
    monkeypatch.setattr(E, "datetime", Clock)

    async def run():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        async with sf() as s:
            s.add(WickwallSettings(user_id="u1", alerts=True))
            await s.commit()
        async with sf() as s:
            st = await s.get(WickwallSettings, "u1")
        await E.wickwall_engine._review_if_due(st)
        await E.wickwall_engine._review_if_due(st)                # same day: not again
        assert written == ["2026-12-14"] and len(sent) == 1 and "Daily debrief" in sent[0]

    asyncio.run(run())


def test_plans_are_documented():
    assert set(S.TP_PLANS) == {1, 2, 3}
    for n, p in S.TP_PLANS.items():
        assert len(p["weights"]) == len(p["targets"]) == len(p["names"]) == n and abs(sum(p["weights"]) - 1) < 1e-9


def test_tick_stream_over_websocket(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from jose import jwt

    from backend.api.deps import JWT_ALGORITHM, JWT_SECRET_KEY
    from backend.api.routes import wickwall as R
    from backend.wickwall import ticks as TK

    prices = iter([4300.0, 4300.0, 4300.5, 4301.0] + [4301.0] * 1000)

    async def tick(sym):
        p = next(prices)
        return {"bid": p, "ask": p + 0.2, "time": 1}

    async def offset(sym):
        return 7200

    async def chart_sym(s):
        return "USDX" if s.upper() == "USDX" else "XAUUSD"

    monkeypatch.setattr(TK.L, "tick", tick)
    monkeypatch.setattr(TK, "bars_offset", offset)
    monkeypatch.setattr(TK, "POLL_S", 0.001)
    monkeypatch.setattr(R, "_chart_sym", chart_sym)
    TK._quotes.clear()
    app = FastAPI()
    app.include_router(R.router)
    c = TestClient(app)
    tok = jwt.encode({"sub": "u1", "type": "access"}, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)
    with c.websocket_connect(f"/api/wickwall/ticks?symbol=XAUUSD&token={tok}") as ws:
        got = [ws.receive_json() for _ in range(3)]
    assert [g["bid"] for g in got] == [4300.0, 4300.5, 4301.0]          # only changes are sent
    assert all(g["offset"] == 7200 and g["type"] == "tick" for g in got)
    with c.websocket_connect("/api/wickwall/ticks?symbol=XAUUSD&token=bad") as ws:
        from starlette.websockets import WebSocketDisconnect
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4001
    with c.websocket_connect(f"/api/wickwall/ticks?symbol=USDX&token={tok}") as ws:
        assert ws.receive_json()["type"] == "none"


def test_page_settings_are_kept(monkeypatch):
    import backend.data.database as D
    from backend.api.routes import wickwall as R
    from backend.data.database import Base
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(D, "async_session", sf)
    monkeypatch.setattr(R, "async_session", sf)
    user = SimpleNamespace(id="u1")

    async def run():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        ui = {"values": {"symbol": "US Tech 100", "tf": "H1", "lots": 0.2, "n_tps": 3, "drafts:XAUUSD": [{"top": "4310", "bottom": "4300"}]}, "ts": 1765690000000}
        await R.save_settings(R.SettingsIn(ui=ui), user=user)
        st = await R.status(user=user)
        assert st["settings"]["ui"] == ui
        await R.save_settings(R.SettingsIn(alerts=False), user=user)          # other settings leave it alone
        assert (await R.status(user=user))["settings"]["ui"] == ui
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            await R.save_settings(R.SettingsIn(ui={"values": {"x": "y" * 40000}, "ts": 1}), user=user)

    asyncio.run(run())
