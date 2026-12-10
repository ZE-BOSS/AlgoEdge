"""News trading: rules, the tick simulation, the calendar, and the API (terminal and data stubbed)."""
import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.news import backtest as NBT
from backend.news import calendar as C
from backend.news import rules as R
from backend.news import sim as S

UTC = timezone.utc
T0 = 1_000_000.0
# the simulator tests were written for these grid settings (not the shipped defaults, which may change with research)
OLD = {"step": 1.0, "first_offset": 1.2, "trail_start": 0.0, "opposite": "keep", "rearm_after_reversal": False,
       "lead_seconds": 120, "end_on_trail_exit": False, "max_loss_pct": 0}


def RM(d):
    return R.merge({**OLD, **d})


def _path(moves, start=100.0, spread=0.3, dt=15):
    """Quiet ticks for 10 minutes, then `moves` (price offsets from start) one per dt seconds from the release."""
    pts = [(T0 - 600 + i * 15, start, start + 0.16) for i in range(40)]
    for k, m in enumerate(moves):
        pts.append((T0 + k * dt, start + m, start + m + spread))
    return pts


def test_rules_merge_validate_and_instruments():
    r = R.merge({"levels": 5, "nonsense": 1, "instruments": [{"symbol": "XAUUSD"}, {"symbol": "US Tech 100", "step": 5,
                                                                                       "enabled": False}]})
    assert r["levels"] == 5 and "nonsense" not in r and R.validate(r) == []
    insts = R.enabled_instruments(r)
    assert [i["symbol"] for i in insts] == ["XAUUSD"] and insts[0]["levels"] == 5
    bad = R.merge({"lead_seconds": 2, "ladder": "zigzag", "instruments": [{"symbol": "X", "step": -1}]})
    errs = " ".join(R.validate(bad))
    assert "lead_seconds" in errs and "ladder" in errs and "X: step" in errs
    assert R.merge({})["events"] == ["ALL"]


def test_lot_ladders_and_sizing():
    r = R.merge({"levels": 6})
    assert R.lots(r, 0.01) == [0.01, 0.01, 0.02, 0.02, 0.04, 0.04]
    assert R.lots(dict(r, ladder="double"), 0.01) == [0.01, 0.02, 0.04, 0.08, 0.16, 0.32]
    assert R.lots(dict(r, ladder="flat"), 0.01) == [0.01] * 6
    assert R.lots(dict(r, ladder="custom", custom_lots=[1, 3]), 0.01) == [0.01, 0.03, 0.03, 0.03, 0.03, 0.03]
    assert R.lots(r, 0.001, vol_min=0.01) == [0.01] * 6          # never below the broker minimum
    wc = R.worst_case_per_side(r, R.lots(r, 0.01), 100)
    assert wc == pytest.approx(0.14 * 100 * (2.4 + 4 * 2.4))                   # the stop plus a 4-stop gap
    assert R.worst_case_per_side(dict(r, opposite="keep"), R.lots(r, 0.01), 100) == pytest.approx(2 * wc)
    assert R.worst_case_per_side(r, R.lots(r, 0.01), 100, slip=0.5) == pytest.approx(0.14 * 100 * 2.9)
    base = R.auto_base_lot(dict(r, sizing="risk", risk_pct=50), 1000, 100, 0.01, 0.01, 100)
    assert R.worst_case_per_side(r, R.lots(r, base), 100) <= 500 + 1e-6
    assert R.worst_case_per_side(r, R.lots(r, base + 0.01), 100) > 500


def test_a_clean_one_way_release_makes_money_and_trails():
    r = RM({"levels": 10, "trail_distance": 5, "initial_sl": 5})
    res = S.simulate(_path([min(40, k * 2) for k in range(120)]), T0, r, 0.01)
    assert res["fills_buy"] == 10 and res["fills_sell"] == 0 and res["pnl"] > 0
    assert res["move_up"] == pytest.approx(40.07, abs=0.2)


