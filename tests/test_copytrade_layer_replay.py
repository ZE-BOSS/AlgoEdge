"""replay with zone_entry='layer', on_first_fill='keep' fills legs the way the live copier places them."""
import pytest

from backend.copytrade.replay import Sig, replay


def bars(path, t0=1_000_000):
    """path: list of (low, high) per minute; open/close = midpoint."""
    T = [t0 + 60 * k for k in range(len(path))]
    L = [p[0] + SHIFT for p in path]
    H = [p[1] + SHIFT for p in path]
    O = [(lo + hi) / 2 for lo, hi in zip(L, H)]
    return {"time": T, "open": O, "high": H, "low": L, "close": O}


SHIFT = 900.0          # prices near 1000, so a 5-point stop is a realistic distance


def sig():
    s = Sig(1, 1_000_000 - 10, "BUY", "LIMIT", 1000.0, 995.0, [1002.0, 1004.0, 1006.0])
    s.zone_lo, s.zone_hi = 998.0, 1000.0
    return s


KW = dict(sl_frac=1.0, scheme="equal", be_after_tp1=False, spread=0.0, be_after_tp=0, zone_entry="layer",
          on_first_fill="keep")


def test_only_the_near_leg_fills_on_a_tap():
    # price taps 99.9 (leg 1 at 100), then runs to 102 (TP1): legs 2/3 (99, 98) never fill and are cancelled
    b = bars([(100.5, 101.0), (99.9, 100.4), (100.2, 101.0), (101.0, 102.2), (102.0, 103.0), (99.0, 103.0)])
    r = replay(sig(), b, **KW)
    assert r.status == "FILLED"
    assert r.leg_filled == [True, False, False]
    dist = (5 + 4 + 3) / 3
    assert r.r_split == pytest.approx((1 / 3) * 2 / dist)          # TP1 leg only
    assert r.tp1_hit and r.tps_hit == 1


def test_all_legs_fill_and_stop_is_minus_one_r():
    b = bars([(100.5, 101.0), (97.5, 100.4), (94.0, 97.0)])
    r = replay(sig(), b, **KW)
    assert r.leg_filled == [True, True, True]
    assert r.r_split == pytest.approx(-1.0)


def test_breakeven_after_tp1_uses_each_legs_own_entry():
    # all three fill, TP1 hits, the rest go to their own entries (99 and 98), price falls back: those close at 0
    b = bars([(100.5, 101.0), (97.5, 100.4), (98.5, 101.0), (101.5, 102.5), (97.0, 101.0)])
    r = replay(sig(), b, **{**KW, "be_after_tp": 1})
    dist = (5 + 4 + 3) / 3
    assert r.leg_filled == [True, True, True]
    assert r.r_split == pytest.approx((1 / 3) * 2 / dist)
    assert r.exit_reason == "breakeven stop"


def test_breakeven_at_tp2_never_triggers_when_leg2_never_filled():
    # only leg 1 fills; TP1 and TP2 prices are reached but leg 2 was cancelled at TP1 - live counts TP2 only
    # when leg 2 closed there, so nothing moves to breakeven (and leg 1 is already closed anyway)
    b = bars([(100.5, 101.0), (99.9, 100.4), (100.5, 102.5), (102.0, 104.5), (95.5, 104.0)])
    r = replay(sig(), b, **{**KW, "be_after_tp": 2})
    assert r.leg_filled == [True, False, False]
    assert r.tps_hit == 1


def test_first_fill_market_is_the_old_replay():
    b = bars([(100.5, 101.0), (99.9, 100.4), (100.2, 101.0), (101.0, 102.2), (102.0, 103.0), (99.0, 103.0)])
    old = replay(sig(), b, 1.0, "equal", False, 0.0, be_after_tp=0)
    new = replay(sig(), b, **{**KW, "on_first_fill": "market"})
    assert new.r_split == pytest.approx(old.r_split)
    assert not new.leg_filled


def test_never_reached_is_no_fill_and_expiry_cancels():
    b = bars([(100.5, 101.0)] * 30)
    assert replay(sig(), b, **KW).status == "NO_FILL"
    b2 = bars([(100.5, 101.0)] * 70 + [(97.0, 100.0)])
    assert replay(sig(), b2, **{**KW, "expiry_h": 1.0}).status == "NO_FILL"
