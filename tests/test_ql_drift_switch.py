"""QL_DriftSwitch_v1: drift z-score follow on Deriv Drift Switch indices (quant lab, 1 Dec 2026).

The engine must make the same decisions as scripts/drift_switch_study.py, which produced the
evidence: same z, same entries, same exits (stop, z flip)."""

from __future__ import annotations

import asyncio
import importlib.util
import math
from pathlib import Path

import numpy as np
import pandas as pd

from backend.core.config_schema import UserConfigV2
from backend.strategies.registry import get_strategy
from backend.strategies.strategy_roboquant.engine_quant import drift_z

SIG_BARS, L, K, STOP = 300, 15, 2.0, 2.0


def _study():
    spec = importlib.util.spec_from_file_location("dss", Path("scripts/drift_switch_study.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _series(n=3000, seed=11):
    """Driftless stretches alternating with up- and down-drift regimes, M1 bars."""
    rng = np.random.default_rng(seed)
    drift = np.zeros(n)
    for a in range(400, n, 500):
        drift[a:a + 220] = rng.choice([-1, 1]) * 0.0009
    lr = drift + rng.normal(0, 0.001, n)
    c = 1000 * np.exp(np.cumsum(lr))
    h = c * (1 + np.abs(rng.normal(0, 0.0004, n)))
    lo = c * (1 - np.abs(rng.normal(0, 0.0004, n)))
    t = 1_764_547_200 + 60 * np.arange(n)
    return pd.DataFrame({"time": t, "open": np.r_[c[0], c[:-1]], "high": np.maximum(h, c), "low": np.minimum(lo, c),
                         "close": c})


def _study_sigma(c, bars):
    lr = np.diff(np.log(c), prepend=np.log(c[0]))
    return np.sqrt(np.convolve(lr ** 2, np.ones(bars) / bars, mode="full")[:len(lr)])


def _engine(**kw):
    cfg = UserConfigV2()
    p = cfg.ql_drift_switch
    p.lookback_bars, p.z_entry, p.sigma_bars, p.stop_mult, p.time_stop_bars = L, K, SIG_BARS, STOP, 100000
    for k, v in kw.items():
        setattr(p, k, v)
    return get_strategy("QL_DriftSwitch_v1")(cfg)


def test_z_is_the_studys_z():
    df = _series()
    c = df["close"].to_numpy()
    sig = _study_sigma(c, SIG_BARS)
    cs = np.cumsum(np.diff(np.log(c), prepend=np.log(c[0])))
    for i in (SIG_BARS + 20, 900, 1700, 2999):
        z, s = drift_z(c[: i + 1], L, SIG_BARS)
        assert math.isclose(s, sig[i], rel_tol=1e-9)
        assert math.isclose(z, (cs[i] - cs[i - L]) / (sig[i] * math.sqrt(L)), rel_tol=1e-9)
    assert drift_z(c[:SIG_BARS], L, SIG_BARS) == (None, None)


def test_engine_trades_match_the_study():
    """Bar by bar through the engine (enter at the signal bar's close, stop checked on each
    later bar's range, then the z flip) gives the study's trades exactly."""
    df = _series()
    c, h, lo = (df[k].to_numpy() for k in ("close", "high", "low"))
    ref = _study().simulate(c, h, lo, _study_sigma(c, SIG_BARS), L, K, 10 ** 9, STOP, 0.0)
    ref = [(i, j, round(r, 9)) for r, i, j in ref]
    assert len(ref) >= 8

    eng = _engine()
    got, pos, i, n = [], None, max(L, 1440) + 1, len(df)      # the study starts at bar 1441
    while i < n:
        win = df.iloc[max(0, i - 1699): i + 1].reset_index(drop=True)
        if pos is None:
            if i >= n - 1:
                break
            s = asyncio.run(eng.on_bar("Drift Switch Index 10", "M1", win))
            if s is not None:
                pos = {"ticket": 1, "direction": s.direction, "entry_time": int(df["time"].iloc[i]),
                       "entry": s.entry_price, "sl": s.stop_loss, "i": i}
            i += 1
            continue
        d = 1 if pos["direction"] == "BUY" else -1
        px = None
        if (lo[i] <= pos["sl"]) if d > 0 else (h[i] >= pos["sl"]):
            px = pos["sl"]
        elif eng.on_position_bar("Drift Switch Index 10", "M1", win, pos) is not None:
            px = c[i]
        if px is not None:
            risk = abs(pos["entry"] - pos["sl"])
            got.append((pos["i"], i, round((px - pos["entry"]) * d / risk, 9)))
            pos = None
        i += 1
    if pos is not None:                                    # the study closes a trade still open at the end
        risk = abs(pos["entry"] - pos["sl"])
        d = 1 if pos["direction"] == "BUY" else -1
        got.append((pos["i"], n - 1, round((c[n - 1] - pos["entry"]) * d / risk, 9)))
    assert got == ref


def test_time_stop_and_signal_fields():
    df = _series()
    eng = _engine(time_stop_bars=5)
    c = df["close"].to_numpy()
    for i in range(SIG_BARS + L + 2, len(df)):
        s = asyncio.run(eng.on_bar("Drift Switch Index 20", "M1", df.iloc[: i + 1]))
        if s is not None:
            break
    z, sig = drift_z(c[: i + 1], L, SIG_BARS)
    risk = STOP * sig * math.sqrt(L) * c[i]
    d = 1 if z > 0 else -1
    assert s.direction == ("BUY" if d > 0 else "SELL")
    assert math.isclose(s.stop_loss, c[i] - d * risk) and math.isclose(s.take_profit, c[i] + d * 40 * risk)
    pos = {"ticket": 7, "direction": s.direction, "entry_time": int(df["time"].iloc[i])}
    # five bars later, still drifting: the time stop closes it
    for j in range(i + 1, i + 6):
        zj, _ = drift_z(c[: j + 1], L, SIG_BARS)
        act = eng.on_position_bar("Drift Switch Index 20", "M1", df.iloc[: j + 1], pos)
        if zj * d <= 0:
            assert act is not None and act.close_reason == "QL_DRIFT_FLIP"
            return
        assert (act is not None) == (j - i >= 5)
    assert act.close_reason == "QL_DRIFT_TIME_EXIT"


def test_registered_with_no_measured_target():
    from backend.strategies.strategy_defaults import NO_MEASURED_TARGET, STRATEGY_DEFAULTS
    assert "QL_DriftSwitch_v1" in NO_MEASURED_TARGET
    assert STRATEGY_DEFAULTS["QL_DriftSwitch_v1"]["tp1_rr"] == 40.0
    js = Path("frontend/src/components/slotSpec.js").read_text()
    assert "'QL_DriftSwitch_v1'" in js and "'ql_drift_switch'" in js