def test_whipsaw_costs_money_with_flat_lots():
    # up 6 (buys fill) then straight back down through the stops and on below (sells fill), then back to start
    mv = [0, 2, 4, 6, 4, 2, 0, -2, -4, -6, -4, -2, 0, 2] + [2] * 50
    r = RM({"levels": 5, "ladder": "flat", "trail_distance": 3, "initial_sl": 3})
    res = S.simulate(_path(mv), T0, r, 0.01)
    assert res["fills_buy"] > 0 and res["fills_sell"] > 0 and res["pnl"] < 0


def test_cancel_first_and_rearm():
    mv = [0, 3, 6, 3, 0, -3, -8, -15, -20] + [-20] * 40
    base = RM({"levels": 5, "trail_distance": 3, "initial_sl": 3, "opposite": "cancel_first"})
    no = S.simulate(_path(mv), T0, base, 0.01)
    assert no["fills_sell"] == 0 and not no["rearmed"]
    yes = S.simulate(_path(mv), T0, dict(base, rearm_after_reversal=True), 0.01)
    assert yes["rearmed"] and yes["fills_sell"] > 0
    keep = S.simulate(_path(mv), T0, dict(base, opposite="keep"), 0.01)
    assert keep["fills_sell"] > 0


def test_the_spike_s_trailing_exit_ends_the_release():
    # up 20 (buys fill and trail), back down 30 (the retracement / reversal sells would catch), then flat
    mv = [min(20, k * 2) for k in range(12)] + [20 - k * 3 for k in range(11)] + [-10] * 40
    r = RM({"levels": 5, "trail_distance": 3, "initial_sl": 3})                     # keep both sides
    old = S.simulate(_path(mv), T0, r, 0.01)
    new = S.simulate(_path(mv), T0, dict(r, end_on_trail_exit=True), 0.01)
    assert old["fills_sell"] > 0 and old["ended"] is None
    assert new["ended"] == "trail_exit" and new["fills_sell"] == 0 and new["fills_buy"] > 0 and new["pnl"] > 0
    # cancel_first + rearm: a PROFITABLE first side never lays the reversal grid (the US Tech 100 re-entry of 9 Dec)
    cf = dict(r, opposite="cancel_first", rearm_after_reversal=True)
    assert not S.simulate(_path(mv), T0, cf, 0.01)["rearmed"]
    assert not S.simulate(_path(mv), T0, dict(cf, end_on_trail_exit=True), 0.01)["rearmed"]


def test_rearm_only_after_a_losing_first_side():
    # a small pop fills one buy, then the real move is down: the buy is stopped at a loss, the fresh sell grid follows it
    mv = [0, 2, 0, -3, -8, -15, -20, -25, -30] + [-30] * 40
    r = RM({"levels": 5, "trail_distance": 3, "initial_sl": 3, "trail_start": 5, "opposite": "cancel_first",
            "rearm_after_reversal": True, "end_on_trail_exit": True})
    res = S.simulate(_path(mv), T0, r, 0.01)
    assert res["fills_buy"] >= 1 and res["rearmed"] and res["fills_sell"] > 0


def test_a_trailing_exit_before_the_release_does_not_end_it():
    # pre-release noise: up 4 and back 60 s before the release, then the real spike up
    pts = [(T0 - 600 + i * 15, 100.0, 100.16) for i in range(36)]
    pts += [(T0 - 60 + k * 5, 100 + m, 100.16 + m) for k, m in enumerate([2, 4, 4, 1, 0, 0])]
    pts += [(T0 + k * 15, 100 + min(30, k * 3), 100.3 + min(30, k * 3)) for k in range(40)]
    r = RM({"levels": 5, "trail_distance": 2, "initial_sl": 2, "end_on_trail_exit": True})
    res = S.simulate(pts, T0, r, 0.01)
    assert res["fills_buy"] >= 3 and res["pnl"] > 0


def test_loss_limit_closes_everything():
    mv = [0, 3, 6, 9, 12] + [12 - k * 4 for k in range(12)] + [-36] * 30
    r = RM({"levels": 10, "ladder": "double", "trail_distance": 50, "initial_sl": 50, "trail_start": 99})
    free = S.simulate(_path(mv), T0, r, 0.01, balance=500)
    capped = S.simulate(_path(mv), T0, dict(r, max_loss_pct=20), 0.01, balance=500)
    assert free["pnl"] < -100
    assert capped["ended"] == "loss_limit" and capped["pnl"] > free["pnl"] / 4   # closed at the first tick past -$100


