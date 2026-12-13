"""Manual Trading order flow (backend/wickwall/flow.py), retest counting, and the bot resuming after a restart."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.wickwall import flow as F
from backend.wickwall import review as RV

DAY = date(2026, 12, 7)


def _minutes(start: datetime, n: int, px: float, step: float = 0.0, buy: float = 10, sell: float = 10, big: float = 0):
    idx = pd.date_range(start, periods=n, freq="1min")
    close = px + step * np.arange(n)
    return pd.DataFrame({"open": close, "high": close + 0.1, "low": close - 0.1, "close": close,
                         "volume": buy + sell, "buy": float(buy), "sell": float(sell), "big_buy": float(big),
                         "big_sell": 0.0, "pv": close * (buy + sell)}, index=idx).rename_axis("minute")


@pytest.fixture
def md(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKETDATA_DIR", str(tmp_path))
    monkeypatch.setenv("MARKETDATA_SOURCE", "databento")
    F._cache.clear()
    from backend.marketdata import store
    return store


def test_flow_bars_from_the_minute_store(md):
    start = datetime(2026, 12, 7, 0, 0)
    md.write_day("GC.v.0", DAY, _minutes(start, 600, 3700.0, 0.01, buy=30, sell=10))
    b = F.flow_bars("XAUUSD", "M15", 40, end=datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc))
    assert len(b) == 40
    row = b.iloc[-1]
    assert row["buy"] == 15 * 30 and row["sell"] == 15 * 10 and row["delta"] == 15 * 20
    assert int(row["time"]) % 900 == 0


def test_usdx_moves_against_the_euro_and_counts_dollar_flow(md):
    start = datetime(2026, 12, 7, 0, 0)
    n = 300
    # euro futures rising, sellers of euro (= dollar buyers) light; other legs flat
    md.write_day("6E.v.0", DAY, _minutes(start, n, 1.10, 0.0001, buy=50, sell=10))
    for fut, px in (("6J.v.0", 0.0067), ("6B.v.0", 1.30), ("6C.v.0", 0.72), ("6S.v.0", 1.20)):
        md.write_day(fut, DAY, _minutes(start, n, px, 0.0, buy=5, sell=5))
    m = F.usdx_minutes(start, start + timedelta(minutes=n))
    assert len(m) == n
    assert m["close"].iloc[-1] < m["close"].iloc[0]          # euro up = dollar index down
    assert 80 < m["close"].iloc[0] < 130                     # a DXY-like level
    # 50 euro contracts bought per minute = euros bought, dollars sold
    assert m["sell"].iloc[0] > m["buy"].iloc[0]
    assert m["sell"].iloc[0] == pytest.approx((50 * 125_000 * 1.10 + 5 * 12_500_000 * 0.0067 + 5 * 62_500 * 1.30
                                               + 5 * 100_000 * 0.72 + 5 * 125_000 * 1.20) / 1e6, rel=1e-6)


def _bars(close, vol, delta, high=None, low=None, big_buy=None, big_sell=None):
    n = len(close)
    close = np.asarray(close, float)
    high = np.asarray(high if high is not None else close + 0.5, float)
    low = np.asarray(low if low is not None else close - 0.5, float)
    vol = np.asarray(vol, float)
    delta = np.asarray(delta, float)
    return pd.DataFrame({"time": np.arange(n) * 900, "open": close, "high": high, "low": low, "close": close,
                         "of_vol": vol, "delta": delta, "delta_h2": delta / 2, "buy": (vol + delta) / 2,
                         "sell": (vol - delta) / 2, "big_buy": big_buy if big_buy is not None else np.zeros(n),
                         "big_sell": big_sell if big_sell is not None else np.zeros(n)})


def test_absorption_flags():
    n = 30
    close = np.full(n, 100.0)
    vol = np.full(n, 100.0)
    delta = np.zeros(n)
    high, low = close + 0.5, close - 0.5
    # last bar: three times the volume, buyers hitting the ask (+150), price closes at its low -> sellers absorbing
    vol[-1], delta[-1], high[-1], low[-1], close[-1] = 300, 150, 101.0, 99.0, 99.1
    out = F.analyse(_bars(close, vol, delta, high, low))
    assert "absorb_bear" in out["bars"][-1]["flags"]
    assert "absorb_bull" not in out["bars"][-1]["flags"]
    # the mirror: heavy selling, close near the high -> buyers absorbing
    delta[-1], close[-1] = -150, 100.9
    out = F.analyse(_bars(close, vol, delta, high, low))
    assert "absorb_bull" in out["bars"][-1]["flags"]


def test_divergence_new_high_on_weaker_buying():
    n = 30
    close = np.linspace(100, 104, n)
    high = close + 0.2
    delta = np.full(n, 5.0)
    high[-10] = 106                       # an earlier high, made on strong buying up to then
    delta[-9:] = -8.0                     # then net selling while price grinds up to a new high
    high[-1] = 106.5
    out = F.analyse(_bars(close, np.full(n, 100.0), delta, high=high))
    assert "div_bear" in out["bars"][-1]["flags"]


def test_state_and_zone_verdict():
    n = 40
    close = np.concatenate([np.full(30, 100.0), np.linspace(100, 104, 10)])
    delta = np.concatenate([np.zeros(30), np.full(10, -20.0)])    # price up, cvd down
    b = _bars(close, np.full(n, 100.0), delta)
    out = F.analyse(b)
    assert out["state"]["label"].startswith("Buyers fading")
    out["bars"][-1]["flags"].append("absorb_bear")
    z = F.at_zone(out["bars"], out["state"], [{"side": "SELL", "top": 104.5, "bottom": 103.8, "method_label": "x"}],
                  104.0, 1.0)
    assert z["direction"] == "down" and z["verdict"] == "order flow supports a rejection here"
    assert F.at_zone(out["bars"], out["state"], [{"side": "SELL", "top": 120, "bottom": 119}], 104.0, 1.0) is None


def test_rejections_count_visits_not_bars():
    t = np.arange(20) * 900
    h = np.full(20, 99.0)
    c = np.full(20, 98.5)
    for i in (3, 4, 12):                  # two visits: bars 3-4 together, bar 12 later
        h[i] = 100.4
    df = pd.DataFrame({"t": t, "o": c, "h": h, "l": c - 0.5, "c": c})
    n, last = RV.rejections(df, 100.5, 100.0, "SELL")
    assert n == 2 and last == 12 * 900
    assert RV.rejections(df, 100.5, 100.0, "BUY")[0] == 0


def test_source_of():
    assert F.source_of("XAUUSD")["future"] == "GC.v.0"
    assert F.source_of("US Tech 100")["future"] == "NQ.v.0"
    assert F.source_of("dxy")["symbol"] == "USDX"
    assert F.source_of("Volatility 90 (1s) Index") is None


def test_bot_resumes_after_restart_unless_stopped(monkeypatch):
    from backend.data.database import Base
    from backend.services import bot_resume as R
    import backend.data.database as D

    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    sf = async_sessionmaker(eng, expire_on_commit=False)
    monkeypatch.setattr(D, "async_session", sf)
    monkeypatch.setattr(R, "WAIT_FIRST_S", 0)

    started = []

    class FakeBot:
        running = False

        async def start(self, user_id, symbols, scan_interval=60):
            started.append((user_id, symbols, scan_interval))
            self.running = True

        def log_system_event(self, *a, **k):
            pass

    import backend.services.bot_service as BS
    monkeypatch.setattr(BS, "bot_service", FakeBot())

    async def ready():
        return True
    monkeypatch.setattr(R, "_mt5_ready", ready)

    async def quiet(text):
        pass
    monkeypatch.setattr(R, "_tell", quiet)

    async def run():
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        await R.resume_later()                       # nothing saved: nothing to do
        assert started == []
        await R.save(True, "u1", ["XAUUSD", "Volatility 90 (1s) Index"], 60)
        await R.resume_later()
        assert started == [("u1", ["XAUUSD", "Volatility 90 (1s) Index"], 60)]
        BS.bot_service.running = False
        await R.save(False)                          # a deliberate stop keeps it off
        await R.resume_later()
        assert len(started) == 1
    asyncio.run(run())


def test_15m_retest_layer_adds_zones_on_top_of_the_profile():
    from pathlib import Path
    from backend.wickwall import strategy as S
    fx = Path(__file__).parent / "fixtures" / "wickwall"
    fr = {g: pd.read_csv(fx / f"USTECH_{g}.csv.gz") for g in (300, 900, 3600, 14400, 86400)}
    base = S.active_zones(fr, S.PROFILES["US Tech 100"])
    more = S.active_zones(fr, {**S.PROFILES["US Tech 100"], "zones": ("piv1", "piv4", "clu15")})
    extra = [z for z in more if z["method"] == "clu15"]
    assert extra and all(z["method_label"] == "15m retested & rejected" for z in extra)
    assert len(more) >= len(base)
    assert "clu15" in S.LAYERS


def test_zone_verdict_reports_the_rejection_candle_flow():
    rows = [{"flags": [], "delta": 5.0}] * 3 + [{"flags": [], "delta": -40.0}]
    z = F.at_zone(rows, None, [{"side": "SELL", "top": 101, "bottom": 99}], 100.0, 1.0)
    assert z["candle"]["with"] is True and "sellers" in z["candle"]["text"]
    z = F.at_zone(rows, None, [{"side": "BUY", "top": 101, "bottom": 99}], 100.0, 1.0)
    assert z["candle"]["with"] is False
