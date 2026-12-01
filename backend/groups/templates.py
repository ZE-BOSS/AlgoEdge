"""
backend/groups/templates.py

Every signal and result message the group bot posts. Fixed templates - the
LLM never writes a signal or a result.

Written the way signal rooms write (Dec 2026, from the channels we copy):
prices and pips, short lines, no "R". A trade's result is in pips (points
for indices and synthetics); R is kept only in the database. There is no
"risk 1-2% of your balance" line - members are told to use proper risk
management. A few phrasings rotate (picked from the signal key, so one
thread reads consistently) so the room does not read like a bot.

Rule: no source. Nothing here names the strategy, the copy-trading channel or
the account; members see one branded signal.
"""
from __future__ import annotations

import hashlib
import html
import re
from typing import Any

DISPLAY = {
    "XAUUSD": "GOLD", "XAUUSDM": "GOLD", "GOLD": "GOLD",
    "US_TECH_100": "NASDAQ", "US TECH 100": "NASDAQ", "NAS100": "NASDAQ",
    "USTEC": "NASDAQ", "NDX100": "NASDAQ", "US100": "NASDAQ",
    "US_SP_500": "S&P 500", "US SP 500": "S&P 500", "SPX500": "S&P 500", "US500": "S&P 500",
    "WALL_STREET_30": "US30", "WALL STREET 30": "US30", "US30": "US30",
    "XAGUSD": "SILVER", "BTCUSD": "BTCUSD", "USOIL": "USOIL", "UKOIL": "UKOIL",
}


def e(x: Any) -> str:
    return html.escape(str(x if x is not None else ""), quote=False)


def name(symbol: str) -> str:
    s = (symbol or "").upper().replace("-", "_")
    s = s[:-1] if s.endswith("M") and s[:-1] in DISPLAY else s
    return DISPLAY.get(s, DISPLAY.get(s.replace("_", " "), (symbol or "").upper().replace("_", " ")))


def digits_for(price: float | None) -> int:
    if price is None:
        return 2
    p = abs(float(price))
    if p < 20:
        return 5
    if p < 200:
        return 3
    return 2


def px(price: float | None, d: int | None = None) -> str:
    if price is None:
        return "-"
    d = digits_for(price) if d is None else d
    out = f"{float(price):,.{d}f}"
    return out.rstrip("0").rstrip(".") if "." in out else out      # 3,620 not 3,620.00


# ── pips ──────────────────────────────────────────────────────────────────────

_SYNTH = re.compile(r"volatility|boom|crash|step|jump|range break|dex|drift|multi step|skew", re.I)
_INDEX = re.compile(r"US ?30|WALL ?STREET|US ?TECH|NAS|NDX|US ?100|US ?500|SPX|S&P|GER|DAX|DE40|UK ?100|FTSE|JP ?225|"
                    r"NIKKEI|HK ?50|AUS ?200|EU ?50|FRA ?40|US ?2000", re.I)
_FX = re.compile(r"^(EUR|GBP|AUD|NZD|USD|CAD|CHF|JPY|SGD|ZAR|MXN|SEK|NOK|TRY|HKD|CNH|PLN)"
                 r"(EUR|GBP|AUD|NZD|USD|CAD|CHF|JPY|SGD|ZAR|MXN|SEK|NOK|TRY|HKD|CNH|PLN)")


def pip_unit(symbol: str) -> tuple[float, str]:
    """(price move of one pip, "pips" / "points") the way signal rooms count it:
    gold 0.10, silver and oil 0.01, FX 0.0001 (JPY 0.01); indices, synthetics and
    crypto in points of 1.0."""
    s = (symbol or "").upper().replace("_", " ").replace(".", "")
    s = s[:-1] if s.endswith("M") and len(s) in (7, 8) and not _SYNTH.search(s) else s
    if _SYNTH.search(s):
        return 1.0, "points"
    if "XAU" in s or s.startswith("GOLD"):
        return 0.1, "pips"
    if "XAG" in s or "SILVER" in s:
        return 0.01, "pips"
    if "OIL" in s or "WTI" in s or "BRENT" in s:
        return 0.01, "pips"
    if _INDEX.search(s):
        return 1.0, "points"
    if s.startswith(("BTC", "ETH", "SOL", "XRP", "LTC")):
        return 1.0, "points"
    m = _FX.match(s.replace(" ", ""))
    if m:
        return (0.01, "pips") if "JPY" in s else (0.0001, "pips")
    return 1.0, "points"


