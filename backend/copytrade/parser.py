"""
backend/copytrade/parser.py

Turns a Telegram signal-channel message into trading instructions.

Channels write signals in a few dozen house styles; the shapes that recur:

    XAUUSD BUY NOW @ 2350-2347        GOLD SELL LIMIT 2365          #US100 buy
    SL 2340                           SL: 2372                      Entry 27000
    TP1 2355  TP2 2360 ... TP10 2400  TP 2350 / 2340 / 2330         Stop 26900 / Target 27150

and follow-ups, usually as a REPLY to the signal:

    "move SL to entry" / "SL to BE" / "secure the trade"     -> BREAKEVEN
    "move SL to 2352" / "new SL 2352" / "SL 2352"            -> MOVE_SL
    "close now" / "close all" / "exit" / "close half / 50%"  -> CLOSE (all / partial)
    "cancel" / "delete the buy limit" / "remove pending"     -> CANCEL
    "TP1 hit" / "TP2 done 50 pips"                           -> INFO (no action)
    "change TP3 to 2390"                                     -> MOVE_TP

This module is deterministic and has no I/O: the same text always gives the
same result, and every number it returns came out of the message. It does not
guess a stop that is not written - a signal without one is returned as
incomplete and the executor applies the channel's rule for that (skip, or use a
default distance) instead.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any

# Common names -> canonical symbol. The executor maps canonical -> the broker's
# own name per channel (e.g. NAS100 -> "US Tech 100" on Deriv).
SYMBOL_ALIASES: dict[str, str] = {
    "XAUUSD": "XAUUSD", "GOLD": "XAUUSD", "XAU": "XAUUSD", "XAU/USD": "XAUUSD",
    "XAGUSD": "XAGUSD", "SILVER": "XAGUSD",
    "NAS100": "NAS100", "NAS 100": "NAS100", "US100": "NAS100", "US 100": "NAS100", "USTEC": "NAS100",
    "NASDAQ": "NAS100", "NDX": "NAS100", "NDX100": "NAS100", "US TECH 100": "NAS100", "USTECH": "NAS100",
    "US30": "US30", "DOW": "US30", "DJ30": "US30", "WALLSTREET": "US30", "WALL STREET": "US30",
    "US500": "US500", "SPX500": "US500", "SPX": "US500", "S&P500": "US500", "S&P 500": "US500",
    "GER40": "GER40", "DAX": "GER40", "DE40": "GER40", "UK100": "UK100",
    "BTCUSD": "BTCUSD", "BTC": "BTCUSD", "BITCOIN": "BTCUSD", "BTC/USD": "BTCUSD",
    "ETHUSD": "ETHUSD", "ETH": "ETHUSD",
    "USOIL": "USOIL", "WTI": "USOIL", "OIL": "USOIL", "UKOIL": "UKOIL", "BRENT": "UKOIL",
}
_FX = ("EUR", "USD", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF")
for a in _FX:
    for b in _FX:
        if a != b:
            SYMBOL_ALIASES[a + b] = a + b
            SYMBOL_ALIASES[f"{a}/{b}"] = a + b

# Deriv synthetic indices, written many ways ("Boom 1000", "BOOM1000", "V75", "Vol 75")
_SYNTH = [
    (r"BOOM\s*(\d{2,4})", "Boom {} Index"), (r"CRASH\s*(\d{2,4})", "Crash {} Index"),
    # "1S" reaches here as "1 S" (number|letter is split before this runs)
    (r"(?:VOLATILITY|VOL|V)\s*(\d{1,3})\s*\(?\s*1\s?S\b\)?", "Volatility {} (1s) Index"),
    (r"(?:VOLATILITY|VOL|V)\s*(\d{1,3})(?!\d)", "Volatility {} Index"),
    (r"JUMP\s*(\d{2,3})", "Jump {} Index"), (r"STEP\s*(?:INDEX)?\s*(\d{3})?", "Step Index {}"),
]

NUM = r"(\d{1,7}(?:[.,]\d{1,6})?)"


def _num(s: str) -> float:
    return float(s.replace(",", "."))


@dataclass
class ParsedSignal:
    """What a message says. `kind` is one of OPEN, BREAKEVEN, MOVE_SL, MOVE_TP,
    CLOSE, CANCEL, INFO, NONE."""
    kind: str = "NONE"
    symbol: str | None = None
    side: str | None = None                  # BUY / SELL
    order_type: str = "MARKET"               # MARKET, LIMIT, STOP
    entry: float | None = None               # single price, or the zone's edge nearest the market
    entry_low: float | None = None
    entry_high: float | None = None
    sl: float | None = None
    tps: list[float] = field(default_factory=list)
    tp_open: bool = False                    # "TP: open" - one leg left without a target
    close_fraction: float | None = None      # CLOSE: 1.0 = all, 0.5 = half
    tp_index: int | None = None              # MOVE_TP / INFO "TP2 hit"
    new_price: float | None = None           # MOVE_SL / MOVE_TP target
    applies_to: str = "reply_or_last"        # reply_or_last / symbol / all
    also_breakeven: bool = False             # CLOSE that also says "and set breakeven" ("closed half & set BE")
    add_on: bool = False                     # OPEN that adds to the running trade: "ADD MORE BUY 4198 / NEW SL 4190"
    now: bool = False                        # "BUY NOW", "SELL MARKET", "INSTANT", "CMP": enter at once, not a zone to wait for
    confidence: float = 0.0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def complete(self) -> bool:
        """An OPEN with everything needed to place it."""
        return (self.kind == "OPEN" and bool(self.symbol) and self.side in ("BUY", "SELL")
                and self.sl is not None and (self.order_type == "MARKET" or self.entry is not None))


def find_symbol(text: str) -> str | None:
    up = text.upper()
    for pat, fmt in _SYNTH:
        m = re.search(r"(?<![A-Z])" + pat, up)
        if m:
            g = m.group(1) if m.lastindex else None
            if fmt.startswith("Step"):
                return "Step Index" if not g else f"Step Index {g}"
            return fmt.format(g)
    # Every alias mention, then: the one written next to BUY/SELL ("GBPCHF SELL",
    # "SELL GBPCHF"), else the first one in the message. Promo footers ("Our
    # XAUUSD Channel 👉") come after the signal, so they lose either way. At the
    # same position the longer alias wins ("US TECH 100" over "US100").
    cleaned = re.sub(r"[#$]", " ", up)
    hits: list[tuple[int, int, str]] = []
    for alias, canon in SYMBOL_ALIASES.items():
        for m in re.finditer(r"(?<![A-Z0-9])" + re.escape(alias) + r"(?![A-Z0-9])", cleaned):
            hits.append((m.start(), m.end(), canon))
    if not hits:
        return None
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    for s, e, canon in hits:
        if (re.match(r"\W{0,3}(?:BUY|SELL|LONG|SHORT)\b", cleaned[e:e + 8])
                or re.search(r"\b(?:BUY|SELL|LONG|SHORT)(?:\s+(?:LIMIT|STOP|NOW))?\W{0,3}$", cleaned[max(0, s - 14):s])):
            return canon
    return hits[0][2]


def _side_and_type(up: str) -> tuple[str | None, str]:
    m = re.search(r"\b(BUY|SELL|LONG|SHORT)\s*(LIMIT|STOP)?\b", up)
    if not m:
        return None, "MARKET"
    side = "BUY" if m.group(1) in ("BUY", "LONG") else "SELL"
    return side, (m.group(2) or "MARKET")


def _entry(up: str, side: str | None) -> tuple[float | None, float | None, float | None]:
    # the digits of a synthetic index's name are not a price: "Buy v75 1s / SL 7351" has no entry
    for pat, _ in _SYNTH:
        up = re.sub(r"(?<![A-Z])" + pat, " SYMBOL ", up)
    # "GOLD BUY 2 / Entry Zone: 3898": a labelled entry beats a number written after BUY/SELL
    lab = re.search(r"\bENTRY\s*(?:ZONES?|PRICE|POINT)?\s*[:=@]\s*" + NUM + r"(?:\s*(?:-|/|TO|~)\s*" + NUM + r")?(?!\s*PIPS?\b)", up)
    if lab:
        a = _num(lab.group(1))
        b = _num(lab.group(2)) if lab.group(2) else a
        lo, hi = min(a, b), max(a, b)
        if hi / max(lo, 1e-9) < 1.05:
            return (hi if side == "BUY" else lo), lo, hi
    zone = re.search(r"(?:ENTRY|ENTER|@|AT|PRICE|ZONE|BUY|SELL|NOW|LIMIT)\b(?:(?!\b(?:SL|S/L|STOP|TP\d*|T/P|TARGETS?|TAKE)\b)[^\d]){0,24}?" + NUM + r"\s*(?:-|–|/|TO|~)\s*" + NUM, up)
    if zone:
        a, b = _num(zone.group(1)), _num(zone.group(2))
        lo, hi = min(a, b), max(a, b)
        if hi / max(lo, 1e-9) < 1.05:
            # a buy fills at the top of its zone first, a sell at the bottom
            return (hi if side == "BUY" else lo), lo, hi
    # "OPEN 3 MINUTES" (a promo line) is not an entry at 3
    single = re.search(r"(?:ENTRY|ENTER|@|AT|PRICE|OPEN)\s*[:=]?\s*" + NUM
                       + r"(?!\s*(?:MIN\w*|HOURS?|HRS?|SEC\w*|DAYS?|PEOPLE|SLOTS?|SPOTS?|PIPS?)\b)", up)
    if not single:
        single = re.search(r"\b(?:BUY|SELL|LONG|SHORT)\b(?:(?!\b(?:SL|S/L|STOP|TP\d*|T/P|TARGETS?|TAKE)\b)[^\d]){0,24}?" + NUM, up)
    if single:
        v = _num(single.group(1))
        return v, v, v
    return None, None, None


_SL_LABEL = r"\b(?:SL|S/L|STOP\s*LOSS|STOPLOSS|STOP)\s*[:=@\-.]?\s*"


def _sl(up: str) -> float | None:
    # "Stop loss 60 Pips" is a distance (see _sl_pips), not a price of 60
    m = re.search(_SL_LABEL + NUM + r"(?![\d.,])(?!\s*\+?\s*PIPS?\b)", up)
    return _num(m.group(1)) if m else None


def _sl_pips(up: str) -> float | None:
    m = re.search(_SL_LABEL + r"(\d{1,4})(?![\d.,])\s*\+?\s*PIPS?\b", up)
    return _num(m.group(1)) if m else None


def _tp_pips(up: str) -> list[float]:
    """Targets written as a distance: "TP: 50PIPS / TP: 100PIPS" -> [50, 100] (pips)."""
    return [_num(x) for x in re.findall(r"\bT\.?P\s*(?:\d{1,2}\s*[:=.)]\s*|\d{1,2}\s+|[:=.]?\s*)(\d{1,4})(?![\d.,])\s*\+?\s*PIPS?\b", up)]


def pip_size(symbol: str | None) -> float | None:
    """One pip in price, for the symbols where traders agree what a pip is (gold 0.1, FX 0.0001 /
    JPY 0.01). None elsewhere - indices and synthetics are written in points that differ by channel."""
    if not symbol:
        return None
    if symbol == "XAUUSD":
        return 0.1
    if symbol == "XAGUSD":
        return 0.01
    if len(symbol) == 6 and symbol[:3] in _FX and symbol[3:] in _FX:
        return 0.01 if "JPY" in symbol else 0.0001
    return None


def _tps(up: str) -> tuple[list[float], bool]:
    # "TP: 50PIPS" is a distance, not a price (see _tp_pips)
    up = re.sub(r"\bT\.?P\s*(?:\d{1,2}\s*[:=.)]\s*|\d{1,2}\s+|[:=.]?\s*)\d{1,4}(?![\d.,])\s*\+?\s*PIPS?\b", " ", up)
    found: dict[int, float] = {}
    # the index must be followed by a separator or a space before the price:
    # "TP1 2355", "TP 2: 2360", "TP3=2370", "TP1: .. 2230,843" (filler dots) - never "TP 14900" read as TP14 = 900
    for m in re.finditer(r"\b(?:TP|T/P|TAKE\s*PROFIT|TARGET)\s*(\d{1,2})(?:\s*[:=@\-\).](?:\s*\.{1,3}(?=\s))?\s*|\s+)" + NUM, up):
        k = int(m.group(1))
        if 1 <= k <= 20:
            found.setdefault(k, _num(m.group(2)))
    # "TP4 Open (4504/4507/4512/4518)": the bracketed prices are TP4, TP5, ...
    mo = re.search(r"\bTP\s*(\d{1,2})?\s*[:=]?\s*OPEN\s*\(([^)]*)\)", up)
    if mo:
        k0 = int(mo.group(1)) if mo.group(1) else (max(found) + 1 if found else 1)
        for j, x in enumerate(re.findall(NUM, mo.group(2))):
            found.setdefault(k0 + j, _num(x))
    tps = [found[k] for k in sorted(found)]
    if not tps:
        # "TP: 4021 TP: 4019 TP. 4017 TP: open" - one unindexed TP per target
        rep = [_num(x) for x in re.findall(r"\bT\.?P\s*[:.=]\s*" + NUM, up)]
        if len(rep) < 2:
            # "TP 4131 TP 4135 TP 4138" - unindexed, no separator (the indexed forms were handled above)
            rep = [_num(x) for x in re.findall(r"\bT\.?P\s+(\d{3,7}(?:[.,]\d{1,6})?|\d{1,2}[.,]\d{2,6})\b", up)]
        if len(rep) >= 2:
            tps = rep
    if not tps:
        # "TP 2350 / 2340 / 2330", "Targets: 2350, 2340" - prices of 3+ digits, not "TP7 ✅"
        m = re.search(r"\b(?:TP|T/P|TAKE\s*PROFITS?|TARGETS?)(?!\s*\d{1,2}\b(?![.,]\d))\s*[:=@.]?\s*"
                      r"((?:(?:\d{3,7}(?:[.,]\d{1,6})?|\d{1,2}[.,]\d{2,6})\s*(?:/|,|-|\||&|AND)?\s*)+)", up)
        if m:
            tps = [_num(x) for x in re.findall(NUM, m.group(1))]
    tp_open = bool(re.search(r"\bTP\s*\d*\s*[:.=]?\s*OPEN\b", up)) and not mo
    return tps[:10], tp_open


_FUTURE = re.compile(r"\b(I'LL|I WILL|WILL|WE'LL|GOING TO|GONNA)\b")
_CONDITIONAL = re.compile(r"^\W*(IF|WHEN|ONCE|AS SOON AS|AS PRICE GOES|AFTER|AT TP\s*\d|AT TAKE ?PROFIT|UNTIL)\b|\bTP\s*\d\s+TO\s+(CLOSE|TAKE|SET)\b|\b(IF|ONCE|AS SOON AS)\b.{0,40}\b(HIT|HITS|REACH|BREAK|GOES|PUSH)")
# "I'm going to close my entries" is what he is doing now - unless the clause
# also says when ("I'm going to close half at TP3", "...if we break 3300").
_IMMINENT = re.compile(r"\b(I'?M|I AM|WE'?RE|WE ARE)\s+(GOING TO|GONNA)\b")
_DEFER = re.compile(r"\b(AT|IF|ONCE|WHEN|AFTER|BEFORE|LATER|TOMORROW|TONIGHT|NEXT|SOON|UNTIL|MONDAY|TUESDAY|"
                    r"WEDNESDAY|THURSDAY|FRIDAY|WEEK)\b|\bTP\s*\d|\bIN \d+\s*(MIN|HOUR)|\bWILL\b|\bI'LL\b")
_NEGATED = re.compile(r"\b(NOT|DON'?T|DONT|DO NOT|NEVER|NO NEED TO|WON'?T|WOULDN'?T|I'?M NOT)\b\W*(\w+\W+){0,2}?(CLOSE|CLOSING|ADJUST\w*|MOVE|MOVING|CANCEL\w*|EXIT|SET)")
# A bare "BE" is breakeven only when nothing follows it but punctuation or a
# breakeven word ("stops to BE 💡", "SL to BE now", "BE on all") - never in
# "be disciplined", "what needs to be done", "let be patient".
BE_WORD = (r"(?:B/E|B\.E\b|\bBE\b(?=\s*(?:$|[^\w\s]|NOW\b|SET\b|ON\b|ACTIVE\b|ALL\b|HIT\b|TRIGGERED\b|AT\b|AND\b|"
           r"FOR\b|PLEASE\b|GUYS\b|EVERYONE\b))|BRE?A?K\s*-?\s*E?VEN\w*|BREKAEVEN\w*|BREAKEVE\w*)")


def _sentences(up: str) -> list[str]:
    return [x.strip() for x in re.split(r"(?<!\d)\.|\.(?!\d)|[!?\n;]|💡|📌|🎯|🤝|💯|🏆|👇|🤑|🚀|💰|🙏🏽|👍🏽|💪🏽|👊🏽|💦|🔥", up) if x.strip()]


def _clauses(sentence: str) -> list[str]:
    return [x.strip() for x in re.split(r",|&|\bAND\b|\s-\s|\bTHEN\b|\bBUT\b", sentence) if x.strip()]


def _acting_now(up: str) -> str:
    """The parts of a message that describe something to do NOW. A sentence
    that opens with a condition ("once TP1 hits...", "at TP3 I'll...") is
    dropped whole; inside the rest, a clause in the future tense ("will
    update", "I'll close") is dropped unless it also says NOW ("I'll close
    all now", "will set breakeven now")."""
    keep = []
    for sent in _sentences(up):
        if _CONDITIONAL.search(sent):
            continue
        for cl in _clauses(sent):
            if _FUTURE.search(cl) and not re.search(r"\bNOW+\b|\bRIGHT AWAY\b|\bIMMEDIATELY\b", cl) \
                    and not (_IMMINENT.search(cl) and not _DEFER.search(cl)):
                continue
            keep.append(cl)
    return " | ".join(keep)


# Sales and scam lines that ride along in signal channels ("Join free, delete it soon",
# "I will recover your loss", "No loss no risk", "Send me HELP @handle"). On 1 Dec 2026
# "Delete it soon join free" read as CANCEL and "No Loss No Risk" as BREAKEVEN; neither
# found a trade to act on, but the next one would have. Such lines (and sentences) are
# dropped before follow-ups are read, so "TP1 hit, set BE ✅ / Join VIP t.me/.." still acts.
_PROMO_LINE = re.compile(
    r"T\.ME/|HTTPS?://|\bJOIN\b|\bRECOVER\w*|ACCOUNT\s*MANAG\w*|\bGIVEAWAY|\bSEND ME\b|\bCONTACT\b|\bDM ME\b|"
    r"\bMESSAGE ME\b|\bINBOX\b|\bNO LOSS\b|\bPROFIT\s*SHARE|\bLIFETIME\b|\bFREE\s+FOR\b|"
    r"\bDELETE\b[^.!?\n]{0,20}\b(SOON|LINK|MINUTES?|AFTER)\b|\bVIP\s+(LINK|ACCESS|SLOTS?|GROUP|SIGNALS?\s*\?)")


# Telegram (or any web) links. A trade signal has no reason to carry one; adverts dressed as signals do
# ("XAUUSD BUY NOW 2650 SL 2640 TP 2670 ... join t.me/+abc") - XAUUSD Profit Trader posts them and deletes them
# soon after (10 Dec 2026). With the copy rule skip_signals_with_links an OPEN carrying one is not taken.
_LINK = re.compile(r"(?:\bt\.me/|\btelegram\.(?:me|dog)/|\btg://|https?://|\bwww\.)", re.IGNORECASE)


def has_link(text: str | None) -> bool:
    return bool(_LINK.search(_plain(text or "")))


def _strip_promo(text: str) -> str:
    """The message without its sales lines and sentences (see _PROMO_LINE)."""
    out = []
    for ln in text.splitlines():
        parts = re.split(r"(?<=[.!?])\s+", ln)
        out.append(" ".join(x for x in parts if not _PROMO_LINE.search(x.upper())))
    return "\n".join(x for x in out if x.strip())


# Hangul fillers and other blank-looking letters some channels pad messages with ("ᅠ ￴￴￴￴ᅠᅠ")
_BLANKS = dict.fromkeys(map(ord, "\u115f\u1160\u3164\uffa0\u2800"), " ")


def _plain(text: str) -> str:
    """Styled Unicode to plain text: "𝙓𝘼𝙐𝙐𝙎𝘿 𝙎𝙀𝙇𝙇 𝙉𝙊𝙒" -> "XAUUSD SELL NOW", "𝐓𝐏𝟏" -> "TP1",
    "Tp¹" -> "Tp1" (NFKC), with invisible and filler characters dropped. TRADE WITH JAMES
    (Dec 2026) writes its headers in math-bold letters; read raw they parsed as a stop move."""
    t = unicodedata.normalize("NFKC", text).translate(_BLANKS)
    return "".join(c for c in t if unicodedata.category(c) not in ("Cf", "Cn", "Co", "Cs"))


def _norm(text: str) -> str:
    up = _plain(text).upper()
    # thousands separators with decimals: "51,100.00" -> "51100.00" (QAS VIP SIGNAL on Free Volatility Index FX
    # Signals; read as 51.1 before). A bare "9,375" stays a decimal comma - it is ambiguous.
    up = re.sub(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?=\.\d)", lambda m: m.group(0).replace(",", ""), up)
    # an emoji between a label and its number: "SL🔴4035", "TP✅4055", "SL:🔴 4022" -> "SL 4035"
    up = re.sub(r"(?<=[A-Z:=@])\s*[^\x00-\x7f\w\s]+\s*(?=\d)", " ", up).replace("—", "-").replace("–", "-").replace("’", "'").replace("‘", "'")
    # "4495Stop Loss 4483TP1 4497TP2" (line breaks lost when copied): split number|word
    up = re.sub(r"(\d)([A-Z])", r"\1 \2", up).replace("_", " ")
    up = " ".join(up.split())
    return re.sub(r"(?<=\d)\s+(?=\d{3}\b)", "", up) if re.search(r"\d \d{3}\b", up) else up


# "Closed all trades", "FULLY CLOSED ALL MY TRADES", "Sell full close", "I closed my last
# position now", "breakeven hit, out of all trades now": the admin is flat - so are we.
_FLAT = re.compile(
    r"^\W*(FULLY\s+)?CLOSED\s+ALL\s+(MY\s+|THE\s+|OUR\s+)?(TRADES|POSITIONS|ENTRIES)\b|\bFULLY\s+CLOSED\s+(ALL|EVERYTHING|THE TRADE|MY)\b|"
    r"\b(BUY|SELL|TRADE)\s+FULL(Y)?\s+CLOSE(D)?\b|\bFULL\s+CLOSE\b|\bCLOSED\s+(MY\s+)?(LAST|FINAL|REMAINING)\s+(POSITION|ENTRY|ENTRIES|TRADE)S?\b|"
    r"\bOUT\s+OF\s+(ALL\s+)?(THIS|THE|MY|ALL|OUR)\s+(TRADES?|POSITIONS?|ENTRIES)\s+NOW\b|"
    # The Inner Circle Trader: "Can close trade same profit", "Can close trade 30 pips loss",
    # "Trade active can close 20 pips loss", "Trade close 40 pips boom boom"
    r"\b(?<!T\s)(?<!NOT\s)CAN\s+CLOSE\b|^\W*TRADE\s+CLOSE(D)?\b")


def _management(up: str) -> ParsedSignal | None:
    """Follow-ups, in priority order. Only what is being done NOW acts (see
    _acting_now); results, progress reports and "breakeven got hit" are
    information; "not close", "I'm not adjusting" never act."""
    p = ParsedSignal()
    # a question ("Hold or close?", "Everyone closed his trades yes?") is never an instruction
    up = re.sub(r"[^.!?|]*\?", " ", up).strip()
    if not up:
        return None
    now = _acting_now(up)
    # "3 minutes from M15 to close", "candle close", "market will close for the week": not about the trade
    now = " | ".join(c for c in now.split(" | ") if not re.search(
        r"\b(CANDLE|M\d{1,2}|H\d{1,2}|D1|BAR|MARKET|SESSION|WEEK|DAILY|MINUTES?|MINS?)\b[^|]{0,14}\bCLOS", c))

    # trade-tracking bots (Cornix etc.) and results recaps: never an instruction
    if re.search(r"#\w+/USDT|CLOSED AT STOPLOSS|CLOSED DUE TO OPPOSITE|AVERAGE ENTRY PRICE|ALL TARGETS ACHIEVED|"
                 r"ALL ENTRIES ACHIEVED|TAKE-PROFIT TARGET \d", up):
        p.kind = "INFO"
        return p
    if re.match(r"^\s*(OVER\s*\$|\$\s*\d)", up) or re.search(
            r"PROFIT TARGETS HIT|TAKE PROFITS HIT|TP TARGETS HIT|PIPS\s*(SMASHED|SECURED)|\bTHIS (MONTH|WEEK) SO FAR", up):
        p.kind = "INFO"
        m = re.search(r"\bTP\s*(\d{1,2})\b", up)
        p.tp_index = int(m.group(1)) if m else None
        return p

    # something that already happened to the positions: "breakeven (got) hit", "some entries hit breakeven",
    # "SL hit", "tapped me out", "out on breakeven" - the broker already did it
    already = re.search(BE_WORD + r"\s*(GOT\s*|HAS\s*|WAS\s*|JUST\s*)?(HIT|TAKEN|TRIGGERED)|"
                        r"\b(HIT|HITS|HITTING|ABOUT TO HIT|WILL HIT|OUT ON|OUT AT|WICKED ME OUT ON)\s+(MY\s+|THE\s+|ON\s+)?" + BE_WORD + r"|"
                        r"\b(SL|STOP\s*LOSS|STOP)\s*(GOT\s*|WAS\s*)?(HIT|TAKEN|TRIGGERED)\b|"
                        r"\b(REACHED|HIT|TAPPED ME OUT)\b(?![^|]{0,20}\b(MOVE|MOVING|SET|SETTING|PUT)\b)[^|]{0,20}\b(SL|STOP)\b(?!\s*(TO|AT|@|:|=)\b)"
                        r"|CLOSED THE TRADES ITSELVES", up)
    # "TP1 hit - move SL to entry": the TP is news, the stop move is an instruction
    instruct_be = re.search(r"\b(SET|SETTING|PUT|MOVE|MOVING)\b[^|]{0,20}(" + BE_WORD + r"|\bENTRY\b|\bOPEN(?:ING)?\s*PRICE\b)", now)
    if already and not instruct_be:
        if _FLAT.search(now) and not _NEGATED.search(up):
            p.kind, p.close_fraction = "CLOSE", 1.0
            return p
        p.kind = "INFO"
        return p

    m = re.search(r"\bTP\s*(\d{1,2})\s*(?:HIT|DONE|REACHED|SMASHED|ACHIEVED|CHECK\w*|✅)", up) or \
        re.search(r"\bTAKE\s*PROFIT\s*(\d{1,2})\s*(?:HIT\w*|DONE|REACHED|SMASH\w*|CHECK\w*|✅)", up)
    tp_info = int(m.group(1)) if m else None

    # pending orders: cancelling / closing / adjusting / removing LIMIT or STOP ORDERS
    # touches only unfilled orders - "closing buy limit orders" must never close a position
    if re.search(r"\b(CANCEL\w*|CLOS\w*|ADJUST\w*|REMOV\w*|DELET\w*|PULL\w*)\b[^|]{0,20}?\b(BUY|SELL)?\s*(LIMIT|STOP|PENDING)\s*ORDERS?\b", now) \
            or re.search(r"\b(CANCEL|DELETE|REMOVE)\b.*\b(ORDER|LIMIT|PENDING|SIGNAL|ENTRY|SETUP|IT)\b|\b(CANCEL|DELETE)\b\s*$", now) \
            or re.search(r"\b(ORDERS?|LIMITS?|PENDING|SETUP|SIGNAL)\s+(CANCEL\w*|DELET\w*|REMOV\w*)", now):
        p.kind = "CANCEL"
        return p
    if re.search(r"\bSTILL HOLDING\b|\bHOLDING (MY )?(BUY|SELL) LIMIT|LIMIT ORDERS? READY|\bI'M LIVE\b|REACHED MY ZONE", up):
        p.kind = "INFO"
        return p

    # a new stop level stated wins over everything below ("moving SL to 4148 ok cause I closed many entries")
    if not re.search(r"\b(NOT|NO|WON'?T|WILL NOT)\b[^|]{0,15}\b(ADJUST\w*|MOVE|MOVING)\b", up):
        m = re.search(r"\b(?:MOVE|MOVING|SET|SETTING|NEW|ADJUST\w*|CHANGE|CHANGING|UPDATE|PUT|TRAIL)\b[^\d|]{0,45}?\b(?:SL|S/L|STOP\s*LOSS|STOPS?)\b[^\d]{0,60}?" + NUM, up) \
            or re.search(r"\b(?:SL|STOP\s*LOSS)\s*(?:MOVED|NOW|UPDATED|CHANGED)?\s*(?:TO|AT|:|=)\s*" + NUM, up) \
            or re.search(r"\bLAST\s+(?:SL\s+)?ADJUST\w*\b[^\d]{0,30}?" + NUM, up) \
            or re.search(r"\b(?:MOVED|CHANGED|UPDATED|EXTEND\w*)\s+(?:SL|S/L|STOP\s*LOSS)\s*[:=]?\s*" + NUM, up) \
            or re.search(r"\b(?:SL|STOP\s*LOSS)\s*(?:UPDATE|CHANGE)\s*[:=]?\s*" + NUM, up)
        if m and 100 <= _num(m.group(1)):
            p.kind, p.new_price = "MOVE_SL", _num(m.group(1))
            return p

    # closing positions, all or part. Explicit amounts only: "close all", "closing all entries", "I'm out of
    # this trade", "close/closed half", "take half profits", "take 60%", "close worst / top entries",
    # "closed most". "Take some profits" names no amount: advice (the TP legs already take profit).
    # Past-tense reports with no amount ("$12,000 closed already", "closed nice profit") are not orders.
    if not _NEGATED.search(up):
        frac = 0.0
        if re.search(r"\bI'?M OUT (OF )?(THIS|THE|MY|ALL) (SETUP|TRADE|TRADES|POSITION|POSITIONS|ENTRIES)", now) or \
                re.search(r"\b(CLOS(E|ING)|EXIT\w*)\b\s*(ALL|EVERYTHING|THE TRADE|THIS TRADE|ALL (MY |THE )?(ENTRIES|POSITIONS|TRADES)|(MY|OUR) (ENTRIES|POSITIONS|TRADES))\b(?!\s+(TOP|WORST|BOTTOM|BEST|BAD)\b)", now) or \
                re.search(r"\b(CLOSE|CLOSING)\b\s*(IT|NOW|EVERYTHING)?\s*(NOW)?\s*$", now) or \
                re.search(r"\bALL\s+(MY\s+|THE\s+|OUR\s+)?(ENTRIES|POSITIONS|TRADES)\s+(ARE\s+|NOW\s+)?CLOSED\b|"
                          r"\bI\s*(HAVE\s+|'VE\s+)?(JUST\s+)?CLOSED\s+(ALL|EVERYTHING)\b(?!\s+(MY\s+|THE\s+|OUR\s+|OF\s+(MY|THE)\s+)?(TOP|WORST|BOTTOM|BEST|BAD)\b)", now) or \
                _FLAT.search(now) or \
                re.search(r"\bCOLLECT\w*\s+(ALL|EVERYTHING)\b(?!\s+OR\b)", now):
            # TRADE WITH JAMES: "Collect all of the layers now and enjoy the profit"
            frac = 1.0
        elif (m2 := re.search(r"\b(CLOS\w*|TAKE|TAKING|TOOK|SECURE\w*|BOOK\w*|COLLECT\w*)\b[^|]{0,25}?\b(HALF|(\d{2})\s*%)", now)):
            # "close half", "take 60%", "Collect another half layers now and hold 1-2 layers to TP2"
            frac = 0.5 if m2.group(2) == "HALF" else int(m2.group(3)) / 100.0
        elif re.search(r"\b(TAKE|TAKING)\s+(SOME\s+)?PARTIALS?\b|\bTAKE\s+PROFITS?\s+AS\s+TP\s*\d", now):
            # Volatility 75 STUNNER: "Take partial profits as TP1", "Take profits as TP2" - its signals carry
            # no targets, these posts are them
            frac = 0.5
        elif re.search(r"\b(CLOS\w*)\b[^|]{0,15}\b(WORST|TOP|BOTTOM|BAD)\s+(ENTR\w*|POSITIONS?|LAYERS?)", now):
            frac = 0.5
        elif re.search(r"\bCLOS\w*\b[^|]{0,10}\bMOST\b", now):
            frac = 0.75
        if frac > 0:
            p.kind, p.close_fraction = "CLOSE", frac
            p.also_breakeven = frac < 1.0 and bool(re.search(BE_WORD + r"|ZERO RISK|RISK[\s-]*FREE|NO (MORE )?RISK", now))
            if re.search(r"\bALL\b.{0,10}\b(TRADES|POSITIONS|ORDERS)\b", now):
                p.applies_to = "all"
            return p

    # breakeven / zero risk: "set breakeven", "breakeven set", "SET BREAKEVENNNN", "zero risk", "risk free",
    # "reduce risk to zero", "move your SL above your entries", "SL to entry"
    be = re.search(
        r"\b(SL|SLS|STOP|STOPS|STOP\s*LOSS(ES)?|POSITIONS?|ALL|ENTRIES|TRADES?|SET|SETTING|PUT|MOVE|MOVING|MOVED|FULLY|FULL)\b[^|]{0,25}?"
        r"(" + BE_WORD + r")"
        # "SL to entry", "move stops to entry" - not "trade another jackpot entry"
        r"|\b(SL|SLS|STOP|STOPS|STOP\s*LOSS(ES)?|SET|SETTING|PUT|MOVE|MOVING|MOVED)\b[^|]{0,25}?(\bENTRY\b|\bOPEN(?:ING)?\s*PRICE\b)"
        r"|\bMAKE\s+SURE\s+(TO\s+)?BE\s+(YOUR|ALL|THE|MY|OUR)\s+(ENTR\w*|POSITIONS?|TRADES?|SLS?|STOPS?)\b"
        r"|" + BE_WORD + r"\s*(IS\s*|FULLY\s*|NOW\s*)?(SET|ON|ACTIVE|DONE)\b"
        r"|\b(SET|SETTING)\s+" + BE_WORD +
        r"|" + BE_WORD + r"\s+ON\s+ALL\b|\bRISK[\s-]*FREE\b|\bZERO+\s*RISK\w*|\bREDUCE\s*(THE\s*)?RISK\b[^|]{0,15}\bZERO\b"
        r"|\bNO MORE RISK\b|\bSL\b[^|]{0,15}\b(ABOVE|BELOW)\b[^|]{0,15}\bENTR\w*"
        r"|\bMAKE SURE\b[^|]{0,30}" + BE_WORD + r"|^\W*" + BE_WORD + r"\W*(NOW+)?\W*$|(?:^|\|)\W*" + BE_WORD + r"\W*NOW+\W*(?=\||$)"
        r"|\b(ON|AT|RUNNING|ABOVE|BELOW)\s+" + BE_WORD +
        # TRADE WITH JAMES: "Scalpers secure ur Profits & BE+ ur entries"
        r"|\bBE\s*\+\s*(UR|YOUR|ALL|THE|OUR)\s+(ENTR\w*|POSITIONS?|TRADES?|LAYERS?)", now)
    if be and not _NEGATED.search(now):
        p.kind = "BREAKEVEN"
        return p

    m = re.search(r"\b(?:MOVE|SET|NEW|ADJUST|ADJUSTING|CHANGE|UPDATE)\b[^|]{0,15}\bTP\s*(\d{1,2})?\b[^|]{0,12}?" + NUM, now)
    if m:
        p.kind, p.new_price = "MOVE_TP", _num(m.group(2))
        p.tp_index = int(m.group(1)) if m.group(1) else None
        return p

    if tp_info is not None:
        p.kind, p.tp_index = "INFO", tp_info
        return p
    if already:
        p.kind = "INFO"
        return p
    return None


_TP_LABEL = re.compile(r"\b(?:TP\s*\d{0,2}|T/P|TAKE\s*PROFITS?|TARGETS?)\b")
_PROMO = re.compile(
    r"\bJOIN\s+(?:OUR\s+|THE\s+|MY\s+)?(?:VIP|PREMIUM|PAID|PRIVATE)\b"
    r"|\b(?:VIP|PREMIUM)\s+(?:GROUP|CHANNEL|MEMBERS?|ACCESS|SLOTS?)\b"
    r"|\bONLY\s+\d+\s+(?:PEOPLE|SLOTS?|SPOTS?|MEMBERS?|PERSONS?)\b"
    r"|\b(?:PEOPLE|SLOTS?|SPOTS?)\s+(?:ALLOWED|LEFT|REMAINING|AVAILABLE)\b"
    r"|\b(?:FULL|COMPLETE)\s+(?:SIGNAL|TARGETS?|TPS?)\s+(?:IN|ON)\s+(?:VIP|PREMIUM)\b"
    r"|\bTPS?\s+(?:IN|ON)\s+(?:VIP|PREMIUM)\b"
    r"|T\.ME/(?:\+|JOINCHAT/)")


def parse_message(text: str) -> ParsedSignal:
    if not text or not text.strip():
        return ParsedSignal()
    text = _plain(text)
    up = _norm(text)
    symbol = find_symbol(up)
    side, otype = _side_and_type(up)
    sl = _sl(up)
    tps, tp_open = _tps(up)
    tp_pips = [] if tps else _tp_pips(up)
    sl_pips = None if sl is not None else _sl_pips(up)
    # An OPEN names a side and at least a stop or a target; otherwise it is a
    # follow-up (or chat).
    if side and (sl is not None or tps or (sl_pips and tp_pips)) and not re.search(
            r"\b(CLOS\w*|CANCEL\w*|ADJUST\w* (BUY|SELL)|HIT|SMASHED)\b|^\s*OVER\s*\$", up):
        # A VIP teaser: a target label left blank ("Tp" with no number, the
        # target withheld) next to a sales line ("JOIN VIP GROUP", "ONLY 30
        # PEOPLE ALLOWED"). Copied on 24 Nov 2026 from XAUUSD PROFIT TRADER as
        # a real signal. A sales footer on its own does not count: real signals
        # carry them. Only would-be OPENs are checked, so "TP1 hit, join VIP"
        # stays a follow-up.
        if not tps and not tp_open and _TP_LABEL.search(up) and _PROMO.search(up):
            p = ParsedSignal()
            p.notes.append("VIP teaser: the target is withheld behind a sales line - not copied")
            return p
        p = ParsedSignal(kind="OPEN", symbol=symbol, side=side, order_type=otype, sl=sl, tps=tps, tp_open=tp_open,
                         add_on=bool(re.match(r"^\W*ADD(ING)?\s+(MORE\s+)?(BUY|SELL)", up)))
        p.entry, p.entry_low, p.entry_high = _entry(up, side)
        near = lambda x, y: 0.5 < x / max(y, 1e-9) < 2   # noqa: E731
        if p.entry is not None and sl is not None and not near(p.entry, sl):
            if tps and near(p.entry, tps[0]) and not near(sl, tps[0]):
                # "Entry @ 4352 / Targets: 4357 / STOP LOSS : 437": the stop is the typo - no stop
                p.notes.append(f"stop {sl} is not near the entry {p.entry} or the targets - ignored")
                p.sl = sl = None
            else:
                # "Sell v75 1s / SL 7001.80": a number that cannot be this market's price is not the entry
                p.notes.append(f"entry {p.entry} is not near the stop {sl} - ignored")
                p.entry = p.entry_low = p.entry_high = None
        ps = pip_size(symbol)
        if sl_pips and p.sl is None and ps and p.entry is not None:
            p.sl = sl = round(p.entry - (1 if side == "BUY" else -1) * sl_pips * ps, 6)
            p.notes.append(f"stop written in pips ({sl_pips:g}) - priced from entry {p.entry}")
        p.now = otype == "MARKET" and bool(re.search(r"\b(?:BUY|SELL)\s*(?:NOW|MARKET|INSTANT\w*)\b|\bCMP\b|\b(?:ENTER|ENTRY)\s*NOW\b", up))
        if otype == "MARKET" and p.entry is None:
            p.notes.append("market entry, no price written")
        if tp_pips and ps and p.entry is not None:
            sgn = 1 if side == "BUY" else -1
            p.tps = sorted({round(p.entry + sgn * x * ps, 6) for x in tp_pips}, key=lambda t: (t - p.entry) * sgn)
            p.notes.append(f"targets written in pips {tp_pips} - priced from entry {p.entry}")
        elif tp_pips:
            p.notes.append(f"targets written in pips {tp_pips} - no entry or pip size to price them, ignored")
        p.confidence = 0.4 + 0.2 * bool(symbol) + 0.2 * (sl is not None) + 0.2 * bool(tps)
        if p.add_on and sl is not None:
            p.confidence = max(p.confidence, 0.8)   # symbol and targets come from the trade it adds to
        _sanity(p)
        return p
    clean = _strip_promo(text)
    m = _management(_norm(clean)) if clean.strip() else None
    if m:
        m.symbol = symbol
        m.side = side
        m.confidence = 0.8
        return m
    return ParsedSignal()


def _sanity(p: ParsedSignal) -> None:
    """Drop numbers that cannot be what the message means: a stop on the wrong
    side of the entry, targets on the wrong side, and order the targets nearest
    first."""
    ref = p.entry
    if ref is None:
        return
    s = 1 if p.side == "BUY" else -1
    if p.sl is not None and (p.sl - ref) * s >= 0:
        p.notes.append(f"stop {p.sl} is on the wrong side of entry {ref} - ignored")
        p.sl = None
    good = [t for t in p.tps if (t - ref) * s > 0]
    if len(good) != len(p.tps):
        p.notes.append("dropped targets on the wrong side of the entry")
    p.tps = sorted(good, key=lambda t: (t - ref) * s)
    if p.order_type == "LIMIT" and p.entry is not None:
        pass
