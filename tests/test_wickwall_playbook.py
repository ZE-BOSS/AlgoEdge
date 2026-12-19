"""VOL PLAYBOOK v2 on the Manual Trading page (backend/wickwall/playbook.py): the port of the TradingView script,
TradingView's candles from 1-hour bars, the alerts, the one-tap trades and how the engine manages them."""
import asyncio
import time

import numpy as np
import pandas as pd
import pytest

from backend.wickwall import playbook as PB


def _h1(n_hours=24 * 120, seed=3, start=1_767_225_600):           # 2026-01-01 00:00 UTC
    rng = np.random.default_rng(seed)
    px = 10_000 * np.exp(np.cumsum(rng.normal(0, 0.004, n_hours)))
    t = start + 3600 * np.arange(n_hours)
    o = np.concatenate([[px[0]], px[:-1]])
    h = np.maximum(o, px) * (1 + np.abs(rng.normal(0, 0.0015, n_hours)))
    lo = np.minimum(o, px) * (1 - np.abs(rng.normal(0, 0.0015, n_hours)))
    return pd.DataFrame({"t": t.astype(np.int64), "o": o, "h": h, "l": lo, "c": px})


def test_names_setups_and_instruments():
    assert PB.ticker("Volatility 90 (1s) Index") == "VOLATILITY_90_1S_INDEX"
    assert PB.mt5_name("VOLATILITY_25_INDEX") == "Volatility 25 Index"
    assert PB.mt5_name("VOLATILITY_10_1S_INDEX") == "Volatility 10 (1s) Index"
    st = PB.setup("Volatility 90 (1s) Index")
    assert st["name"] == "ZONE-4H touch at 4H swing zones · 2R week" and st["grade"] == 2 and st["lot_min"] == 0.1
    assert PB.setup("Volatility 25 Index")["name"].startswith("VTR-4H trend rider")
    assert PB.setup("Volatility 50 Index")["be"] and PB.setup("Volatility 5 (1s) Index")["tp_r"] < 0
    assert PB.setup("XAUUSD") is None and not PB.has_setup("Crash 1000 Index")
    ins = PB.instruments()
    assert ins[0]["symbol"] == "Volatility 90 (1s) Index" and len(ins) == len(PB.PRESETS)
    assert all(ins[i]["grade"] >= ins[i + 1]["grade"] for i in range(len(ins) - 1))


