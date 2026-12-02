"""VID_ZeroLoss_v1 must take the same entries, stops and exits as the research rule it was ported from
(scripts/vs_strats.s3_zeroloss + the simulator's indicator exit in scripts/vs_common.simulate)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.core.config_schema import UserConfigV2
from backend.strategies.registry import get_strategy
from backend.strategies.strategy_roboquant.params import VIDZeroLossParams

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import vs_common as vc  # noqa: E402
from vs_strats import s3_zeroloss  # noqa: E402

H1 = 3600
T0 = 1767225600


def _bars(n=2600, seed=7):
    """Price with regimes (runs of same-sign drift) so the blue line reaches its extremes often."""
    rng = np.random.default_rng(seed)
    drift = np.repeat(rng.choice([-1.0, 0.0, 1.0], n // 20 + 1), 20)[:n] * 0.6
    c = 1.10 + np.cumsum((rng.normal(0, 1, n) + drift) * 0.0008)
    o = np.r_[c[0], c[:-1]]
    w = np.abs(rng.normal(0, 0.0006, n))
    h = np.maximum(o, c) + w
    l = np.minimum(o, c) - np.abs(rng.normal(0, 0.0006, n))
    t = T0 + np.arange(n) * H1
    df = pd.DataFrame({"time": t, "open": o, "high": h, "low": l, "close": c, "tick_volume": 1.0, "spread": 0})
    D = {"t": t, "o": o, "h": h, "l": l, "c": c, "sp": np.zeros(n), "tf": "H1", "sym": f"zl{seed}"}
    D["atr"] = vc.atr(D, 14)
    return df, D


def _engine(**kw):
    cfg = UserConfigV2()
    cfg.vid_zero_loss = VIDZeroLossParams(**kw)
    return get_strategy("VID_ZeroLoss_v1")(cfg)


def _engine_signals(eng, df, start):
    out = {}
    for i in range(start, len(df) - 1):
        win = df.iloc[max(0, i - eng.WINDOW + 1): i + 1]
        s = asyncio.run(eng.on_bar("EURUSD", "H1", win))
        if s is not None:
            out[i] = s
    return out


@pytest.mark.parametrize("p", [
    dict(w=3, lvl=20, ao=100, sl="swing", tp="ind90"),
    dict(w=5, lvl=10, ao=100, sl="atr2", tp="ind90"),
    dict(w=5, lvl=20, ao=30, sl="swing", tp="ind90"),
])
def test_entries_match_research_rule(p):
    df, D = _bars()
    sigs, _, _ = s3_zeroloss(D, p, {})
    eng = _engine(blue_level=p["lvl"], lookback=p["w"], ao_pct=p["ao"], stop=p["sl"])
    start = 700                                  # the engine's 600-bar window is full; ATR has converged
    want = {s.i: s for s in sigs if s.i >= start}
    got = _engine_signals(eng, df, start)
    assert len(want) >= 15, "test data must produce signals"
    assert sorted(got) == sorted(want)
    for i, s in want.items():
        g = got[i]
        assert g.direction == ("BUY" if s.d > 0 else "SELL")
        assert g.entry_price == pytest.approx(D["c"][i])
        if p["sl"] == "swing":
            assert g.stop_loss == pytest.approx(s.sl, rel=0, abs=1e-12)
        else:
            assert abs(g.entry_price - g.stop_loss) == pytest.approx(s.sl_from_fill, abs=1e-12)
        risk = abs(g.entry_price - g.stop_loss)
        assert abs(g.take_profit - g.entry_price) == pytest.approx(40 * risk)


def test_exit_matches_simulator_bar():
    df, D = _bars(seed=11)
    p = dict(w=3, lvl=20, ao=100, sl="swing", tp="ind90")
    sigs, x1, _ = s3_zeroloss(D, p, {})
    eng = _engine(max_hold_bars=200)
    checked = 0
    for s in sigs:
        if s.i < 700 or s.i + 260 >= len(df):
            continue
        fill = s.i + 1
        xs = x1[0] if s.d > 0 else x1[1]
        want = next((j for j in range(fill + 1, fill + 201) if xs[j]), fill + 200)
        pos = {"ticket": 1, "direction": "BUY" if s.d > 0 else "SELL", "entry_time": pd.Timestamp(int(D["t"][fill]), unit="s")}
        got = None
        for j in range(fill, fill + 201):
            win = df.iloc[max(0, j - eng.POSITION_BAR_WINDOW + 1): j + 1]
            win = win.set_index(pd.to_datetime(win["time"], unit="s")).drop(columns=["time"])
            if eng.on_position_bar("EURUSD", "H1", win, pos) is not None:
                got = j
                break
        assert got == want, (s.i, got, want)
        checked += 1
    assert checked >= 10


def test_live_fill_seconds_after_the_open_counts_the_same():
    df, _ = _bars(n=400)
    eng = _engine(exit_blue=0.0)                  # any blue level exits: shows the first bar the check runs
    fill = 300
    for entry in (pd.Timestamp(int(df["time"][fill]), unit="s"), pd.Timestamp(int(df["time"][fill]) + 3, unit="s")):
        pos = {"ticket": 1, "direction": "BUY", "entry_time": entry}
        first = None
        for j in range(fill, fill + 5):
            if eng.on_position_bar("EURUSD", "H1", df.iloc[: j + 1].tail(80), pos) is not None:
                first = j
                break
        assert first == fill + 1                  # never on the fill bar itself, always on the next one


def test_time_exit_and_window_cover_max_hold():
    eng = _engine(exit_blue=101.0, max_hold_bars=150)   # blue never reaches 101: only the time exit
    assert eng.POSITION_BAR_WINDOW >= 160
    df, _ = _bars(n=600)
    fill = 400
    pos = {"ticket": 1, "direction": "SELL", "entry_time": pd.Timestamp(int(df["time"][fill]), unit="s")}
    hits = [j for j in range(fill, 560)
            if eng.on_position_bar("EURUSD", "H1", df.iloc[max(0, j - eng.POSITION_BAR_WINDOW + 1): j + 1], pos)]
    assert hits[0] == fill + 150


def test_config_and_bad_stop():
    cfg = UserConfigV2.from_dict({"vid_zero_loss": {"exit_blue": 80, "stop": "atr1.5", "junk": 1}})
    assert cfg.vid_zero_loss.exit_blue == 80 and cfg.vid_zero_loss.stop == "atr1.5"
    df, _ = _bars()
    with pytest.raises(ValueError):
        eng = _engine(stop="atrX")
        _engine_signals(eng, df, 700)
    from backend.strategies.strategy_defaults import NO_MEASURED_TARGET
    assert "VID_ZeroLoss_v1" in NO_MEASURED_TARGET
