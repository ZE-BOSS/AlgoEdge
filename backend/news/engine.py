"""
backend/news/engine.py - the live news trading loop.

One release at a time, on the news MT5 terminal only (backend/news/terminal.py):

  1. `lead_seconds` before the release: check the terminal, the spread and the account, size the base lot, and lay
     the grid - `levels` buy stops above and sell stops below the price, `step` apart, the first `first_offset` away,
     each with its own stop `initial_sl` away so a fill is protected the instant it happens
  2. until `flat_after_min`: a fast loop (every ~150 ms) that trails every open position's stop `trail_distance`
     behind the price (largest position first), cancels the other side on the first fill when told to, removes
     unfilled orders at `cancel_unfilled_after_min`
  3. at `flat_after_min`: close what is left, remove every order, and write the result to the journal

The release ends EARLY when (each logged in the journal):
  * `end_on_trail_exit`: a position is closed in profit by its trailed stop (from 5 s before the release on) - the
    spike is over; every other position is closed and every order removed. No retracement is ever followed.
  * you close positions by hand (MT5 desktop, mobile or web): every pending order is removed at once, nothing new is
    ever laid on that release, what you left open keeps its trailing stop, and the release ends when nothing is open
  * `max_loss_pct`: the news account's equity falls that far below its balance at the start of the release
  * nothing is left to manage (no position, no order) after the release

Nothing is ever added after the grid is laid, except the one optional fresh grid of `rearm_after_reversal`, and that
only after the first side was stopped out at a LOSS.

Releases left alone: titles containing a `skip_titles` word (the Fed press conference), a release within
`cluster_minutes` of one already traded, and any release while news positions from an earlier one are still open.

Dry run: no order is sent. The loop records the live bid/ask instead, and the journal gets what the same rules would
have done on those prices (backend/news/sim.py).

A restart in the middle of a release resumes it: orders and positions keep their server-side stops, and the loop
picks them up again by their magic number.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.news import calendar, rules as R, sim, terminal as T
from backend.utils.logger import get_logger

logger = get_logger(__name__)
UTC = timezone.utc
MAGIC_BASE = 7_700_000
MAGIC_SPAN = 100_000                             # news magics are MAGIC_BASE .. MAGIC_BASE + MAGIC_SPAN - 1
FAST_LOOP_S = 0.15
MANUAL_REASONS = (0, 1, 2)                       # DEAL_REASON_CLIENT, _MOBILE, _WEB: closed by a person
END_GRACE_S = 5                                  # a profitable trailed exit this long before the release ends it too
PAUSE_BEFORE_S = 120                             # the scalper stops this long before the grid goes in


def is_news_magic(m) -> bool:
    try:
        return MAGIC_BASE <= int(m) < MAGIC_BASE + MAGIC_SPAN
    except (TypeError, ValueError):
        return False


def magic_for(run_id: int) -> int:
    return MAGIC_BASE + int(run_id) % 100_000


class NewsEngine:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.active: dict[int, dict] = {}        # run id -> the instrument being traded on the current release
        self.stop_requested = False
        self.last_error: str | None = None
        self._keepalive = 0.0
        self.halt: str | None = None             # set once the release must end everywhere (loss limit)
        self.next_release: dict | None = None    # what the scheduler will trade next: {key, title, time, t_place}
        self._skipped: set[str] = set()          # releases already recorded as skipped
        self._reminded: dict[str, set[int]] = {}  # release key -> reminder marks sent (alerts.py)
        self._rep: dict[str, dict] = {}          # release key -> {"placed": {symbol: text}} for the placed alert

    # ── lifecycle ────────────────────────────────────────────────────────────
    def start(self) -> None:
        if self.task and not self.task.done():
            return
        if not T.configured():
            logger.info("[NEWS] no news terminal configured on this server - news trading is idle")
            return
        self.task = asyncio.create_task(self._loop(), name="news-engine")
        logger.info("[NEWS] engine started")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()

    def request_stop(self) -> None:
        """Flatten the release in progress now (the page's stop button)."""
        self.stop_requested = True

    # ── scheduling ───────────────────────────────────────────────────────────
    async def _settings(self) -> tuple[Any, dict] | None:
        from sqlalchemy import select

        from backend.data.database import async_session
        from backend.news.models import NewsSettings

        async with async_session() as s:
            row = (await s.execute(select(NewsSettings).where(NewsSettings.enabled.is_(True)))).scalars().first()
        if not row:
            return None
        return row, R.merge(row.rules)

    async def _custom(self, user_id: str) -> list[dict]:
        from sqlalchemy import select

        from backend.data.database import async_session
        from backend.news.models import NewsCustomEvent

        async with async_session() as s:
            rows = (await s.execute(select(NewsCustomEvent).where(NewsCustomEvent.user_id == user_id))).scalars().all()
        return [{"id": r.id, "kind": r.kind, "title": r.title,
                 "time": (r.time if r.time.tzinfo else r.time.replace(tzinfo=UTC)).isoformat()} for r in rows]

    async def next_event(self, user_id: str, rules: dict) -> dict | None:
        for ev in await calendar.upcoming(await self._custom(user_id)):
            t = datetime.fromisoformat(ev["time"])
            if not (calendar.selected(ev["kind"], rules.get("events")) or ev["source"] == "manual"):
                continue
            if ev.get("key") in self._skipped:
                continue
            if t - timedelta(seconds=int(rules["lead_seconds"])) > datetime.now(UTC) - timedelta(seconds=30):
                return ev
        return None

    async def skip_reason(self, user_id: str, rules: dict, ev: dict) -> str | None:
        """Why this release is not traded at all, or None. Manual (added by hand) releases skip only on clusters."""
        if ev.get("source") != "manual":
            w = R.skipped_title(ev.get("title") or "", rules)
            if w:
                return f"title contains \"{w}\" (skip_titles)"
        mins = float(rules.get("cluster_minutes") or 0)
        if mins > 0:
            from sqlalchemy import select

            from backend.data.database import async_session
            from backend.news.models import NewsRun

            t = datetime.fromisoformat(ev["time"])
            async with async_session() as s:
                prior = (await s.execute(select(NewsRun).where(
                    NewsRun.user_id == user_id, NewsRun.event_key != ev["key"],
                    NewsRun.status.in_(("armed", "active", "done", "stopped")),
                    NewsRun.release_time >= t - timedelta(minutes=mins), NewsRun.release_time < t)
                    .order_by(NewsRun.release_time.desc()))).scalars().first()
            if prior is not None:
                pt = prior.release_time if prior.release_time.tzinfo else prior.release_time.replace(tzinfo=UTC)
                return (f"{int((t - pt).total_seconds() // 60)} min after {prior.kind} {pt:%H:%M} UTC, which was traded "
                        f"(cluster_minutes {mins:g})")
        return None

    async def _record_skip(self, user_id: str, rules: dict, ev: dict, why: str) -> None:
        from backend.data.database import async_session
        from backend.news.models import NewsRun

        self._skipped.add(ev["key"])
        logger.info(f"[NEWS] {ev['key']} {ev.get('title')}: not traded - {why}")
        async with async_session() as s:
            s.add(NewsRun(user_id=user_id, event_key=ev["key"], kind=ev["kind"], title=ev.get("title") or "",
                          release_time=datetime.fromisoformat(ev["time"]), mode="dry" if rules.get("dry_run", True) else "live",
                          status="skipped", symbol="ALL", rules=rules, note=why, orders=[],
                          log=[{"t": datetime.now(UTC).isoformat(timespec="seconds"), "what": f"not traded: {why}"}],
                          finished_at=datetime.now(UTC)))
            await s.commit()

    def blocking(self) -> str | None:
        """Why other bots on the news account (the scalper) must stand aside now, or None."""
        if self.active:
            return "a news release is being traded"
        nr = self.next_release
        if nr:
            t_place = datetime.fromisoformat(nr["t_place"])
            if datetime.now(UTC) >= t_place - timedelta(seconds=PAUSE_BEFORE_S):
                return f"news release {nr['title'] or nr['key']} at {datetime.fromisoformat(nr['time']):%H:%M} UTC"
        return None

    async def _loop(self) -> None:
        await asyncio.sleep(20)                   # let the API and the bridges settle after a restart
        try:
            await self._resume()
        except Exception as e:  # noqa: BLE001
            logger.exception(f"[NEWS] resume failed: {e}")
        while True:
            try:
                await self._remind()
            except Exception as e:  # noqa: BLE001 - a reminder must never stop the scheduler
                logger.warning(f"[NEWS] reminder: {e}")
            try:
                got = await self._settings()
                if not got:
                    self.next_release = None
                if got:
                    row, rules = got
                    ev = await self.next_event(row.user_id, rules)
                    if ev:
                        t_place = datetime.fromisoformat(ev["time"]) - timedelta(seconds=int(rules["lead_seconds"]))
                        wait = (t_place - datetime.now(UTC)).total_seconds()
                        why = await self.skip_reason(row.user_id, rules, ev) if wait <= 3600 else None
                        if why:
                            await self._record_skip(row.user_id, rules, ev, why)
                            continue
                        self.next_release = {"key": ev["key"], "title": ev.get("title") or "", "time": ev["time"],
                                             "t_place": t_place.isoformat()}
                        if wait <= 45:
                            await self.trade(row.user_id, rules, ev)
                            self.next_release = None
                            continue
                    else:
                        self.next_release = None
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - the loop must survive anything one release throws
                self.last_error = f"{type(e).__name__}: {e}"
                logger.exception(f"[NEWS] scheduler: {e}")
            try:
                # keeps the news terminal logged in: a status check starts a re-login with the saved account after a
                # terminal restart, even when nobody has the page open
                if T.configured() and time.monotonic() - self._keepalive > 60:
                    self._keepalive = time.monotonic()
                    await T.status(30)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[NEWS] keep-alive: {e}")
            await asyncio.sleep(15)

    # ── alerts (alerts.py) ───────────────────────────────────────────────────
    async def _remind(self) -> None:
        """30 / 15 / 10 / 5 minute reminders of the releases the settings select, News Trading on or off."""
        from sqlalchemy import select

        from backend.data.database import async_session
        from backend.news import alerts as A
        from backend.news.models import NewsSettings

        async with async_session() as s:
            row = (await s.execute(select(NewsSettings).order_by(NewsSettings.enabled.desc()))).scalars().first()
        if row is None:
            return
        rules = R.merge(row.rules)
        for ev in await calendar.upcoming(await self._custom(row.user_id), days=1):
            left = A.minutes_to(ev)
            if left > max(A.REMIND_MIN) or left <= 0:
                continue
            if not (calendar.selected(ev["kind"], rules.get("events")) or ev.get("source") == "manual"):
                continue
            mark = A.due_reminder(left, self._reminded.setdefault(ev["key"], set()))
            if mark is None:
                continue
            skip = await self.skip_reason(row.user_id, rules, ev) if row.enabled else None
            A.alerts.post(A.reminder_message(ev, mark, bool(row.enabled), rules, skip))
        A.prune(self._reminded)

    async def _placed_alert(self, ev: dict, at: datetime) -> None:
        from backend.news import alerts as A

        await asyncio.sleep(max(0.0, (at - datetime.now(UTC)).total_seconds()))
        rep = self._rep.get(ev["key"]) or {}
        if not rep.get("sent"):
            rep["sent"] = True
            A.alerts.post(A.placed_message(ev, dict(rep.get("placed") or {})))

    async def _result_alert(self, ev: dict, ids: list[int]) -> None:
        from backend.data.database import async_session
        from backend.news import alerts as A
        from backend.news.models import NewsRun

        results: dict[str, float | None] = {}
        notes: dict[str, str] = {}
        async with async_session() as s:
            for rid in ids:
                row = await s.get(NewsRun, rid)
                if row is None:
                    continue
                results[row.symbol] = row.pnl if row.status in ("done", "stopped", "error") else None
                n = (row.note or "").replace("ended: ", "")
                if row.status in ("skipped", "error") or (n and n != "flat time"):
                    notes[row.symbol] = n[:80]
        if not any(v is not None for v in results.values()) and not results:
            return
        bal = None
        try:
            st = await T.status(10)
            bal = st.get("balance") if st.get("connected") else None
        except Exception:  # noqa: BLE001
            pass
        A.alerts.post(A.result_message(ev, results, bal, notes))

    # ── one release ──────────────────────────────────────────────────────────
    async def _save(self, run_id: int, **fields) -> None:
        from backend.data.database import async_session
        from backend.news.models import NewsRun

        async with async_session() as s:
            row = await s.get(NewsRun, run_id)
            if row is None:
                return
            for k, v in fields.items():
                setattr(row, k, v)
            await s.commit()

    def _log(self, run_id: int, what: str) -> None:
        a = self.active.get(run_id)
        if a is not None:
            a["log"].append({"t": datetime.now(UTC).isoformat(timespec="seconds"), "what": what})
            key = (a.get("event") or {}).get("key")
            if key and what.startswith(("skipped", "grid laid", "dry run: would place", "the account allows")):
                placed = self._rep.setdefault(key, {}).setdefault("placed", {})
                placed[a["symbol"]] = (placed.get(a["symbol"], "") + "; " if what.startswith("grid") and
                                       placed.get(a["symbol"]) else "") + what
        logger.info(f"[NEWS] #{run_id} {a['symbol'] if a else ''}: {what}")

    async def _spec(self, symbol: str) -> dict | None:
        def go(mt5):
            mt5.symbol_select(symbol, True)
            i = mt5.symbol_info(symbol)
            if i is None:
                return None
            return {"digits": int(i.digits), "tick_size": float(i.trade_tick_size or i.point),
                    "vol_min": float(i.volume_min), "vol_step": float(i.volume_step), "vol_max": float(i.volume_max),
                    "contract": float(getattr(i, "trade_contract_size", 100.0) or 100.0),
                    "stops_level": int(i.trade_stops_level or 0), "point": float(i.point)}
        return await T.run(go)

    async def trade(self, user_id: str, rules: dict, ev: dict) -> list[int]:
        """Trade one release on every enabled instrument at once. Returns the journal row ids."""
        self.stop_requested = False
        self.halt = None
        insts = R.enabled_instruments(rules)
        if rules["sizing"] == "risk" and insts:
            for i in insts:                       # the account's risk budget is shared between the instruments
                i["risk_pct"] = float(rules["risk_pct"]) / len(insts)
        dry = bool(rules.get("dry_run", True))
        if not dry:
            left = await self._open_news_positions()
            if left:
                await self._record_skip(user_id, rules, ev, f"{left} news position(s) from an earlier release are still "
                                                            f"open on the news account")
                from backend.news import alerts as A
                A.alerts.post(f"⏭️ *{A.esc(ev.get('title') or ev['kind'])}: not traded*\n"
                              f"{left} news position(s) from an earlier release are still open")
                return []
        guard = None
        st = await T.status()
        pct = float(rules.get("max_loss_pct") or 0)
        if not dry and pct > 0 and st.get("connected") and st.get("balance"):
            guard = asyncio.create_task(self._loss_guard(float(st["balance"]), pct), name="news-loss-guard")
        self._rep[ev["key"]] = {"placed": {}}
        t_place = datetime.fromisoformat(ev["time"]) - timedelta(seconds=int(rules["lead_seconds"]))
        placed_alert = asyncio.create_task(self._placed_alert(ev, t_place + timedelta(seconds=60)),
                                           name="news-placed-alert")
        try:
            ids = await asyncio.gather(*(self.trade_instrument(user_id, i, ev) for i in insts), return_exceptions=True)
        finally:
            if guard:
                guard.cancel()
        out = [x for x in ids if isinstance(x, int)]
        try:
            if not placed_alert.done():           # the release ended inside the first minute: send it now
                placed_alert.cancel()
                rep = self._rep.get(ev["key"]) or {}
                if rep.get("placed") and not rep.get("sent"):
                    from backend.news import alerts as A
                    A.alerts.post(A.placed_message(ev, dict(rep["placed"])))
            await self._result_alert(ev, out)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[NEWS] result alert: {e}")
        self._rep.pop(ev["key"], None)
        return out

    async def _open_news_positions(self) -> int:
        got = await T.call("positions_get")
        return sum(1 for p in (got or ()) if is_news_magic(getattr(p, "magic", 0)))

    async def _loss_guard(self, start_balance: float, pct: float) -> None:
        """Ends the release on every instrument once equity is `pct` % below the balance it started with."""
        floor = start_balance * (1 - pct / 100.0)
        while True:
            await asyncio.sleep(1.0)
            acc = await T.call("account_info")
            if acc is not None and float(acc.equity) <= floor:
                self.halt = (f"loss limit: equity {float(acc.equity):.2f} is {pct:g}% below the starting balance "
                             f"{start_balance:.2f}")
                for rid in list(self.active):
                    self._log(rid, self.halt)
                return

    async def trade_instrument(self, user_id: str, rules: dict, ev: dict, resume: dict | None = None) -> int | None:
        """One instrument on one release, from its grid time to flat. `rules` are that instrument's flat rules."""
        from backend.data.database import async_session
        from backend.news.models import NewsRun

        release = datetime.fromisoformat(ev["time"])
        sym = str(rules["symbol"])
        dry = bool(rules.get("dry_run", True))
        if resume:
            run_id = resume["id"]
        else:
            async with async_session() as s:
                row = NewsRun(user_id=user_id, event_key=ev["key"], kind=ev["kind"], title=ev.get("title") or "",
                              release_time=release, mode="dry" if dry else "live", status="armed", symbol=sym,
                              rules=rules, log=[], orders=[])
                s.add(row)
                await s.commit()
                run_id = row.id
        magic = magic_for(run_id)
        self.active[run_id] = {"run_id": run_id, "symbol": sym, "event": ev, "phase": "waiting", "magic": magic,
                               "dry": dry, "log": list((resume or {}).get("log") or []), "fills": {"B": 0, "S": 0},
                               "sl_moves": 0, "max_lots": 0.0, "worst_float": 0.0}
        try:
            return await self._trade(run_id, magic, user_id, rules, ev, release, sym, dry, bool(resume))
        except Exception as e:  # noqa: BLE001
            self._log(run_id, f"error: {type(e).__name__}: {e}")
            logger.exception(f"[NEWS] release {ev['key']} {sym}: {e}")
            try:
                await self._flatten(run_id, sym, magic, "error")
            except Exception:  # noqa: BLE001
                pass
            await self._save(run_id, status="error", note=f"{type(e).__name__}: {e}", log=self.active[run_id]["log"],
                             finished_at=datetime.now(UTC))
            return run_id
        finally:
            self.active.pop(run_id, None)

    async def _trade(self, run_id, magic, user_id, rules, ev, release, sym, dry, resumed) -> int:
        lead = int(rules["lead_seconds"])
        t_place = release - timedelta(seconds=lead)
        t_cancel = release + timedelta(minutes=float(rules["cancel_unfilled_after_min"]))
        t_flat = release + timedelta(minutes=float(rules["flat_after_min"]))
        st = await T.status()
        if not st.get("connected"):
            self._log(run_id, f"skipped: news terminal not ready ({st.get('message', 'not connected')})")
            await self._save(run_id, status="skipped", note=st.get("message", ""), log=self.active[run_id]["log"],
                             finished_at=datetime.now(UTC))
            return run_id
        spec = await self._spec(sym)
        if spec is None:
            self._log(run_id, f"skipped: {sym} is not available on the news account")
            await self._save(run_id, status="skipped", note=f"{sym} not available", log=self.active[run_id]["log"],
                             finished_at=datetime.now(UTC))
            return run_id
        account = f"{st['login']} @ {st['server']}"
        await self._save(run_id, account=account, balance_before=st["balance"])
        if not resumed:
            while datetime.now(UTC) < t_place - timedelta(seconds=1):
                if self.stop_requested:
                    self._log(run_id, "stopped before the grid was laid")
                    await self._save(run_id, status="stopped", log=self.active[run_id]["log"], finished_at=datetime.now(UTC))
                    return run_id
                await asyncio.sleep(min(1.0, max(0.05, (t_place - datetime.now(UTC)).total_seconds())))
            # spread guard: wait for a normal spread until 10 s before the release
            q = None
            while True:
                q = await T.call("symbol_info_tick", sym)
                if q and (q.ask - q.bid) <= float(rules["max_spread"]):
                    break
                if datetime.now(UTC) >= release - timedelta(seconds=10):
                    self._log(run_id, f"skipped: spread {((q.ask - q.bid) if q else float('nan')):.2f} above max {rules['max_spread']}")
                    await self._save(run_id, status="skipped", note="spread too wide", log=self.active[run_id]["log"],
                                     finished_at=datetime.now(UTC))
                    return run_id
                await asyncio.sleep(0.5)
            base = float(rules["base_lot"])
            if rules["sizing"] == "risk":
                base = R.auto_base_lot(rules, st["balance"], spec["contract"], spec["vol_min"], spec["vol_step"], spec["vol_max"])
            lot_list = R.lots(rules, base, spec["vol_min"], spec["vol_step"], spec["vol_max"])
            self.active[run_id]["base"] = base
            mid = (q.bid + q.ask) / 2
            self.active[run_id]["ticks"] = [(time.time(), q.bid, q.ask)]
            grid = self._grid(rules, mid, lot_list, ("B", "S"))
            placed = []
            if dry:
                placed = [{"ticket": None, "side": s, "price": round(p, spec["digits"]), "lot": v} for s, p, v in grid]
                self._log(run_id, f"dry run: would place {len(grid)} stop orders around {mid:.2f}, base lot {base}")
            else:
                placed = await self._place(run_id, sym, grid, rules, spec, magic, ev["kind"])
                self._log(run_id, f"grid laid: {sum(1 for x in placed if x['ticket'])}/{len(grid)} orders around {mid:.2f}, "
                          f"base lot {base}, {sum(lot_list):.2f} lots per side")
            await self._save(run_id, status="active", base_lot=base, orders=placed, spread_at_place=round(q.ask - q.bid, 3),
                             log=self.active[run_id]["log"])
        else:
            self._log(run_id, "resumed after a restart")
            self.active[run_id]["ticks"] = []
        self.active[run_id]["phase"] = "trading"
        await self._manage(run_id, rules, sym, spec, magic, release, t_cancel, t_flat, dry)
        # result
        pnl, bal_after = None, None
        if dry:
            ticks = self.active[run_id].get("ticks") or []
            res = sim.simulate(ticks, release.timestamp(), rules, float(self.active[run_id].get("base") or rules["base_lot"]), spec["contract"],
                               spec["vol_min"], spec["vol_step"], spec["vol_max"]) if len(ticks) > 2 else None
            if res:
                pnl = res["pnl"]
                self.active[run_id]["fills"] = {"B": res["fills_buy"], "S": res["fills_sell"]}
                self.active[run_id]["max_lots"], self.active[run_id]["worst_float"] = res["max_lots"], res["worst_float"]
                if res.get("ended") == "trail_exit":
                    self.active[run_id]["ended"] = "the spike's trailing stop was hit in profit (dry run)"
            self._log(run_id, f"dry run result on the live prices: {pnl if pnl is not None else 'no prices'}")
        else:
            pnl = await self._realised(magic, t_place - timedelta(minutes=5))
            st2 = await T.status()
            bal_after = st2.get("balance")
            self._log(run_id, f"done: result {pnl:+.2f}")
        a = self.active[run_id]
        note = a.get("ended") or ("stop button" if self.stop_requested else "flat time")
        await self._save(run_id, status="stopped" if self.stop_requested else "done", pnl=pnl, balance_after=bal_after,
                         note=f"ended: {note}",
                         fills_buy=a["fills"]["B"], fills_sell=a["fills"]["S"], max_lots=round(a["max_lots"], 2),
                         worst_float=round(a["worst_float"], 2), sl_moves=a["sl_moves"], move_up=a.get("move_up"),
                         move_down=a.get("move_down"), spread_release_max=a.get("spread_release_max"),
                         log=a["log"], finished_at=datetime.now(UTC))
        return run_id

    @staticmethod
    def _grid(rules: dict, mid: float, lot_list: list[float], sides) -> list[tuple[str, float, float]]:
        off, step = float(rules["first_offset"]), float(rules["step"])
        g = []
        for i, v in enumerate(lot_list):
            if "B" in sides:
                g.append(("B", mid + off + i * step, v))
            if "S" in sides:
                g.append(("S", mid - off - i * step, v))
        return g

    async def _place(self, run_id, sym, grid, rules, spec, magic, kind) -> list[dict]:
        ts, dg = spec["tick_size"], spec["digits"]
        rnd = lambda p: round(round(p / ts) * ts, dg)  # noqa: E731
        isl = float(rules["initial_sl"])

        def go(mt5):
            out = []
            # a stop order must sit beyond the current price by the broker's stops level; in a news spread the
            # nearest levels can be inside it ("10015 Invalid price"). Shift that side out, keeping the spacing.
            q = mt5.symbol_info_tick(sym)
            if q is not None:
                gap = max(float(spec.get("stops_level") or 0) * float(spec.get("point") or ts), 2 * ts)
                lo_buy = min((p for s, p, v in grid if s == "B"), default=None)
                hi_sell = max((p for s, p, v in grid if s == "S"), default=None)
                up = max(0.0, float(q.ask) + gap - lo_buy) if lo_buy is not None else 0.0
                dn = max(0.0, hi_sell - (float(q.bid) - gap)) if hi_sell is not None else 0.0
                if up or dn:
                    grid_ = [(s, p + up if s == "B" else p - dn, v) for s, p, v in grid]
                    out.append({"note": f"moved buys up {up:.5g} / sells down {dn:.5g} to clear the spread"})
                else:
                    grid_ = grid
            else:
                grid_ = grid
            # the account's pending-order limit (Deriv demo: "10033 Orders limit reached" with 3 instruments): keep the
            # nearest levels of each side that fit instead of sending orders the broker will refuse
            acc = mt5.account_info() if hasattr(mt5, "account_info") else None
            lim = int(getattr(acc, "limit_orders", 0) or 0) if acc is not None else 0
            if lim:
                free = lim - int(mt5.orders_total() or 0)
                if free < len(grid_):
                    per = max(0, free // 2)
                    keep = []
                    for side in ("B", "S"):
                        lv = sorted((x for x in grid_ if x[0] == side), key=lambda x: abs(x[1] - float(q.ask if side == "B" else q.bid)) if q is not None else 0)
                        keep += lv[:per]
                    out.append({"note": f"the account allows {lim} pending orders and {lim - free} are in: laying "
                                        f"{len(keep)} of {len(grid_)} (the nearest {per} per side)"})
                    grid_ = keep
            for s, p, v in grid_:
                buy = s == "B"
                req = {"action": int(mt5.TRADE_ACTION_PENDING),
                       "type": int(mt5.ORDER_TYPE_BUY_STOP if buy else mt5.ORDER_TYPE_SELL_STOP),
                       "symbol": sym, "volume": float(v), "price": float(rnd(p)),
                       "sl": float(rnd(p - isl if buy else p + isl)), "tp": 0.0,
                       "magic": int(magic), "comment": f"AE_NEWS {kind}"[:31],
                       "type_time": int(mt5.ORDER_TIME_GTC), "type_filling": int(mt5.ORDER_FILLING_RETURN)}
                r = mt5.order_send(req)
                ok = r is not None and r.retcode in (10008, 10009)
                out.append({"ticket": int(r.order) if ok else None, "side": s, "price": req["price"], "lot": v,
                            "error": None if ok else (f"{r.retcode} {r.comment}" if r is not None else str(mt5.last_error()))})
            return out
        placed = await T.run(go) or []
        for x in [x for x in placed if "note" in x]:
            self._log(run_id, x["note"])
        placed = [x for x in placed if "note" not in x]
        for x in placed:
            if x.get("error"):
                self._log(run_id, f"order refused: {x['side']} stop {x['price']} {x['lot']} lots: {x['error']}")
        return placed

    async def _manage(self, run_id, rules, sym, spec, magic, release, t_cancel, t_flat, dry) -> None:
        a = self.active[run_id]
        trd, trs, tst = float(rules["trail_distance"]), float(rules["trail_start"]), float(rules["trail_step"])
        ts, dg = spec["tick_size"], spec["digits"]
        rnd = lambda p: round(round(p / ts) * ts, dg)  # noqa: E731
        end_on_trail = bool(rules.get("end_on_trail_exit", True))
        first_side = None
        cancelled_other = False
        cancelled_all = False
        rearmed = False
        known: dict[int, dict] = {}              # ticket -> side, open price, last stop seen, lots (open positions)
        gone: dict[int, float] = {}              # ticket -> when it disappeared, until its closing deal is read
        losses = 0
        profit_exit = False                      # any position closed in profit: never re-arm after that
        manual = False                           # you closed something by hand: no new orders, ever, on this release
        manual_cancelled = False
        ended: str | None = None
        empty_since: float | None = None
        hi = lo = None
        rel_spreads = []
        last_save = time.monotonic()
        while datetime.now(UTC) < t_flat and not self.stop_requested and not self.halt:
            q = await T.call("symbol_info_tick", sym)
            if q is None:
                await asyncio.sleep(0.5)
                continue
            now = datetime.now(UTC)
            mid = (q.bid + q.ask) / 2
            hi = mid if hi is None else max(hi, mid)
            lo = mid if lo is None else min(lo, mid)
            if release <= now < release + timedelta(seconds=60):
                rel_spreads.append(q.ask - q.bid)
            if dry:
                a["ticks"].append((time.time(), float(q.bid), float(q.ask)))
                await asyncio.sleep(FAST_LOOP_S)
                continue

            def snapshot(mt5):
                rp, ro = mt5.positions_get(symbol=sym), mt5.orders_get(symbol=sym)
                if (rp is None or ro is None) and int((mt5.last_error() or (0,))[0]) != 1:
                    return None                  # a failed read is not "everything closed"
                ps = [p for p in (rp or ()) if int(p.magic) == magic]
                os_ = [o for o in (ro or ()) if int(o.magic) == magic]
                return ps, os_
            got = await T.run(snapshot)
            if got is None:
                await asyncio.sleep(0.5)
                continue
            ps, os_ = got
            cur = {int(p.ticket): p for p in ps}
            for tk, p in cur.items():
                if tk not in known:
                    side = "B" if int(p.type) == 0 else "S"
                    a["fills"][side] += 1
                    first_side = first_side or side
                    self._log(run_id, f"filled {'buy' if side == 'B' else 'sell'} {p.volume} at {p.price_open}")
                known[tk] = {"side": "B" if int(p.type) == 0 else "S", "open": float(p.price_open),
                             "sl": float(p.sl or 0), "lots": float(p.volume)}
            for tk in known:
                if tk not in cur and tk not in gone:
                    gone[tk] = time.monotonic()
            # how did the positions that disappeared close? (their closing deal: by a person, by a stop, in profit?)
            if gone:
                how = await self._closed_how(list(gone))
                for tk in list(gone):
                    h = how.get(tk)
                    k = known[tk]
                    if h is None:
                        if time.monotonic() - gone[tk] < 5:
                            continue             # the deal is not in the history yet; look again next pass
                        locked = (k["sl"] > k["open"]) if k["side"] == "B" else (0 < k["sl"] < k["open"])
                        h = {"reason": -1, "net": 1.0 if locked else -1.0, "price": None}
                    gone.pop(tk)
                    known.pop(tk)
                    what = "buy" if k["side"] == "B" else "sell"
                    if h["reason"] in MANUAL_REASONS:
                        manual = True
                        where = {0: "desktop or the platform", 1: "mobile", 2: "web"}[h["reason"]]
                        self._log(run_id, f"you closed the {what} {k['lots']} from {k['open']} by hand ({where}), "
                                          f"result {h['net']:+.2f}")
                    elif h["net"] > 0:
                        profit_exit = True
                        self._log(run_id, f"{what} {k['lots']} from {k['open']} closed by its trailing stop, {h['net']:+.2f}")
                        if end_on_trail and now >= release - timedelta(seconds=END_GRACE_S):
                            ended = "the spike's trailing stop was hit in profit - the rest closed, no retracement followed"
                    else:
                        losses += 1
                        self._log(run_id, f"{what} {k['lots']} from {k['open']} stopped out, {h['net']:+.2f}")
            if ended:
                self._log(run_id, f"release over: {ended}")
                break
            if manual and not manual_cancelled:
                manual_cancelled = True
                if os_:
                    await self._cancel([int(o.ticket) for o in os_])
                    self._log(run_id, f"removed the {len(os_)} pending orders - nothing new is laid after a hand close")
                os_ = []
            if manual and not cur and not gone:
                ended = "you closed the positions by hand - left alone, nothing reopened"
                self._log(run_id, f"release over: {ended}")
                break
            # the other side
            if rules["opposite"] == "cancel_first" and first_side and not cancelled_other:
                other = [o for o in os_ if (int(o.type) == 4) != (first_side == "B")]   # 4 = BUY_STOP
                await self._cancel([int(o.ticket) for o in other])
                cancelled_other = True
                if other:
                    self._log(run_id, f"first fill was a {'buy' if first_side == 'B' else 'sell'}: removed {len(other)} orders on the other side")
            if (rules["opposite"] == "cancel_first" and rules.get("rearm_after_reversal") and first_side and not rearmed
                    and not cur and not gone and a["fills"][first_side] and losses and not profit_exit and not manual
                    and now < t_cancel):
                lot_list = R.lots(rules, float(a.get("base") or rules["base_lot"]), spec["vol_min"], spec["vol_step"], spec["vol_max"])
                other = "S" if first_side == "B" else "B"
                await self._place(run_id, sym, self._grid(rules, mid, lot_list, (other,)), rules, spec, magic, "REARM")
                rearmed = True
                self._log(run_id, f"first side stopped out at a loss: laid a fresh {'sell' if other == 'S' else 'buy'} grid from {mid:.2f}")
                await asyncio.sleep(FAST_LOOP_S)
                continue
            if now >= t_cancel and not cancelled_all and os_:
                await self._cancel([int(o.ticket) for o in os_])
                cancelled_all = True
                self._log(run_id, f"removed {len(os_)} unfilled orders")
                os_ = []
            if not cur and not gone and not os_ and now >= release + timedelta(seconds=10):
                empty_since = empty_since or time.monotonic()
                if time.monotonic() - empty_since >= 2:          # seen twice, two seconds apart: really empty
                    ended = "nothing left open or pending"
                    self._log(run_id, f"release over: {ended}")
                    break
            else:
                empty_since = None
            # trail, largest first
            moves = []
            for p in sorted(ps, key=lambda x: -float(x.volume)):
                buy = int(p.type) == 0
                px = q.bid if buy else q.ask
                gain = (px - p.price_open) if buy else (p.price_open - px)
                if gain < trs:
                    continue
                ns = rnd(px - trd if buy else px + trd)
                cur_sl = float(p.sl or 0)
                if (buy and (cur_sl == 0 or ns >= cur_sl + tst)) or (not buy and (cur_sl == 0 or ns <= cur_sl - tst)):
                    moves.append((int(p.ticket), ns))
            if moves:
                def modify(mt5, moves=moves):
                    n = 0
                    for tk, ns in moves:
                        r = mt5.order_send({"action": int(mt5.TRADE_ACTION_SLTP), "position": tk, "symbol": sym,
                                            "sl": float(ns), "tp": 0.0, "magic": int(magic)})
                        n += r is not None and r.retcode == 10009
                    return n
                a["sl_moves"] += await T.run(modify) or 0
            flo = sum(float(p.profit) for p in ps)
            a["worst_float"] = min(a["worst_float"], flo)
            a["max_lots"] = max(a["max_lots"], sum(float(p.volume) for p in ps))
            if time.monotonic() - last_save > 20:
                await self._save(run_id, log=a["log"], fills_buy=a["fills"]["B"], fills_sell=a["fills"]["S"])
                last_save = time.monotonic()
            await asyncio.sleep(FAST_LOOP_S)
        if ended:
            a["ended"] = ended
        elif self.halt:
            a["ended"] = self.halt
        ref = None
        for x in (a.get("ticks") or [])[:1]:
            ref = (x[1] + x[2]) / 2
        if hi is not None and lo is not None:
            base = ref if ref is not None else (hi + lo) / 2
            a["move_up"], a["move_down"] = round(hi - base, 2), round(base - lo, 2)
        if rel_spreads:
            a["spread_release_max"] = round(max(rel_spreads), 3)
        if not dry:
            why = ("release over" if ended else "loss limit" if self.halt
                   else "stop button" if self.stop_requested else "flat time")
            await self._flatten(run_id, sym, magic, why)

    async def _closed_how(self, tickets: list[int]) -> dict[int, dict]:
        """For positions no longer open: who closed each (deal reason) and its net result."""
        def go(mt5):
            out = {}
            for tk in tickets:
                ds = mt5.history_deals_get(position=int(tk)) or ()
                outs = [d for d in ds if int(d.entry) in (1, 2, 3)]          # OUT, INOUT, OUT_BY
                if not outs:
                    continue
                net = sum(float(d.profit) + float(d.commission) + float(d.swap) + float(getattr(d, "fee", 0) or 0)
                          for d in ds)
                reason = int(outs[-1].reason)
                if str(getattr(outs[-1], "comment", "") or "").startswith("AE_USER"):
                    reason = 0                   # closed from the platform's close buttons: a hand close
                out[int(tk)] = {"reason": reason, "net": round(net, 2), "price": float(outs[-1].price)}
            return out
        return await T.run(go) or {}

    async def _cancel(self, tickets: list[int]) -> None:
        if not tickets:
            return

        def go(mt5):
            for tk in tickets:
                mt5.order_send({"action": int(mt5.TRADE_ACTION_REMOVE), "order": int(tk)})
        await T.run(go)

    async def _flatten(self, run_id: int, sym: str, magic: int, why: str) -> None:
        def go(mt5):
            n_o = n_p = 0
            for o in [o for o in (mt5.orders_get(symbol=sym) or ()) if int(o.magic) == magic]:
                mt5.order_send({"action": int(mt5.TRADE_ACTION_REMOVE), "order": int(o.ticket)})
                n_o += 1
            for p in [p for p in (mt5.positions_get(symbol=sym) or ()) if int(p.magic) == magic]:
                t = mt5.symbol_info_tick(sym)
                buy = int(p.type) == 0
                for filling in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
                    r = mt5.order_send({"action": int(mt5.TRADE_ACTION_DEAL), "position": int(p.ticket), "symbol": sym,
                                        "volume": float(p.volume),
                                        "type": int(mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY),
                                        "price": float(t.bid if buy else t.ask), "deviation": 200, "magic": int(magic),
                                        "comment": "AE_NEWS flat", "type_time": int(mt5.ORDER_TIME_GTC),
                                        "type_filling": int(filling)})
                    if r is not None and r.retcode == 10009:
                        n_p += 1
                        break
            return n_o, n_p
        got = await T.run(go)
        if got and (got[0] or got[1]):
            self._log(run_id, f"{why}: removed {got[0]} orders, closed {got[1]} positions")

    async def _realised(self, magic: int, since: datetime) -> float:
        def go(mt5):
            deals = mt5.history_deals_get(since, datetime.now(UTC) + timedelta(minutes=5)) or ()
            return sum(float(d.profit) + float(d.commission) + float(d.swap) + float(getattr(d, "fee", 0) or 0)
                       for d in deals if int(d.magic) == magic)
        got = await T.run(go)
        return round(float(got or 0.0), 2)

    async def _resume(self) -> None:
        """A release still in progress when the API restarted: manage it to the end."""
        from sqlalchemy import select

        from backend.data.database import async_session
        from backend.news.models import NewsRun

        cutoff = datetime.now(UTC) - timedelta(hours=4)
        async with async_session() as s:
            rows = (await s.execute(select(NewsRun).where(NewsRun.status.in_(("armed", "active"))))).scalars().all()
        for row in rows:
            rel = row.release_time if row.release_time.tzinfo else row.release_time.replace(tzinfo=UTC)
            rules = R.merge(row.rules)
            t_flat = rel + timedelta(minutes=float(rules["flat_after_min"]))
            if rel < cutoff or datetime.now(UTC) > t_flat + timedelta(minutes=5):
                if row.mode == "live":
                    await self._flatten(row.id, row.symbol or rules["symbol"], magic_for(row.id), "restart after the release")
                await self._save(row.id, status="error", note="the API restarted during this release; closed on restart",
                                 finished_at=datetime.now(UTC))
                continue
            ev = {"key": row.event_key, "kind": row.kind, "title": row.title, "time": rel.isoformat()}
            placed = row.status == "active"
            if not placed:
                continue                          # not laid yet: the scheduler lays it normally
            await self.trade_instrument(row.user_id, rules, ev, resume={"id": row.id, "log": row.log})

    # ── for the page ─────────────────────────────────────────────────────────
    def state(self) -> dict:
        return {"running": bool(self.task and not self.task.done()), "last_error": self.last_error,
                "active": [{"run_id": a["run_id"], "symbol": a["symbol"], "event": a["event"], "phase": a["phase"],
                            "dry": a["dry"], "fills": a["fills"], "sl_moves": a["sl_moves"], "max_lots": a["max_lots"],
                            "worst_float": a["worst_float"], "log": a["log"][-20:]} for a in self.active.values()]}


news_engine = NewsEngine()
