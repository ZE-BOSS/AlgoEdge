"""
backend/wickwall/notify.py - one way to tell the trader something.

notify() saves the message for the site (the bell on Manual Trading, pop-ups on every page, phone notifications
while the site is open) and sends it to Telegram, unless told not to. Messages carry a title, a few short lines and
the facts behind them (data), so the site can show them well and Telegram gets a readable card instead of one line.
"""
from __future__ import annotations

import os
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from backend.utils.logger import get_logger

logger = get_logger(__name__)

TRADER_TZ = os.getenv("WICKWALL_TZ", "Africa/Lagos")
ICON = {"signal": "🎯", "zone": "📍", "trade": "💼", "journal": "📝", "rules": "🛑", "brief": "☀️", "debrief": "📓",
        "system": "⚙️"}
LEVEL_ICON = {"success": "✅", "error": "❌", "warning": "⚠️"}


def local(t: datetime | str | None) -> str:
    """'13:15 Lagos' for a UTC time (the trader's own clock)."""
    if t is None:
        return ""
    if isinstance(t, str):
        t = datetime.fromisoformat(t)
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    try:
        z = ZoneInfo(TRADER_TZ)
        return f"{t.astimezone(z):%H:%M} {TRADER_TZ.split('/')[-1].replace('_', ' ')}"
    except Exception:
        return f"{t:%H:%M} UTC"


def _md(s: str) -> str:
    """Telegram's Markdown treats _ * ` [ as formatting: keep them out of plain text."""
    return (s or "").replace("_", " ").replace("`", "'").replace("[", "(").replace("]", ")")


def telegram_text(kind: str, level: str, title: str, body: str) -> str:
    icon = LEVEL_ICON.get(level) if level in ("error", "warning") and kind != "rules" else None
    icon = icon or ICON.get(kind, "")
    head = f"{icon} *{_md(title)}*".strip()
    return head + (f"\n{_md(body)}" if body else "")


async def notify(user_id: str | None, kind: str, title: str, body: str = "", level: str = "info",
                 data: dict | None = None, telegram: bool = True) -> None:
    """Save for the site (for `user_id`, or every Manual Trading user when None) and send to Telegram."""
    from sqlalchemy import select

    from backend.data.database import async_session
    from backend.wickwall.models import WickwallNotification, WickwallSettings
    try:
        async with async_session() as s:
            users = [user_id] if user_id else [r.user_id for r in (await s.execute(select(WickwallSettings))).scalars().all()]
            for u in users:
                s.add(WickwallNotification(user_id=u, kind=kind, level=level, title=title[:160], body=body or None,
                                           data=data or None))
            await s.commit()
    except Exception as e:
        logger.warning(f"[WICKWALL] could not save a notification: {e}")
    if telegram:
        try:
            from backend.services.telegram import telegram_service
            if telegram_service.configured:
                await telegram_service.send_message(telegram_text(kind, level, title, body))
        except Exception as e:
            logger.debug(f"[WICKWALL] telegram: {e}")


async def recent(user_id: str, after: int | None = None, limit: int = 50) -> dict:
    from sqlalchemy import func, select

    from backend.data.database import async_session
    from backend.wickwall.models import WickwallNotification
    async with async_session() as s:
        q = select(WickwallNotification).where(WickwallNotification.user_id == user_id)
        if after:
            q = q.where(WickwallNotification.id > after)
        rows = list((await s.execute(q.order_by(WickwallNotification.id.desc()).limit(limit))).scalars().all())
        unread = (await s.execute(select(func.count()).select_from(WickwallNotification).where(
            WickwallNotification.user_id == user_id, WickwallNotification.read.is_(False)))).scalar() or 0
    return {"items": [{"id": r.id, "kind": r.kind, "level": r.level, "title": r.title, "body": r.body, "data": r.data,
                       "read": bool(r.read), "time": r.created_at.isoformat() if r.created_at else None} for r in rows],
            "unread": int(unread)}


async def mark_read(user_id: str, ids: list[int] | None = None) -> int:
    from sqlalchemy import update

    from backend.data.database import async_session
    from backend.wickwall.models import WickwallNotification
    async with async_session() as s:
        q = update(WickwallNotification).where(WickwallNotification.user_id == user_id, WickwallNotification.read.is_(False))
        if ids:
            q = q.where(WickwallNotification.id.in_(ids))
        n = (await s.execute(q.values(read=True))).rowcount
        await s.commit()
    return n or 0
