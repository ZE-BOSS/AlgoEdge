"""
tests/test_wickwall.py - WICKWALL v2 (Manual Trading page).

The fixture is the last ~8 weeks of Deriv gold and US Tech 100 bars (Deriv API, Dec 2026). The frozen numbers below
come from the same code that reproduced the optimization report on the full year (gold 161 trades / +40.3R, US Tech
100 trades / +55.4R); a change that moves them changed the strategy, not just the code.
"""
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from backend.wickwall import review as RV
from backend.wickwall import strategy as S

FX = Path(__file__).parent / "fixtures" / "wickwall"


def frames(key: str) -> dict:
    return {g: pd.read_csv(FX / f"{key}_{g}.csv.gz") for g in (300, 900, 3600, 14400, 86400)}


@pytest.fixture(scope="module")
def gold():
    return frames("XAUUSD")


@pytest.fixture(scope="module")
def ustech():
    return frames("USTECH")


def test_backtest_matches_frozen_results(gold, ustech):
    g = S.backtest(gold, S.PROFILES["XAUUSD"])
    n = S.backtest(ustech, S.PROFILES["US Tech 100"])
    assert (len(g), round(sum(t["R"] for t in g), 2)) == (44, 6.48)
    assert (len(n), round(sum(t["R"] for t in n), 2)) == (23, 9.14)


def test_profiles_are_the_tested_rules():
    assert S.PROFILES["XAUUSD"]["zones"] == ("pdw", "clu4") and S.PROFILES["XAUUSD"]["p1"] == 0.5
    assert S.PROFILES["US Tech 100"]["zones"] == ("piv1", "piv4") and S.PROFILES["US Tech 100"]["p1"] == 0.75
    assert S.PROFILES["US Tech 100"]["trend_filter"] and not S.PROFILES["XAUUSD"]["trend_filter"]
    assert S.canonical("NAS100") == "US Tech 100" and S.canonical("gold") == "XAUUSD" and S.canonical("EURUSD") is None


def test_active_zones_are_well_formed(gold, ustech):
    for fr, sym in ((gold, "XAUUSD"), (ustech, "US Tech 100")):
        now = int(fr[300].t.values[-1] + 300)
        zs = S.active_zones(fr, S.PROFILES[sym])
        assert zs, sym
        for z in zs:
            assert z["top"] > z["bottom"] and z["side"] in ("BUY", "SELL")
            assert z["born"] <= now < z["expires"]


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_levels_geometry(gold, side):
    prof = S.PROFILES["XAUUSD"]
    px = float(gold[300].c.values[-1])
    lv = S.levels(gold, prof, side, px)
    s = 1 if side == "BUY" else -1
    assert lv["ok"]
    assert s * (px - lv["sl"]) > 0                       # stop on the losing side
    assert s * (lv["tp1"] - px) > 0 and s * (lv["tp2"] - lv["tp1"]) >= 0
    assert lv["risk_price"] >= S.COMMON["slmin"] * lv["atr15"] - 1e-9


def test_levels_respects_a_stop_override(gold):
    px = float(gold[300].c.values[-1])
    lv = S.levels(gold, S.PROFILES["XAUUSD"], "BUY", px, sl_override=px - 5)
    assert lv["sl"] == px - 5 and "stop set by you" in lv["notes"]
    bad = S.levels(gold, S.PROFILES["XAUUSD"], "BUY", px, sl_override=px + 5)
    assert not bad["ok"]


def _m5(prices, t0=1_700_000_000):
    rows = [{"t": t0 + 300 * i, "o": p, "h": p + 0.5, "l": p - 0.5, "c": p} for i, p in enumerate(prices)]
    return {300: pd.DataFrame(rows)}


def test_exit_outcomes():
    t0 = 1_700_000_000
    fr = _m5([100, 101, 103, 105, 110], t0)
    # buy at 100, stop 98, TP1 101, TP2 110
    _, out = RV.exit_checks(fr, "BUY", 100, 98, 101, 110, t0, t0 + 1500, 110, True)
    assert out == "TP2"
    _, out = RV.exit_checks(fr, "BUY", 100, 98, 101, 110, t0, t0 + 1500, 98, False)
    assert out == "SL"
    checks, out = RV.exit_checks(fr, "BUY", 100, 98, 101, 110, t0, t0 + 1500, 104, False)
    assert out == "HAND"
    assert checks[0]["ok"] is False                      # TP1 was reached and half was not taken


def test_entry_checks_shape(gold):
    prof = S.PROFILES["XAUUSD"]
    ts = int(gold[300].t.values[-1] + 300)
    px = float(gold[300].c.values[-1])
    zs = S.active_zones(gold, prof)
    checks, info = RV.entry_checks(gold, prof, "BUY", ts, px, px - 8, zs, losses_today=2)
    rules = {c["rule"]: c for c in checks}
    assert rules["Fewer than 2 losses today"]["ok"] is False
    assert info["grade"] in ("A+", "A", "-")


def test_zone_checks(gold):
    prof = S.PROFILES["XAUUSD"]
    zs = S.active_zones(gold, prof)
    z = zs[0]
    checks = RV.zone_checks(gold, prof, {"top": z["top"], "bottom": z["bottom"]}, zs)
    assert any(c["rule"] == "Matches the algorithm's map" and c["ok"] for c in checks)


