"""Telegram alerts for News Trading and the Scalping Bot (11 Dec 2026) - few, short, each for a reason.

News Trading
  reminders     30, 15, 10 and 5 minutes before every release the settings select, whether News Trading is on or
                off (off says so: nothing will be placed). After a restart only the nearest reminder still due is
                sent, never a burst of old ones.
  placed        about a minute after the grid time: what was placed on each instrument (or why not)
  result        when the release is over: the result per instrument, the total and the balance

Scalping Bot
  state         only real changes: started / turned off, standing aside for news and back, session over / open,
                daily loss limit, paused by a hand close, blocked, error. Spread and price waits are not sent.
  summary       every `notify_summary_min` minutes (60 by default) with closes in it: count, won, net, today,
                open positions. Nothing is sent for an hour without closes.

Everything goes through the copy trader's queue (one message ~1.1 s apart, one retry after a 429).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from backend.copytrade.notify import alerts, esc, money, server_label

UTC = timezone.utc
LAGOS = ZoneInfo("Africa/Lagos")
REMIND_MIN = (30, 15, 10, 5)


def _lab() -> str:
    lab = server_label()
    return f"  `{esc(lab)}`" if lab else ""


def _when(t: datetime) -> str:
    return f"{t.astimezone(UTC):%H:%M} UTC ({t.astimezone(LAGOS):%H:%M} Lagos)"


# ── News Trading ────────────────────────────────────────────────────────────
def due_reminder(minutes_left: float, sent: set[int]) -> int | None:
    """The reminder mark to send now, or None. Only the smallest mark already reached is sent; the larger ones are
    counted as sent too, so a restart 12 minutes before a release sends one '15 min' message, not three."""
    reached = [m for m in REMIND_MIN if minutes_left <= m and m not in sent]
    if not reached or minutes_left <= 0:
        return None
    m = min(reached)
    sent.update(x for x in REMIND_MIN if x >= m)
    return m


def reminder_message(ev: dict, mark: int, enabled: bool, rules: dict | None, skip: str | None) -> str:
    t = datetime.fromisoformat(ev["time"])
    title = ev.get("title") or ev.get("kind") or "release"
    head = f"📰 *{esc(title)} in {mark} min* - {_when(t)}{_lab()}"
    if not enabled or not rules:
        return head + "\nNews Trading is OFF - nothing will be placed. The scalper stands aside around it."
    if skip:
        return head + f"\nNot traded: {esc(skip)}"
    insts = ", ".join(str(i.get("symbol")) for i in (rules.get("instruments") or []) if i.get("enabled", True)) \
        or str(rules.get("symbol") or "")
    mode = "DRY RUN" if rules.get("dry_run", True) else "LIVE"
    size = (f"risk {float(rules.get('risk_pct') or 0):g}%" if rules.get("sizing") == "risk"
            else f"base lot {rules.get('base_lot')}")
    opp = "first fill cancels the other side" if rules.get("opposite") == "cancel_first" else "both sides kept"
    lead = int(rules.get("lead_seconds") or 0)
    return head + f"\nNews Trading ON ({mode}): {esc(insts)}, {size}, {opp}. Orders go in {lead} s before."


def placed_message(ev: dict, lines: dict[str, str]) -> str:
    title = ev.get("title") or ev.get("kind") or "release"
    out = [f"📌 *{esc(title)}: orders placed*{_lab()}"]
    out += [f"{esc(sym)}: {esc(txt)}" for sym, txt in lines.items()] or ["nothing was placed"]
    return "\n".join(out)


def result_message(ev: dict, results: dict[str, float | None], balance: float | None, notes: dict[str, str]) -> str:
    title = ev.get("title") or ev.get("kind") or "release"
    vals = [v for v in results.values() if v is not None]
    total = sum(vals) if vals else None
    icon = "✅" if (total or 0) > 0 else ("🛑" if (total or 0) < 0 else "➖")
    out = [f"{icon} *{esc(title)}: done* {money(total) if total is not None else ''}{_lab()}"]
    for sym, v in results.items():
        n = notes.get(sym)
        out.append(f"{esc(sym)}: {money(v) if v is not None else 'not traded'}" + (f" ({esc(n)})" if n else ""))
    if balance is not None:
        out.append(f"Balance {balance:,.2f}")
    return "\n".join(out)


# ── Scalping Bot ────────────────────────────────────────────────────────────
def scalper_class(state: str, reason: str) -> str | None:
    """The kind of state worth a message, or None for the quiet ones (spread, price, short waits)."""
    r = (reason or "").lower()
    if state == "trading":
        return "on"
    if state == "off":
        return "off"
    if state == "paused":
        if r.startswith("news"):
            return "news"
        if r.startswith("daily loss"):
            return "daily"
        return "hand"
    if state in ("blocked", "error"):
        return state
    if state == "waiting":
        if r.startswith("outside session"):
            return "session"
        if r.startswith("balance"):
            return "balance"
        if "terminal not ready" in r:
            return "terminal"
    return None


TITLES = {
    "on": ("🟢", "Scalper trading"), "off": ("⚪", "Scalper turned off"), "news": ("📰", "Scalper standing aside"),
    "daily": ("🛑", "Scalper stopped for the day"), "hand": ("✋", "Scalper paused"), "blocked": ("⛔", "Scalper blocked"),
    "error": ("❌", "Scalper error"), "session": ("🌙", "Scalper: session over"), "balance": ("⚠️", "Scalper waiting"),
    "terminal": ("⚠️", "Scalper waiting"),
}


class ScalperAlerts:
    """Decides what the scalper sends. Pure apart from `post` (replaced in tests)."""

    def __init__(self, post=None) -> None:
        self.post = post or alerts.post
        self.cls: str | None = None
        self.last_sent: dict[str, float] = {}
        self.closes: list[dict] = []
        self.window_start = time.monotonic()

    def state(self, state: str, reason: str, mode: str | None) -> None:
        c = scalper_class(state, reason)
        if c is None or c == self.cls:
            return
        prev, self.cls = self.cls, c
        if prev is None and c == "off":
            return                                     # a server start with the bot off: nothing to say
        now = time.monotonic()
        if c in ("error", "terminal") and now - self.last_sent.get(c, -1e9) < 1800:
            return                                     # a flapping terminal or error: at most every 30 min
        self.last_sent[c] = now
        icon, title = TITLES[c]
        if c == "on":
            title = {"news": "Scalper back after the news", "session": "Scalper: session open",
                     "hand": "Scalper resumed", "daily": "Scalper trading (new day)"}.get(prev or "", title)
        m = f" ({mode})" if mode else ""
        body = "" if c == "on" and prev in ("news", "session") else f"\n{esc(reason)}"
        self.post(f"{icon} *{title}*{m}{_lab()}{body}")

    def closed(self, trades: list[dict]) -> None:
        self.closes.extend(trades)

    def summary_due(self, every_min: float) -> bool:
        return every_min > 0 and time.monotonic() - self.window_start >= every_min * 60

    def summary(self, every_min: float, today: float | None, open_n: int, open_pnl: float, mode: str | None) -> None:
        trades, self.closes, self.window_start = self.closes, [], time.monotonic()
        if not trades:
            return
        net = sum(float(t.get("pnl") or 0) for t in trades)
        won = sum(1 for t in trades if float(t.get("pnl") or 0) > 0)
        mins = int(every_min)
        span = f"{mins // 60} h" if mins % 60 == 0 else f"{mins} min"
        line2 = (f"Today {money(today)}" if today is not None else "") + \
            (f" · open {open_n} ({money(open_pnl)})" if open_n else " · flat")
        self.post(f"⚡ *Scalper, last {span}*{f' ({mode})' if mode else ''}{_lab()}\n"
                  f"{len(trades)} closed, {won} won, {money(net)}\n{line2.strip(' ·')}")


def prune(sent: dict[str, set[int]], keep: int = 200) -> None:
    """Forget the reminders of old releases (keep the newest `keep`)."""
    if len(sent) > keep:
        for k in list(sent)[: len(sent) - keep]:
            sent.pop(k, None)


def minutes_to(ev: dict, now: datetime | None = None) -> float:
    now = now or datetime.now(UTC)
    return (datetime.fromisoformat(ev["time"]) - now).total_seconds() / 60.0