def test_slow_stop_updates_and_rejections_change_the_result():
    mv = [min(30, k * 3) for k in range(12)] + [30 - k * 2 for k in range(15)] + [0] * 30
    r = RM({"levels": 10, "trail_distance": 5, "initial_sl": 5})
    fast = S.simulate(_path(mv), T0, r, 0.01)
    slow = S.simulate(_path(mv), T0, r, 0.01, lag=60)
    assert fast["pnl"] > slow["pnl"]
    rej = S.simulate(_path(mv), T0, r, 0.01, reject=1.0)
    assert rej["fills_buy"] < fast["fills_buy"]          # orders hit in the release minute are gone


def test_no_ticks_before_the_grid_time_is_no_result():
    assert S.simulate([(T0 + 1, 1, 1.1)], T0, RM({}), 0.01) is None


def test_summary():
    s = S.summarise([{"pnl": 10, "worst_float": -5, "max_lots": 1}, None, {"pnl": -4, "worst_float": -9, "max_lots": 2}], 100)
    assert s["events"] == 2 and s["net"] == 6 and s["in_profit"] == 1 and s["profit_factor"] == 2.5
    assert s["worst_open_loss"] == -9 and s["max_drawdown"] == 4 and s["return_pct"] == 6.0


def test_calendar_kinds_and_dates():
    assert C.kind_of("Non-Farm Employment Change") == "NFP" and C.kind_of("Core CPI m/m") == "CPI"
    assert C.kind_of("Federal Funds Rate") == "FOMC" and C.kind_of("ISM Manufacturing PMI") == "ISM"
    assert C.kind_of("Something else") == "OTHER"
    assert C.selected("PPI", ["ALL"]) and C.selected("CPI", ["CPI", "NFP"]) and not C.selected("PPI", ["NFP"])
    # the BLS rule reproduces every NFP date of the year except the shutdown-delayed ones
    off = [d for d in C.PAST["NFP"] if str(C.nfp_estimate(int(d[:4]), int(d[5:7]))) != d]
    assert set(off) == {"2025-11-20", "2025-12-16", "2026-02-11"}
    fomc = C.past(["FOMC"])
    assert fomc[0]["time"].endswith("19:00:00+00:00")              # 14:00 New York in December
    assert {e["kind"] for e in C.past()} == {"NFP", "CPI", "PPI", "FOMC"}


def test_upcoming_merges_feed_rule_and_manual(monkeypatch):
    now = datetime.now(UTC)
    nfp = C.at_830_ny(C.nfp_estimate(now.year + (now.month == 12), now.month % 12 + 1))

    async def feed():
        return [{"kind": "CPI", "title": "CPI m/m", "time": (now + timedelta(days=2)).isoformat(), "source": "forexfactory"},
                {"kind": "NFP", "title": "Non-Farm", "time": nfp.isoformat(), "source": "forexfactory"}]
    monkeypatch.setattr(C, "_feed", feed)
    evs = asyncio.run(C.upcoming([{"id": 1, "kind": "CUSTOM", "title": "Mine", "time": (now + timedelta(days=1)).isoformat()}]))
    keys = [e["key"] for e in evs]
    assert len(keys) == len(set(keys))
    assert [e["source"] for e in evs][:2] == ["manual", "forexfactory"]
    assert sum(1 for e in evs if e["kind"] == "NFP" and datetime.fromisoformat(e["time"]) == nfp) == 1


