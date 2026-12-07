"""
backend/news/calendar.py - the releases news trading can act on.

Sources, merged:
  1. ForexFactory's weekly feed (this week and next): EVERY high-impact USD release (NFP, CPI, FOMC, PPI, GDP,
     retail sales, PCE, ISM, JOLTS ... ), named and timed by the feed
  2. a NFP rule for the weeks the feed does not cover yet: first Friday of the month, 08:30 New York
     (marked "estimated"; the BLS moves a few each year, which the feed then corrects)
  3. events added by hand on the page (any name, any time)

Each release has a `kind` (KINDS below) that the rules' `events` list selects on; ALL selects every one.
"""
from __future__ import annotations

import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.utils.logger import get_logger

logger = get_logger(__name__)
UTC = timezone.utc
NY = ZoneInfo("America/New_York")
FEEDS = ("https://nfs.faireconomy.media/ff_calendar_thisweek.json",
         "https://nfs.faireconomy.media/ff_calendar_nextweek.json")
_cache: tuple[float, list[dict]] = (0.0, [])
CACHE_S = 3600

# Releases already past, for backtests (New York time). Sources: BLS release schedules (Employment Situation, CPI,
# PPI; 08:30) and the Fed's FOMC calendar (statement 14:00). Oct 2025 NFP and CPI were not published (shutdown);
# Sep 2025's NFP came out on 20 Nov 2025.
PAST = {
    "NFP": ["2025-11-20", "2025-12-16", "2026-01-09", "2026-02-11", "2026-03-06", "2026-04-03", "2026-05-08",
            "2026-06-05", "2026-07-02", "2026-08-07", "2026-09-04", "2026-10-02", "2026-11-06", "2026-12-04"],
    "CPI": ["2026-01-13", "2026-02-13", "2026-03-11", "2026-04-10", "2026-05-12", "2026-06-10", "2026-07-14",
            "2026-08-12", "2026-09-11", "2026-10-14", "2026-11-10"],
    "PPI": ["2026-01-14", "2026-01-30", "2026-02-27", "2026-03-18", "2026-04-14", "2026-05-14"],
    "FOMC": ["2025-12-10", "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16",
             "2026-10-28"],
}
PAST_TIME = {"NFP": (8, 30), "CPI": (8, 30), "PPI": (8, 30), "FOMC": (14, 0)}
TITLES = {"NFP": "Non-Farm Employment Change", "CPI": "CPI m/m", "PPI": "PPI m/m", "FOMC": "FOMC statement / Federal Funds Rate"}
PAST_NFP = PAST["NFP"]


KINDS = ("NFP", "CPI", "FOMC", "PPI", "GDP", "RETAIL", "PCE", "ISM", "JOLTS", "CLAIMS", "OTHER", "CUSTOM")


def kind_of(title: str) -> str:
    t = (title or "").upper()
    if "NON-FARM" in t or "NONFARM" in t or "NFP" in t:
        return "NFP"
    if "CPI" in t:
        return "CPI"
    if "FOMC" in t or "FEDERAL FUNDS RATE" in t or "FED CHAIR" in t:
        return "FOMC"
    if "PPI" in t:
        return "PPI"
    if "GDP" in t:
        return "GDP"
    if "RETAIL SALES" in t:
        return "RETAIL"
    if "PCE" in t:
        return "PCE"
    if "ISM" in t:
        return "ISM"
    if "JOLTS" in t:
        return "JOLTS"
    if "UNEMPLOYMENT CLAIMS" in t or "JOBLESS" in t:
        return "CLAIMS"
    return "OTHER"


def selected(kind: str, events: list) -> bool:
    ev = {str(e).upper() for e in events or []}
    return "ALL" in ev or kind in ev


def at_830_ny(d: str | date, hm: tuple[int, int] = (8, 30)) -> datetime:
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return datetime.combine(d, dtime(*hm), NY).astimezone(UTC)


