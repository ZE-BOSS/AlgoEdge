"""
backend/main.py

FastAPI application entry point.
All routes registered, DB initialized, CORS configured for remote frontend access.
"""

import asyncio
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware

# Import API route modules
from backend.api.routes import (
    admin,
    admin_investors,
    analysis,
    auth,
    backtest,
    bot,
    broker,
    cash,
    charts,
    config,
    copytrade,
    dashboard,
    llm,
    logs,
    investor_portal,
    public,
    mt5_test,
    push,
    signals,
    stats,
    strategy_factory,
    system,
    trades,
)
from backend.data.database import close_db, init_db
from backend.utils.logger import get_logger

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup and shutdown events."""
    logger.info("Starting AlgoEdge Backend...")

    # [Phase 13 section G] Attach the log hub to the WebSocket manager. The
    # loguru sink itself is installed at import time in utils/logger.py, so
    # records are already being captured into the ring buffer by now; this is
    # what starts the pump that pushes them to connected clients. It has to
    # happen here rather than at import because creating the pump task needs a
    # running event loop.
    try:
        from backend.api.websocket import manager as ws_manager
        from backend.services.log_stream import log_hub
        log_hub.attach(ws_manager)
        logger.info("Log stream attached to WebSocket manager")
    except Exception as e:
        logger.warning(f"Log stream not attached: {e}")

    # 1. Init Database (PostgreSQL on Railway)
    await init_db()
    logger.info("Database initialized")

    # The legal identity, into the cache the email templates read. They are
    # synchronous and cannot await a query, so without this the first email
    # after a restart would carry no postal address — and commercial email
    # would be refused even once the address had been entered.
    try:
        from backend.notify import company as company_profile

        snap = await company_profile.refresh_quietly()
        if not snap.can_send_commercial_email:
            logger.warning(
                "[COMPANY] no legal entity name and postal address on file — "
                "commercial email is blocked until Settings > Company is filled in"
            )
    except Exception as e:
        logger.warning(f"Legal profile not loaded: {e}")

    # Investor platform scheduled jobs: nightly ledger check, daily digest.
    investor_jobs = None
    # An audit server runs the real app against a COPY of the database (see
    # .claude/audit_server.py); it must never send investors a notice or
    # close a fee period from that copy.
    if os.getenv("ALGOEDGE_AUDIT") == "1":
        logger.warning("[AUDIT] investor jobs disabled on this server")
    else:
        try:
            from backend.investor import jobs as investor_jobs_mod
            investor_jobs = investor_jobs_mod.start()
        except Exception as e:
            logger.warning(f"Investor jobs not started: {e}")

    # Clean up ghost manual trades on boot
    try:
        from sqlalchemy import select

        from backend.data.database import async_session
        from backend.data.models import Trade, TradePosition
        async with async_session() as session:
            # 1. Clean Ghosts
            result = await session.execute(select(Trade).where(Trade.status == "OPEN", Trade.strategy_id == "MANUAL"))
            ghosts = result.scalars().all()
            for t in ghosts:
                pos_res = await session.execute(select(TradePosition).where(TradePosition.parent_trade_id == t.id))
                for p in pos_res.scalars().all(): await session.delete(p)
                await session.delete(t)
            
            # 2. Repair Corrupted Initial SLs for open trades
            result2 = await session.execute(select(Trade).where(Trade.status == "OPEN"))
            open_trades = result2.scalars().all()
            repaired = 0
            for t in open_trades:
                tp1_res = await session.execute(select(TradePosition).where(TradePosition.parent_trade_id == t.id, TradePosition.tp_level == 1))
                tp1 = tp1_res.scalar_one_or_none()
                if tp1 and tp1.take_profit:
                    # Risk = TP1 - Entry, so SL = Entry - Risk (for buy) => 2*Entry - TP1
                    t.stop_loss = 2 * tp1.entry_price - tp1.take_profit
                    repaired += 1
            
            # Dump DB state
            try:
                dump_lines = ["=== OPEN TRADES ==="]
                for t in open_trades:
                    dump_lines.append(f"Trade ID: {t.id} | Strategy: {t.strategy_id} | Symbol: {t.symbol} | Dir: {t.direction} | Vol: {t.volume} | Entry: {t.entry_price}")
                    pos_res = await session.execute(select(TradePosition).where(TradePosition.parent_trade_id == t.id))
                    for p in pos_res.scalars().all():
                        dump_lines.append(f"   -> Sub-Pos: TP{p.tp_level} | Ticket: {p.mt5_ticket} | Vol: {p.volume} | SL: {p.stop_loss} | TP: {p.take_profit}")
                with open("db_state.txt", "w") as f:
                    f.write("\n".join(dump_lines))
            except Exception as e:
                logger.error(f"Dump failed: {e}")
                
            await session.commit()
            if ghosts: logger.info(f"Cleaned {len(ghosts)} ghost manual trades.")
            if repaired: logger.info(f"Repaired Initial SL for {repaired} live trades.")
    except Exception as e:
        logger.error(f"Ghost cleanup / SL repair failed: {e}")

    # 2. Connect Redis (optional — graceful skip if unavailable)
    redis_ok = False
    try:
        from backend.data.redis_client import redis_client
        await redis_client.connect()
        redis_ok = True
        logger.info("Redis connected")

        # A backtest cannot survive a process restart, but its Redis status can
        # (1h TTL). Without this, a client polling after a restart sees a run
        # still "running", parks on "Stop Backtest", and never starts another.
        try:
            from backend.api.routes.backtest import reconcile_orphaned_runs
            await reconcile_orphaned_runs()
        except Exception as e:
            logger.warning(f"Orphaned-run reconciliation skipped: {e}")
    except Exception as e:
        logger.warning(f"Redis not available — skipping: {e}")

    # 3. Connect MT5 - on Windows, or on Linux through the Wine bridge
    # (ALGOEDGE_MT5_BRIDGE; backend/__init__.py installs it as MetaTrader5).
    # Windows-only here left the VPS broker never connected: every trade was
    # refused "No MT5 account info available - broker not connected".
    mt5_ok = False
    if os.name == "nt" or os.environ.get("ALGOEDGE_MT5_BRIDGE"):
        try:
            from backend.brokers.factory import broker_factory
            broker = broker_factory.get_broker("MT5")
            mt5_ok = bool(await broker.ensure_connected())
            logger.info("MT5 connected" if mt5_ok else "MT5 connect failed - will retry on the next trade")
        except Exception as e:
            logger.warning(f"MT5 not available — running in mock mode: {e}")
    else:
        logger.info("MT5 skipped (not Windows) — using mock data")

    # 4. Load Telegram credentials into the notification service.
    #
    # These used to be loaded ONLY from inside the bot's scan loop, which meant
    # the process had no token at all until the bot was started — so every alert
    # raised before that (startup errors, prop-firm breaches, manual test sends)
    # was dropped silently by the "not configured" guard. Loading here makes
    # notifications work independently of whether the bot is running.
    tg_ok = False
    try:
        from backend.services.telegram import load_telegram_config_any_user
        tg_ok = await load_telegram_config_any_user()
        logger.info(
            "Telegram credentials loaded" if tg_ok
            else "Telegram not configured — notifications disabled"
        )
    except Exception as e:
        logger.warning(f"Telegram config load failed: {e}")

    # Log startup events to the activity log for frontend visibility
    from backend.services.bot_service import bot_service
    bot_service.log_system_event("AlgoEdge Backend started", category="SYSTEM")
    bot_service.log_system_event(f"Database: connected | Redis: {'connected' if redis_ok else 'offline'} | MT5: {'connected' if mt5_ok else 'mock mode'}", category="SYSTEM")
    bot_service.log_system_event(
        f"Telegram: {'configured' if tg_ok else 'NOT configured — no alerts will be sent'}",
        "INFO" if tg_ok else "WARN", category="SYSTEM",
    )

    # Telegram copy trading: reconnect saved logins and start the housekeeping
    # loop. Never on an audit server - it runs against a COPY of the database
    # and must not place trades from it.
    if os.getenv("ALGOEDGE_AUDIT") != "1":
        try:
            from backend.copytrade.telegram_client import telegram_manager
            await telegram_manager.start_all()
        except Exception as e:
            logger.warning(f"Copy trading not started: {e}")

    # End-of-day Telegram report (strategies + copy trading per channel),
    # 21:00 Africa/Lagos unless DAILY_REPORT_TIME / DAILY_REPORT_TZ say otherwise.
    daily_report_task = None
    if os.getenv("ALGOEDGE_AUDIT") != "1" and os.getenv("DAILY_REPORT", "1") != "0":
        from backend.copytrade.notify import daily_report_loop
        daily_report_task = asyncio.create_task(daily_report_loop())

    # Exchange order flow (Databento): only where ORDERFLOW=1 and the key are set.
    if os.getenv("ALGOEDGE_AUDIT") != "1":
        try:
            from backend.orderflow.feed import orderflow_feed
            await orderflow_feed.start()
        except Exception as e:
            logger.warning(f"Order flow not started: {e}")

    # A VVIP client's own instance: start its bot and enforce its limits.
    if os.getenv("ALGOEDGE_AUDIT") != "1" and os.getenv("VVIP_CLIENT", "").strip():
        try:
            from backend.groups.client_guard import start_if_client
            await start_if_client()
        except Exception as e:
            logger.warning(f"VVIP client guard not started: {e}")

    # Signal groups bot (General / VIP / VVIP). Only where GROUP_BOT_TOKEN is
    # set - the live instance - and never on an audit copy.
    if os.getenv("ALGOEDGE_AUDIT") != "1" and os.getenv("GROUP_BOT_TOKEN", "").strip():
        try:
            from backend.groups.bot import group_bot
            await group_bot.start()
        except Exception as e:
            logger.warning(f"Group bot not started: {e}")

    # News trading: only where a separate news MT5 terminal is configured (NEWS_MT5_BRIDGE), never on an audit copy.
    if os.getenv("ALGOEDGE_AUDIT") != "1":
        try:
            from backend.news.engine import news_engine
            news_engine.start()
        except Exception as e:
            logger.warning(f"News trading not started: {e}")
        # Scalping Bot: on the same news MT5 account, standing aside around the news engine's releases
        try:
            from backend.scalper.engine import scalper_engine
            scalper_engine.start()
        except Exception as e:
            logger.warning(f"Scalping bot not started: {e}")
        # Manual Trading (WICKWALL): zone alerts, TP1 -> breakeven on page trades, the journal, the morning brief
        try:
            from backend.wickwall.engine import wickwall_engine
            wickwall_engine.start()
            from backend.wickwall.engine import sends_market_alerts as _ww_alerts
            if _ww_alerts():
                from backend.wickwall.tg_trade import tap_trade_bot
                tap_trade_bot.start()   # Telegram lot buttons on setup cards (off if WICKWALL_TG_TRADE=0)
        except Exception as e:
            logger.warning(f"WICKWALL engine not started: {e}")
        # Strategy bot: back on after a restart if it was running before (a Stop keeps it off)
        try:
            from backend.services import bot_resume
            app.state.bot_resume_task = asyncio.create_task(bot_resume.resume_later(), name="bot-resume")
        except Exception as e:
            logger.warning(f"Bot resume not scheduled: {e}")
        # Journal: copy trading, news trading and the scalper write no Journal rows of their own - this does
        try:
            from backend.services import journal_sync
            app.state.journal_sync_task = asyncio.create_task(journal_sync.loop(), name="journal-sync")
        except Exception as e:
            logger.warning(f"Journal sync not started: {e}")

    yield

    try:
        from backend.news.engine import news_engine as _ne
        await _ne.stop()
    except Exception:
        pass
    try:
        from backend.scalper.engine import scalper_engine as _se
        await _se.stop()
    except Exception:
        pass
    try:
        from backend.wickwall.engine import wickwall_engine as _we
        _we.stop()
    except Exception:
        pass
    _js = getattr(app.state, "journal_sync_task", None)
    if _js is not None:
        _js.cancel()

    if daily_report_task is not None:
        daily_report_task.cancel()

    try:
        from backend.groups.bot import group_bot as _gb
        await _gb.stop()
    except Exception:
        pass

    try:
        from backend.copytrade.telegram_client import telegram_manager as _tgm
        await _tgm.stop_all()
    except Exception:
        pass

    if investor_jobs is not None:
        investor_jobs.cancel()
    try:  # let committed emails finish sending rather than drop them
        from backend.notify import outbox as _outbox
        await asyncio.wait_for(_outbox.drain(), timeout=15)
    except Exception:
        pass

    # Shutdown
    logger.info("Shutting down AlgoEdge Backend...")

    # Disconnect the broker FIRST. Its disconnect() cancels the MT5
    # auto-reconnect daemon, which is an infinite `while True` task. Without
    # this, uvicorn's graceful shutdown waits on that task forever and the
    # process hangs on "Waiting for background tasks to complete" — wedging
    # every --reload cycle in dev and blocking `pm2 restart` in production
    # until pm2's kill_timeout force-kills it.
    try:
        from backend.brokers.factory import BrokerFactory
        # Read the singleton directly rather than calling get_broker(), which
        # would CONSTRUCT a broker during shutdown if none was ever created.
        active_broker = BrokerFactory._broker_instance
        if active_broker is not None:
            await active_broker.disconnect()
    except Exception as e:
        logger.warning(f"Broker disconnect during shutdown failed (continuing): {e}")

    # The log pump is the other infinite background task; same hang, same fix.
    try:
        from backend.services.log_stream import log_hub
        stop = getattr(log_hub, "stop", None)
        if callable(stop):
            res = stop()
            if asyncio.iscoroutine(res):
                await res
    except Exception as e:
        logger.warning(f"Log hub stop during shutdown failed (continuing): {e}")

    try:
        from backend.data.redis_client import redis_client
        await redis_client.disconnect()
    except Exception:
        pass
    await close_db()


from backend.utils.global_error_handler import setup_global_error_handler
setup_global_error_handler()

app = FastAPI(
    title="AlgoEdge Trading Bot API",
    version="1.0.0",
    description="Smart Money Concepts algorithmic trading backend",
    lifespan=lifespan,
)

# CORS — allow any frontend (Vercel, Netlify, etc.) to reach the local backend
# CORS_STRICT=1 (production, behind Caddy) allows ONLY the configured sites.
# Without it the development origins below are also allowed.
_SITE_ORIGINS = [os.getenv(k, "").rstrip("/") for k in
                 ("FRONTEND_URL", "ADMIN_APP_URL", "INVESTOR_APP_URL", "PUBLIC_SITE_URL")]
if os.getenv("PUBLIC_SITE_URL"):
    # the landing page is also reachable on www.
    _SITE_ORIGINS.append(os.getenv("PUBLIC_SITE_URL").rstrip("/").replace("https://", "https://www.", 1))
_STRICT = os.getenv("CORS_STRICT", "").lower() in ("1", "true", "yes")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o for o in _SITE_ORIGINS if o] if _STRICT else [o for o in [
        *_SITE_ORIGINS,
        "http://localhost:5174",           # investor-web dev server
        "http://127.0.0.1:5174",
        "http://localhost:5175",           # landing page, served locally
        "http://127.0.0.1:5175",
        "http://52.201.102.37",
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
    ] if o],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Register API Routers ─────────────────────────────────────────────────────
app.include_router(auth.router)
app.include_router(trades.router)
app.include_router(stats.router)
app.include_router(admin.router)
app.include_router(admin_investors.router)  # Investor platform, Phase 2
app.include_router(investor_portal.router)   # Investor platform, Phase 3 (investor audience)
app.include_router(public.router)            # Investor platform, Phase 5 (the public website)
app.include_router(backtest.router)
app.include_router(config.router)
app.include_router(charts.router)
app.include_router(llm.router)
app.include_router(logs.router)
app.include_router(analysis.router)
app.include_router(push.router)
app.include_router(signals.router)
app.include_router(bot.router)
app.include_router(broker.router)
app.include_router(mt5_test.router)
app.include_router(dashboard.router)
# Its read-only routes (the measured defaults table), NOT behind the factory's
# opt-in gate - the Trading Book and the Backtester read them on every server.
app.include_router(strategy_factory.read_router)
app.include_router(system.router)  # Telegram status/test, live account, state reset
# What the ACCOUNT did, as opposed to what the bot did: deposits,
# withdrawals, costs, and whether the journal adds up to the balance.
app.include_router(cash.router)
app.include_router(copytrade.router)          # Telegram copy trading
from backend.api.routes import groups as _groups_routes   # noqa: E402
from backend.groups import vvip as _vvip                    # noqa: E402
app.include_router(_groups_routes.router)     # signal groups admin
app.include_router(_vvip.portal)              # VVIP, investor audience
app.include_router(_vvip.payments)            # Paystack webhook (off until keyed)
from backend.api.routes import orderflow as _orderflow_routes   # noqa: E402
from backend.api.routes import portfolio_report as _portfolio_report_routes   # noqa: E402
app.include_router(_orderflow_routes.router)  # order-flow levels (Databento)
app.include_router(_portfolio_report_routes.router)  # Portfolio Report: strategies + copy channels on one balance
from backend.api.routes import news as _news_routes   # noqa: E402
app.include_router(_news_routes.router)       # News trading: its own MT5 account, grid around high-impact releases
from backend.api.routes import scalper as _scalper_routes   # noqa: E402
app.include_router(_scalper_routes.router)    # Scalping Bot: always-on grid on the news account, aside around news
from backend.api.routes import wickwall as _wickwall_routes   # noqa: E402
app.include_router(_wickwall_routes.router)   # Manual Trading: WICKWALL zones, order panel, zone review, journal


# ── Request Logging Middleware ───────────────────────────────────────────────

@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Log every API request/response to the terminal for transparency."""
    start = time.time()
    method = request.method
    path = request.url.path

    # Skip noisy health/polling endpoints from detailed logs
    is_polling = path in ("/api/health", "/api/bot/status", "/api/bot/logs")

    if not is_polling:
        logger.info(f"→ {method} {path}")

    response = await call_next(request)
    elapsed = (time.time() - start) * 1000  # ms

    if not is_polling:
        status_icon = "✓" if response.status_code < 400 else "✗"
        logger.info(f"{status_icon} {method} {path} → {response.status_code} ({elapsed:.0f}ms)")
    elif response.status_code >= 400:
        logger.warning(f"✗ {method} {path} → {response.status_code} ({elapsed:.0f}ms)")

    return response