def test_tradingview_candles_start_at_athens_midnight():
    h1 = _h1(24 * 10)
    h4, d1 = PB.tv_candles(h1, now=2e9)
    # winter: 4H candles open at 22:00, 02:00, 06:00 ... UTC; days at 22:00 UTC
    assert {int(x) % 86400 // 3600 for x in h4.t} == {22, 2, 6, 10, 14, 18}
    assert {int(x) % 86400 // 3600 for x in d1.t} == {22}
    # a candle over the October clock change (Athens 04:00 -> 03:00) is 5 hours long: not closed after 4
    t0 = int(pd.Timestamp("2026-10-24 21:00", tz="UTC").timestamp())          # Sun 25 Oct 00:00 Athens (EEST)
    assert PB._local_end(t0, PB.H4) - t0 == 5 * 3600
    assert PB._local_end(int(pd.Timestamp("2026-03-28 22:00", tz="UTC").timestamp()), PB.D1) - \
        int(pd.Timestamp("2026-03-28 22:00", tz="UTC").timestamp()) == 23 * 3600
    # a candle is built from its four hours
    k = 3
    a = int(h4.t.iloc[k])
    part = h1[(h1.t >= a) & (h1.t < a + 4 * 3600)]
    assert h4.h.iloc[k] == pytest.approx(part.h.max()) and h4.c.iloc[k] == pytest.approx(part.c.iloc[-1])
    # the candle still forming is left out
    last = float(h1.t.iloc[-1])
    h4b, d1b = PB.tv_candles(h1, now=last + 1800)
    assert len(h4b) == len(h4) - 1 and len(d1b) == len(d1) - 1
    # summer: 21:00, 01:00 ...
    h4s, _ = PB.tv_candles(_h1(24 * 5, start=1_783_036_800), now=2e9)                   # July 2026
    assert {int(x) % 86400 // 3600 for x in h4s.t} == {21, 1, 5, 9, 13, 17}


def test_previous_day_and_week_are_local_and_complete():
    h4, d1 = PB.tv_candles(_h1(24 * 40), now=2e9)
    t4 = h4.t.values
    pdh, pdl, _, _, _ = PB._prev_period(t4, d1, "D")
    pwh, pwl = PB._prev_period(t4, d1, "W")
    for i in range(30, len(t4), 7):
        day0 = PB._local_start(np.array([t4[i]]), "D")[0]
        prev = d1[d1.t < day0].iloc[-1]
        assert pdh[i] == prev.h and pdl[i] == prev.l                     # never the day the candle is in
        wk0 = PB._local_start(np.array([t4[i]]), "W")[0]
        before = d1[d1.t < wk0]
        last_wk = PB._local_start(np.array([int(before.t.iloc[-1])]), "W")[0]
        rows = before[PB._local_start(before.t.values, "W") == last_wk]
        assert pwh[i] == rows.h.max() and pwl[i] == rows.l.min()


@pytest.mark.parametrize("sym", [x["symbol"] for x in PB.instruments()])
def test_every_setup_runs_one_trade_at_a_time(sym):
    h4, d1 = PB.tv_candles(_h1(24 * 150, seed=len(sym)), now=2e9)
    res = PB.run(sym, h4, d1)
    tr = res["trades"]
    for a, b in zip(tr, tr[1:]):
        assert b["entry_time"] >= a["exit_time"]                        # one trade at a time, as the script trades
    st = res["setup"]
    for x in tr:
        s = 1 if x["side"] == "BUY" else -1
        assert x["exit_time"] - x["entry_time"] <= st["hold"] * PB.H4
        assert s * (x["entry"] - x["sl"]) > 0 and s * (x["tp"] - x["entry"]) > 0
    taken = [x for x in res["signals"] if x["taken"]]
    assert len(taken) == len(tr) + (1 if res["open"] else 0)
    assert res["direction"] in ("UP", "DOWN", "mixed") and res["bar_close"] == int(h4.t.iloc[-1]) + PB.H4
    for z in res["zones"]:
        assert z["top"] >= z["bottom"] and z["side"] in ("BUY", "SELL") and z["key"].startswith("pb:")
    if res["signals"]:
        p = PB.signal_payload(sym, res, res["signals"][-1])
        assert {"side", "entry", "sl", "tp1", "tp2", "zone", "confirmations", "valid", "exit_by"} <= set(p)


def _scan_result(sym="Volatility 90 (1s) Index", side="BUY", entry=1000.0, sl=990.0, tp=1020.0):
    st = PB.setup(sym)
    bar = int(time.time()) - 60
    sig = {"i": 99, "time": bar, "bar_time": bar - PB.H4, "side": side, "entry": entry, "sl": sl, "tp": tp,
           "risk": abs(entry - sl) + st["cost"] / 2, "valid": True, "taken": True, "skip_reasons": []}
    return {"setup": st, "signals": [sig], "trades": [], "zones": [], "lines": [], "open": None, "direction": "UP",
            "atr": 5.0, "bar_close": bar, "symbol": sym, "stats": {"trades": 0}}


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


def test_engine_stores_and_alerts_a_new_setup_once(db, monkeypatch):
    from types import SimpleNamespace as NS

    from backend.wickwall import engine as E
    from backend.wickwall import notify as N
    from backend.wickwall.models import WickwallSignal, WickwallTicket
    sym = "Volatility 90 (1s) Index"
    res = _scan_result(sym)

    async def scan(s, use_cache=True):
        assert s == sym
        return res
    monkeypatch.setattr(PB, "scan", scan)
    monkeypatch.setattr(E, "sends_market_alerts", lambda: True)
    sent, cards = [], []

    async def notify(uid, kind, title, body="", level="info", data=None, telegram=True):
        sent.append((kind, title, body, data, telegram))
    monkeypatch.setattr(N, "notify", notify)

    async def send_ticket(title, body, token, side, lots):
        cards.append((title, token, side, lots))
        return True
    monkeypatch.setattr(E.tap_trade_bot, "send_ticket", send_ticket)
    st = NS(user_id="u1", alerts=True, ui={"values": {"pbAlerts": [sym], f"lots:{sym}": 0.2}})
    eng = E.WickwallEngine()
    assert eng.playbook_watch(st) == [sym]
    assert sym in eng.playbook_watch(NS(ui=None)) and "Volatility 30 (1s) Index" not in eng.playbook_watch(NS(ui=None))

    async def go():
        await eng._playbook(st)
        await eng._playbook(st)                                      # the same candle again: nothing new
        from backend.data.database import async_session
        from sqlalchemy import select
        async with async_session() as s:
            sigs = (await s.execute(select(WickwallSignal))).scalars().all()
            tks = (await s.execute(select(WickwallTicket))).scalars().all()
        return sigs, tks
    sigs, tks = asyncio.run(go())
    assert len(sigs) == 1 and sigs[0].grade == "PB" and sigs[0].alerted and sigs[0].payload["strategy"] == "playbook"
    assert len(tks) == 1 and tks[0].source == "PLAYBOOK" and tks[0].result["exit_by"] == res["bar_close"] + 30 * PB.H4
    assert len(cards) == 1 and cards[0][2] == "BUY" and cards[0][3] == [0.1, 0.2, 0.4]
    from backend.wickwall import tickets as TK
    assert TK.lot_choices(None, TK.min_lot("Volatility 50 Index")) == [4.0, 8.0]
    assert TK.lot_choices(0.1, TK.min_lot("Volatility 10 (1s) Index")) == [0.5]
    assert len(sent) == 1 and sent[0][4] is False and "VOL PLAYBOOK" in sent[0][1] and "Target" in sent[0][2]


def test_old_candle_after_a_restart_is_stored_not_alerted(db, monkeypatch):
    from types import SimpleNamespace as NS

    from backend.wickwall import engine as E
    from backend.wickwall import notify as N
    res = _scan_result()
    res["signals"][0]["time"] = res["bar_close"] = int(time.time()) - 3 * 3600

    async def scan(s, use_cache=True):
        return res
    monkeypatch.setattr(PB, "scan", scan)
    monkeypatch.setattr(E, "sends_market_alerts", lambda: True)
    sent = []

    async def notify(*a, **k):
        sent.append(a)
    monkeypatch.setattr(N, "notify", notify)
    st = NS(user_id="u1", alerts=True, ui={"values": {"pbAlerts": ["Volatility 90 (1s) Index"]}})
    asyncio.run(E.WickwallEngine()._playbook(st))
    assert not sent


def test_playbook_ticket_places_one_position_and_the_engine_manages_it(db, monkeypatch):
    from types import SimpleNamespace as NS

    from backend.wickwall import engine as E
    from backend.wickwall import live as L
    from backend.wickwall import notify as N
    from backend.wickwall import orders as O
    from backend.wickwall import tickets as TK
    sym = "Volatility 50 Index"                                      # uses breakeven at +1R, a day's hold
    st_ = PB.setup(sym)
    price = {"p": 70.0}

    async def tick(s):
        return {"bid": price["p"], "ask": price["p"]}
    monkeypatch.setattr(L, "tick", tick)
    placed, moved, closed = [], [], []

    async def place_legs(symbol, side, lots, sl, targets):
        placed.append((symbol, side, lots, sl, targets))
        pos.append(dict(the_pos))
        return {"success": True, "legs": [{"leg": None, "lots": lots[0], "tp": targets[0], "success": True, "ticket": 901,
                                           "price": 70.02}]}
    monkeypatch.setattr(O, "place_legs", place_legs)
    pos = []
    the_pos = {"ticket": 901, "symbol": sym, "side": "BUY", "lots": 4.0, "entry": 70.02, "sl": 69.0, "tp": 72.0,
               "price": 70.5, "profit": 1.0, "magic": O.WICKWALL_MAGIC, "time": 0, "comment": "", "source": "platform"}
    terminal = {"up": True}

    async def platform_positions(syms):
        if not terminal["up"]:
            return None
        return [dict(p, price=price["p"]) for p in pos if p["symbol"] in syms]
    monkeypatch.setattr(O, "platform_positions", platform_positions)

    async def volume_limits(symbol):
        return 4.0, 0.01
    monkeypatch.setattr(O, "volume_limits", volume_limits)

    async def set_sltp(ticket, sl, tp):
        moved.append((ticket, sl, tp))
        return {"success": True, "sl": sl, "tp": tp}
    monkeypatch.setattr(O, "set_sltp", set_sltp)

    broker = {"closes": True}

    async def close(ticket, volume=None, comment=""):
        closed.append((ticket, comment))
        if not broker["closes"]:
            return {"success": False, "error": "off quotes"}
        pos.clear()
        return {"success": True}
    monkeypatch.setattr(O, "close", close)
    notes = []

    async def notify(uid, kind, title, body="", level="info", data=None, telegram=True):
        notes.append(body)
    monkeypatch.setattr(N, "notify", notify)

    async def go():
        payload = {"side": "BUY", "grade": "PB", "entry": 70.0, "sl": 69.0, "tp1": 72.0, "tp2": 72.0}
        exit_by = int(time.time()) + 3600
        tok = await TK.create("u1", sym, payload, source="PLAYBOOK", meta={"exit_by": exit_by, "rr": 1.01, "signal_time": 777})
        d = TK.as_dict(await TK.get(tok))
        assert d["default_exit"] == "playbook" and d["lot_min"] == 4.0
        below = await TK.fire(tok, 0.1, "u1", via="telegram")      # below V50's 4-lot minimum: refused, not raised
        assert not below["ok"] and "minimum lot" in below["error"] and not placed and (await TK.get(tok)).status == "open"
        out = await TK.fire(tok, 4.0, "u1", via="site")
        assert out["ok"] and out["exit_mode"] == "playbook" and out["tickets"] == [901]
        assert placed == [(sym, "BUY", [4.0], 69.0, [72.0])]
        t = await TK.get(tok)
        assert t.status == "fired" and t.result["managed"] and t.result["be"] and t.result["fill"] == 70.02
        # the same setup again (another ticket, e.g. the page and Telegram): refused, one trade at a time
        tok2 = await TK.create("u1", sym, payload, source="PLAYBOOK", meta={"exit_by": exit_by, "rr": 1.01, "signal_time": 777})
        again = await TK.fire(tok2, 4.0, "u1")
        assert not again["ok"] and "already open" in again["error"] and len(placed) == 1
        eng = E.WickwallEngine()
        st = NS(user_id="u1", alerts=True)
        terminal["up"] = False                                     # the terminal does not answer: nothing is given up
        await eng._manage_playbook(st)
        assert not (await TK.get(tok)).result.get("done")
        terminal["up"] = True
        price["p"] = 70.6                                          # not +1R yet
        await eng._manage_playbook(st)
        assert not moved
        price["p"] = 71.1                                          # +1R: stop to breakeven + the cost
        await eng._manage_playbook(st)
        assert moved and moved[0][1] == pytest.approx(70.02 + st_["cost"]) and (await TK.get(tok)).result["be_done"]
        await eng._manage_playbook(st)
        assert len(moved) == 1                                     # once
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallTicket
        async with async_session() as s:
            row = await s.get(WickwallTicket, t.id)
            row.result = {**row.result, "exit_by": int(time.time()) - 1}
            await s.commit()
        broker["closes"] = False                                   # the day is up but the close is refused: retried
        await eng._manage_playbook(st)
        assert not (await TK.get(tok)).result.get("done") and any("could not close" in n for n in notes)
        broker["closes"] = True
        await eng._manage_playbook(st)                             # closed now
        assert closed[-1] == (901, "PLAYBOOK time exit") and (await TK.get(tok)).result["done"]
        assert any("is up" in n for n in notes) and any("breakeven" in n for n in notes)
    asyncio.run(go())


def test_routes_for_the_playbook_are_registered():
    from backend.api.routes.wickwall import router
    paths = {r.path for r in router.routes}
    assert {"/api/wickwall/playbook", "/api/wickwall/playbook/order"} <= paths


def test_smart_and_one_tp_orders_are_one_trade(monkeypatch):
    from backend.api.routes import wickwall as R
    seen = {}

    async def levels(user_id, sym, side, sl):
        seen["called"] = True
        raise R.HTTPException(400, "stop here")
    monkeypatch.setattr(R, "_levels", levels)

    async def settings(uid):
        return None
    monkeypatch.setattr(R, "_settings", settings)
    monkeypatch.setattr(R.DSC, "rules", lambda st: {"require_reason": False})

    async def state(uid, rules):
        return {}
    monkeypatch.setattr(R.DSC, "state", state)
    monkeypatch.setattr(R.DSC, "check", lambda ds, sym, side: [])
    body = R.OrderIn(symbol="XAUUSD", side="BUY", lots=0.1, n_tps=3, exit_mode="smart", tps=[1.0, 2.0, 3.0])
    with pytest.raises(R.HTTPException):
        asyncio.run(R.place_order("u1", body))
    assert seen["called"]
    fixed = body.model_copy(update={"n_tps": 1, "tps": [3.0], "leg_lots": None})
    assert fixed.n_tps == 1 and fixed.tps == [3.0]