def past(kinds: list[str] | None = None) -> list[dict]:
    """Past releases of the given kinds (all known kinds when None), earliest first."""
    out = []
    for k, days in PAST.items():
        if kinds and k not in kinds and "ALL" not in kinds:
            continue
        out += [{"kind": k, "title": TITLES[k], "time": at_830_ny(d, PAST_TIME[k]).isoformat(), "source": "history",
                 "key": f"{k}:{d}"} for d in days]
    return sorted(out, key=lambda x: x["time"])


def past_nfp() -> list[dict]:
    return past(["NFP"])


def nfp_estimate(year: int, month: int) -> date:
    """The BLS rule: the third Friday after the end of the reference week (the week, Sunday-Saturday, holding the
    12th of the previous month); a week later at New Year, the Thursday before at Independence Day."""
    py, pm = (year, month - 1) if month > 1 else (year - 1, 12)
    twelfth = date(py, pm, 12)
    week_end = twelfth + timedelta(days=(5 - twelfth.weekday()) % 7)       # the Saturday
    d = week_end + timedelta(days=(4 - week_end.weekday()) % 7 or 7)       # first Friday after
    d += timedelta(days=14)
    if (d.month, d.day) in ((1, 1), (1, 2)):
        d += timedelta(days=7)
    elif (d.month, d.day) in ((7, 3), (7, 4)):
        d -= timedelta(days=1)                       # Independence Day (observed): the Thursday before
    return d


def _first_fridays(n_months: int = 3) -> list[dict]:
    out = []
    today = datetime.now(UTC).date()
    y, m = today.year, today.month
    for _ in range(n_months + 1):
        t = at_830_ny(nfp_estimate(y, m))
        if t > datetime.now(UTC):
            out.append({"kind": "NFP", "title": "Non-Farm Employment Change (estimated date)",
                        "time": t.isoformat(), "source": "rule"})
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


async def _feed() -> list[dict]:
    global _cache
    if time.time() - _cache[0] < CACHE_S and _cache[1]:
        return _cache[1]
    try:
        import httpx
    except ImportError:
        return []
    out = []
    async with httpx.AsyncClient(timeout=15.0) as client:
        for url in FEEDS:
            try:
                rows = (await client.get(url)).json()
            except Exception as e:  # noqa: BLE001 - the feed is best-effort; the rule still covers NFP
                logger.debug(f"[NEWS] calendar feed {url}: {e}")
                continue
            for x in rows if isinstance(rows, list) else []:
                if (x.get("country") or "").upper() != "USD" or (x.get("impact") or "").lower() != "high":
                    continue
                k = kind_of(x.get("title", ""))
                try:
                    t = datetime.fromisoformat(str(x["date"])).astimezone(UTC)
                except (KeyError, ValueError):
                    continue
                out.append({"kind": k, "title": x.get("title"), "time": t.isoformat(), "source": "forexfactory",
                            "forecast": x.get("forecast"), "previous": x.get("previous")})
    if out:
        _cache = (time.time(), out)
    return out


async def upcoming(custom: list[dict] | None = None, days: int = 45) -> list[dict]:
    """Releases from now to `days` ahead, earliest first, de-duplicated (the feed beats the rule)."""
    now = datetime.now(UTC)
    horizon = now + timedelta(days=days)
    feed = await _feed()
    items = list(feed)
    feed_nfp_days = {datetime.fromisoformat(x["time"]).date() for x in feed if x["kind"] == "NFP"}
    feed_nfp_months = {(d.year, d.month) for d in feed_nfp_days}
    for x in _first_fridays():
        d = datetime.fromisoformat(x["time"]).date()
        if (d.year, d.month) not in feed_nfp_months:
            items.append(x)
    for c in custom or []:
        items.append({"kind": c.get("kind") or "CUSTOM", "title": c.get("title") or "Custom release",
                      "time": c["time"], "source": "manual", "id": c.get("id")})
    seen, out = set(), []
    for x in sorted(items, key=lambda z: z["time"]):
        t = datetime.fromisoformat(x["time"])
        if not (now - timedelta(minutes=60) <= t <= horizon):
            continue
        key = (x["kind"], t.replace(second=0, microsecond=0))
        if key in seen:
            continue
        seen.add(key)
        x["key"] = f"{x['kind']}:{t.strftime('%Y-%m-%dT%H:%M')}"
        out.append(x)
    return out
