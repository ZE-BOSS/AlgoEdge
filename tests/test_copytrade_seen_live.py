"""The copy backtest reads each message as the live copier saw it (4 Dec 2026): no edited-text hindsight."""
from datetime import datetime
from types import SimpleNamespace as NS

from backend.copytrade.backtest import as_seen_live, messages_to_signals

T0 = datetime(2026, 11, 27, 5, 0)


def row(i, msg_id, text, minute, edited=False):
    return NS(id=i, msg_id=msg_id, text=text, edited=edited, reply_to=None,
              created_at=T0.replace(minute=minute))


def tg(msg_id, text, minute, edit_minute=None, hour=5):
    d = datetime(2026, 11, 27, hour, minute).isoformat() + "+00:00"
    e = datetime(2026, 11, 27, hour if edit_minute is not None and edit_minute >= minute else hour + 1,
                 edit_minute).isoformat() + "+00:00" if edit_minute is not None else None
    return {"id": msg_id, "date": d, "text": text, "reply_to": None, "edit_date": e, "from_admin": True}


FINAL = "XAUUSD SELL 3640\nTP 3636\nTP 3632\nSL 3647"
FIRST = "XAUUSD SELL 3637\nTP 3633\nTP 3629\nSL 3647"
NO_SL = "XAUUSD SELL NOW 3640"


def test_the_copier_first_version_beats_the_edited_text():
    out, c = as_seen_live([tg(10, FINAL, 0, 20)], [row(1, 10, FIRST, 0), row(2, 10, FINAL, 20, edited=True)])
    assert out[0]["text"] == FIRST and out[0]["source"] == "copier" and c["from_copier"] == 1
    assert messages_to_signals(out)[0].entry == 3637


def test_a_correction_inside_the_window_is_taken_at_its_own_time():
    out, c = as_seen_live([tg(11, FINAL, 0, 7)], [row(1, 11, NO_SL, 0), row(2, 11, FINAL, 7, edited=True)])
    assert out[0]["text"] == FINAL and out[0]["date"].startswith("2026-11-27T05:07") and c["edits_taken_at_edit_time"] == 1


def test_a_correction_after_the_window_is_not_taken():
    out, _ = as_seen_live([], [row(1, 12, NO_SL, 0), row(2, 12, FINAL, 59, edited=True)], edit_window_min=30)
    assert out[0]["text"] == NO_SL and not messages_to_signals(out)


def test_telegram_only_messages_edited_quickly_move_to_the_edit_time_late_notes_do_not():
    quick = tg(20, FINAL, 0, 5)                     # corrected 5 min after posting: the numbers existed from 05:05
    late = tg(21, FINAL, 0, 0, hour=5)              # edit_date one hour later: a "TP1 hit" note - kept as posted
    late["edit_date"] = "2026-11-27T08:00:00+00:00"
    out, c = as_seen_live([quick, late], [])
    by = {m["id"]: m for m in out}
    assert by[20]["date"].startswith("2026-11-27T05:05") and by[21]["date"].startswith("2026-11-27T05:00")
    assert c["telegram_edits_moved_to_edit_time"] == 1
