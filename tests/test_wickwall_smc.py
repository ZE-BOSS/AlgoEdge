"""SMC ZONES on the Manual Trading page (backend/wickwall/smc.py): structure, zones and 5m setups from candles only,
the same trades as the research backtest (research/r2612/smc/v1.py), no look-ahead, and short one-off alerts."""
import asyncio
import json
import os
import sys
import time

import numpy as np
import pandas as pd
import pytest

from backend.wickwall import smc as SMC

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _m5(n=12 * 24 * 40, seed=5, start=1_767_225_600, px0=1000.0):
    rng = np.random.default_rng(seed)
    px = px0 * np.exp(np.cumsum(rng.normal(0, 0.0012, n)))
    t = start + 300 * np.arange(n)
    o = np.concatenate([[px[0]], px[:-1]])
    h = np.maximum(o, px) * (1 + np.abs(rng.normal(0, 0.0004, n)))
    lo = np.minimum(o, px) * (1 - np.abs(rng.normal(0, 0.0004, n)))
    return pd.DataFrame({"t": t.astype(np.int64), "o": o, "h": h, "l": lo, "c": px})


def test_structure_breaks_and_order_blocks():
    # a clean up leg: swing high at 5, pullback to a low at 8 (bearish candle), then a close above the swing high
    c = np.array([10, 11, 12, 13, 14, 15, 14, 13, 12, 13, 14, 15, 16, 17], float)
    o = np.concatenate([[c[0]], c[:-1]])
    h, lo = np.maximum(o, c) + 0.2, np.minimum(o, c) - 0.2
    t = np.arange(len(c)) * 3600
    ev = SMC.structure(t, o, h, lo, c, 2, 3600)
    up = [e for e in ev if e["d"] == 1]
    assert up and up[0]["level"] == pytest.approx(15.2) and up[0]["i"] == 12
    lo_, hi_ = up[0]["ob"]
    assert lo_ == pytest.approx(11.8) and hi_ == pytest.approx(13.2)      # the down candle at the leg's base (bar 8)
    assert up[0]["t_close"] == t[12] + 3600


@pytest.mark.parametrize("sym", ["Volatility 100 (1s) Index", "Volatility 90 Index"])
def test_same_trades_as_the_research_backtest(sym):
    f = os.path.join(ROOT, "data", "deriv_new", sym.replace(" ", "_") + "_M5.npz")
    if not os.path.exists(f):
        pytest.skip("no local bars")
    sys.path.insert(0, os.path.join(ROOT, "research", "r2612", "smc"))
    try:
        import v1
        from core import load_m5
    finally:
        sys.path.pop(0)
    m = load_m5(sym).iloc[:30000]
    P = dict(n_htf=3, n_ltf=2, sl="htf", entry="mid", need_fvg=False, tp="r", tp_r=1.0, sl_buf=0.0, watch_h=24,
             limit_h=24)
    a = [x["r"] for x in v1.run(m, sym, P)]
    res = SMC.run(sym, m.rename(columns={"time": "t", "open": "o", "high": "h", "low": "l", "close": "c"}))
    b = [x["r"] for x in res["setups"] if x["r"] is not None]
    assert len(a) == len(b) > 10
    assert np.allclose(a, b, atol=1e-3)


def test_no_look_ahead_finished_setups_do_not_change():
    m = _m5()
    full = SMC.run("Volatility 100 (1s) Index", m)
    cut = len(m) - 12 * 24 * 8
    part = SMC.run("Volatility 100 (1s) Index", m.iloc[:cut].reset_index(drop=True))
    end = int(m.t.values[cut - 1])
    done = [(s["t"], s["side"], round(s["entry"], 6), s["status"], s["r"]) for s in part["setups"]
            if s["exit_t"] is not None or s["status"] in ("missed", "expired")]
    assert done, "the synthetic month should give some setups"
    same = [(s["t"], s["side"], round(s["entry"], 6), s["status"], s["r"]) for s in full["setups"] if s["t"] <= end]
    assert done == same[:len(done)]


def test_view_is_json_and_zones_are_read_only_rows():
    res = SMC.run("Volatility 90 (1s) Index", _m5(px0=20000.0, seed=9))
    v = SMC.view(res)
    json.dumps(v)
    assert v["trend"] in ("UP", "DOWN")
    assert all(z["method"] == "smc_poi" and z["playbook"] and z["bottom"] < z["top"] for z in v["zones"])
    assert all(m["text"] in ("BOS", "CHoCH") or m["text"].startswith("SMC") for m in v["marks"])
    assert {"trades", "setups"} <= set(v["stats"])