def test_backtest_run_uses_cached_ticks(monkeypatch, tmp_path):
    monkeypatch.setattr(NBT, "OUT_DIR", tmp_path)
    monkeypatch.setattr(C, "PAST", {"NFP": ["2026-01-09", "2026-02-11"]})

    async def ticks(sym, rel, after):
        t0 = datetime.fromisoformat(rel).timestamp()
        mv = [min(30, k * 2) for k in range(100)] if rel.startswith("2026-01") else [-min(20, k * 2) for k in range(100)]
        return [(t0 - 600 + i * 15, 100.0, 100.16) for i in range(40)] + [(t0 + k * 15, 100 + m, 100.3 + m) for k, m in enumerate(mv)]

    async def spec(sym):
        return {"contract": 100.0, "vol_min": 0.01, "vol_step": 0.01, "vol_max": 100.0}
    monkeypatch.setattr(NBT, "ticks_for", ticks)
    monkeypatch.setattr(NBT, "spec_of", spec)
    rep = asyncio.run(NBT.run("u1", {}, ["NFP"], 500, sweep=True))
    p = rep["per_instrument"][0]
    assert p["symbol"] == "XAUUSD" and len(p["rows"]) == 2 and all(x["pnl"] > 0 for x in p["rows"])
    assert rep["summary"]["events"] == 2 and rep["variations"] and "levels" in rep["variations"][0]
    rid = NBT.save("u1", rep)
    assert NBT.load("u1", rid)["id"] == rid and NBT.listing("u1")[0]["id"] == rid and NBT.delete("u1", rid)


@pytest.fixture
def api(monkeypatch, tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from backend.api.routes import news as route
    from backend.data.models import Base
    from backend.news import engine as E
    from backend.news import models  # noqa: F401

    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path.as_posix()}/n.db")

    async def mk():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
    asyncio.run(mk())
    sess = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(route, "async_session", sess)
    import backend.data.database as D
    monkeypatch.setattr(D, "async_session", sess)

    async def no_feed():
        return []
    monkeypatch.setattr(C, "_feed", no_feed)
    monkeypatch.delenv("NEWS_MT5_BRIDGE", raising=False)
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[route.get_current_user] = lambda: type("U", (), {"id": "u1"})()
    monkeypatch.setattr(E.news_engine, "start", lambda: None)
    return TestClient(app), route


def test_api_settings_calendar_journal(api, monkeypatch):
    c, route = api
    st = c.get("/api/news/status").json()
    assert st["terminal"]["configured"] is False and st["enabled"] is False and st["dry_run"] is True
    g = c.get("/api/news/settings").json()
    assert g["rules"]["symbol"] == "XAUUSD" and "NFP" in g["kinds"]
    assert c.put("/api/news/settings", json={"rules": {"levels": 99}}).status_code == 400
    r = c.put("/api/news/settings", json={"enabled": True, "rules": {**g["rules"], "levels": 5}})
    assert r.status_code == 200 and r.json()["rules"]["levels"] == 5
    # live (not dry) needs a connected news terminal
    assert c.put("/api/news/settings", json={"enabled": True, "rules": {**g["rules"], "dry_run": False}}).status_code == 400
    t = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    eid = c.post("/api/news/events", json={"title": "Fed speech", "time": t, "kind": "fomc"}).json()["id"]
    cal = c.get("/api/news/calendar").json()["events"]
    assert any(e["title"] == "Fed speech" and e["kind"] == "FOMC" and e["selected"] for e in cal)
    assert c.post("/api/news/events", json={"title": "old", "time": "2020-01-01T00:00:00"}).status_code == 400
    assert c.delete(f"/api/news/events/{eid}").status_code == 200
    assert c.get("/api/news/journal").json()["runs"] == []
    assert c.post("/api/news/test").status_code == 400                   # no news terminal
    assert len(c.get("/api/news/past-events").json()["events"]) > 30


def test_api_backtest_job(api, monkeypatch, tmp_path):
    c, route = api
    monkeypatch.setattr(NBT, "OUT_DIR", tmp_path / "bt")

    async def fake(uid, rules, kinds, balance, sweep, progress):
        progress("x", 0.5)
        return {"summary": {"net": 12.0, "events": 3}, "kinds": kinds, "per_instrument": [], "variations": []}
    monkeypatch.setattr(NBT, "run", fake)
    assert c.post("/api/news/backtest", json={"balance": 0}).status_code == 400
    jid = c.post("/api/news/backtest", json={"kinds": ["nfp", "cpi"], "balance": 300}).json()["job_id"]
    for _ in range(100):
        j = c.get(f"/api/news/backtest/jobs/{jid}").json()
        if j["status"] != "running":
            break
        time.sleep(0.05)
    assert j["status"] == "done", j
    rep = c.get(f"/api/news/backtests/{j['result_id']}").json()
    assert rep["kinds"] == ["NFP", "CPI"] and c.get("/api/news/backtests").json()["backtests"][0]["net"] == 12.0


