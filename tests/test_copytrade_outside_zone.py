"""4 Dec 2026: price not at the signal's entry/zone -> limit orders there, live and in the backtest replay alike."""
from backend.copytrade.parser import parse_message
from backend.copytrade.replay import Sig, replay
from backend.copytrade.rules import build_open_plan, merge_rules, outside_zone_mode

GOLD = {"point": 0.01, "tick_size": 0.01, "tick_value": 1.0, "volume_min": 0.01, "volume_step": 0.01,
        "volume_max": 100, "digits": 2, "stops_level": 0}
SELL = "XAUUSD SELL 3612\nTP 3609\nTP 3606\nTP 3603\nSL 3630"


def plan(text, bid, ask, **over):
    return build_open_plan(parse_message(text).to_dict(), {"bid": bid, "ask": ask}, GOLD, 10_000,
                           merge_rules(over), "XAUUSD")


def test_default_is_limit_and_legacy_values_are_overridden():
    assert outside_zone_mode(merge_rules({})) == "limit"
    assert outside_zone_mode(merge_rules({"chase_rule": "market"})) == "limit"       # the new rule wins
    assert outside_zone_mode(merge_rules({"outside_zone": "skip"})) == "skip"


def test_price_far_past_the_entry_places_limits_at_the_entry():
    p = plan(SELL, 3600.0, 3600.2)                  # ran 12 past the entry, beyond TP3
    assert p.ok and p.order_type == "LIMIT" and p.entry == 3612
    assert [l["tp"] for l in p.legs][:2] == [3609.0, 3606.0]


def test_a_dead_signal_is_still_skipped():
    p = plan(SELL, 3631.0, 3631.2)                  # beyond the stop
    assert not p.ok


def test_at_the_entry_is_still_market():
    p = plan(SELL, 3611.9, 3612.1)
    assert p.ok and p.order_type == "MARKET"


def _bars(prices, t0=1_000_000):
    n = len(prices)
    return {"time": [t0 + 60 * i for i in range(n)], "open": prices, "high": [x + 0.2 for x in prices],
            "low": [x - 0.2 for x in prices], "close": prices}


def test_replay_waits_at_the_entry_and_fills_on_the_retest():
    # signal at t0 with price already at 3600 (past TP3); price comes back to 3612, then falls to 3603
    path = [3600.0] * 30 + [3605.0, 3608.0, 3611.0, 3612.3] + [3610.0, 3606.0, 3603.0, 3602.0] + [3601.0] * 20
    s = Sig(1, 1_000_000, "SELL", "MARKET", 3612.0, 3630.0, [3609.0, 3606.0, 3603.0], "", "XAUUSD", [])
    r = replay(s, _bars(path), chase_rule="limit", tol_pct=0.15, skip_if_tp1_passed=True, late_frac=1.0, expiry_h=24)
    assert r.status == "FILLED" and r.r_split > 0
    r2 = replay(s, _bars(path), chase_rule="market", tol_pct=0.15, skip_if_tp1_passed=True, late_frac=1.0)
    assert r2.status == "SKIPPED_LATE"


# ── duplicate signals (27 Nov 2026, The Inner Circle) ──
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

from backend.copytrade.rules import duplicate_of


def _row(text, minutes_ago, msg_id=1):
    return NS(parsed=parse_message(text).to_dict() | {"symbol": "XAUUSD"}, msg_id=msg_id,
              created_at=datetime(2026, 11, 27, 5, 12) - timedelta(minutes=minutes_ago))


NOW = datetime(2026, 11, 27, 5, 12)
FIRST = "XAUUSD SELL    3637.00\nTP 3633\nTP 3629\nTP 3605\nSL 3647"
SECOND = "XAUUSD SELL    3640.00\nTP 3636\nTP 3632\nTP 3605\nSL 3647"


def test_same_trade_posted_twice_is_a_duplicate():
    pd = parse_message(SECOND).to_dict() | {"symbol": "XAUUSD"}
    assert duplicate_of(pd, [_row(FIRST, 6, 77)], merge_rules({}), NOW).msg_id == 77


def test_not_a_duplicate_when_old_other_side_other_stop_or_off():
    pd = parse_message(SECOND).to_dict() | {"symbol": "XAUUSD"}
    assert duplicate_of(pd, [_row(FIRST, 45)], merge_rules({}), NOW) is None                      # outside 30 min
    assert duplicate_of(pd, [_row("XAUUSD BUY 3637\nTP 3641\nSL 3627", 6)], merge_rules({}), NOW) is None
    assert duplicate_of(pd, [_row("XAUUSD SELL 3600\nTP 3596\nSL 3610", 6)], merge_rules({}), NOW) is None
    assert duplicate_of(pd, [_row(FIRST, 6)], merge_rules({"duplicate_window_minutes": 0}), NOW) is None
    assert duplicate_of(pd | {"add_on": True}, [_row(FIRST, 6)], merge_rules({}), NOW) is None   # add-ons add
