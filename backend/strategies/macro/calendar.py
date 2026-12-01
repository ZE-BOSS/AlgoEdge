"""
backend/strategies/macro/calendar.py - the US releases that move gold and the US indices, with their
scheduled times, for backtests and live trading.

Sources (fetched 1 Dec 2026): BLS 2026 schedule (Employment Situation, CPI, PPI, JOLTS - the dates as
rescheduled after the 2025 shutdown), Census 2026 economic-indicator calendar (advance retail sales),
BEA release schedule and post-shutdown updates (GDP advance estimates; Personal Income and Outlays,
which from spring 2026 comes out with the GDP release), the Federal Reserve FOMC calendar (decision
days, statement 14:00 ET), and ISM's fixed rule (manufacturing on the 1st US business day of the
month, services on the 3rd, both 10:00 ET; 2026 from ISM's published table, which moves a few).

A date that turns out wrong costs nothing but a missed trade: the strategy only acts when the
release minute actually shows a shock in price (see MacroReleaseParams.shock_mult).

Keep it current: add next year's dates when the agencies publish them (BLS/Census/BEA/Fed each
post the following year's schedule in the autumn). `upcoming()` warns when the list runs out.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

# (kind, "YYYY-MM-DD", "HH:MM" ET)
_FIXED: list[tuple[str, str, str]] = []


def _add(kind: str, hhmm: str, days: str) -> None:
    for d in days.split():
        _FIXED.append((kind, d, hhmm))


_add("NFP", "08:30", "2026-01-09 2026-02-11 2026-03-06 2026-04-03 2026-05-08 2026-06-05 2026-07-02 "
                     "2026-08-07 2026-09-04 2026-10-02 2026-11-06 2026-12-04")
_add("CPI", "08:30", "2026-01-13 2026-02-13 2026-03-11 2026-04-10 2026-05-12 2026-06-10 2026-07-14 "
                     "2026-08-12 2026-09-11 2026-10-14 2026-11-10 2026-12-10")
_add("PPI", "08:30", "2026-01-14 2026-01-30 2026-02-27 2026-03-18 2026-04-14 2026-05-13 2026-06-11 "
                     "2026-07-15 2026-08-13 2026-09-10 2026-10-15 2026-11-13 2026-12-15")
_add("JOLTS", "10:00", "2026-01-07 2026-02-05 2026-03-13 2026-03-31 2026-05-05 2026-06-02 2026-06-30 "
                       "2026-08-04 2026-09-01 2026-09-29 2026-11-03 2026-12-01")
_add("RETAIL", "08:30", "2026-01-14 2026-02-10 2026-03-06 2026-04-01 2026-04-21 2026-05-14 2026-06-17 "
                        "2026-07-16 2026-08-14 2026-09-16 2026-10-15 2026-11-17 2026-12-16 "
                        "2027-01-15 2027-02-17 2027-03-16 2027-04-16 2027-05-14 2027-06-16 2027-07-16 "
                        "2027-08-16 2027-09-16 2027-10-15 2027-11-16 2027-12-15")
_add("GDP_PCE", "08:30", "2026-02-20 2026-03-13 2026-04-09 2026-04-30 2026-05-28 2026-06-25 2026-07-30 "
                         "2026-08-26 2026-09-30 2026-10-29 2026-11-25 2026-12-23")
_add("PCE", "10:00", "2026-01-22")
# ISM's own 2026 table (ismworld.org release calendar): Jan moved for an ISM holiday, Jul 6 for July 4th.
_add("ISM_MFG", "10:00", "2026-01-05 2026-02-02 2026-03-02 2026-04-01 2026-05-01 2026-06-01 2026-07-01 "
                         "2026-08-03 2026-09-01 2026-10-01 2026-11-02 2026-12-01")
_add("ISM_SERV", "10:00", "2026-01-07 2026-02-04 2026-03-04 2026-04-06 2026-05-05 2026-06-03 2026-07-06 "
                          "2026-08-05 2026-09-03 2026-10-05 2026-11-04 2026-12-03")
_add("FOMC", "14:00", "2026-01-28 2026-03-18 2026-04-29 2026-06-17 2026-07-29 2026-09-16 2026-10-28 "
                      "2026-12-09 2027-01-27 2027-03-17 2027-04-28 2027-06-09 2027-07-28 2027-09-15 "
                      "2027-10-27 2027-11-17")

US_HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
    "2026-09-07", "2026-10-12", "2026-11-11", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06",
    "2027-10-11", "2027-11-11", "2027-11-25", "2027-12-24",
}
# Good Friday 2026-04-03 is a market holiday but NFP still came out that day (BLS publishes on it).
_NOT_A_RELEASE_HOLIDAY = {"2026-04-03"}

LAST_DATE = date(2027, 12, 31)


def _business_days(y: int, m: int) -> list[date]:
    d = date(y, m, 1)
    out = []
    while d.month == m:
        if d.weekday() < 5 and (d.isoformat() not in US_HOLIDAYS or d.isoformat() in _NOT_A_RELEASE_HOLIDAY):
            out.append(d)
        d += timedelta(days=1)
    return out


def _ism(y0: int, y1: int) -> list[tuple[str, str, str]]:
    out = []
    for y in range(y0, y1 + 1):
        for m in range(1, 13):
            b = [d for d in _business_days(y, m) if d.isoformat() not in US_HOLIDAYS]
            if len(b) >= 3:
                out.append(("ISM_MFG", b[0].isoformat(), "10:00"))
                out.append(("ISM_SERV", b[2].isoformat(), "10:00"))
    return out


def _to_utc(day: str, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime.combine(date.fromisoformat(day), time(h, m), tzinfo=ET).astimezone(timezone.utc)


def events(start: datetime | None = None, end: datetime | None = None,
           kinds: set[str] | None = None) -> list[dict]:
    """Release events between start and end (UTC datetimes), oldest first. Several releases at the same
    minute (CPI with jobless claims, ISM with JOLTS) come back as ONE event whose `kinds` lists them."""
    rows = _FIXED + _ism(2027, 2027)       # 2026 from ISM's own table above; 2027 by its rule until published
    by_t: dict[datetime, set[str]] = {}
    for kind, day, hhmm in rows:
        if kinds and kind not in kinds:
            continue
        t = _to_utc(day, hhmm)
        if (start is None or t >= start) and (end is None or t <= end):
            by_t.setdefault(t, set()).add(kind)
    return [{"time": t, "epoch": int(t.timestamp()), "kinds": sorted(k)} for t, k in sorted(by_t.items())]


def upcoming(now: datetime | None = None, hours: float = 48.0) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    if now.date() > LAST_DATE - timedelta(days=60):
        import logging
        logging.getLogger(__name__).warning("macro calendar ends %s - add the next year's release dates", LAST_DATE)
    return events(now - timedelta(hours=1), now + timedelta(hours=hours))
