"""11 Dec 2026: news reminders / placed / result alerts and the scalper's few, short alerts."""
from datetime import datetime, timezone

from backend.news import alerts as A

UTC = timezone.utc


def test_due_reminder_marks_and_restart():
    sent: set[int] = set()
    assert A.due_reminder(31, sent) is None
    assert A.due_reminder(29.9, sent) == 30
    assert A.due_reminder(29.0, sent) is None
    assert A.due_reminder(14.8, sent) == 15
    assert A.due_reminder(9.5, sent) == 10
    assert A.due_reminder(4.9, sent) == 5
    assert A.due_reminder(1.0, sent) is None
    fresh: set[int] = set()                         # restart 12 min before: one message, not three
    assert A.due_reminder(12, fresh) == 15 and A.due_reminder(11.9, fresh) is None and 30 in fresh


def test_reminder_text_on_off_and_skip():
    ev = {"time": (datetime(2026, 12, 11, 13, 30, tzinfo=UTC)).isoformat(), "title": "US CPI", "kind": "CPI"}
    off = A.reminder_message(ev, 30, False, None, None)
    assert "US CPI in 30 min" in off and "13:30 UTC (14:30 Lagos)" in off and "OFF" in off
    rules = {"instruments": [{"symbol": "XAUUSD", "enabled": True}, {"symbol": "EURUSD", "enabled": False}],
             "dry_run": False, "sizing": "risk", "risk_pct": 10, "opposite": "cancel_first", "lead_seconds": 60}
    on = A.reminder_message(ev, 5, True, rules, None)
    assert "LIVE" in on and "XAUUSD" in on and "EURUSD" not in on and "risk 10%" in on and "first fill" in on
    assert "Not traded: clustered" in A.reminder_message(ev, 5, True, rules, "clustered")


def test_placed_and_result():
    ev = {"title": "NFP", "kind": "NFP"}
    m = A.placed_message(ev, {"XAUUSD": "grid laid: 10/10 orders around 4000.00, base lot 0.05"})
    assert "NFP: orders placed" in m and "10/10" in m
    r = A.result_message(ev, {"XAUUSD": 120.5, "US Tech 100": None}, 620.0, {"US Tech 100": "skipped"})
    assert "+$120.50" in r and "not traded" in r and "Balance 620.00" in r


def test_scalper_alerts_only_real_changes():
    sent = []
    a = A.ScalperAlerts(post=sent.append)
    a.state("off", "turned off", None)               # server start, bot off: quiet
    a.state("trading", "trading", "paper")
    a.state("waiting", "spread 0.8 above 0.5", "paper")   # quiet
    a.state("trading", "trading", "paper")           # same class as before: quiet
    a.state("paused", "news: US CPI at 13:30 UTC", "paper")
    a.state("paused", "news: US CPI at 13:30 UTC", "paper")
    a.state("trading", "trading", "paper")
    a.state("waiting", "outside session hours (12-21 UTC): no new grids", "paper")
    assert len(sent) == 4
    assert "Scalper trading" in sent[0] and "standing aside" in sent[1] and "back after the news" in sent[2]
    assert "session over" in sent[3]


def test_scalper_summary_only_with_closes():
    sent = []
    a = A.ScalperAlerts(post=sent.append)
    a.summary(60, 5.0, 0, 0.0, "live")
    assert sent == []
    a.closed([{"pnl": 1.2}, {"pnl": -0.5}, {"pnl": 0.8}])
    a.summary(60, 12.4, 2, -1.1, "live")
    assert len(sent) == 1 and "3 closed, 2 won, +$1.50" in sent[0] and "Today +$12.40" in sent[0] and "open 2" in sent[0]
    assert "last 1 h" in sent[0]
