"""Daily rules, replayed on Chris's real day (14 Dec 2026, live, all trades opened in MT5): what the platform would
have allowed, and when it would have stopped him."""
from datetime import UTC, date, datetime
from types import SimpleNamespace

from backend.wickwall import discipline as D

# (open UTC, close UTC, symbol, side, R or None, pnl)
DAY = [("01:31:54", "01:43:03", "XAUUSD", "SELL", None, 36.68), ("01:46:22", "01:50:26", "XAUUSD", "SELL", 0.71, 64.40),
       ("02:08:19", "02:11:32", "XAUUSD", "SELL", -1.12, -47.18), ("02:16:07", "02:42:07", "XAUUSD", "BUY", 0.31, 34.44),
       ("08:45:09", "09:02:42", "US Tech 100", "SELL", None, 87.21), ("09:14:34", "09:23:10", "US Tech 100", "BUY", 0.10, 9.59),
       ("10:45:16", "11:00:47", "XAUUSD", "BUY", None, -78.54), ("11:15:04", "11:19:47", "XAUUSD", "BUY", 0.06, 3.50),
       ("11:58:41", "12:03:40", "US Tech 100", "SELL", None, 4.86), ("12:03:56", "12:12:28", "US Tech 100", "SELL", 0.06, 4.19),
       ("12:13:04", "12:15:08", "US Tech 100", "SELL", -0.15, -7.29), ("12:33:21", "12:50:26", "US Tech 100", "SELL", -1.70, -148.37),
       ("12:56:50", "13:00:22", "XAUUSD", "SELL", 0.61, 40.18), ("13:20:26", "13:22:49", "US Tech 100", "SELL", None, -51.84),
       ("13:23:25", "13:25:22", "US Tech 100", "BUY", None, 2.16)]


def ts(hms):
    return datetime.fromisoformat(f"2026-12-14T{hms}+00:00")


def orders_until(t):
    out = []
    for o, c, sym, side, r, pnl in DAY:
        if ts(o) >= t:
            continue
        done = ts(c) <= t
        out.append({"symbol": sym, "side": side, "status": "CLOSED" if done else "OPEN", "r": r if done else None,
                    "pnl": pnl if done else None, "open_time": ts(o).isoformat(), "close_time": ts(c).isoformat() if done else None})
    return out


RECENT = [SimpleNamespace(symbol=sym, r_result=r, pnl=pnl) for _, _, sym, _, r, pnl in DAY if r and abs(r) > 0.2]


def replay(rules):
    """Take each of the day's trades only if the rules allowed it at that moment (with only the allowed ones counted)."""
    taken = []
    for o, c, sym, side, r, pnl in DAY:
        t = ts(o)
        sofar = [x for x in taken if ts(x[0]) < t]
        ords = [{"symbol": s, "side": sd, "status": "CLOSED" if ts(cc) <= t else "OPEN", "r": rr if ts(cc) <= t else None,
                 "pnl": pp if ts(cc) <= t else None, "open_time": ts(oo).isoformat(), "close_time": ts(cc).isoformat() if ts(cc) <= t else None}
                for oo, cc, s, sd, rr, pp in sofar]
        st = D.summarize(ords, RECENT, rules, t)
        if not D.check(st, sym, side):
            taken.append((o, c, sym, side, r, pnl))
    return taken


def test_the_default_rules_on_14_december():
    taken = replay(D.DEFAULTS)
    assert [x[0] for x in taken] == ["01:31:54", "01:46:22", "02:08:19", "08:45:09", "09:14:34"]
    assert round(sum(x[5] for x in taken), 2) == 150.70           # instead of -46.01 on all 15


def test_what_the_page_would_have_said():
    st = D.summarize(orders_until(ts("02:16:00")), RECENT, D.DEFAULTS, ts("02:16:00"))
    why = D.check(st, "XAUUSD", "BUY")
    assert any("3 trades on this market" in w for w in why)          # the 4th gold trade
    assert any("cooling off" in w for w in why)                      # 5 minutes after the 02:11 loss
    assert any("no BUY right after a losing SELL" in w for w in why)
    st = D.summarize(orders_until(ts("10:45:00")), RECENT, D.DEFAULTS, ts("10:45:00"))
    why = D.check(st, "XAUUSD", "BUY")
    assert any("6 trades today" in w for w in why) and any("outside the tested hours" in w for w in why)
    st = D.summarize(orders_until(ts("13:20:00")), RECENT, D.DEFAULTS, ts("13:20:00"))
    assert st["markets"]["US Tech 100"]["losses"] == 2 and st["totals"]["losses"] >= 3 and st["stopped"]


def test_r_is_estimated_for_trades_without_a_stop():
    st = D.summarize(orders_until(ts("11:01:00")), RECENT, D.DEFAULTS, ts("11:01:00"))
    g = st["markets"]["XAUUSD"]
    assert g["losses"] == 2                                           # the 10:45 buy without a stop counts as a loss
    assert 1.3 < st["totals"]["peak_r"] < 1.7                         # the morning peak was about +1.5R


def test_looser_rules_wait_for_tomorrow():
    st = SimpleNamespace(discipline={}, discipline_next=None, discipline_from=None)
    now, later, frm = D.propose(st, {"max_trades_day": 10, "max_losses_market": 1, "sessions": False, "cooldown_min": 45},
                                today=date(2026, 12, 14))
    assert now["max_trades_day"] == 5 and later["max_trades_day"] == 10        # looser: tomorrow
    assert now["max_losses_market"] == 1 and now["cooldown_min"] == 45        # tighter: now
    assert later["sessions"] is False and frm == "2026-12-15"
    st = SimpleNamespace(discipline=now, discipline_next=later, discipline_from=frm)
    assert D.rules(st, date(2026, 12, 14))["max_trades_day"] == 5
    assert D.rules(st, date(2026, 12, 15))["max_trades_day"] == 10
    assert D.propose(st, {"max_trades_day": 999}, today=date(2026, 12, 14))[1]["max_trades_day"] == 40   # capped


