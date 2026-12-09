"""
backend/news/terminal.py - the news trading MT5 terminal.

News trading never touches the instance's main MT5 account. Each instance (demo, live) has a second MT5 terminal in
its own Wine prefix with its own bridge (deploy/linux/add_terminal.sh demo-news / live-news), named in the
instance's .env:

    NEWS_MT5_BRIDGE=127.0.0.1:18821
    NEWS_MT5_BRIDGE_KEY_FILE=/opt/algoedge/demo-news/bridge.key

Calls run on this module's own single thread, so a slow news call never queues behind the main bot's MT5 work and
the bot never waits for the news loop. Without NEWS_MT5_BRIDGE news trading reports "no news terminal" and does
nothing.
"""
from __future__ import annotations

import asyncio
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from backend.utils.logger import get_logger

logger = get_logger(__name__)

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="news-mt5")
_mt5: Any = None
_init_ok = False
_last_init = 0.0


def configured() -> bool:
    return bool(os.environ.get("NEWS_MT5_BRIDGE"))


def terminal_name() -> str:
    """demo-news / live-news: the folder that holds the news terminal's bridge key."""
    kf = os.environ.get("NEWS_MT5_BRIDGE_KEY_FILE", "")
    return Path(kf).parent.name if kf else ""


def _path() -> str:
    return os.environ.get("NEWS_MT5_TERMINAL", r"C:\Program Files\MetaTrader 5\terminal64.exe")


async def main_logins() -> set[int]:
    """Every account number this server's MAIN trading uses. The news terminal must never be logged in to one."""
    out: set[int] = set()
    for k in ("MT5_ACCOUNT", "DERIV_MT5_ACCOUNT"):
        v = (os.environ.get(k) or "").strip()
        if v.isdigit():
            out.add(int(v))
    try:
        from backend.brokers.factory import BrokerFactory
        b = BrokerFactory._broker_instance
        acc = getattr(b, "account_info", None) if b is not None else None
        if acc is not None and getattr(acc, "login", None):
            out.add(int(acc.login))
    except Exception:  # noqa: BLE001
        pass
    try:
        from sqlalchemy import select
        from backend.data.database import async_session
        from backend.data.models import User
        async with async_session() as s:
            for (v,) in (await s.execute(select(User.mt5_account).where(User.mt5_account.isnot(None)))).all():
                out.add(int(v))
    except Exception:  # noqa: BLE001
        pass
    out.discard(0)
    return out


def _client():
    """The BridgedMT5 for the news terminal (not installed as the MetaTrader5 module - the main bot owns that)."""
    global _mt5
    if _mt5 is not None:
        return _mt5
    spec = os.environ.get("NEWS_MT5_BRIDGE", "")
    if not spec:
        return None
    from backend.mt5.bridge_client import BridgedMT5

    host, _, port = spec.rpartition(":")
    kf = os.environ.get("NEWS_MT5_BRIDGE_KEY_FILE", "")
    key = os.environ.get("NEWS_MT5_BRIDGE_KEY", "").encode() or (Path(kf).read_bytes().strip() if kf else b"")
    if not key:
        logger.error("[NEWS] NEWS_MT5_BRIDGE is set but no key (NEWS_MT5_BRIDGE_KEY_FILE)")
        return None
    _mt5 = BridgedMT5((host or "127.0.0.1", int(port)), key, 20.0)
    return _mt5


def _ensure(mt5) -> bool:
    global _init_ok, _last_init
    if _init_ok:
        return True
    if time.monotonic() - _last_init < 10:
        return False
    _last_init = time.monotonic()
    try:
        # pinned to the news terminal's own install (its Wine prefix holds only that one)
        # timeout (ms) under the bridge client's 20 s, so a terminal that is not ready fails fast instead of
        # stalling every news call behind it
        _init_ok = bool(mt5.initialize(path=_path(), timeout=8000))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[NEWS] news terminal initialize failed: {e}")
        _init_ok = False
    return _init_ok


async def call(fn_name: str, *args, **kwargs) -> Any:
    """mt5.<fn_name>(*args) on the news terminal, on the news thread. None when the terminal is unavailable."""
    mt5 = _client()
    if mt5 is None:
        return None

    def go():
        global _init_ok
        if not _ensure(mt5):
            return None
        try:
            return getattr(mt5, fn_name)(*args, **kwargs)
        except ConnectionError as e:
            _init_ok = False
            logger.warning(f"[NEWS] {fn_name}: {e}")
            return None
    return await asyncio.get_running_loop().run_in_executor(_executor, go)


