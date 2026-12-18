"""
backend/wickwall/models.py - Manual Trading (WICKWALL) tables.

    wickwall_settings        one row per user: alerts on/off, morning brief time, the last brief sent
    wickwall_zones           zones the trader marked, or corrected / accepted / rejected from the algorithm's map
    wickwall_zone_comments   the discussion on each zone (the trader and Claude)
    wickwall_trades          the journal: every gold / US Tech trade, placed on the page or by hand in MT5,
                             with the rule check, the result and the trader's exit reason
    wickwall_signals         setups the engine saw (alerted once each)
    wickwall_notifications   what the engine told the trader (site bell, pop-ups, phone) - also sent to Telegram
    wickwall_day_reviews     the daily debrief: the day's trades, Claude's write-up, the trader's own notes
                             (its discussion lives in wickwall_zone_comments under zone_key "day:YYYY-MM-DD")

Registered with Base.metadata on import; backend/data/database.init_db imports this module.
"""
from __future__ import annotations

from sqlalchemy import JSON, BigInteger, Boolean, Column, DateTime, Float, Integer, String, Text, func

from backend.data.models import Base, generate_id


class WickwallSettings(Base):
    __tablename__ = "wickwall_settings"
    user_id = Column(String(36), primary_key=True)
    alerts = Column(Boolean, default=True)
    symbols = Column(JSON, default=list)          # empty = every WICKWALL instrument
    brief_utc = Column(String(5), default="06:30")
    last_brief = Column(String(10), nullable=True)
    review_utc = Column(String(5), nullable=True)    # when the daily debrief is written (UTC); default REVIEW_UTC
    last_review = Column(String(10), nullable=True)
    ui = Column(JSON, nullable=True)               # the page's settings ({values, ts}): market, timeframe, tab, lots, TPs...
    discipline = Column(JSON, nullable=True)       # the daily rules in force (discipline.py); unset = the defaults
    discipline_next = Column(JSON, nullable=True)  # looser values waiting for the next day
    discipline_from = Column(String(10), nullable=True)
    rules_alerted = Column(JSON, nullable=True)    # {"day": ..., "keys": [...]}: rule messages already sent today
    brief = Column(JSON, nullable=True)            # the last morning brief, for the page
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class WickwallZone(Base):
    __tablename__ = "wickwall_zones"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    user_id = Column(String(36), index=True)
    symbol = Column(String(32), index=True)
    origin = Column(String(16))                    # user | auto
    auto_id = Column(String(64), nullable=True)    # "method:origin" of the algorithm's zone this row reviews
    status = Column(String(12), default="active")  # active (mine / accepted / edited) | rejected
    side = Column(String(4))                       # BUY | SELL | BOTH
    top = Column(Float)
    bottom = Column(Float)
    timeframe = Column(String(8), default="H4")
    start_time = Column(BigInteger, nullable=True)  # where a drawn zone starts on the chart (epoch s)
    valid_until = Column(DateTime(timezone=True), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class WickwallZoneComment(Base):
    __tablename__ = "wickwall_zone_comments"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    user_id = Column(String(36), index=True)
    zone_key = Column(String(80), index=True)      # "db:<id>" for a stored zone, "auto:<method:origin>" otherwise
    symbol = Column(String(32))
    author = Column(String(12))                    # trader | claude
    body = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class WickwallTrade(Base):
    __tablename__ = "wickwall_trades"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    user_id = Column(String(36), index=True)
    account = Column(BigInteger, nullable=True)
    ticket = Column(BigInteger, nullable=True, unique=True)   # MT5 position id
    source = Column(String(12))                    # platform | mt5 (opened by hand outside the page)
    group_id = Column(BigInteger, nullable=True, index=True)  # one page order = a TP1 trade + a runner, sharing this id
    leg = Column(String(8), nullable=True)         # tp1 (closes at TP1) | tp2 (middle target of 3) | runner | None (single)
    n_tps = Column(Integer, nullable=True)         # how many take-profits the order had (1-3)
    symbol = Column(String(32))
    side = Column(String(4))
    lots = Column(Float)
    entry = Column(Float)
    sl = Column(Float)
    tp1 = Column(Float, nullable=True)
    tp2 = Column(Float, nullable=True)
    risk_price = Column(Float, nullable=True)
    open_time = Column(DateTime(timezone=True))
    close_time = Column(DateTime(timezone=True), nullable=True, index=True)
    exit_price = Column(Float, nullable=True)
    pnl = Column(Float, nullable=True)
    r_result = Column(Float, nullable=True)
    status = Column(String(8), default="OPEN")     # OPEN | CLOSED
    outcome = Column(String(16), nullable=True)    # TP2 | TP1+BE | SL | HAND | ...
    tp1_done = Column(Boolean, default=False)
    grade = Column(String(4), nullable=True)       # A+ | A | - (no setup)
    zone = Column(JSON, nullable=True)
    confirmations = Column(JSON, nullable=True)
    checks = Column(JSON, nullable=True)           # [{rule, ok, detail}]
    rules_followed = Column(Boolean, nullable=True)
    exit_reason = Column(Text, nullable=True)      # the trader's own words
    entry_reason = Column(Text, nullable=True)     # why he took it
    key_confirmation = Column(String(80), nullable=True)   # the confirmation that mattered most
    weak_confirmation = Column(String(80), nullable=True)  # the one that mattered least
    loss_reason = Column(Text, nullable=True)      # on a loss: what went wrong, in his words
    exit_review = Column(JSON, nullable=True)      # [{rule, ok, detail}] on the exit
    notes = Column(Text, nullable=True)
    exit_mode = Column(String(12), nullable=True)  # None/"plan": targets + BE after TP1 | "smart": BE at +1R, out on the next opposite setup
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class WickwallSignal(Base):
    __tablename__ = "wickwall_signals"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    user_id = Column(String(36), index=True)
    symbol = Column(String(32), index=True)
    bar_time = Column(BigInteger, index=True)
    side = Column(String(4))
    grade = Column(String(4))
    valid = Column(Boolean)
    payload = Column(JSON)
    alerted = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class WickwallDayReview(Base):
    __tablename__ = "wickwall_day_reviews"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    user_id = Column(String(36), index=True)
    day = Column(String(10), index=True)           # YYYY-MM-DD, UTC trading day
    stats = Column(JSON, nullable=True)            # the day's numbers when the review was written
    review = Column(Text, nullable=True)           # Claude's write-up (markdown)
    trader_notes = Column(Text, nullable=True)     # what Chris was thinking, in his words
    written_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class WickwallNotification(Base):
    """Everything the engine tells the trader: shown in the site (bell + pop-ups + phone notifications) and on Telegram."""
    __tablename__ = "wickwall_notifications"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    user_id = Column(String(36), index=True)
    kind = Column(String(16))                  # signal | zone | trade | journal | rules | brief | debrief | system
    level = Column(String(8), default="info")  # info | success | warning | error
    title = Column(String(160))
    body = Column(Text, nullable=True)
    data = Column(JSON, nullable=True)         # e.g. {"symbol": "XAUUSD", "side": "SELL", "entry": 3723.5}
    read = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)


class WickwallTicket(Base):
    """A setup the trader can take with one tap (site bell, phone notification or Telegram button), at his own lots.
    One ticket per alerted setup; it fires once, and only while the setup is still fresh (tickets.py)."""
    __tablename__ = "wickwall_tickets"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    token = Column(String(24), unique=True, index=True)
    user_id = Column(String(36), index=True)
    symbol = Column(String(32))
    side = Column(String(4))
    grade = Column(String(4), nullable=True)
    entry = Column(Float)                          # price at the signal
    sl = Column(Float)
    tp1 = Column(Float, nullable=True)
    tp2 = Column(Float, nullable=True)
    source = Column(String(16), default="WICKWALL")  # the strategy that raised it
    expires_at = Column(BigInteger)                # epoch s
    status = Column(String(10), default="open")    # open | fired | skipped | expired
    fired_at = Column(DateTime(timezone=True), nullable=True)
    fired_from = Column(String(10), nullable=True)  # site | telegram
    result = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
