"""QL_GoldMacro_v1: the engine must take the same trades as scripts/gold_macro_study.py's rule, and the macro
module must read only data dated before the trading day."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from backend.core.config_schema import UserConfigV2
from backend.marketdata import macro_daily as md
from backend.strategies.registry import get_strategy
from backend.strategies.strategy_roboquant import common as c

ET = ZoneInfo("America/New_York")


# ------------------------------------------------------------------------------------------- macro module
def test_parse_treasury_and_cboe():
    real = 'Date,"5 YR","7 YR","10 YR","20 YR","30 YR"\n11/30/2026,2.59,2.68,2.78,3.03,3.18\n11/27/2026,2.58,2.68,2.79,3.05,3.19\n'
    s = md.parse_treasury(real, "10 YR")
    assert list(s.index) == [date(2026, 11, 27), date(2026, 11, 30)] and s.iloc[-1] == 2.78
    nom = 'Date,"1 Mo","10 Yr"\n11/30/2026,4.28,4.93\n'
    assert md.parse_treasury(nom, "10 Yr").iloc[0] == 4.93
    vix = "DATE,OPEN,HIGH,LOW,CLOSE\n11/27/2026,15,16,14,15.5\n11/30/2026,15.5,17,15,16.25\n"
    v = md.parse_cboe(vix)
    assert v.loc[date(2026, 11, 30)] == 16.25
    with pytest.raises(ValueError):
        md.parse_treasury(real, "10 Yr X")


def _data():
    d = [date(2026, 11, k) for k in (23, 24, 25, 27, 30)] + [date(2026, 12, 1)]
    return {"real10": pd.Series([2.0, 1.9, 1.8, 1.7, 1.6, 9.0], index=d),     # falling: bullish (+1)
            "nom10": pd.Series([4.0, 3.9, 3.8, 3.7, 3.6, 9.0], index=d),      # falling: +1
            "be10": pd.Series([2.0, 2.0, 2.0, 2.0, 2.0, -9.0], index=d),      # flat: 0
            "vix": pd.Series([20, 19, 18, 17, 16, 99.0], index=d),            # falling: -1
            "eurusd": pd.Series([1.10, 1.11, 1.12, 1.13, 1.14, 0.5], index=d)}  # rising: +1


def test_side_reads_only_days_before():
    data = _data()
    day = date(2026, 12, 1)                       # the 12/1 values (9.0, -9.0, 99, 0.5) must be ignored
    v = md.votes(data, day, 3)
    assert v == {"real10": 1, "nom10": 1, "be10": 0, "vix": -1, "eurusd": 1}
    assert md.side_for(data, day, "ALL>=3", 3) == 0           # net +2
    assert md.side_for(data, day, "ALL>=4", 3) == 0
    assert md.side_for(data, day, "YIELDS+USD", 3) == 1
    assert md.side_for(data, day, "real10", 1) == 1
    assert md.side_for(data, day, "FRED>=3", 3) == 0           # +1 +1 0 -1
    data["vix"] = data["vix"] * 0 + 20
    assert md.side_for(data, day, "ALL>=3", 3) == 1             # +1 +1 0 0 +1
    assert md.change_before(data["real10"], date(2026, 11, 24), 3) is None
    with pytest.raises(ValueError):
        md.side_for(data, day, "nope", 3)


def test_drift_combinations():
    data = _data()
    day = date(2026, 12, 1)
    assert md.side_for(data, day, "SHORT", 3) == -1 and md.side_for(data, day, "LONG", 3) == 1
    assert md.side_for(data, day, "eurusd", 3) == 1
    assert md.side_for(data, day, "SHORT_IF_eurusd", 3) == 0          # dollar says buy: no short
    assert md.side_for(data, day, "SHORT_UNLESS_eurusd", 3) == 0
    assert md.side_for(data, day, "LONG_IF_eurusd", 3) == 1
    assert md.side_for(data, day, "SHORT_UNLESS_ALL>=3", 3) == -1     # ALL>=3 neutral (net +2): still sell
    assert md.side_for(data, day, "SHORT_IF_ALL>=3", 3) == 0
    data["eurusd"] = data["eurusd"][::-1].set_axis(data["eurusd"].index)   # dollar now stronger: sell
    assert md.side_for(data, day, "SHORT_IF_eurusd", 3) == -1


def test_ny_close_is_the_last_bar_before_four():
    t = np.array([datetime(2026, 11, 30, h, m, tzinfo=ET).timestamp() for h, m in ((15, 30), (15, 59), (16, 0))],
                 dtype="int64")
    s = md.ny_closes(t, np.array([1.0, 2.0, 3.0]))
    assert s.loc[date(2026, 11, 30)] == 2.0


# ------------------------------------------------------------------------------------------- engine parity
def _bars(days=40, seed=3):
    """M5 gold-like bars on weekdays, 01:00-17:00 New York."""
    rng = np.random.default_rng(seed)
    t = []
    d0 = date(2026, 9, 1)
    for k in range(days * 2):
        d = d0 + timedelta(days=k)
        if d.weekday() >= 5:
            continue
        base = datetime(d.year, d.month, d.day, 1, 0, tzinfo=ET).timestamp()
        t.extend(base + 300 * np.arange(192))
    t = np.array(t, dtype="int64")
    cl = 2600 + np.cumsum(rng.normal(0, 1.2, len(t)))
    op = np.r_[cl[0], cl[:-1]]
    hi = np.maximum(op, cl) + np.abs(rng.normal(0, 0.6, len(t)))
    lo = np.minimum(op, cl) - np.abs(rng.normal(0, 0.6, len(t)))
    return pd.DataFrame({"time": t, "open": op, "high": hi, "low": lo, "close": cl})


def _reference(df, p, sides):
    """The study's rule written out independently (scripts/gold_macro_study.py: rows with >= 12 window bars,
    average range of the previous atr_days such days (>= min_atr_days), first bar whose low/high reaches the level,
    fill on the next bar inside the window)."""
    t = df["time"].to_numpy()
    o, h, l = (df[k].to_numpy() for k in ("open", "high", "low"))
    day, hhmm = c.et_parts(t)
    until = p.entry_until or p.window_end
    win = (hhmm >= p.window_start) & (hhmm < p.window_end)
    days = [d for d in np.unique(day) if (win & (day == d)).sum() >= 12]
    rng = {d: h[win & (day == d)].max() - l[win & (day == d)].min() for d in days}
    out = []
    for k, d in enumerate(days):
        prev = [rng[x] for x in days[max(0, k - p.atr_days):k]]
        if len(prev) < p.min_atr_days or not sides.get(int(d)):
            continue
        s = sides[int(d)]
        A = float(np.mean(prev))
        idx = np.where(win & (day == d))[0]
        i, j = idx[0], idx[-1]
        if p.pullback_atr == 0:
            out.append((int(d), int(i - 1), s))
            continue
        lvl = o[i] - s * p.pullback_atr * A
        for q in idx:
            if hhmm[q] >= until:
                break
            if (s > 0 and l[q] <= lvl) or (s < 0 and h[q] >= lvl):
                if q + 1 <= j:
                    out.append((int(d), int(q), s))
                break
    return out


def _engine(sides, **kw):
    cfg = UserConfigV2()
    p = cfg.ql_gold_macro
    for k, v in kw.items():
        setattr(p, k, v)
    eng = get_strategy("QL_GoldMacro_v1")(cfg)

    async def fake_side(day):
        return sides.get(day, 0), {}
    eng.macro_side = fake_side
    return eng, p


@pytest.mark.parametrize("kw", [
    dict(pullback_atr=0.1, window_start=930, window_end=1600),
    dict(pullback_atr=0.3, window_start=300, window_end=1600, entry_until=1200),
    dict(pullback_atr=0.0, window_start=930, window_end=1600),
    dict(pullback_atr=0.2, window_start=800, window_end=1200),
])
def test_engine_entries_match_the_rule(kw):
    df = _bars()
    day, _ = c.et_parts(df["time"].to_numpy())
    rng = np.random.default_rng(9)
    sides = {int(d): int(rng.choice([-1, 0, 1])) for d in np.unique(day)}
    eng, p = _engine(sides, **kw)
    ref = _reference(df, p, sides)
    assert len(ref) >= 8
    got = []
    for i in range(300, len(df) - 1):
        win = df.iloc[max(0, i - eng.WINDOW + 1): i + 1].reset_index(drop=True)
        s = asyncio.run(eng.on_bar("XAUUSD", "M5", win))
        if s is not None:
            got.append((int(s.metadata["macro_day"]), i, 1 if s.direction == "BUY" else -1))
            risk = abs(s.entry_price - s.stop_loss)
            assert risk == pytest.approx(p.stop_atr * s.metadata["window_range"])
    ref = [x for x in ref if x[1] >= 300]
    assert got == ref


def test_position_closes_at_the_window_end():
    df = _bars(days=10)
    eng, p = _engine({}, window_start=930, window_end=1600)
    t = df["time"].to_numpy()
    _, hhmm = c.et_parts(t)
    i_entry = int(np.where(hhmm == 1000)[0][3])
    pos = {"ticket": 7, "direction": "BUY", "entry_time": int(t[i_entry])}
    closes = []
    for i in range(i_entry + 1, i_entry + 120):
        a = eng.on_position_bar("XAUUSD", "M5", df.iloc[i - 30:i + 1].reset_index(drop=True), pos)
        if a is not None:
            closes.append(int(hhmm[i]))
            break
    assert closes == [1555]                     # the last bar that opens inside the window


def test_yields_lag_matches_fred_timing():
    data = _data()
    day = date(2026, 12, 1)                                   # Tuesday
    lag2 = md.lagged(data, day, 2)
    assert lag2["real10"].index.max() == date(2026, 11, 27)   # Monday 11/30 not yet published at 03:00 Tue
    assert lag2["eurusd"].index.max() == date(2026, 12, 1)    # untouched (side_for still cuts at the day)
    assert md.lagged(data, day, 1) is data
    assert md.business_days_back(date(2026, 11, 30), 1) == date(2026, 11, 27)


def test_failed_download_is_not_retried_every_call(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(md, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(md, "_mem", {})
    monkeypatch.setattr(md, "_last_try", {})

    def boom(name, start):
        calls.append(name)
        raise RuntimeError("offline")
    monkeypatch.setattr(md, "_download", boom)
    for _ in range(5):
        s = md._series_sync("real10", date(2026, 12, 1), date(2026, 8, 1))
    assert calls == ["real10"] and len(s) == 0
