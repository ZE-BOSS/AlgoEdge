"""
backend/scalper/models.py - Scalping Bot tables.

    scalper_settings  one row per user: on/off and the rules (backend.scalper.rules.DEFAULT_RULES)
    scalper_trades    every closed position, paper and live: side, lots, prices, times, result, how it closed

Registered with Base.metadata on import; backend/data/database.init_db imports this module.
"""
from __future__ import annotations

from sqlalchemy import JSON, BigInteger, Boolean, Column, DateTime, Float, String, func

from backend.data.models import Base, generate_id


class ScalperSettings(Base):
    __tablename__ = "scalper_settings"
    user_id = Column(String(36), primary_key=True)
    enabled = Column(Boolean, default=False)
    rules = Column(JSON, default=dict)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class ScalperTrade(Base):
    __tablename__ = "scalper_trades"
    id = Column(BigInteger, primary_key=True, default=generate_id)
    user_id = Column(String(36), index=True)
    mode = Column(String(8))                    # paper | live
    account = Column(String(64), nullable=True)
    ticket = Column(BigInteger, nullable=True, unique=True)   # live: the MT5 position id
    symbol = Column(String(32))
    side = Column(String(4))                    # BUY | SELL
    lots = Column(Float)
    open_price = Column(Float)
    close_price = Column(Float, nullable=True)
    open_time = Column(DateTime(timezone=True))
    close_time = Column(DateTime(timezone=True), index=True)
    pnl = Column(Float)
    reason = Column(String(16))                 # trail | stop | hand | flat | stopout
    created_at = Column(DateTime, server_default=func.now())