def test_engine_grid_and_magic():
    from backend.news.engine import NewsEngine, magic_for

    g = NewsEngine._grid(R.merge({"levels": 3, "step": 1.0, "first_offset": 1.2}), 100.0, [0.01, 0.01, 0.02], ("B", "S"))
    assert [(s, round(p, 2), v) for s, p, v in g] == [("B", 101.2, 0.01), ("S", 98.8, 0.01), ("B", 102.2, 0.01),
                                                      ("S", 97.8, 0.01), ("B", 103.2, 0.02), ("S", 96.8, 0.02)]
    assert magic_for(5) == 7_700_005 and magic_for(123_456) == 7_723_456


# ── the news terminal: never a main account, never a hanging status ──────────────────────────────────────────────
def _fake_terminal(monkeypatch, login=40111222, hang=False):
    import asyncio as _a
    from types import SimpleNamespace as NS
    from backend.news import terminal as TT

    class Fake:
        def account_info(self):
            if hang:
                import time as _t
                _t.sleep(30)
            return NS(login=login, server="Deriv-Demo", name="N", company="Deriv", currency="USD", balance=500.0,
                      equity=500.0, margin_free=500.0, leverage=1000, trade_mode=0)

        def terminal_info(self):
            return NS(connected=True, trade_allowed=True)

        def initialize(self, **kw):
            return True

        def login(self, *a, **kw):
            return True

        def last_error(self):
            return (1, "ok")

    monkeypatch.setenv("NEWS_MT5_BRIDGE", "127.0.0.1:1")
    monkeypatch.setenv("NEWS_MT5_BRIDGE_KEY_FILE", "/opt/algoedge/demo-news/bridge.key")
    monkeypatch.setattr(TT, "_mt5", Fake())
    monkeypatch.setattr(TT, "_init_ok", True)
    monkeypatch.setattr(TT, "_status_cache", None)
    return TT, _a


def test_status_reports_the_news_account_and_terminal(monkeypatch):
    TT, a = _fake_terminal(monkeypatch)

    async def none():
        return set()
    monkeypatch.setattr(TT, "main_logins", none)
    st = a.run(TT.status(0))
    assert st["connected"] and st["login"] == 40111222 and st["terminal"] == "demo-news" and st["demo"]


def test_a_main_account_on_the_news_terminal_blocks_news_trading(monkeypatch):
    TT, a = _fake_terminal(monkeypatch, login=140747450)

    async def mains():
        return {140747450}
    monkeypatch.setattr(TT, "main_logins", mains)
    st = a.run(TT.status(0))
    assert st["main_account"] and not st["connected"]          # the engine skips every release while this holds
    res = a.run(TT.login(140747450, "x", "DerivSVG-Server-03"))
    assert not res["ok"] and "main trading account" in res["error"]


def test_login_to_a_separate_account(monkeypatch):
    TT, a = _fake_terminal(monkeypatch)

    async def mains():
        return {140747450}
    monkeypatch.setattr(TT, "main_logins", mains)
    res = a.run(TT.login(40111222, "pw", "Deriv-Demo"))
    assert res["ok"] and res["status"]["login"] == 40111222


def test_status_does_not_hang_on_a_stuck_terminal(monkeypatch):
    import time
    TT, a = _fake_terminal(monkeypatch, hang=True)
    t = time.monotonic()
    st = a.run(TT.status(0))
    assert not st["connected"] and "not answering" in st["message"] and time.monotonic() - t < 12


