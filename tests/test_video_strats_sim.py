"""Hand-built bars for the research simulator in scripts/vs_common.py (used by scripts/video_strats.py)."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import vs_common as vc  # noqa: E402


def bars(rows, sp=0.0):
    a = np.array(rows, dtype=float)
    n = len(a)
    D = {"t": 1767225600 + np.arange(n) * 60, "o": a[:, 0], "h": a[:, 1], "l": a[:, 2], "c": a[:, 3],
         "sp": np.full(n, sp), "tf": "M1", "sym": "T"}
    D["atr"] = vc.atr(D)
    return D


FLAT = [100, 100.5, 99.5, 100]


def test_market_buy_hits_target():
    D = bars([FLAT, [100, 100.2, 99.8, 100.1], [100.1, 102.5, 100.0, 102.2], FLAT])
    tr = vc.simulate(D, [vc.Sig(0, 1, "market", sl=99.0, tp_r=(2.0,))])
    assert len(tr) == 1 and tr[0]["why"] == "tp1" and tr[0]["R"] == pytest.approx(2.0)


def test_bar_touching_stop_and_target_is_a_loss():
    D = bars([FLAT, [100, 100.2, 99.8, 100.0], [100, 103, 98, 100], FLAT])
    tr = vc.simulate(D, [vc.Sig(0, 1, "market", sl=99.0, tp_r=(2.0,))])
    assert tr[0]["why"] == "sl" and tr[0]["R"] == pytest.approx(-1.0)


def test_limit_fill_then_stop_in_the_same_bar():
    D = bars([FLAT, [100, 100.2, 98.5, 99.0], FLAT])
    tr = vc.simulate(D, [vc.Sig(0, 1, "limit", 99.5, 99.0, tp_r=(2.0,), expiry=3)])
    assert tr[0]["why"] == "sl" and tr[0]["R"] == pytest.approx(-1.0)


def test_limit_not_reached_is_not_a_trade():
    D = bars([FLAT, [100, 100.5, 99.8, 100.2], [100.2, 101, 100, 100.8]])
    assert vc.simulate(D, [vc.Sig(0, 1, "limit", 99.5, 99.0, tp_r=(2.0,), expiry=2)]) == []


def test_stop_beyond_before_fill_cancels_the_order():
    D = bars([FLAT, [100, 100.3, 98.0, 98.5], [98.5, 101, 98.4, 100.9]])
    assert vc.simulate(D, [vc.Sig(0, 1, "stop", 100.5, 99.0, tp_r=(2.0,), expiry=3)]) == []


def test_short_pays_the_spread_on_exit():
    D = bars([FLAT, [100, 100.2, 99.8, 100.0], [100, 100.1, 97.0, 97.5], FLAT], sp=0.2)
    tr = vc.simulate(D, [vc.Sig(0, -1, "market", sl=101.0, tp_r=(2.0,))])
    # entry at the bid 100.0, risk 1.0, target 98.0 bought back at the ask: needs bid low <= 97.8
    assert tr[0]["why"] == "tp1" and tr[0]["R"] == pytest.approx(2.0)


def test_partial_target_then_breakeven():
    D = bars([FLAT, [100, 100.2, 99.8, 100.0], [100, 101.2, 99.9, 101.0], [101.0, 101.1, 99.9, 100.0], FLAT])
    s = vc.Sig(0, 1, "market", sl=99.0, tp1=101.0, tp2=103.0, split=0.5, be=True)
    tr = vc.simulate(D, [s])
    assert tr[0]["why"] == "be" and tr[0]["R"] == pytest.approx(0.5)


def test_indicator_exit_at_close():
    D = bars([FLAT, [100, 100.2, 99.8, 100.0], [100, 100.8, 99.9, 100.6], FLAT])
    x1 = np.array([False, False, True, False])
    tr = vc.simulate(D, [vc.Sig(0, 1, "market", sl=99.0)], x1, None)
    assert tr[0]["why"] == "x1" and tr[0]["R"] == pytest.approx(0.6)


def test_one_position_at_a_time():
    D = bars([FLAT] * 3 + [[100, 100.2, 99.8, 100.0]] * 5 + [[100, 103, 99.9, 102.5]])
    sigs = [vc.Sig(0, 1, "market", sl=99.0, tp_r=(2.0,)), vc.Sig(2, 1, "market", sl=99.0, tp_r=(2.0,))]
    assert len(vc.simulate(D, sigs)) == 1


def test_random_walk_has_no_edge():
    rng = np.random.default_rng(1)
    p = 1000 + np.cumsum(rng.normal(0, 0.25, 4000 * 240)).reshape(4000, 240)
    o = np.r_[1000, p[:-1, -1]]
    D = {"t": 1767225600 + np.arange(4000) * 900, "o": o, "h": np.maximum(p.max(1), o),
         "l": np.minimum(p.min(1), o), "c": p[:, -1], "sp": np.zeros(4000), "tf": "M15", "sym": "RW"}
    D["atr"] = vc.atr(D)
    sigs = [vc.Sig(i, 1 if i % 2 else -1, "market", sl_from_fill=2 * D["atr"][i], tp_r=(2.0,))
            for i in range(50, 3900, 7)]
    r = np.array([x["R"] for x in vc.simulate(D, sigs)])
    assert abs(r.mean()) < 3 * r.std() / np.sqrt(len(r)) + 0.02
