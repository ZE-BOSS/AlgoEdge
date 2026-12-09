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

Nothing is ever added after the grid is laid, except the one optional fresh grid of `rearm_after_reversal`.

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
FAST_LOOP_S = 0.15


def magic_for(run_id: int) -> int:
    return MAGIC_BASE + int(run_id) % 100_000


class NewsEngine:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.active: dict[int, dict] = {}        # run id -> the instrument being traded on the current release
        self.stop_requested = False
        self.last_error: str | None = None
        self._keepalive = 0.0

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
            if t - timedelta(seconds=int(rules["lead_seconds"])) > datetime.now(UTC) - timedelta(seconds=30):
                return ev
        return None

    async def _loop(self) -> None:
        await asyncio.sleep(20)                   # let the API and the bridges settle after a restart
        try:
            await self._resume()
        except Exception as e:  # noqa: BLE001
            logger.exception(f"[NEWS] resume failed: {e}")
        while True:
            try:
                got = await self._settings()
                if got:
                    row, rules = got
                    ev = await self.next_event(row.user_id, rules)
                    if ev:
                        t_place = datetime.fromisoformat(ev["time"]) - timedelta(seconds=int(rules["lead_seconds"]))
                        wait = (t_place - datetime.now(UTC)).total_seconds()
                        if wait <= 45:
                            await self.trade(row.user_id, rules, ev)
                            continue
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
        insts = R.enabled_instruments(rules)
        if rules["sizing"] == "risk" and insts:
            for i in insts:                       # the account's risk budget is shared between the instruments
                i["risk_pct"] = float(rules["risk_pct"]) / len(insts)
        ids = await asyncio.gather(*(self.trade_instrument(user_id, i, ev) for i in insts), return_exceptions=True)
        return [x for x in ids if isinstance(x, int)]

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
            ticks = self.active.get("ticks") or []
            res = sim.simulate(ticks, release.timestamp(), rules, float(self.active[run_id].get("base") or rules["base_lot"]), spec["contract"],
                               spec["vol_min"], spec["vol_step"], spec["vol_max"]) if len(ticks) > 2 else None
            if res:
                pnl = res["pnl"]
                self.active[run_id]["fills"] = {"B": res["fills_buy"], "S": res["fills_sell"]}
                self.active[run_id]["max_lots"], self.active[run_id]["worst_float"] = res["max_lots"], res["worst_float"]
            self._log(run_id, f"dry run result on the live prices: {pnl if pnl is not None else 'no prices'}")
        else:
            pnl = await self._realised(magic, t_place - timedelta(minutes=5))
            st2 = await T.status()
            bal_after = st2.get("balance")
            self._log(run_id, f"done: result {pnl:+.2f}")
        a = self.active[run_id]
        await self._save(run_id, status="stopped" if self.stop_requested else "done", pnl=pnl, balance_after=bal_after,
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
            for s, p, v in grid:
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
        for x in placed:
            if x.get("error"):
                self._log(run_id, f"order refused: {x['side']} stop {x['price']} {x['lot']} lots: {x['error']}")
        return placed

    async def _manage(self, run_id, rules, sym, spec, magic, release, t_cancel, t_flat, dry) -> None:
        a = self.active[run_id]
        trd, trs, tst = float(rules["trail_distance"]), float(rules["trail_start"]), float(rules["trail_step"])
        ts, dg = spec["tick_size"], spec["digits"]
        rnd = lambda p: round(round(p / ts) * ts, dg)  # noqa: E731
        first_side = None
        cancelled_other = False
        cancelled_all = False
        rearmed = False
        known: set[int] = set()
        hi = lo = None
        rel_spreads = []
        last_save = time.monotonic()
        while datetime.now(UTC) < t_flat and not self.stop_requested:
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
                ps = [p for p in (mt5.positions_get(symbol=sym) or ()) if int(p.magic) == magic]
                os_ = [o for o in (mt5.orders_get(symbol=sym) or ()) if int(o.magic) == magic]
                return ps, os_
            got = await T.run(snapshot)
            if got is None:
                await asyncio.sleep(0.5)
                continue
            ps, os_ = got
            for p in ps:
                if int(p.ticket) not in known:
                    known.add(int(p.ticket))
                    side = "B" if int(p.type) == 0 else "S"
                    a["fills"][side] += 1
                    first_side = first_side or side
                    self._log(run_id, f"filled {'buy' if side == 'B' else 'sell'} {p.volume} at {p.price_open}")
            # the other side
            if rules["opposite"] == "cancel_first" and first_side and not cancelled_other:
                other = [o for o in os_ if (int(o.type) == 4) != (first_side == "B")]   # 4 = BUY_STOP
                await self._cancel([int(o.ticket) for o in other])
                cancelled_other = True
                if other:
                    self._log(run_id, f"first fill was a {'buy' if first_side == 'B' else 'sell'}: removed {len(other)} orders on the other side")
            if (rules["opposite"] == "cancel_first" and rules.get("rearm_after_reversal") and first_side and not rearmed
                    and not ps and a["fills"][first_side] and now < t_cancel):
                lot_list = R.lots(rules, float(a.get("base") or rules["base_lot"]), spec["vol_min"], spec["vol_step"], spec["vol_max"])
                other = "S" if first_side == "B" else "B"
                await self._place(run_id, sym, self._grid(rules, mid, lot_list, (other,)), rules, spec, magic, "REARM")
                rearmed = True
                self._log(run_id, f"first side stopped out: laid a fresh {'sell' if other == 'S' else 'buy'} grid from {mid:.2f}")
            if now >= t_cancel and not cancelled_all and os_:
                await self._cancel([int(o.ticket) for o in os_])
                cancelled_all = True
                self._log(run_id, f"removed {len(os_)} unfilled orders")
            # trail, largest first
            moves = []
            for p in sorted(ps, key=lambda x: -float(x.volume)):
                buy = int(p.type) == 0
                px = q.bid if buy else q.ask
                gain = (px - p.price_open) if buy else (p.price_open - px)
                if gain < trs:
                    continue
                ns = rnd(px - trd if buy else px + trd)
                cur = float(p.sl or 0)
                if (buy and (cur == 0 or ns >= cur + tst)) or (not buy and (cur == 0 or ns <= cur - tst)):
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
        ref = None
        for x in (a.get("ticks") or [])[:1]:
            ref = (x[1] + x[2]) / 2
        if hi is not None and lo is not None:
            base = ref if ref is not None else (hi + lo) / 2
            a["move_up"], a["move_down"] = round(hi - base, 2), round(base - lo, 2)
        if rel_spreads:
            a["spread_release_max"] = round(max(rel_spreads), 3)
        if not dry:
            await self._flatten(run_id, sym, magic, "stop button" if self.stop_requested else "flat time")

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