def pips(symbol: str, side: str, entry: float | None, price: float | None) -> float | None:
    """Signed pips from the entry to `price` for a trade in `side`."""
    if entry is None or price is None:
        return None
    unit, _ = pip_unit(symbol)
    s = 1 if side == "BUY" else -1
    return (float(price) - float(entry)) * s / unit


def dist_pips(symbol: str, a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return abs(float(a) - float(b)) / pip_unit(symbol)[0]


def fmt_pips(symbol: str, p: float | None, sign: bool = True) -> str:
    if p is None:
        return ""
    unit = pip_unit(symbol)[1]
    v = round(p) if abs(p) >= 10 else round(p, 1)
    v = int(v) if float(v).is_integer() else v
    if not sign:
        return f"{abs(v)} {unit}"
    return f"{'+' if p >= 0 else '−'}{abs(v)} {unit}"


def r_of(side: str, entry: float | None, sl: float | None, price: float | None) -> float | None:
    """Kept for the database and the admin; never shown to members."""
    if None in (entry, sl, price) or entry == sl:
        return None
    s = 1 if side == "BUY" else -1
    return (float(price) - float(entry)) * s / abs(float(entry) - float(sl))


def fmt_r(r: float | None) -> str:
    return "" if r is None else f"{r:+.1f}R"


def _icon(side: str) -> str:
    return "🟢" if side == "BUY" else "🔴"


def _pick(key: Any, options: list[str]) -> str:
    """One of a few phrasings, the same one for the same key."""
    h = int(hashlib.md5(str(key).encode()).hexdigest(), 16)
    return options[h % len(options)]


def status_line(status: str) -> str:
    return f"<i>{e(status)}</i>"


RISK_LINE = "Use proper risk management."


# ── the signal thread ─────────────────────────────────────────────────────────

def headsup(symbol: str, side: str, level: float, cross: str, stop: float | None, limit_hint: bool = True) -> str:
    verb = "buy" if side == "BUY" else "sell"
    lines = [_pick(f"{symbol}{level}", [
        f"👀 Watching {e(name(symbol))} for a {verb} around <b>{px(level)}</b>. Get ready.",
        f"📣 {e(name(symbol))} {verb} setup building near <b>{px(level)}</b>. Signal could drop soon.",
        f"👀 Eyes on {e(name(symbol))} at <b>{px(level)}</b> for a {verb}. Be ready.",
    ])]
    if stop:
        lines.append(f"SL would be {px(stop)} ({fmt_pips(symbol, dist_pips(symbol, level, stop), sign=False)})")
    if limit_hint:
        order = verb + (" limit" if (side == "BUY") == (cross == "below") else " stop")
        lines.append(f"Want to be early? {order.capitalize()} at {px(level)}, or wait for the entry post.")
    return "\n".join(lines)


def entry(symbol: str, side: str, price: float | None, sl: float | None, tps: list[float], *,
          zone: tuple[float, float] | None = None, chase_limit: float | None = None, limit_order: bool = False) -> str:
    nm = e(name(symbol))
    ref = price if price is not None else (sum(zone) / 2 if zone else None)
    if zone and zone[0] != zone[1]:
        lo, hi = min(zone), max(zone)
        a, b = (hi, lo) if side == "BUY" else (lo, hi)
        head = f"{_icon(side)} <b>{nm} {e(side)} NOW {px(a)} - {px(b)}</b>"
    elif limit_order:
        head = f"{_icon(side)} <b>{nm} {e(side)} LIMIT @ {px(price)}</b>"
    else:
        head = f"{_icon(side)} <b>{nm} {e(side)} NOW @ {px(price)}</b>"
    lines = [head, ""]
    if sl is not None:
        lines.append(f"🛑 SL {px(sl)} ({fmt_pips(symbol, dist_pips(symbol, ref, sl), sign=False)})")
    for i, tp in enumerate(tps[:5], start=1):
        p = pips(symbol, side, ref, tp)
        lines.append(f"🎯 TP{i} {px(tp)}" + (f" ({fmt_pips(symbol, p)})" if p is not None else ""))
    lines.append("")
    if limit_order:
        lines.append("Set it as a limit order at the entry.")
    elif chase_limit is not None:
        lines.append(f"Missed it? Don't chase past {px(chase_limit)}.")
    lines.append(RISK_LINE)
    return "\n".join(lines)


def in_zone(symbol: str, side: str, zone: tuple[float, float]) -> str:
    lo, hi = min(zone), max(zone)
    limit = hi if side == "BUY" else lo
    return (f"📍 {e(name(symbol))} is in the zone {px(lo)} - {px(hi)}. Orders filling. "
            f"Don't {'buy above' if side == 'BUY' else 'sell below'} {px(limit)}.")


def tp_hit(n: int, price: float | None, r: float | None = None, *, move_be: bool = False, last: bool = False,
           symbol: str = "", side: str = "", entry_px: float | None = None, key: Any = "") -> str:
    p = pips(symbol, side, entry_px, price) if symbol else None
    gain = f" {fmt_pips(symbol, p)}" if p is not None and p > 0 else ""
    ticks = "✅" * min(max(n, 1), 4)
    if last:
        return _pick(key, [f"TP{n} {ticks}{gain}. All targets hit, that one is done 🎯",
                           f"TP{n} smashed {ticks}{gain}. Full target, trade closed 🔥",
                           f"Final target TP{n} {ticks}{gain}. Beautiful, we're out 💯"])
    s = _pick(f"{key}{n}", [f"TP{n} {ticks}{gain}", f"TP{n} hit {ticks}{gain}", f"Boom, TP{n} {ticks}{gain}"])
    if move_be:
        s += ". " + _pick(key, ["Move your SL to entry and let the rest run.",
                                "SL to entry now, the rest is running risk free.",
                                "Secure it: SL to entry, we hold the rest."])
    else:
        s += ". " + _pick(f"{key}hold{n}", ["Still running.", "Holding the rest.", "Let it run."])
    return s


def breakeven() -> str:
    return "🛡 SL moved to entry. No more risk on this one."


def stop_moved(price: float | None, symbol: str = "", side: str = "", entry_px: float | None = None) -> str:
    p = pips(symbol, side, entry_px, price) if symbol else None
    lock = f", locking {fmt_pips(symbol, p, sign=False)}" if p is not None and p > 0 else ""
    return f"🛡 SL moved to {px(price)}{lock}."


def closed(result_r: float | None = None, how: str = "", *, symbol: str = "", side: str = "",
           result_pips: float | None = None, key: Any = "") -> str:
    """The close of a trade, in pips when the symbol is known. Within 3 pips (points) of the
    entry counts as breakeven - a stop at entry plus a little locked profit."""
    nm = e(name(symbol)) if symbol else "Trade"
    if result_pips is None and result_r is None:
        return f"🏁 {nm} closed."
    if result_pips is not None:
        sign = 0 if abs(result_pips) < 3 else (1 if result_pips > 0 else -1)
        tag = fmt_pips(symbol, result_pips)
    else:
        sign = 0 if abs(result_r) <= 0.05 else (1 if result_r > 0 else -1)
        tag = ""
    if sign > 0:
        return _pick(key, [f"✅ {nm} closed in profit {tag} 💰".replace("  ", " "),
                           f"✅ {nm} done, {tag} banked 💪".replace(", ", " ").replace("done  banked", "done, banked")
                           if not tag else f"✅ {nm} done, {tag} banked 💪",
                           f"💰 {nm} closed {tag}. Well done if you took it.".replace("  ", " ")])
    if sign < 0:
        return _pick(key, [f"❌ {nm} SL hit {tag}. It happens, we go again.".replace("  ", " "),
                           f"❌ Stopped out on {nm} {tag}. Part of trading, next one.".replace("  ", " "),
                           f"❌ {nm} hit SL {tag}. Risk was set, we move on.".replace("  ", " ")])
    return _pick(key, [f"⚪ {nm} closed at entry. No loss, capital protected.",
                       f"⚪ {nm} came back to entry and closed. Breakeven, no harm done."])


def cancelled(symbol: str, why: str) -> str:
    return f"🚫 Cancel the {e(name(symbol))} order: {e(why)}. Delete it if you placed it."


def withdrawn(symbol: str, side: str) -> str:
    return f"↩️ {e(name(symbol))} {e(side).lower()} setup didn't come together. Cancel any pending order for it."


def order_added(symbol: str, side: str, price: float, sl: float | None) -> str:
    return (f"⏳ {e(name(symbol))} {e(side)} LIMIT placed at {px(price)}"
            + (f", SL {px(sl)}" if sl else "") + ". Waiting for price to come to us.")


# ── daily posts (template parts; the LLM may add one line) ────────────────────

def _res(r: dict) -> float | None:
    if r.get("result_pips") is not None:
        return float(r["result_pips"])
    return None


def day_summary(rows: list[dict], day_label: str) -> str:
    if not rows:
        return f"📊 <b>{e(day_label)}</b>\nNo trades today. No setup, no trade. We go again tomorrow."
    lines = [f"📊 <b>Today's results, {e(day_label)}</b>", ""]
    by_unit: dict[str, float] = {}
    wins = losses = 0
    for r in rows:
        p = _res(r)
        sym = r["symbol"]
        if p is None and r.get("status") in ("OPEN", "QUEUED"):
            tag = "running ⏳"
        elif p is None:
            tag = (e(r.get("status", "")) or "closed").lower()
        else:
            tag = fmt_pips(sym, p) + (" ✅" if p > 0 else " ❌" if p < 0 else " ⚪")
            unit = pip_unit(sym)[1]
            by_unit[unit] = by_unit.get(unit, 0.0) + p
            wins += p > 0
            losses += p < 0
        lines.append(f"{_icon(r['side'])} {e(name(sym))} {e(r['side'])}: {tag}")
    lines.append("")
    net = " and ".join(f"{'+' if v >= 0 else '−'}{abs(round(v)):,} {u}" for u, v in by_unit.items()) or "nothing closed yet"
    lines.append(f"<b>{wins} win{'s' if wins != 1 else ''}, {losses} loss{'es' if losses != 1 else ''}. Net {net}.</b>")
    return "\n".join(lines)


def week_summary(rows: list[dict], label: str) -> str:
    closed_rows = [r for r in rows if _res(r) is not None]
    by_unit: dict[str, float] = {}
    for r in closed_rows:
        u = pip_unit(r["symbol"])[1]
        by_unit[u] = by_unit.get(u, 0.0) + _res(r)
    wins = sum(1 for r in closed_rows if _res(r) > 0)
    best = max(closed_rows, key=lambda r: _res(r), default=None)
    net = " and ".join(f"{'+' if v >= 0 else '−'}{abs(round(v)):,} {u}" for u, v in by_unit.items()) or "0 pips"
    lines = [f"🗓 <b>Our week, {e(label)}</b>", "",
             f"Trades: {len(rows)} · closed {len(closed_rows)} · won {wins}",
             f"Net: <b>{net}</b>"]
    if best and _res(best) > 0:
        lines.append(f"Best: {e(name(best['symbol']))} {e(best['side'])} {fmt_pips(best['symbol'], _res(best))} 🔥")
    return "\n".join(lines)


RISK_PIN = ("📌 <b>Read me first</b>\n"
            "• Trading carries risk. Past results don't promise future ones.\n"
            "• Use proper risk management: size every trade so a stop loss is a small hit you can afford.\n"
            "• Every signal has an entry, a stop loss and targets. Every result is posted, wins and losses.\n"
            "• Don't chase. If price ran past the entry, wait for the next one.\n"
            "• Questions about money, payments or your account: message the admin directly.")
