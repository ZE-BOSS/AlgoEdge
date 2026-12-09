"""
backend/news/models.py - news trading tables.

    news_settings   one row per user: on/off and the rules (backend.news.rules.DEFAULT_RULES)
    news_events     releases added by hand on the page
    news_runs       the journal: one row per release the engine acted on (or skipped), with what it did,
                    the market's move and the result

Registered with Base.metadata on import; backend/data/database.init_db imports this module.
"""
from __future__ import annotations

from sqlalchemy import JSON, BigInteger, Boolean, Column, DateTime, Float, Integer, String, Text, func

from backend.data.models import Base, generate_id


class NewsSettings(Base):
    __tablename__ = "news_settings"
    user_id = Column(String(36), primary_key=True)
    enabled = Column(Boolean, default=False)
    rules = Column(JSON, default=dict)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class NewsAccount(Base):
    """The news terminal's MT5 login, so the API can log it back in after the terminal restarts (MT5 itself keeps the
    account but asks for the password again). One row per server; the password is Fernet-encrypted
    (backend.copytrade.crypto, the key the Telegram session uses) and never returned by the API."""
    __tablename__ = "news_account"
    id = Column(String(16), primary_key=True, default="default")
    login = Column(BigInteger, nullable=False)
    server = Column(String(64), nullable=False)
    password_enc = Column(String(512), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class NewsCustomEvent(Base):
    __tablename__ = "news_events"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    user_id = Column(String(36), nullable=False, index=True)
    kind = Column(String(16), default="CUSTOM")
    title = Column(String(128), default="")
    time = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime, server_default=func.now())


class NewsRun(Base):
    __tablename__ = "news_runs"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    user_id = Column(String(36), nullable=False, index=True)
    event_key = Column(String(64), nullable=False, index=True)
    kind = Column(String(16), default="")
    title = Column(String(128), default="")
    release_time = Column(DateTime(timezone=True), nullable=False)
    mode = Column(String(8), default="dry")          # live | dry
    status = Column(String(16), default="armed")     # armed | active | done | skipped | error | stopped
    symbol = Column(String(32), default="")
    rules = Column(JSON, default=dict)               # as used
    base_lot = Column(Float, nullable=True)
    account = Column(String(64), default="")         # login @ server
    balance_before = Column(Float, nullable=True)
    balance_after = Column(Float, nullable=True)
    pnl = Column(Float, nullable=True)
    fills_buy = Column(Integer, default=0)
    fills_sell = Column(Integer, default=0)
    max_lots = Column(Float, default=0.0)
    worst_float = Column(Float, default=0.0)
    move_up = Column(Float, nullable=True)
    move_down = Column(Float, nullable=True)
    spread_at_place = Column(Float, nullable=True)
    spread_release_max = Column(Float, nullable=True)
    sl_moves = Column(Integer, default=0)
    log = Column(JSON, default=list)                 # [{t, what}] timeline
    orders = Column(JSON, default=list)              # the grid as placed: [{ticket, side, price, lot}]
    note = Column(Text, default="")
    created_at = Column(DateTime, server_default=func.now())
    finished_at = Column(DateTime(timezone=True), nullable=True)
