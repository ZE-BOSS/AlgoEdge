"""
backend/groups/router.py

Turns trading events into group posts.

Sources call four entry points (all never raise into the trading path):

    on_open(source_type, source_key, key, symbol, side, entry, sl, tps, ...)
    on_headsup(source_type, source_key, key, symbol, side, level, cross, stop)
    on_withdrawn(key)
    on_event(key, {"type": "tp" | "be" | "sl_moved" | "closed" | "cancelled" | "in_zone", ...})

`source_type` is "strategy" (key = the live trade's group id) or "channel"
(key = the copier's root signal id). Matching routes decide which groups get
the post; sampling and delay make General a teaser of VIP. Posts are written
to group_posts as QUEUED; the bot's outbox sends them in order, threads every
update under the signal's first post and keeps a status line on it.

The source never appears in a post (templates.py).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import desc, select

from backend.groups import settings as S
from backend.groups import templates as T
from backend.groups.models import GroupPost, GroupSignal, SignalGroup, SignalRoute
from backend.utils.logger import get_logger

logger = get_logger(__name__)

DEDUP_WINDOW = timedelta(minutes=10)
DEDUP_PCT = 0.15


def _now() -> datetime:
    return datetime.utcnow()


def _session_factory():
    from backend.data.database import async_session
    return async_session


class GroupRouter:
    def __init__(self, session_factory=None):
        self._sf = session_factory
        self.admin_notify = None          # async callable(text) - the bot sets it

    @property
    def sf(self):
        return self._sf or _session_factory()

    # -- matching ------------------------------------------------------------
    async def _routes(self, s, source_type: str, source_key: str, symbol: str) -> list[tuple[SignalRoute, SignalGroup]]:
        q = select(SignalRoute, SignalGroup).join(SignalGroup, SignalGroup.id == SignalRoute.group_id).where(
            SignalRoute.source_type == source_type, SignalRoute.source_key == str(source_key),
            SignalRoute.enabled.is_(True), SignalGroup.posting.is_(True))
        out = []
        for route, group in (await s.execute(q)).all():
            if route.paused_reason:
                continue
            if route.symbol and not _same_symbol(route.symbol, symbol):
                continue
            out.append((route, group))
        return out

    async def _duplicate(self, s, group_id: int, symbol: str, side: str, price: float | None) -> GroupSignal | None:
        if price is None:
            return None
        rows = (await s.execute(select(GroupSignal).where(
            GroupSignal.group_id == group_id, GroupSignal.kind == "SIGNAL", GroupSignal.side == side,
            GroupSignal.status.in_(("QUEUED", "OPEN")), GroupSignal.created_at >= _now() - DEDUP_WINDOW))).scalars().all()
        for g in rows:
            if _same_symbol(g.symbol, symbol) and g.entry and abs(g.entry - price) / price * 100 <= DEDUP_PCT:
                return g
        return None

    def _queue(self, s, chat_id: int, kind: str, text: str, signal: GroupSignal | None, send_at: datetime,
               photo: str | None = None) -> GroupPost:
        p = GroupPost(chat_id=chat_id, kind=kind, text=text, status="QUEUED", send_at=send_at,
                      signal_id=signal.id if signal is not None else None, photo=photo)
        s.add(p)
        return p

    # -- entry points ----------------------------------------------------------
    async def on_open(self, source_type: str, source_key: str, key: str, symbol: str, side: str,
                      entry: float | None, sl: float | None, tps: list[float] | None, *,
                      zone: tuple[float, float] | None = None, limit_order: bool = False,
                      chase_pct: float = 0.05) -> int:
        """Post a new signal to every matching group. Returns how many groups got it."""
        try:
            return await self._on_open(source_type, source_key, key, symbol, side, entry, sl, list(tps or []),
                                       zone, limit_order, chase_pct)
        except Exception as e:  # noqa: BLE001 - never break trading
            logger.warning(f"[GROUPS] on_open failed: {e}")
            return 0

    async def _on_open(self, source_type, source_key, key, symbol, side, entry, sl, tps, zone, limit_order, chase_pct):
        n = 0
        async with self.sf() as s:
            cfg = await S.load(s)
            ladder = [float(x) for x in (cfg.get("strategy_tp_rr") or []) if float(x) > 0]
            if source_type == "strategy" and ladder and entry is not None and sl is not None and entry != sl:
                # our own strategies: members get the standard ladder (0.5R, 1R, 2R, 3R by default),
                # whatever targets the bot itself trades
                risk, sg = abs(float(entry) - float(sl)), (1 if side == "BUY" else -1)
                tps = [float(entry) + sg * k * risk for k in sorted(ladder)]
            tps = list(tps)[:5]                                 # the post shows five targets: follow those five
            track = "price" if cfg.get("track_signals", True) else ""
            pending = bool(limit_order or zone)
            for route, group in await self._routes(s, source_type, source_key, symbol):
                route.counter = (route.counter or 0) + 1
                every = max(1, int(route.sample_every or 1))
                if (route.counter - 1) % every:
                    continue
                if await self._duplicate(s, group.id, symbol, side, entry):
                    continue
                send_at = _now() + timedelta(seconds=int(route.delay_s or 0))
                # an earlier heads-up from the same source becomes this signal's thread
                hu = (await s.execute(select(GroupSignal).where(
                    GroupSignal.group_id == group.id, GroupSignal.kind == "HEADSUP", GroupSignal.status == "OPEN",
                    GroupSignal.symbol == symbol, GroupSignal.side == side,
                    GroupSignal.route_id == route.id).order_by(desc(GroupSignal.created_at)))).scalars().first()
                chase = None
                if entry is not None and not limit_order and not zone:
                    chase = entry * (1 + chase_pct / 100.0) if side == "BUY" else entry * (1 - chase_pct / 100.0)
                text = T.entry(symbol, side, entry, sl, tps, zone=zone, chase_limit=chase, limit_order=limit_order)
                if hu is not None:
                    hu.status = "CLOSED"
                    text = text + "\n<i>This is the one we were watching ☝️</i>"
                g = GroupSignal(group_id=group.id, route_id=route.id, key=str(key), kind="SIGNAL", symbol=symbol,
                                side=side, entry=entry if entry is not None else (sum(zone) / 2 if zone else None),
                                sl=sl, tps=tps, tps_hit=[], status="QUEUED",
                                entry_low=min(zone) if zone else None, entry_high=max(zone) if zone else None,
                                text=text, send_at=send_at, track=track, phase="pending" if pending else "live",
                                stop_now=sl, source_type=source_type)
                s.add(g)
                await s.flush()
                p = self._queue(s, group.chat_id, "signal", text, g, send_at)
                if hu is not None and hu.message_id:
                    p.reply_to = hu.message_id
                n += 1
            await s.commit()
        return n

    async def on_headsup(self, source_type: str, source_key: str, key: str, symbol: str, side: str,
                         level: float, cross: str, stop: float | None) -> int:
        try:
            n = 0
            async with self.sf() as s:
                for route, group in await self._routes(s, source_type, source_key, symbol):
                    if not route.headsups or route.lifecycle != "full":
                        continue
                    open_hu = (await s.execute(select(GroupSignal).where(
                        GroupSignal.group_id == group.id, GroupSignal.kind == "HEADSUP", GroupSignal.status == "OPEN",
                        GroupSignal.symbol == symbol, GroupSignal.side == side))).scalars().first()
                    if open_hu is not None:
                        continue
                    text = T.headsup(symbol, side, level, cross, stop)
                    send_at = _now() + timedelta(seconds=int(route.delay_s or 0))
                    g = GroupSignal(group_id=group.id, route_id=route.id, key=str(key), kind="HEADSUP", symbol=symbol,
                                    side=side, entry=level, sl=stop, tps=[], status="OPEN", text=text, send_at=send_at)
                    s.add(g)
                    await s.flush()
                    self._queue(s, group.chat_id, "headsup", text, g, send_at)
                    n += 1
                await s.commit()
            return n
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[GROUPS] on_headsup failed: {e}")
            return 0

    async def on_withdrawn(self, key: str) -> None:
        try:
            async with self.sf() as s:
                rows = (await s.execute(select(GroupSignal).where(
                    GroupSignal.key == str(key), GroupSignal.kind == "HEADSUP", GroupSignal.status == "OPEN"))).scalars().all()
                for g in rows:
                    g.status = "WITHDRAWN"
                    grp = await s.get(SignalGroup, g.group_id)
                    if grp is not None:
                        self._queue(s, grp.chat_id, "withdrawn", T.withdrawn(g.symbol, g.side), g, _now())
                await s.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[GROUPS] on_withdrawn failed: {e}")

    async def on_event(self, key: str, ev: dict[str, Any]) -> None:
        try:
            await self._on_event(str(key), ev)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[GROUPS] on_event failed: {e}")

    async def _on_event(self, key: str, ev: dict[str, Any]) -> None:
        typ = ev.get("type")
        async with self.sf() as s:
            rows = (await s.execute(select(GroupSignal).where(
                GroupSignal.key == key, GroupSignal.kind == "SIGNAL",
                GroupSignal.status.in_(("QUEUED", "OPEN"))))).scalars().all()
            for g in rows:
                grp = await s.get(SignalGroup, g.group_id)
                route = await s.get(SignalRoute, g.route_id) if g.route_id else None
                if grp is None:
                    continue
                basic = route is not None and route.lifecycle == "basic"
                text, status = None, None
                tracked = (g.track or "") == "price"
                if tracked and typ in ("tp",):
                    continue                                   # the price tracker posts the plan's own targets
                if tracked and typ in ("be", "sl_moved") and (g.source_type or "") != "channel":
                    continue                                   # the bot's own stop management is not the posted plan
                if tracked and typ == "closed":
                    px = ev.get("price")
                    exits = [x for x in (ev.get("exits") or []) if x is not None]
                    px = exits[-1] if px is None and exits else px
                    how = (ev.get("how") or "").lower()
                    if how in ("target hit", "stop hit", "trailing stop") or px is None or g.entry is None:
                        continue                               # the tracker sees targets and stops itself
                    risk = abs((g.entry or 0) - (g.sl or g.entry or 0)) or 0
                    stop = g.stop_now if g.stop_now is not None else g.sl
                    if stop is not None and risk and abs(px - stop) <= 0.15 * risk:
                        continue                               # a stop-out: the tracker posts it
                    if g.tps and ((px - g.tps[-1]) * (1 if g.side == "BUY" else -1)) >= 0:
                        continue
                    if g.phase == "pending":
                        g.status, g.closed_at = "CANCELLED", _now()
                        text, status = T.cancelled(g.symbol, "the setup was called off"), "cancelled"
                    else:
                        await self._close(s, g, float(px), early=True)
                        continue
                elif typ == "tp":
                    n = int(ev.get("n") or (len(g.tps_hit or []) + 1))
                    hit = list(g.tps_hit or [])
                    if n in hit:
                        continue
                    hit.append(n)
                    g.tps_hit = hit
                    last = bool(g.tps) and n >= len(g.tps)
                    text = T.tp_hit(n, ev.get("price"), None, move_be=(n == 1 and not last), last=last,
                                    symbol=g.symbol, side=g.side, entry_px=g.entry, key=g.key)
                    status = f"TP{n} hit" + (", all targets done" if last else ", running")
                elif typ == "be":
                    g.stop_now = g.entry
                    text, status = T.breakeven(), "SL at entry, running"
                elif typ == "sl_moved":
                    if ev.get("price") is not None:
                        g.stop_now = float(ev["price"])
                    text, status = T.stop_moved(ev.get("price"), g.symbol, g.side, g.entry), "SL moved, running"
                elif typ == "in_zone" and g.entry_low and g.entry_high:
                    text = T.in_zone(g.symbol, g.side, (g.entry_low, g.entry_high))
                elif typ == "cancelled":
                    g.status = "CANCELLED"
                    g.closed_at = _now()
                    text, status = T.cancelled(g.symbol, ev.get("why") or "entry never reached"), "cancelled"
                elif typ == "closed":
                    r = ev.get("r")
                    exits = [x for x in (ev.get("exits") or []) if x is not None]
                    if not exits and ev.get("price") is not None:
                        exits = [ev["price"]]
                    if r is None:
                        rs = [T.r_of(g.side, g.entry, g.sl, x) for x in exits]
                        rs = [x for x in rs if x is not None]
                        r = sum(rs) / len(rs) if rs else None
                    pp = [T.pips(g.symbol, g.side, g.entry, x) for x in exits]
                    pp = [x for x in pp if x is not None]
                    if g.tps_hit and g.tps:                    # rooms count the best target reached
                        best = T.pips(g.symbol, g.side, g.entry, g.tps[max(g.tps_hit) - 1])
                        pp = [best] if best is not None else pp
                    elif r is not None and not pp and g.entry is not None and g.sl is not None:
                        pp = [r * T.dist_pips(g.symbol, g.entry, g.sl)]
                    g.result_r = r
                    g.result_pips = max(pp) if pp and g.tps_hit else (sum(pp) / len(pp) if pp else None)
                    g.status = "CLOSED"
                    g.closed_at = _now()
                    text = T.closed(r, ev.get("how") or "", symbol=g.symbol, side=g.side,
                                    result_pips=g.result_pips, key=g.key)
                    status = (f"closed {T.fmt_pips(g.symbol, g.result_pips)}" if g.result_pips is not None
                              else "closed")
                if text is None:
                    continue
                if basic and typ not in ("closed", "cancelled"):
                    continue
                if g.status == "QUEUED" and typ in ("tp", "be", "sl_moved", "in_zone"):
                    pass                                   # the reply waits in the queue behind its signal
                self._queue(s, grp.chat_id, typ, text, g, max(_now(), g.send_at or _now()))
                if status:
                    self._queue(s, grp.chat_id, "edit", status, g, max(_now(), g.send_at or _now()))
                if typ == "closed" and route is not None:
                    await self._maybe_pause(s, route)
            await s.commit()

    # -- the price tracker: the posted plan followed on live quotes ---------------
    async def _close(self, s, g: GroupSignal, px: float, early: bool = False, chart: str | None = None) -> None:
        """Close a tracked signal at `px`: results in pips (the best target reached, as rooms count it,
        or the move to the exit), R kept for the admin (equal legs: hit targets at their R, the rest at px)."""
        grp = await s.get(SignalGroup, g.group_id)
        route = await s.get(SignalRoute, g.route_id) if g.route_id else None
        hit = sorted(set(g.tps_hit or []))
        n = max(1, len(g.tps or []))
        rs = [T.r_of(g.side, g.entry, g.sl, g.tps[i - 1]) for i in hit]
        rest = T.r_of(g.side, g.entry, g.sl, px)
        if rest is not None and all(x is not None for x in rs):
            g.result_r = (sum(rs) + rest * (n - len(hit))) / n
        if hit and not early:
            g.result_pips = T.pips(g.symbol, g.side, g.entry, g.tps[max(hit) - 1])
        else:
            g.result_pips = T.pips(g.symbol, g.side, g.entry, px)
            if hit and g.result_pips is not None:
                g.result_pips = max(g.result_pips, T.pips(g.symbol, g.side, g.entry, g.tps[max(hit) - 1]) or 0)
        g.status, g.closed_at = "CLOSED", _now()
        if early:
            text = (f"⚠️ Close {T.e(T.name(g.symbol))} now at {T.px(px)} "
                    f"({T.fmt_pips(g.symbol, T.pips(g.symbol, g.side, g.entry, px))}). Plan is done on this one.")
        elif hit and g.stop_now is not None and g.entry is not None and abs(px - g.entry) <= abs(g.entry - (g.sl or g.entry)) * 0.15:
            text = (f"⚪ {T.e(T.name(g.symbol))} came back to entry after TP{max(hit)}. "
                    f"{T.fmt_pips(g.symbol, g.result_pips)} secured on the closed part, the rest out at no loss.")
        else:
            text = T.closed(g.result_r, "", symbol=g.symbol, side=g.side, result_pips=g.result_pips, key=g.key)
        if grp is not None:
            self._queue(s, grp.chat_id, "closed", text, g, max(_now(), g.send_at or _now()), photo=chart)
            self._queue(s, grp.chat_id, "edit", f"closed {T.fmt_pips(g.symbol, g.result_pips)}".strip(), g,
                        max(_now(), g.send_at or _now()))
        if route is not None:
            await self._maybe_pause(s, route)

    async def track(self, quote, chart=None, now: datetime | None = None) -> int:
        """One pass over every open, price-tracked signal. `quote(symbol)` -> {"bid", "ask"} or None;
        `chart(signal)` -> a PNG path for a result post (optional). Returns how many posts it queued."""
        now = now or _now()
        posted = 0
        try:
            async with self.sf() as s:
                cfg = await S.load(s)
                be_after = int(cfg.get("signal_be_after_tp") or 0)
                expiry = float(cfg.get("pending_expiry_hours") or 0)
                rows = (await s.execute(select(GroupSignal).where(
                    GroupSignal.kind == "SIGNAL", GroupSignal.status == "OPEN", GroupSignal.track == "price"))).scalars().all()
                quotes: dict[str, Any] = {}
                for g in rows:
                    if g.entry is None or not g.message_id:
                        continue
                    if g.symbol not in quotes:
                        quotes[g.symbol] = await quote(g.symbol)
                    q = quotes[g.symbol]
                    if not q:
                        continue
                    buy = g.side == "BUY"
                    sg = 1 if buy else -1
                    out_px = float(q["bid"] if buy else q["ask"])          # where a position closes
                    in_px = float(q["ask"] if buy else q["bid"])           # where it opens
                    grp = await s.get(SignalGroup, g.group_id)
                    if grp is None:
                        continue
                    if g.phase == "pending":
                        lim = (g.entry_high if buy else g.entry_low) or g.entry
                        if (in_px - lim) * sg <= 0:
                            g.phase = "live"
                            self._queue(s, grp.chat_id, "filled",
                                        f"✅ {T.e(T.name(g.symbol))} entry filled at {T.px(in_px)}. SL and TPs as posted.",
                                        g, now)
                            self._queue(s, grp.chat_id, "edit", "entry filled, running", g, now)
                            posted += 1
                        elif g.tps and (out_px - g.tps[0]) * sg >= 0:
                            g.status, g.closed_at = "CANCELLED", now
                            self._queue(s, grp.chat_id, "cancelled",
                                        T.cancelled(g.symbol, "price hit TP1 without filling the entry"), g, now)
                            self._queue(s, grp.chat_id, "edit", "cancelled", g, now)
                            posted += 1
                        elif expiry and g.created_at and (now - g.created_at).total_seconds() > expiry * 3600:
                            g.status, g.closed_at = "CANCELLED", now
                            self._queue(s, grp.chat_id, "cancelled", T.cancelled(g.symbol, "entry never reached"), g, now)
                            self._queue(s, grp.chat_id, "edit", "cancelled", g, now)
                            posted += 1
                        continue
                    stop = g.stop_now if g.stop_now is not None else g.sl
                    if stop is not None and (out_px - stop) * sg <= 0:
                        path = await chart(g) if chart else None
                        await self._close(s, g, float(stop), chart=path)
                        posted += 1
                        continue
                    hit = list(g.tps_hit or [])
                    k = max(hit) if hit else 0
                    while g.tps and k < len(g.tps) and (out_px - g.tps[k]) * sg >= 0:
                        k += 1
                        hit.append(k)
                        last = k >= len(g.tps)
                        move_be = bool(be_after) and k == be_after and not last
                        g.tps_hit = sorted(set(hit))
                        if last:
                            path = await chart(g) if chart else None
                            self._queue(s, grp.chat_id, "tp", T.tp_hit(k, g.tps[k - 1], last=True, symbol=g.symbol,
                                                                       side=g.side, entry_px=g.entry, key=g.key), g, now)
                            await self._close(s, g, float(g.tps[k - 1]), chart=path)
                            posted += 2
                            break
                        if move_be:
                            g.stop_now = g.entry
                        self._queue(s, grp.chat_id, "tp", T.tp_hit(k, g.tps[k - 1], move_be=move_be, symbol=g.symbol,
                                                                   side=g.side, entry_px=g.entry, key=g.key), g, now)
                        self._queue(s, grp.chat_id, "edit", f"TP{k} hit, running" + (", SL at entry" if
                                    (g.stop_now == g.entry) else ""), g, now)
                        posted += 1
                await s.commit()
        except Exception as e:  # noqa: BLE001 - a bad quote never stops the bot
            logger.warning(f"[GROUPS] tracker: {e}")
        return posted

    async def _maybe_pause(self, s, route: SignalRoute) -> None:
        n = int(route.max_losing_streak or 0)
        if n <= 0:
            return
        last = (await s.execute(select(GroupSignal).where(
            GroupSignal.route_id == route.id, GroupSignal.status == "CLOSED").order_by(
            desc(GroupSignal.closed_at)).limit(n))).scalars().all()
        if len(last) >= n and all((g.result_r or 0) < -0.05 for g in last):
            route.paused_reason = f"{n} losing signals in a row"
            msg = (f"⏸ Group route paused: {route.source_type} {route.source_key}"
                   f"{' ' + route.symbol if route.symbol else ''} after {n} losses in a row. "
                   f"Resume it on the Groups page when you're ready.")
            logger.warning(f"[GROUPS] {msg}")
            if self.admin_notify is not None:
                try:
                    await self.admin_notify(msg)
                except Exception:  # noqa: BLE001
                    pass


def _same_symbol(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    norm = lambda x: T.name(x)          # "XAUUSDm", "XAUUSD", "GOLD" -> one display name
    return norm(a) == norm(b) or a.upper() == b.upper()


group_router = GroupRouter()