def test_a_restarted_terminal_logs_back_in_with_the_saved_login(monkeypatch):
    """After a restart MT5 keeps the account but shows a password dialog and answers nothing; the status check
    closes the dialog and logs back in with the saved (encrypted) login, in the background."""
    TT, a = _fake_terminal(monkeypatch)
    state = {"logged": False, "closed": 0, "logins": []}
    fake = TT._mt5
    orig_acc = fake.account_info.__func__

    def acc(self):
        return orig_acc(self) if state["logged"] else None

    def init(self, **kw):
        if kw.get("login"):
            state["logins"].append((kw["login"], kw["server"]))
            state["logged"] = True
        return state["logged"]
    monkeypatch.setattr(type(fake), "account_info", acc)
    monkeypatch.setattr(type(fake), "initialize", init)

    async def mains():
        return {140747450}

    async def saved():
        return {"login": 40111222, "server": "Deriv-Demo", "password": "pw"}
    monkeypatch.setattr(TT, "main_logins", mains)
    monkeypatch.setattr(TT, "saved_login", saved)
    monkeypatch.setattr(TT, "_close_dialogs", lambda: state.__setitem__("closed", state["closed"] + 1) or 1)
    monkeypatch.setattr(TT, "_recover_last", 0.0)
    monkeypatch.setattr(TT, "_recover_task", None)

    async def go():
        st = await TT.status(0)
        assert not st["logged_in"] and st["recovering"] and st["saved_login"]["login"] == 40111222
        await TT._recover_task
        return await TT.status(0)
    st = a.run(go())
    assert st["logged_in"] and st["login"] == 40111222 and state["closed"] == 1
    assert state["logins"] == [(40111222, "Deriv-Demo")]


def test_no_relogin_to_a_main_account(monkeypatch):
    TT, a = _fake_terminal(monkeypatch)
    calls = []

    async def mains():
        return {140747450}

    async def saved():
        return {"login": 140747450, "server": "DerivSVG-Server-03", "password": "pw"}
    monkeypatch.setattr(TT, "main_logins", mains)
    monkeypatch.setattr(TT, "saved_login", saved)

    async def dl(*a_):
        calls.append(a_)
        return True, None
    monkeypatch.setattr(TT, "_do_login", dl)
    a.run(TT._recover())
    assert calls == []


# ── the live loop against a scripted terminal: end on the spike's trailing exit, respect hand closes ─────────────────
class _FakeMT5:
    """Just enough MT5 for engine._manage: positions, orders, closing deals, and a script run on every price read."""
    TRADE_ACTION_SLTP, TRADE_ACTION_REMOVE, TRADE_ACTION_DEAL, TRADE_ACTION_PENDING = 6, 8, 1, 5
    ORDER_TYPE_BUY, ORDER_TYPE_SELL, ORDER_TYPE_BUY_STOP, ORDER_TYPE_SELL_STOP = 0, 1, 4, 5
    ORDER_FILLING_IOC, ORDER_FILLING_FOK, ORDER_FILLING_RETURN, ORDER_TIME_GTC = 1, 0, 2, 0

    def __init__(self, magic, script):
        from types import SimpleNamespace as NS
        self.NS, self.magic, self.script, self.n = NS, magic, script, 0
        self.positions, self.orders, self.deals, self.sent = [], [], {}, []
        self.bid, self.ask = 100.0, 100.3

    def pos(self, ticket, typ, price, vol=0.01, sl=0.0):
        self.positions.append(self.NS(ticket=ticket, type=typ, price_open=price, volume=vol, sl=sl, profit=0.0,
                                      magic=self.magic))

    def order(self, ticket, typ, price):
        self.orders.append(self.NS(ticket=ticket, type=typ, price_open=price, magic=self.magic))

    def close(self, ticket, reason, net):
        self.positions = [p for p in self.positions if p.ticket != ticket]
        self.deals[ticket] = [self.NS(entry=0, reason=3, profit=0.0, commission=0.0, swap=0.0, fee=0.0, price=0.0),
                              self.NS(entry=1, reason=reason, profit=net, commission=0.0, swap=0.0, fee=0.0, price=0.0)]

    def symbol_info_tick(self, sym):
        self.n += 1
        self.script(self, self.n)
        return self.NS(bid=self.bid, ask=self.ask)

    def positions_get(self, symbol=None):
        return tuple(self.positions)

    def orders_get(self, symbol=None):
        return tuple(self.orders)

    def history_deals_get(self, *a, position=None):
        return tuple(self.deals.get(position, ()))

    def last_error(self):
        return (1, "ok")

    def account_info(self):
        return self.NS(limit_orders=getattr(self, "limit", 0), balance=1000.0, equity=1000.0)

    def orders_total(self):
        return len(self.orders)

    def order_send(self, req):
        self.sent.append(req)
        if req["action"] == self.TRADE_ACTION_REMOVE:
            self.orders = [o for o in self.orders if o.ticket != req["order"]]
        elif req["action"] == self.TRADE_ACTION_DEAL:
            self.close(req["position"], 3, 0.0)
        elif req["action"] == self.TRADE_ACTION_PENDING:
            self.order(900 + len(self.sent), req["type"], req["price"])
        return self.NS(retcode=10009, order=900 + len(self.sent), comment="done")