def test_protect_the_day():
    rules = {**D.DEFAULTS, "max_trades_day": 40, "max_trades_market": 40, "max_losses_day": 40, "max_losses_market": 40}
    o = [{"symbol": "XAUUSD", "side": "SELL", "status": "CLOSED", "r": r, "pnl": r * 50, "open_time": f"2026-12-14T0{i}:00:00+00:00",
          "close_time": f"2026-12-14T0{i}:30:00+00:00"} for i, r in enumerate([1.5, 1.0, -1.0, -0.6])]
    st = D.summarize(o, [], rules, datetime(2026, 12, 14, 9, 30, tzinfo=UTC))
    assert st["totals"]["peak_r"] == 2.5 and st["totals"]["r"] == 0.9
    assert any("protect the day" in w for w in st["day_locks"])


def test_order_is_refused_when_the_rules_say_stop(monkeypatch):
    import asyncio

    import pytest
    from fastapi import HTTPException

    from backend.api.routes import wickwall as R

    async def settings(uid):
        return SimpleNamespace(discipline={}, discipline_next=None, discipline_from=None)

    async def state(uid, rules):
        return D.summarize(orders_until(ts("13:20:00")), RECENT, rules, ts("13:20:00"))

    monkeypatch.setattr(R, "_settings", settings)
    monkeypatch.setattr(R.DSC, "state", state)
    with pytest.raises(HTTPException) as e:
        asyncio.run(R.order(R.OrderIn(symbol="US Tech 100", side="SELL", lots=1.0, entry_reason="x"),
                            user=SimpleNamespace(id="u")))
    assert e.value.status_code == 423 and "losses" in e.value.detail


def test_a_reason_is_required(monkeypatch):
    import asyncio

    import pytest
    from fastapi import HTTPException

    from backend.api.routes import wickwall as R

    async def settings(uid):
        return SimpleNamespace(discipline={}, discipline_next=None, discipline_from=None)

    async def state(uid, rules):
        return D.summarize([], [], rules, ts("02:00:00"))

    monkeypatch.setattr(R, "_settings", settings)
    monkeypatch.setattr(R.DSC, "state", state)
    with pytest.raises(HTTPException) as e:
        asyncio.run(R.order(R.OrderIn(symbol="XAUUSD", side="SELL", lots=0.1), user=SimpleNamespace(id="u")))
    assert e.value.status_code == 400 and "why" in e.value.detail.lower()


def test_notifications_saved_and_read(monkeypatch):
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import backend.data.database as DBM
    from backend.data.database import Base
    from backend.wickwall import notify as N
    from backend.wickwall.models import WickwallSettings
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(DBM, "async_session", sf)
    sent = []

    class TG:
        configured = True

        async def send_message(self, text):
            sent.append(text)

    import backend.services.telegram as T
    monkeypatch.setattr(T, "telegram_service", TG())

    async def run():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        async with sf() as s:
            s.add(WickwallSettings(user_id="u1", alerts=True))
            await s.commit()
        await N.notify(None, "rules", "Gold is done for today", "2 losses on this market today: done at 2.", "warning")
        await N.notify("u1", "signal", "WICKWALL A: Gold SELL", "Entry about 3723.50_x", "info", {"symbol": "XAUUSD"})
        out = await N.recent("u1")
        assert out["unread"] == 2 and out["items"][0]["title"] == "WICKWALL A: Gold SELL"
        newer = await N.recent("u1", after=out["items"][1]["id"])
        assert [x["title"] for x in newer["items"]] == ["WICKWALL A: Gold SELL"]
        assert await N.mark_read("u1", [out["items"][0]["id"]]) == 1
        assert (await N.recent("u1"))["unread"] == 1
        assert sent[0].startswith("🛑 *Gold is done for today*") and "3723.50 x" in sent[1]    # no stray Markdown

    asyncio.run(run())


def test_rule_alerts_are_sent_once_a_day(monkeypatch):
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import backend.data.database as DBM
    from backend.data.database import Base
    from backend.wickwall import engine as E
    from backend.wickwall.models import WickwallSettings
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(DBM, "async_session", sf)
    sent = []

    async def notify(user_id, kind, title, body="", level="info", data=None, telegram=True):
        sent.append((kind, title))

    monkeypatch.setattr(E.N, "notify", notify)

    async def run():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        async with sf() as s:
            s.add(WickwallSettings(user_id="u1", alerts=True))
            await s.commit()
        async with sf() as s:
            st = await s.get(WickwallSettings, "u1")
        E.wickwall_engine._ds["u1"] = D.summarize(orders_until(ts("13:20:00")), RECENT, D.DEFAULTS, ts("13:20:00"))
        await E.wickwall_engine._rules_alerts(st)
        first = list(sent)
        await E.wickwall_engine._rules_alerts(st)                    # the next minute: nothing new
        assert sent == first
        titles = [t for _, t in first]
        assert "Trading day stopped" in titles and "US Tech 100 is done for today" in titles
        async with sf() as s:
            assert (await s.get(WickwallSettings, "u1")).rules_alerted["day"] == "2026-12-14"

    asyncio.run(run())