def test_user_zone_objects_split_rejections_from_active_zones():
    from backend.wickwall.engine import user_zone_objects, zone_dicts
    now = datetime.now(timezone.utc)
    rows = [SimpleNamespace(id=1, auto_id="clu4:123", status="rejected", side="SELL", top=10, bottom=9, valid_until=None, created_at=now),
            SimpleNamespace(id=2, auto_id=None, status="active", side="BOTH", top=20, bottom=19, valid_until=None, created_at=now),
            SimpleNamespace(id=3, auto_id="piv1:5", status="active", side="BUY", top=5, bottom=4, valid_until=None, created_at=now)]
    zs, rejected = user_zone_objects(rows)
    assert rejected == {"clu4:123", "piv1:5"}            # a corrected zone replaces the algorithm's original
    assert sorted(z.side for z in zs) == ["D", "D", "S"]
    assert {d["side"] for d in zone_dicts(rows) if d["id"] == "db:2"} == {"BUY", "SELL"}


def test_messages_are_concise():
    from backend.wickwall.engine import signal_message
    sig = {"grade": "A+", "side": "SELL", "entry": 3808.73, "sl": 3817.79, "tp1": 3803.5, "tp2": 3752.96, "tp2_r": 5.9,
           "zone": {"method_label": "previous day / week high-low", "bottom": 3786.7, "top": 3809.7},
           "confirmations": ["15m sweep and reclaim", "5m pin bar / hammer / shooting star"]}
    msg = signal_message("XAUUSD", sig)
    assert msg.count("\n") == 3 and "SELL" in msg and "A+" in msg


def test_routes_are_registered():
    from backend.api.routes.wickwall import router
    paths = {r.path for r in router.routes}
    for p in ("/api/wickwall/order", "/api/wickwall/preview", "/api/wickwall/zones", "/api/wickwall/zones/thread",
              "/api/wickwall/journal", "/api/wickwall/modify", "/api/wickwall/close", "/api/wickwall/brief"):
        assert p in paths, p


# ── Fixes from the 12 Dec review: two trades per order, journal after a fill, one server for market alerts ──

def test_split_lots_two_trades_and_minimum_lot():
    from backend.wickwall.orders import split_lots
    assert split_lots(0.10, 0.01, 0.01) == (0.05, 0.05, None)
    assert split_lots(0.03, 0.01, 0.01) == (0.01, 0.02, None)        # the runner takes the odd step
    a, b, note = split_lots(0.01, 0.01, 0.01)                         # cannot halve the minimum lot
    assert (a, b) == (0.01, 0.01) and "minimum" in note
    assert split_lots(1.0, 0.1, 0.1) == (0.5, 0.5, None)


def test_exit_checks_tp1_trade(gold):
    m5 = gold[300]
    t0, t1 = int(m5.t.values[-50]), int(m5.t.values[-10])
    e = float(m5.c.values[-50])
    chk, out = RV.exit_checks(gold, "BUY", e, e - 2.0, e + 1.0, e + 6.0, t0, t1, e + 1.0, False, leg="tp1")
    assert out == "TP1" and chk[0]["ok"] is True
    _, out = RV.exit_checks(gold, "BUY", e, e - 2.0, e + 1.0, e + 6.0, t0, t1, e - 2.0, False, leg="tp1")
    assert out == "SL"
    _, out = RV.exit_checks(gold, "BUY", e, e - 2.0, e + 1.0, e + 6.0, t0, t1, e + 0.3, False, leg="tp1")
    assert out == "HAND"


def test_journal_counts_a_pair_once():
    from backend.api.routes.wickwall import _group_results
    row = lambda i, g, lots, r: SimpleNamespace(id=i, group_id=g, lots=lots, r_result=r, status="CLOSED", rules_followed=True)
    res = _group_results([row(1, 7, 0.05, 0.5), row(2, 7, 0.05, 0.0), row(3, None, 0.1, -1.0)])
    assert sorted(x["r"] for x in res) == [-1.0, 0.25]


def test_market_alerts_from_one_server(monkeypatch):
    from backend.wickwall import engine as E
    monkeypatch.delenv("WICKWALL_ALERT_SERVER", raising=False)
    monkeypatch.setenv("ALGOEDGE_SERVER_ROLE", "live")
    assert E.sends_market_alerts()
    monkeypatch.setenv("ALGOEDGE_SERVER_ROLE", "demo")
    assert not E.sends_market_alerts()
    monkeypatch.setenv("WICKWALL_ALERT_SERVER", "demo")
    assert E.sends_market_alerts()


def test_order_answers_ok_once_filled_even_if_the_journal_fails(monkeypatch):
    import asyncio
    from backend.api.routes import wickwall as R

    async def levels(*a, **k):
        return {"ok": True, "side": "BUY", "entry": 100.0, "sl": 98.0, "tp1": 101.0, "tp2": 106.0, "risk_price": 2.0}

    async def vol(*a, **k):
        return 0.01, 0.01

    async def pair(*a, **k):
        return {"success": True, "notes": [], "legs": [
            {"leg": "tp1", "lots": 0.01, "tp": 101.0, "success": True, "ticket": 11},
            {"leg": "runner", "lots": 0.01, "tp": 106.0, "success": True, "ticket": 12}]}

    async def broken(*a, **k):
        raise RuntimeError("database down")

    monkeypatch.setattr(R, "_levels", levels)
    monkeypatch.setattr(R.O, "place_legs", pair)
    monkeypatch.setattr(R, "_volume_limits", vol)
    monkeypatch.setattr(R, "_settings", broken)
    out = asyncio.run(R.order(R.OrderIn(symbol="XAUUSD", side="BUY", lots=0.02, entry_reason="test"),
                              user=SimpleNamespace(id="u")))
    assert out["ok"] is True and out["tickets"] == [11, 12]
    assert any("journal" in w for w in out["warnings"])
