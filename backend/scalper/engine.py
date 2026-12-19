"""
backend/scalper/engine.py - the Scalping Bot loop.

On the news MT5 account (or on paper), all the time except around news:

  * each side (buy stops above, sell stops below) holds `levels` stop orders, `step` apart, the first `first_offset`
    from the price; every fill carries `initial_sl` and its stop then trails `trail_distance` behind the price
  * `reopen`: once a side has had fills and holds no position any more, that side alone is laid again around the new
    price (the other side's orders stay where they are); `both`: the other side's unfilled grid moves with it
  * new grids only in session hours, with a normal spread, and (live) with at least `min_balance`; outside the
    session the orders already working stay and fill as usual - only nothing new is laid
  * stands aside around news: while News Trading trades a release, and from 2 minutes before its grid goes in, every
    scalper position is closed and every order removed; it starts again once the release is over - which can be well
    before its 30 minutes (the spike's trailing exit, a hand close, nothing left). With News Trading off it stands
    aside around every high-impact USD release from the calendar (`news_before_min` .. `news_after_min`) - unless
    `news_aside` says not to (by default Deriv synthetic indices, which US news does not move, keep trading)
  * `relay_hours`: every that many hours on the UTC clock, a side holding no position has its unfilled grid laid
    again at the price, so a 24/7 index does not leave the grid behind and stop trading for weeks
  * stops for the day (closes everything) once the day's result, open positions included, reaches `daily_loss_pct` of
    the day's start balance
  * a position closed by hand (on MT5 or with the page's close buttons) frees its side, which is laid again as usual;
    with `pause_on_hand_close` it pauses the bot (orders removed) until Resume instead
  * turned off: everything of the scalper is closed and removed

Every closed position goes to scalper_trades (paper and live); live trades also reach the Journal (journal_sync).
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.news import terminal as T
from backend.scalper import rules as R
from backend.scalper.broker import LiveBroker, PaperBroker
from backend.utils.logger import get_logger

logger = get_logger(__name__)
UTC = timezone.utc
LOOP_S = 0.3


class ScalperEngine:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.broker: PaperBroker | LiveBroker | None = None
        self.state = "off"
        self.reason = "turned off"
        self.log: list[dict] = []
        self.hand_paused = False
        self.used = {"B": False, "S": False}
        self.laid = {"B": 0, "S": 0}
        self.side_free = {"B": 0.0, "S": 0.0}
        self.day: str | None = None
        self.day_start_balance: float | None = None
        self.stood_aside = False
        self.last: dict[str, Any] = {}
        self.spec: dict | None = None
        self._cal: tuple[float | None, list] = (None, [])
        self._uid = ""
        self._aside_check = 0.0
        self._sums: dict[tuple, tuple[float, float]] = {}
        from backend.news.alerts import ScalperAlerts
        self.alerts = ScalperAlerts()
        self._notify = True
        self._summary_at = time.monotonic()
        self._relay_period: int | None = None

    # ── lifecycle ────────────────────────────────────────────────────────────
    def start(self) -> None:
        if self.task and not self.task.done():
            return
        if not T.configured():
            logger.info("[SCALP] no news terminal configured on this server - the scalping bot is idle")
            return
        self.task = asyncio.create_task(self._loop(), name="scalper")
        logger.info("[SCALP] engine started")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()

    def note(self, what: str) -> None:
        self.log.append({"t": datetime.now(UTC).isoformat(timespec="seconds"), "what": what})
        self.log = self.log[-200:]
        logger.info(f"[SCALP] {what}")

    def _set(self, state: str, reason: str) -> None:
        if (state, reason) != (self.state, self.reason):
            self.note(f"{state}: {reason}")
        self.state, self.reason = state, reason
        if self._notify:
            try:
                b = self.broker
                self.alerts.state(state, reason, None if b is None else ("live" if b.live else "paper"))
            except Exception as e:  # noqa: BLE001 - an alert never stops the bot
                logger.warning(f"[SCALP] alert: {e}")

    async def _maybe_summary(self, user_id: str, r: dict, ps: list[dict]) -> None:
        every = float(r.get("notify_summary_min") or 0)
        if not self._notify or not self.alerts.summary_due(every):
            return
        b = self.broker
        today = await self.today_pnl(user_id, bool(b and b.live)) if b else None
        self.alerts.summary(every, today, len(ps), sum(float(p.get("profit") or 0) for p in ps),
                            None if b is None else ("live" if b.live else "paper"))

    async def _settings(self) -> tuple[Any, dict] | None:
        from sqlalchemy import select

        from backend.data.database import async_session
        from backend.scalper.models import ScalperSettings

        async with async_session() as s:
            row = (await s.execute(select(ScalperSettings).where(ScalperSettings.enabled.is_(True)))).scalars().first()
        if not row:
            return None
        return row, R.merge(row.rules)

    async def _loop(self) -> None:
        await asyncio.sleep(25)                   # after the news engine has resumed anything of its own
        got, last_read = None, 0.0
        while True:
            try:
                if time.monotonic() - last_read > 5:
                    got, last_read = await self._settings(), time.monotonic()
                await self.step(got)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - the loop must survive anything
                logger.exception(f"[SCALP] {e}")
                self._set("error", f"{type(e).__name__}: {e}")
                await asyncio.sleep(5)
            await asyncio.sleep(LOOP_S)

    # ── one pass ─────────────────────────────────────────────────────────────
    async def step(self, got: tuple[Any, dict] | None) -> None:
        if not got:
            if self.broker is not None:
                await self.flatten("turned off")
                await self._record(self._uid, {}, self.last.get("symbol") or "")
                self.broker = None
            self.hand_paused = False
            self._set("off", "turned off")
            return
        row, r = got
        self._uid = row.user_id
        self._notify = bool(r.get("notify", True))
        want_live = bool(r.get("live"))
        sym = str(r["symbol"])
        if self.broker is not None and (self.broker.live != want_live or self.last.get("symbol") not in (None, sym)):
            await self.flatten("switched between paper and live" if self.broker.live != want_live else "symbol changed")
            await self._record(row.user_id, r, self.last.get("symbol") or sym)
            self.broker = None
        if self.broker is None:
            self.broker = LiveBroker() if want_live else PaperBroker(float(r["contract"]))
            self.used, self.laid, self.spec = {"B": False, "S": False}, {"B": 0, "S": 0}, None
            self._relay_period = None
        self.last["symbol"] = sym
        b = self.broker
        now = datetime.now(UTC)

        # ── stand aside around news: close everything once, then stay off the terminal until it is over ─────
        aside = await self._news_block(row.user_id, r, now)
        if aside:
            if not self.stood_aside or time.monotonic() - self._aside_check > 30:
                self._aside_check = time.monotonic()
                await self.flatten(f"news: {aside}")
                await self._record(row.user_id, r, sym)
            self.stood_aside = True
            self._set("paused", f"news: {aside}")
            return
        if self.stood_aside:
            self.stood_aside = False
            self.used, self.laid = {"B": False, "S": False}, {"B": 0, "S": 0}
            self.note("news over: trading again")

        if b.live:
            st = await T.status(10)
            if not st.get("connected"):
                self._set("waiting", f"news terminal not ready ({st.get('message') or 'not connected'})")
                return
            if st.get("main_account"):
                self._set("blocked", "the news terminal is logged in to a main trading account")
                return
        if self.spec is None:
            self.spec = await self._spec(sym)
            if self.spec is None:
                self._set("waiting", f"{sym} is not available on the news terminal")
                return
        q = await T.call("symbol_info_tick", sym)
        if q is None or not q.bid or not q.ask:
            self._set("waiting", "no price")
            return
        await b.on_tick(float(q.bid), float(q.ask))
        snap = await b.snapshot()
        if snap is None:
            return
        ps, os_ = snap
        ps = [p for p in ps if p.get("symbol", sym) == sym]
        os_ = [o for o in os_ if o.get("symbol", sym) == sym]
        await self._record(row.user_id, r, sym)
        mid, spread = (q.bid + q.ask) / 2, q.ask - q.bid
        self.last.update({"bid": q.bid, "ask": q.ask, "positions": ps, "orders": os_})

        # ── the day's loss, a hand close ────────────────────────────────────
        bal = await self._balance(row.user_id, r)
        day = now.strftime("%Y-%m-%d")
        if self.day != day or self.day_start_balance is None:
            self.day, self.day_start_balance = day, bal
        lim = float(r["daily_loss_pct"])
        if lim > 0 and self.day_start_balance:
            today = await self.today_pnl(row.user_id, b.live) + sum(float(p.get("profit") or 0) for p in ps)
            if today <= -lim / 100.0 * self.day_start_balance:          # open losses count too
                if ps or os_:
                    await self.flatten("daily loss limit")
                self._set("paused", f"daily loss limit: {today:+.2f} today (limit {lim:g}% of {self.day_start_balance:.2f})")
                return
        if self.hand_paused:
            if os_:
                await b.cancel([o["ticket"] for o in os_])
            await self._trail(r, sym, ps, q)
            self._set("paused", "you closed a position by hand - press Resume to trade again")
            return

        # ── lay / re-lay ────────────────────────────────────────────────────
        can, why = True, "trading"
        if not R.in_session(r, now.hour):
            # the orders already working stay; only no new grid is laid (see sim.py: removing them lost money)
            can, why = False, f"outside session hours ({r['session_start_utc']}-{r['session_end_utc']} UTC): no new grids"
        elif spread > float(r["max_spread"]):
            can, why = False, f"spread {spread:.2f} above {r['max_spread']}"
        elif b.live and bal is not None and bal < float(r["min_balance"]):
            can, why = False, f"balance {bal:.2f} below the minimum {r['min_balance']}"
        for s in ("B", "S"):
            n_mine = sum(1 for o in os_ if o["side"] == s)
            if self.laid[s] == 0 and n_mine and not self.used[s]:
                self.laid[s] = n_mine            # orders found after a restart: adopt them
            if n_mine < self.laid[s]:
                self.used[s] = True              # something on this side filled (or was removed)
        self._relay(r, ps, os_)
        if can:
            done: set[str] = set()
            for s in ("B", "S"):
                if s in done:
                    continue
                mine = [o for o in os_ if o["side"] == s]
                nopen = sum(1 for p in ps if p["side"] == s)
                if nopen or (mine and not self.used[s]) or time.time() - self.side_free[s] < float(r["cooldown_s"]):
                    continue
                sides = [s]
                o = "S" if s == "B" else "B"
                if r["mode"] == "both" and not any(p["side"] == o for p in ps):
                    sides.append(o)
                drop = [x["ticket"] for x in os_ if x["side"] in sides]
                if drop:
                    await b.cancel(drop)
                os_ = [x for x in os_ if x["side"] not in sides]
                for side in sides:
                    n = await b.place(sym, [(side, p, float(r["lot"])) for p in R.grid(r, mid, side)],
                                      float(r["initial_sl"]), self.spec)
                    self.laid[side], self.used[side] = n, False
                    done.add(side)
                    self.note(f"laid {n} {'buy' if side == 'B' else 'sell'} stops from {mid:.2f}")
        await self._trail(r, sym, ps, q)
        self._set("trading" if can else "waiting", why)
        await self._maybe_summary(row.user_id, r, ps)

    def _relay(self, r: dict, ps: list[dict], os_: list[dict]) -> None:
        """relay_hours: at each new period of the UTC clock, a side holding no position but still holding its unfilled
        grid is marked to be laid again at the price (the lay step below then removes and re-lays it). The first
        period seen after a start only sets the clock."""
        hrs = float(r.get("relay_hours") or 0)
        if hrs <= 0:
            self._relay_period = None
            return
        per = int(time.time() // (hrs * 3600))
        if self._relay_period is None:
            self._relay_period = per
            return
        if per == self._relay_period:
            return
        self._relay_period = per
        for s in ("B", "S"):
            if not any(p["side"] == s for p in ps) and any(o["side"] == s for o in os_) and not self.used[s]:
                self.used[s] = True
                self.note(f"re-lay: the unfilled {'buy' if s == 'B' else 'sell'} grid moves to the price")

    async def _trail(self, r: dict, sym: str, ps: list[dict], q) -> None:
        trd, trs, tst = float(r["trail_distance"]), float(r["trail_start"]), float(r["trail_step"])
        ts, dg = float(self.spec["tick_size"]), int(self.spec["digits"])
        moves = []
        for p in ps:
            buy = p["side"] == "B"
            px = q.bid if buy else q.ask
            gain = (px - p["open"]) if buy else (p["open"] - px)
            if gain < trs:
                continue
            ns = round(round((px - trd if buy else px + trd) / ts) * ts, dg)
            cur = float(p["sl"] or 0)
            if (buy and (cur == 0 or ns >= cur + tst)) or (not buy and (cur == 0 or ns <= cur - tst)):
                moves.append((p["ticket"], ns))
        if moves:
            await self.broker.modify(sym, moves)

    async def flatten(self, why: str) -> None:
        b = self.broker
        if b is None:
            return
        snap = await b.snapshot()
        if snap is None:
            return
        ps, os_ = snap
        if os_:
            await b.cancel([o["ticket"] for o in os_])
        n = await b.close(str(self.last.get("symbol") or ""), [p["ticket"] for p in ps]) if ps else 0
        self._sums.clear()
        if os_ or ps:
            self.note(f"{why}: removed {len(os_)} orders, closed {n}/{len(ps)} positions")
        self.used, self.laid = {"B": False, "S": False}, {"B": 0, "S": 0}

    async def close_positions(self, which: str = "all", cancel_orders: bool = False) -> dict:
        """The page's close buttons. Live: straight on the news terminal (backend/news/closer.py); paper: the book."""
        from backend.news import closer

        b = self.broker
        if b is None or b.live:
            return await closer.close("scalper", which, cancel_orders)
        snap = await b.snapshot()
        if snap is None:
            return {"ok": False, "closed": 0, "error": "no paper book"}
        ps, os_ = snap
        pick = [p for p in ps if which == "all" or (which == "profit" and p["profit"] > 0)
                or (which == "loss" and p["profit"] < 0) or (which == "buy" and p["side"] == "B")
                or (which == "sell" and p["side"] == "S")]
        pnl = round(sum(p["profit"] for p in pick), 2)
        n = await b.close(str(self.last.get("symbol") or ""), [p["ticket"] for p in pick], reason="hand")
        removed = 0
        if cancel_orders and os_:
            await b.cancel([o["ticket"] for o in os_])
            removed = len(os_)
        self.note(f"closed {n} paper position(s) from the page ({which}), {pnl:+.2f}")
        return {"ok": True, "matched": len(pick), "closed": n, "failed": [], "pnl": pnl, "orders_removed": removed}

    def resume(self) -> None:
        self.hand_paused = False
        self.used, self.laid = {"B": False, "S": False}, {"B": 0, "S": 0}
        self.note("resumed")

    # ── helpers ──────────────────────────────────────────────────────────────
    async def _spec(self, symbol: str) -> dict | None:
        def go(mt5):
            mt5.symbol_select(symbol, True)
            i = mt5.symbol_info(symbol)
            if i is None:
                return None
            return {"digits": int(i.digits), "tick_size": float(i.trade_tick_size or i.point),
                    "stops_level": int(i.trade_stops_level or 0), "point": float(i.point),
                    "contract": float(getattr(i, "trade_contract_size", 100.0) or 100.0)}
        return await T.run(go)

    async def _news_block(self, user_id: str, r: dict, now: datetime) -> str | None:
        from backend.news.engine import news_engine

        why = news_engine.blocking()
        if why:
            return why
        if news_engine.next_release is not None or news_engine.active:
            return None                          # News Trading is on: its own schedule decided
        if not R.calendar_aside(r):
            return None                          # e.g. synthetic indices: US news does not move them
        # News Trading off: stand aside around every high-impact USD release
        from backend.news import calendar

        if self._cal[0] is None or time.monotonic() - self._cal[0] > 600:
            try:
                self._cal = (time.monotonic(), await calendar.upcoming())
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[SCALP] calendar: {e}")
                self._cal = (time.monotonic(), self._cal[1])
        for ev in self._cal[1]:
            t = datetime.fromisoformat(ev["time"])
            if t - timedelta(minutes=float(r["news_before_min"])) <= now <= t + timedelta(minutes=float(r["news_after_min"])):
                return f"{ev.get('title') or ev['kind']} at {t:%H:%M} UTC"
        return None

    async def _balance(self, user_id: str, r: dict) -> float | None:
        if self.broker.live:
            a = await self.broker.account()
            return a["balance"] if a else None
        return float(r["paper_balance"]) + await self.total_paper_pnl(user_id)

    async def _cached(self, key: tuple, fn) -> float:
        hit = self._sums.get(key)
        if hit and time.monotonic() - hit[0] < 5:
            return hit[1]
        v = await fn()
        self._sums[key] = (time.monotonic(), v)
        return v

    async def total_paper_pnl(self, user_id: str) -> float:
        return await self._cached(("paper", user_id), lambda: self._total_paper_pnl(user_id))

    async def today_pnl(self, user_id: str, live: bool) -> float:
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        return await self._cached(("today", user_id, live, day), lambda: self._today_pnl(user_id, live))

    async def _total_paper_pnl(self, user_id: str) -> float:
        from sqlalchemy import func, select

        from backend.data.database import async_session
        from backend.scalper.models import ScalperTrade

        async with async_session() as s:
            v = (await s.execute(select(func.coalesce(func.sum(ScalperTrade.pnl), 0.0)).where(
                ScalperTrade.user_id == user_id, ScalperTrade.mode == "paper"))).scalar_one()
        return float(v or 0.0)

    async def _today_pnl(self, user_id: str, live: bool) -> float:
        from sqlalchemy import func, select

        from backend.data.database import async_session
        from backend.scalper.models import ScalperTrade

        start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        async with async_session() as s:
            v = (await s.execute(select(func.coalesce(func.sum(ScalperTrade.pnl), 0.0)).where(
                ScalperTrade.user_id == user_id, ScalperTrade.mode == ("live" if live else "paper"),
                ScalperTrade.close_time >= start))).scalar_one()
        return float(v or 0.0)

    async def _record(self, user_id: str, r: dict, sym: str) -> None:
        closed = self.broker.take_closed()
        if not closed:
            return
        from sqlalchemy import select

        from backend.data.database import async_session
        from backend.scalper.models import ScalperTrade

        acc = None
        if self.broker.live:
            a = await self.broker.account()
            acc = f"{a['login']} @ {a['server']}" if a else None
        async with async_session() as s:
            for c in closed:
                if self.broker.live and c["ticket"]:
                    dup = (await s.execute(select(ScalperTrade.id).where(ScalperTrade.ticket == int(c["ticket"])))).first()
                    if dup:
                        continue
                s.add(ScalperTrade(user_id=user_id, mode="live" if self.broker.live else "paper", account=acc,
                                   ticket=int(c["ticket"]) if self.broker.live else None, symbol=sym,
                                   side="BUY" if c["side"] == "B" else "SELL", lots=c["lots"], open_price=c["open"],
                                   close_price=c["close"], open_time=c["open_time"], close_time=c["close_time"],
                                   pnl=c["pnl"], reason=c["reason"]))
            await s.commit()
        self._sums.clear()
        self.alerts.closed(closed)
        for c in closed:
            self.side_free[c["side"]] = time.time()
            if c["reason"] == "hand" and r.get("pause_on_hand_close", False) and not self.hand_paused:
                self.hand_paused = True
                self.note("a position was closed by hand: pausing (orders removed) until Resume")

    def status(self) -> dict:
        b = self.broker
        return {"running": bool(self.task and not self.task.done()), "state": self.state, "reason": self.reason,
                "mode": None if b is None else ("live" if b.live else "paper"), "hand_paused": self.hand_paused,
                "bid": self.last.get("bid"), "ask": self.last.get("ask"),
                "positions": [{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in p.items()}
                              for p in self.last.get("positions") or []],
                "orders": {"B": sum(1 for o in self.last.get("orders") or [] if o["side"] == "B"),
                           "S": sum(1 for o in self.last.get("orders") or [] if o["side"] == "S")},
                "day_start_balance": self.day_start_balance, "log": self.log[-40:]}


scalper_engine = ScalperEngine()