def _run_manage(monkeypatch, script, rules=None):
    from backend.news import engine as E

    eng = E.NewsEngine()
    magic = E.magic_for(1)
    fake = _FakeMT5(magic, script)

    async def run(fn):
        return fn(fake)

    async def call(name, *a, **kw):
        return getattr(fake, name)(*a, **kw)
    monkeypatch.setattr(E.T, "run", run)
    monkeypatch.setattr(E.T, "call", call)
    monkeypatch.setattr(E, "FAST_LOOP_S", 0.01)
    r = R.for_instrument(R.merge(dict({"opposite": "cancel_first", "rearm_after_reversal": True}, **(rules or {}))),
                         {"symbol": "XAUUSD"})
    eng.active[1] = {"run_id": 1, "symbol": "XAUUSD", "event": {}, "phase": "trading", "magic": magic, "dry": False,
                     "log": [], "fills": {"B": 0, "S": 0}, "sl_moves": 0, "max_lots": 0.0, "worst_float": 0.0,
                     "base": 0.01}
    spec = {"tick_size": 0.01, "digits": 2, "vol_min": 0.01, "vol_step": 0.01, "vol_max": 100, "stops_level": 0,
            "point": 0.01, "contract": 100}
    now = datetime.now(UTC)
    asyncio.run(eng._manage(1, r, "XAUUSD", spec, magic, now - timedelta(seconds=20), now + timedelta(minutes=5),
                            now + timedelta(seconds=4), False))
    return eng, fake


def test_live_a_profitable_trailing_exit_ends_the_release_and_closes_the_rest(monkeypatch):
    def script(f, n):
        if n == 1:
            f.pos(11, 1, 100.0)                               # sells filled on the spike down
            f.pos(12, 1, 99.7)
            f.order(21, 5, 99.4)                              # one sell stop still pending
        if n == 4:
            f.close(11, 4, 5.0)                               # the first sell's trailed stop: +5
    eng, f = _run_manage(monkeypatch, script)
    a = eng.active[1]
    assert "spike's trailing stop" in a["ended"]
    assert not f.positions and not f.orders                   # the other sell closed, the pending sell removed
    assert not any(x["action"] == f.TRADE_ACTION_PENDING for x in f.sent)   # no reversal grid


def test_live_a_hand_close_removes_the_orders_and_never_reopens(monkeypatch):
    def script(f, n):
        if n == 1:
            f.pos(11, 0, 100.5)
            f.order(21, 4, 100.8)
        if n == 4:
            f.close(11, 1, -3.0)                              # closed on the phone at a loss
    eng, f = _run_manage(monkeypatch, script)
    assert "by hand" in eng.active[1]["ended"]
    assert not f.orders and not any(x["action"] == f.TRADE_ACTION_PENDING for x in f.sent)
    assert any("by hand (mobile)" in x["what"] for x in eng.active[1]["log"])


def test_live_rearm_only_after_a_loss(monkeypatch):
    def script(f, n):
        if n == 1:
            f.pos(11, 0, 100.5)
        if n == 4:
            f.close(11, 4, -2.4)                              # the buy's initial stop: a loss
    eng, f = _run_manage(monkeypatch, script)
    laid = [x for x in f.sent if x["action"] == f.TRADE_ACTION_PENDING]
    assert laid and all(x["type"] == f.ORDER_TYPE_SELL_STOP for x in laid)
    assert any("at a loss: laid a fresh sell grid" in x["what"] for x in eng.active[1]["log"])