async def run(fn: Callable[[Any], Any]) -> Any:
    """fn(mt5) on the news thread - for a few calls that must happen back to back."""
    mt5 = _client()
    if mt5 is None:
        return None

    def go():
        if not _ensure(mt5):
            return None
        return fn(mt5)
    return await asyncio.get_running_loop().run_in_executor(_executor, go)


def const(name: str, default: int = 0) -> int:
    mt5 = _client()
    return int(getattr(mt5, name, default)) if mt5 is not None else default


_status_cache: tuple[float, dict] | None = None


async def _status() -> dict:
    acc = await call("account_info")
    term = await call("terminal_info")
    if acc is None:
        return {"configured": True, "connected": False, "logged_in": False,
                "message": "The news terminal is running but not logged in to an account yet. Log in below."}
    return {"configured": True, "logged_in": True, "connected": bool(term and getattr(term, "connected", False)),
            "login": int(acc.login), "server": str(acc.server), "name": str(getattr(acc, "name", "")),
            "company": str(getattr(acc, "company", "")),
            "currency": str(acc.currency), "balance": float(acc.balance), "equity": float(acc.equity),
            "margin_free": float(acc.margin_free), "leverage": int(acc.leverage),
            "trade_allowed": bool(getattr(term, "trade_allowed", False)) if term else False,
            "demo": int(getattr(acc, "trade_mode", 0)) == 0}


async def status(max_age: float = 3.0) -> dict:
    """The news account, answered within ~8 s even when the terminal hangs (cached for max_age seconds)."""
    global _status_cache
    base = {"terminal": terminal_name()}
    if not configured():
        return {**base, "configured": False, "connected": False, "logged_in": False,
                "message": "No news terminal on this server (NEWS_MT5_BRIDGE is not set). See deploy/linux/add_terminal.sh."}
    if _status_cache and time.monotonic() - _status_cache[0] < max_age:
        return _status_cache[1]
    try:
        st = await asyncio.wait_for(_status(), timeout=8)
    except asyncio.TimeoutError:
        st = {"configured": True, "connected": False, "logged_in": False,
              "message": "The news terminal is not answering (starting up, or waiting on a dialog). Try again in a minute."}
    st = {**base, **st}
    creds = await saved_login()
    if creds:
        st["saved_login"] = {"login": creds["login"], "server": creds["server"]}
    if not st.get("logged_in"):
        if creds:
            if _kick_recover():
                st["recovering"] = True
                st["message"] = (f"Logging the news terminal back in to {creds['login']} ({creds['server']}) with the "
                                 "saved login - this takes up to a minute after a restart.")
    if st.get("login") and st["login"] in await main_logins():
        st["connected"] = False
        st["main_account"] = True
        st["message"] = (f"The news terminal is logged in to {st['login']}, one of this server's MAIN trading accounts. "
                         "News trading is blocked until it is logged in to a separate news account.")
    _status_cache = (time.monotonic(), st)
    return st


# ── the saved login, and logging back in after a restart ───────────────────────────────────────────────────────
_recover_task: asyncio.Task | None = None
_recover_last = 0.0
RECOVER_EVERY = 90.0


async def saved_login() -> dict | None:
    """{"login", "server", "password"} of the news account, or None."""
    try:
        from backend.copytrade import crypto
        from backend.data.database import async_session
        from backend.news.models import NewsAccount
        async with async_session() as s:
            row = await s.get(NewsAccount, "default")
            if row is None:
                return None
            return {"login": int(row.login), "server": row.server, "password": crypto.decrypt(row.password_enc)}
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[NEWS] cannot read the saved news login: {e}")
        return None


async def _save_login(account: int, password: str, server: str) -> None:
    try:
        from backend.copytrade import crypto
        from backend.data.database import async_session
        from backend.news.models import NewsAccount
        async with async_session() as s:
            row = await s.get(NewsAccount, "default")
            if row is None:
                row = NewsAccount(id="default", login=account, server=server, password_enc=crypto.encrypt(password))
                s.add(row)
            else:
                row.login, row.server, row.password_enc = account, server, crypto.encrypt(password)
            await s.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[NEWS] could not save the news login (it will not log back in by itself): {e}")