# ── Health Check ─────────────────────────────────────────────────────────────

def _running_commit() -> str | None:
    """The git commit this process was started from, read once at import.
    Two bots that should trade identically must report the same value."""
    import subprocess
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                             timeout=5, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return out.stdout.strip() or None
    except Exception:
        return None


_COMMIT = _running_commit()


def _server_clock_status():
    """How broker bar times are turned into UTC. Reads only what the data
    fetcher has already decided; never calls the terminal."""
    try:
        from backend.mt5.data_fetcher import server_offset_status
        return server_offset_status()
    except Exception:
        return None


@app.get("/api/health")
async def health_check():
    """Basic health check endpoint. `commit` is the code version running;
    `server_clock` is how bar times become UTC. Two bots that should trade
    together must run the same commit, each with its own server's clock."""
    return {"status": "ok", "service": "AlgoEdge Backend", "version": "1.0.0", "commit": _COMMIT,
            "server_clock": _server_clock_status()}


@app.get("/api/health/identity")
async def health_identity():
    """Who this backend actually is, for a front end talking to several.

    THE FRONT END MUST NOT BE THE SOURCE OF TRUTH FOR THIS. A server registry
    is a list a person typed, and a row labelled "demo" pointing at the live
    box is a mislabelling no amount of client-side care prevents — but it is
    one the SERVER can refuse to go along with. So the server states its own
    identity and the registry is checked against it; a mismatch is shown next
    to the server name rather than discovered by placing a trade on the wrong
    account.

    Deliberately unauthenticated, like `/api/health`: it is polled before
    sign-in, every server must answer it, and it reveals nothing an operator
    could not read off the login screen. The MT5 LOGIN NUMBER is the one
    borderline item — it is an account identifier, not a credential, and
    without it the whole point (telling two servers apart) is lost.
    """
    import os as _os

    role = _os.getenv("ALGOEDGE_SERVER_ROLE", "").strip().lower() or None
    label = _os.getenv("ALGOEDGE_SERVER_LABEL", "").strip() or None

    account = broker = server_name = None
    try:
        import MetaTrader5 as mt5

        from backend.mt5.executor import run_mt5

        # bounded: a terminal that is not logged in yet can hang these calls, and
        # the server switcher polls this before sign-in (seen on the new flip box)
        info = await asyncio.wait_for(run_mt5(mt5.account_info), timeout=3)
        if info is not None:
            account = int(info.login)
            server_name = getattr(info, "server", None)
        terminal = await asyncio.wait_for(run_mt5(mt5.terminal_info), timeout=3)
        if terminal is not None:
            broker = getattr(terminal, "company", None)
    except Exception as exc:                      # a detached terminal is a state, not an error
        logger.debug(f"[IDENTITY] MT5 not readable: {exc}")

    bot_running = False
    try:
        from backend.services.bot_service import bot_service

        bot_running = bool(getattr(bot_service, "running", False))
    except Exception:
        pass

    return {
        "status": "ok",
        # What the operator called this box, if they set it. None means the
        # front end has only its own label to go on, and says so.
        "label": label,
        "role": role,                             # "live" | "demo" | None
        "commit": _COMMIT,
        "mt5_account": account,
        "broker": broker,
        "mt5_server": server_name,
        "bot_running": bot_running,
        "server_clock": _server_clock_status(),
    }


# ── WebSocket ────────────────────────────────────────────────────────────────

@app.websocket("/ws/{user_id}")
async def websocket_endpoint(websocket: WebSocket, user_id: str, token: str = None):
    """WebSocket endpoint for live dashboard updates."""
    from backend.api.websocket import websocket_handler
    await websocket_handler(websocket, user_id, token)