def test_live_pending_prices_clear_the_spread():
    from backend.news import engine as E

    eng = E.NewsEngine()
    fake = _FakeMT5(1, lambda f, n: None)
    fake.bid, fake.ask = 100.0, 101.0                         # a news spread of $1
    eng.active[1] = {"log": [], "symbol": "XAUUSD"}

    async def run(fn):
        return fn(fake)
    E.T.run, old = run, E.T.run
    try:
        spec = {"tick_size": 0.01, "digits": 2, "stops_level": 10, "point": 0.01}
        grid = [("B", 100.86, 0.01), ("S", 99.64, 0.01), ("B", 101.16, 0.01), ("S", 99.34, 0.01)]
        out = asyncio.run(eng._place(1, "XAUUSD", grid, R.merge({}), spec, 1, "FOMC"))
    finally:
        E.T.run = old
    buys = sorted(x["price"] for x in out if x["side"] == "B")
    sells = sorted(x["price"] for x in out if x["side"] == "S")
    assert buys[0] >= 101.1 and round(buys[1] - buys[0], 2) == 0.3       # moved out, spacing kept
    assert sells == [99.34, 99.64]                                       # already clear: untouched
    assert any("moved buys up" in x["what"] for x in eng.active[1]["log"])


def test_live_grid_fits_the_account_order_limit():
    from backend.news import engine as E

    eng = E.NewsEngine()
    fake = _FakeMT5(1, lambda f, n: None)
    fake.limit = 5
    fake.bid, fake.ask = 99.9, 100.1
    fake.order(70, 4, 200.0)                                # one order already in from another instrument
    eng.active[1] = {"log": [], "symbol": "XAUUSD"}

    async def run(fn):
        return fn(fake)
    E.T.run, old = run, E.T.run
    try:
        spec = {"tick_size": 0.01, "digits": 2, "stops_level": 0, "point": 0.01}
        grid = [(s, 100.3 + k if s == "B" else 99.7 - k, 0.01) for k in range(4) for s in ("B", "S")]
        out = asyncio.run(eng._place(1, "XAUUSD", grid, R.merge({}), spec, 1, "CPI"))
    finally:
        E.T.run = old
    assert len(out) == 4 and sorted(x["price"] for x in out if x["side"] == "B") == [100.3, 101.3]
    assert any("allows 5 pending orders" in x["what"] for x in eng.active[1]["log"])


def test_skip_titles_and_blocking():
    from backend.news import engine as E

    r = R.merge({})
    assert R.skipped_title("FOMC Press Conference", r) == "Press Conference"
    assert R.skipped_title("Federal Funds Rate", r) is None
    eng = E.NewsEngine()
    assert eng.blocking() is None
    soon = datetime.now(UTC) + timedelta(seconds=60)
    eng.next_release = {"key": "k", "title": "CPI m/m", "time": (soon + timedelta(seconds=60)).isoformat(),
                        "t_place": soon.isoformat()}
    assert "CPI" in eng.blocking()
    eng.next_release = None
    eng.active[3] = {}
    assert eng.blocking() and E.is_news_magic(7_700_003) and not E.is_news_magic(7701)


def test_the_press_conference_after_a_traded_statement_is_skipped(api):
    from backend.news import engine as E
    from backend.news.models import NewsRun
    import backend.data.database as D

    t = datetime(2026, 12, 9, 19, 0, tzinfo=UTC)

    async def go():
        async with D.async_session() as s:
            s.add(NewsRun(user_id="u1", event_key="FOMC:2026-12-09T19:00", kind="FOMC", title="Federal Funds Rate",
                          release_time=t, mode="live", status="done", symbol="XAUUSD", rules={}, log=[], orders=[]))
            await s.commit()
        eng = E.NewsEngine()
        r = R.merge({"skip_titles": []})
        pc = {"key": "FOMC:2026-12-09T19:30", "kind": "FOMC", "title": "FOMC Press Conference", "source": "forexfactory",
              "time": (t + timedelta(minutes=30)).isoformat()}
        why = await eng.skip_reason("u1", r, pc)
        later = await eng.skip_reason("u1", r, dict(pc, key="CPI:x", time=(t + timedelta(hours=3)).isoformat()))
        by_title = await eng.skip_reason("u1", R.merge({"cluster_minutes": 0}), pc)
        await eng._record_skip("u1", r, pc, why)
        nxt = pc["key"] in eng._skipped
        return why, later, by_title, nxt
    why, later, by_title, nxt = asyncio.run(go())
    assert "30 min after FOMC 19:00" in why and later is None and "Press Conference" in by_title and nxt