def test_alerts_only_fresh_taps_with_the_trend_and_setups():
    res = SMC.run("Volatility 100 Index", _m5(seed=11, px0=600.0))
    taps = [z for z in res["zones"] if z["tap_t"]]
    assert taps
    z = taps[-1]
    now = z["tap_t"] + 60
    keys = [a["key"] for a in SMC.alerts(res, now) if a["kind"] == "tap"]
    if z["status"].startswith("tapped (against"):
        assert not any(str(z["tap_t"]) in k for k in keys)
    else:
        assert any(str(z["tap_t"]) in k for k in keys)
    assert not [a for a in SMC.alerts(res, z["tap_t"] + SMC.TAP_ALERT_S + 1) if a["time"] == z["tap_t"]]
    title, body = SMC.alert_text("Volatility 100 Index", {"kind": "setup", "side": "BUY", "setup": {
        "entry": 600.5, "sl": 598.0, "tp": 603.0, "tp2": 610.0}})
    assert title.startswith("V100 SMC BUY") and "Limit 600.500" in body and len(body) < 200


def test_engine_alerts_once_and_skips_old_ones_after_a_restart(monkeypatch):
    from types import SimpleNamespace as NS

    from backend.wickwall import engine as E
    from backend.wickwall import notify as N
    now = time.time()
    zone = {"side": "BUY", "top": 101.0, "bottom": 100.0, "method_label": "1H demand (BOS)"}
    alerts = [{"key": "smc:X:tap:1", "kind": "tap", "side": "BUY", "zone": zone, "time": now - 60},
              {"key": "smc:X:tap:2", "kind": "tap", "side": "BUY", "zone": zone, "time": now - 900}]

    async def scan(s, use_cache=True):
        return {"symbol": s}
    monkeypatch.setattr(SMC, "scan", scan)
    monkeypatch.setattr(SMC, "alerts", lambda res, now=None: alerts)
    monkeypatch.setattr(E, "sends_market_alerts", lambda: True)
    sent = []

    async def notify(*a, **k):
        sent.append(a)
    monkeypatch.setattr(N, "notify", notify)
    st = NS(user_id="u1", alerts=True, ui={"values": {"smcAlerts": ["Volatility 100 Index", "Gold"]}})
    eng = E.WickwallEngine()
    assert eng.smc_watch(st) == ["Volatility 100 Index"]
    assert eng.smc_watch(NS(ui=None)) == SMC.SYMBOLS
    asyncio.run(eng._smc(st))
    assert len(sent) == 1 and sent[0][1] == "zone"            # the 15-minute-old tap was not re-sent after the restart
    asyncio.run(eng._smc(st))
    assert len(sent) == 1
    eng2 = E.WickwallEngine()
    eng2._started -= 3600                                      # running for an hour: a 15-minute-old tap is new to it
    asyncio.run(eng2._smc(st))
    assert len(sent) == 3
    asyncio.run(eng2._smc(NS(user_id="u1", alerts=False, ui=None)))
    assert len(sent) == 3


def test_chart_route_shows_smc_zones_marks_and_lines(monkeypatch):
    from types import SimpleNamespace as NS

    from backend.api.routes import wickwall as R
    from backend.mt5.data_fetcher import DataFetcher
    m = _m5(n=12 * 24 * 20)
    res = SMC.run("Volatility 100 Index", m)

    async def chart_sym(s):
        return s

    async def hist(sym, tf, count=0, **k):
        x = m.tail(count)
        return pd.DataFrame({"time": x.t, "open": x.o, "high": x.h, "low": x.l, "close": x.c})

    async def zone_map(*a, **k):
        return {"auto": [{"side": "BUY", "top": 1, "bottom": 0}], "mine": []}

    async def scan(s, use_cache=True):
        return res

    async def empty(*a, **k):
        return []

    async def tick(s):
        return None
    monkeypatch.setattr(R, "_chart_sym", chart_sym)
    monkeypatch.setattr(DataFetcher, "get_historical_data", staticmethod(hist))
    monkeypatch.setattr(R, "_zone_map", zone_map)
    monkeypatch.setattr(SMC, "scan", scan)
    monkeypatch.setattr(R.O, "positions", empty)
    monkeypatch.setattr(R.L, "tick", tick)
    out = asyncio.run(R.chart("Volatility 100 Index", "H1", 300, "", "smc", NS(id="u1")))
    json.dumps(out, default=str)
    assert out["smc"] and "marks" not in out["smc"] and out["marks"] and out["lines"]
    assert all(z["method"] == "smc_poi" for z in out["zones"]) and out["signals"] == []
    out = asyncio.run(R.chart("Volatility 100 Index", "H1", 300, "", "wickwall", NS(id="u1")))
    assert out["smc"] is None and out["marks"] == [] and out["zones"][0]["top"] == 1
    paths = {r.path for r in R.router.routes}
    assert "/api/wickwall/smc" in paths