def _display() -> str | None:
    """The news terminal's X display, from its instance.env (/opt/algoedge/<terminal>/instance.env)."""
    if os.environ.get("NEWS_MT5_DISPLAY"):
        return os.environ["NEWS_MT5_DISPLAY"]
    kf = os.environ.get("NEWS_MT5_BRIDGE_KEY_FILE", "")
    env = Path(kf).parent / "instance.env" if kf else None
    try:
        for line in env.read_text().splitlines() if env and env.exists() else []:
            if line.startswith("DISPLAY="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def _close_dialogs() -> int:
    """Press Escape on MT5's 'Login' (password) and 'Welcome to LiveUpdate' dialogs: while one is open the terminal
    does not answer the API at all. Returns how many were closed."""
    import subprocess
    disp = _display()
    if not disp:
        return 0
    env = {**os.environ, "DISPLAY": disp}
    n = 0
    for name in ("^Login$", "^Welcome to LiveUpdate$"):
        try:
            ids = subprocess.run(["xdotool", "search", "--name", name], env=env, capture_output=True, text=True,
                                 timeout=10).stdout.split()
            for w in ids:
                subprocess.run(["xdotool", "key", "--window", w, "Escape"], env=env, capture_output=True, timeout=10)
                n += 1
        except (OSError, subprocess.SubprocessError):
            pass
    return n


async def _do_login(account: int, password: str, server: str) -> tuple[bool, Any]:
    mt5 = _client()
    if mt5 is None:
        return False, (0, "The news terminal's bridge key is missing.")

    def go():
        global _init_ok
        try:
            ok = bool(mt5.initialize(path=_path(), login=int(account), password=password, server=server, timeout=15000))
            if ok:
                acc = mt5.account_info()
                if acc is None or int(acc.login) != int(account):
                    ok = bool(mt5.login(int(account), password=password, server=server, timeout=15000))
            err = None if ok else mt5.last_error()
        except Exception as e:  # noqa: BLE001
            ok, err = False, (0, str(e))
        _init_ok = ok
        return ok, err
    return await asyncio.get_running_loop().run_in_executor(_executor, go)


async def _recover() -> None:
    global _status_cache
    creds = await saved_login()
    if not creds or creds["login"] in await main_logins():
        return
    closed = await asyncio.get_running_loop().run_in_executor(None, _close_dialogs)
    if closed:
        await asyncio.sleep(3)
    ok, err = await _do_login(creds["login"], creds["password"], creds["server"])
    _status_cache = None
    if ok:
        logger.info(f"[NEWS] news terminal logged back in to {creds['login']} @ {creds['server']}"
                    f"{f' (closed {closed} MT5 dialog(s))' if closed else ''}")
    else:
        logger.warning(f"[NEWS] could not log the news terminal back in to {creds['login']}: {err}")


def _kick_recover() -> bool:
    """Start one background re-login if none is running and the last one was over RECOVER_EVERY ago."""
    global _recover_task, _recover_last
    if _recover_task is not None and not _recover_task.done():
        return True
    if time.monotonic() - _recover_last < RECOVER_EVERY:
        return False
    _recover_last = time.monotonic()
    _recover_task = asyncio.get_running_loop().create_task(_recover())
    return True


async def login(account: int, password: str, server: str) -> dict:
    """Log the news terminal in to `account`, and keep the login (encrypted) so it logs back in after a restart."""
    global _status_cache
    if not configured():
        return {"ok": False, "error": "No news terminal on this server."}
    if account in await main_logins():
        return {"ok": False, "error": f"{account} is one of this server's main trading accounts. Use a separate account for news."}
    await asyncio.get_running_loop().run_in_executor(None, _close_dialogs)
    ok, err = await _do_login(account, password, server)
    _status_cache = None
    if not ok:
        msg = err[1] if isinstance(err, (tuple, list)) and len(err) > 1 else str(err)
        logger.warning(f"[NEWS] news terminal login to {account} @ {server} failed: {err}")
        return {"ok": False, "error": f"MT5 refused the login: {msg}. Check the account number, password and server."}
    await _save_login(account, password, server)
    logger.info(f"[NEWS] news terminal logged in to {account} @ {server}")
    return {"ok": True, "status": await status(0)}
