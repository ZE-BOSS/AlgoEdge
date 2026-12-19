"""
backend/wickwall/engine.py - the Manual Trading loop (every 60 s).

1. Scan gold and US Tech: zones (the algorithm's, minus the ones the trader rejected, plus the trader's own) and any
   setup confirmed on the newest closed bar. Valid setups are stored and alerted once on Telegram.
2. Zone alerts: the first 15m candle that reaches one of the trader's agreed zones (at most once per zone per 2 h).
3. Trades placed on the page come as 1-3 positions, one per take-profit (TP1 trade, middle target, runner). When the
   TP1 trade closes at its target (the broker takes it), the others' stops move to breakeven + spread.
4. Journal: every gold / US Tech position on the account, from the page or opened by hand in MT5 (magic 0), gets a
   journal row with the entry rule check; when it closes, the result, the exit check, and a request for the reason
   if it was closed by hand.
5. Morning brief at the configured UTC time on weekdays: price, trend, the nearest zones and today's news.
6. VOL PLAYBOOK v2 (playbook.py) on the volatility indices you watch: a setup confirmed on the 4H candle that just
   closed is stored and alerted once, with a one-tap trade; trades taken from it get the setup's breakeven at +1R
   and its time exit (a day or a week).

Alerts follow the platform rule: concise, only when something happened. Market alerts (setups, zone reached, the
morning brief) are the same on every server, so only one server sends them: WICKWALL_ALERT_SERVER (default "live").
Journal alerts are about this server's own account and are sent by each server.
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timezone

from sqlalchemy import func, select

from backend.utils.logger import get_logger
from backend.wickwall import discipline as D
from backend.wickwall import live as L
from backend.wickwall import notify as N
from backend.wickwall import orders as O
from backend.wickwall import playbook as PB
from backend.wickwall import smc as SMC
from backend.wickwall import review as RV
from backend.wickwall import strategy as S
from backend.wickwall import tickets as TK
from backend.wickwall.core import Zone
from backend.wickwall.tg_trade import tap_trade_bot

logger = get_logger(__name__)
UTC = timezone.utc
EVERY_S = 60


def server_name() -> str:
    """This server's name (demo, live, ...), as the deploy sets it."""
    n = os.getenv("ALGOEDGE_SERVER_ROLE") or os.getenv("ALGOEDGE_INSTANCE") or ""
    if not n:
        try:
            from backend.services.signal_sync import _instance_name
            n = _instance_name()
        except Exception:
            n = ""
    return n.strip().lower()


def sends_market_alerts() -> bool:
    """Setups, zone alerts and the morning brief come from one server only. A server with no name (a dev machine)
    sends them, so local testing still sees alerts."""
    want = (os.getenv("WICKWALL_ALERT_SERVER") or "live").strip().lower()
    me = server_name()
    return not me or me == want


def _server_offset_s() -> int:
    try:
        from backend.mt5.data_fetcher import detect_server_utc_offset_hours
        return int(round(detect_server_utc_offset_hours() * 3600))
    except Exception:
        return 0


def user_zone_objects(rows) -> tuple[list, set]:
    """Stored zones -> (core Zones the event scan can use, auto ids the trader switched off)."""
    zs, rejected = [], set()
    now = int(time.time())
    for r in rows:
        if r.auto_id:
            rejected.add(r.auto_id)          # rejected, or replaced by the trader's corrected version below
        if r.status != "active":
            continue
        until = int(r.valid_until.timestamp()) if r.valid_until else now + 30 * 86400
        for side in (("S", "D") if r.side == "BOTH" else (("S",) if r.side == "SELL" else ("D",))):
            z = Zone(side, float(r.top), float(r.bottom), int(r.created_at.timestamp()) if r.created_at else now - 86400,
                     "user", int(r.id) % 10**9, 1.0)
            z.age = max(until - z.born, 3600)
            z.flip = r.side != "BOTH"
            z.maxt = 99
            zs.append(z)
    return zs, rejected


def zone_dicts(rows) -> list[dict]:
    out = []
    for r in rows:
        if r.status != "active":
            continue
        sides = ("SELL", "BUY") if r.side == "BOTH" else (r.side,)
        for sd in sides:
            out.append({"id": f"db:{r.id}", "method": "user", "method_label": "your zone", "side": sd,
                        "top": float(r.top), "bottom": float(r.bottom), "born": 0, "origin": int(r.id),
                        "expires": int(r.valid_until.timestamp()) if r.valid_until else None, "flipped": False,
                        "reactions": None})
    return out


class WickwallEngine:
    def __init__(self):
        self._task: asyncio.Task | None = None
        self.last: dict[str, dict] = {}          # symbol -> last scan summary (for the page)
        self.last_error: str | None = None
        self._zone_alerted: dict[str, float] = {}
        self._be_failed: set[int] = set()
        self._ds: dict[str, dict] = {}            # user -> today's rules state (discipline.py), refreshed each minute
        self._smc_sent: dict[str, float] = {}     # SMC ZONES alerts already sent (key -> when)
        self._started = time.time()

    def start(self):
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="wickwall")
            logger.info("[WICKWALL] engine started")

    def stop(self):
        if self._task:
            self._task.cancel()

    def status(self) -> dict:
        return {"running": bool(self._task and not self._task.done()), "last_error": self.last_error,
                "symbols": {k: {kk: v[kk] for kk in ("bar_close", "signals", "n_zones") if kk in v} for k, v in self.last.items()}}

    async def _loop(self):
        await asyncio.sleep(20)
        while True:
            try:
                await self.tick()
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as e:  # never let one bad minute stop the loop
                self.last_error = str(e)
                logger.exception(f"[WICKWALL] tick failed: {e}")
            await asyncio.sleep(EVERY_S)

    async def _users(self):
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallSettings
        async with async_session() as s:
            return list((await s.execute(select(WickwallSettings))).scalars().all())

    async def tick(self):
        users = await self._users()
        if not users:
            return
        for st in users:
            try:
                self._ds[st.user_id] = await D.state(st.user_id, D.rules(st))
            except Exception as e:
                logger.debug(f"[WICKWALL] rules state: {e}")
            for sym in S.PROFILES:
                if st.symbols and sym not in st.symbols:
                    continue
                try:
                    await self._symbol(st, sym)
                except Exception as e:
                    logger.warning(f"[WICKWALL] {sym}: {e}")
            try:
                await self._playbook(st)
            except Exception as e:
                logger.warning(f"[WICKWALL] playbook: {e}")
            try:
                await self._manage_playbook(st)
            except Exception as e:
                logger.warning(f"[WICKWALL] playbook trades: {e}")
            try:
                await self._smc(st)
            except Exception as e:
                logger.warning(f"[WICKWALL] smc zones: {e}")
            await self._journal(st)          # first, so a TP1 trade that just closed is known to _manage
            await self._manage(st)
            try:
                await self._manage_smart(st)
            except Exception as e:
                logger.warning(f"[WICKWALL] smart exits: {e}")
            try:
                await self._rules_alerts(st)
            except Exception as e:
                logger.warning(f"[WICKWALL] rules alerts: {e}")
            if sends_market_alerts():
                await self._brief_if_due(st)
            try:
                await self._review_if_due(st)
            except Exception as e:
                logger.warning(f"[WICKWALL] daily debrief: {e}")

    async def zones_for(self, user_id: str, sym: str):
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallZone
        async with async_session() as s:
            rows = list((await s.execute(select(WickwallZone).where(
                WickwallZone.user_id == user_id, WickwallZone.symbol == sym))).scalars().all())
        return rows

    async def _symbol(self, st, sym: str):
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallSignal
        rows = await self.zones_for(st.user_id, sym)
        extra, rejected = user_zone_objects(rows)
        sc = await L.scan(sym, extra_zones=extra, rejected=rejected)
        self.last[sym] = {"bar_close": sc["bar_close"], "signals": sc["signals"], "n_zones": len(sc["zones"])}
        for sig in sc["signals"]:
            async with async_session() as s:
                dup = (await s.execute(select(WickwallSignal.id).where(
                    WickwallSignal.user_id == st.user_id, WickwallSignal.symbol == sym,
                    WickwallSignal.bar_time == sc["bar_close"], WickwallSignal.side == sig["side"]))).first()
                if dup:
                    continue
                row = WickwallSignal(user_id=st.user_id, symbol=sym, bar_time=sc["bar_close"], side=sig["side"],
                                     grade=sig["grade"], valid=sig["valid"], payload=sig, alerted=False)
                s.add(row)
                await s.commit()
                if sig["valid"]:
                    await self._smart_close(st, sym, sig)      # smart exits: an opposite setup closes the trade
                token = await TK.create(st.user_id, sym, sig) if sig["valid"] else None
                if st.alerts and sig["valid"] and sends_market_alerts():
                    title, body, data = signal_card(sym, sig, self._ds.get(st.user_id))
                    if token and not data.get("skip"):
                        data["ticket"] = token
                        body += "\nTap Trade to place it at your lots."
                    carded = False
                    if token and not data.get("skip"):
                        try:
                            carded = await tap_trade_bot.send_ticket(title, body, token, sig["side"],
                                                                     TK.lot_choices(TK.saved_lots(st.ui, sym)))
                        except Exception as e:
                            logger.warning(f"[WICKWALL] tap-to-trade card: {e}")
                    await N.notify(st.user_id, "signal", title, body, "info", data, telegram=not carded)
                    row.alerted = True
                    await s.commit()
        # price reached one of the trader's zones (the "agreed" list)
        if st.alerts and sends_market_alerts():
            m15 = sc["frames"][900]
            hi, lo = float(m15.h.values[-1]), float(m15.l.values[-1])
            for z in zone_dicts(rows):
                key = f"{z['id']}:{z['side']}"
                if lo <= z["top"] and hi >= z["bottom"] and time.time() - self._zone_alerted.get(key, 0) > 7200:
                    self._zone_alerted[key] = time.time()
                    px = float(m15.c.values[-1])
                    lab = S.PROFILES.get(sym, {}).get("label") or sym
                    side_txt = {"SELL": "sell", "BUY": "buy"}.get(z["side"], "buy or sell")
                    why = D.check(self._ds[st.user_id], sym, None) if self._ds.get(st.user_id) else []
                    body = (f"Price {px:.2f} is inside your {side_txt} zone {z['bottom']:.2f}-{z['top']:.2f}.\n"
                            f"Wait for a 15m candle to close back out of the zone with a wick through it; no close, no trade.")
                    body += ("\nYour rules say no trade now: " + "; ".join(why)) if why else ("\n" + rules_line(self._ds.get(st.user_id), sym))
                    await N.notify(st.user_id, "zone", f"{lab} at your {z['side']} zone", body, "warning" if why else "info",
                                   {"symbol": sym, "zone": [z["bottom"], z["top"]], "price": px})

    # ── VOL PLAYBOOK ─────────────────────────────────────────────────────────
    @staticmethod
    def playbook_watch(st) -> list[str]:
        """The volatility indices whose VOL PLAYBOOK setups are scanned and alerted: the page's choice (ui value
        "pbAlerts"), by default every index whose setup passed the test (grade 2)."""
        vals = ((st.ui or {}).get("values") or {}) if isinstance(st.ui, dict) else {}
        w = vals.get("pbAlerts")
        if isinstance(w, list):
            return [PB.setup(x)["symbol"] for x in w if isinstance(x, str) and PB.has_setup(x)]
        return [x["symbol"] for x in PB.instruments() if x["grade"] == 2]

    async def _playbook(self, st):
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallSignal
        if not sends_market_alerts():
            return                    # setups are alerted from one server; the page scans on demand everywhere
        for sym in self.playbook_watch(st):
            try:
                res = await PB.scan(sym)
            except Exception as e:
                logger.debug(f"[WICKWALL] playbook {sym}: {e}")
                continue
            self.last[sym] = {"bar_close": res["bar_close"], "signals": [], "n_zones": len(res["zones"])}
            for sig in [x for x in res["signals"] if x["time"] == res["bar_close"]]:
                payload = PB.signal_payload(sym, res, sig)
                self.last[sym]["signals"].append(payload)
                async with async_session() as s:
                    dup = (await s.execute(select(WickwallSignal.id).where(
                        WickwallSignal.user_id == st.user_id, WickwallSignal.symbol == sym,
                        WickwallSignal.bar_time == sig["time"], WickwallSignal.side == sig["side"]))).first()
                    if dup:
                        continue
                    row = WickwallSignal(user_id=st.user_id, symbol=sym, bar_time=sig["time"], side=sig["side"],
                                         grade="PB", valid=payload["valid"], payload=payload, alerted=False)
                    s.add(row)
                    await s.commit()
                    fresh = time.time() - sig["time"] < 900          # not a candle hours old (after a restart)
                    if not (payload["valid"] and fresh and st.alerts and sends_market_alerts()):
                        continue
                    meta = {"exit_by": payload["exit_by"], "rr": sig["risk"], "entry_signal": sig["entry"],
                            "setup": payload["setup"], "signal_time": sig["time"]}
                    token = await TK.create(st.user_id, sym, payload, source="PLAYBOOK", meta=meta)
                    title, body, data = playbook_card(sym, payload, res)
                    carded = False
                    if token:
                        data["ticket"] = token
                        body += "\nTap Trade to place it at your lots."
                        try:
                            carded = await tap_trade_bot.send_ticket(title, body, token, sig["side"],
                                                                     TK.lot_choices(TK.saved_lots(st.ui, sym),
                                                                                    TK.min_lot(sym)))
                        except Exception as e:
                            logger.warning(f"[WICKWALL] playbook tap-to-trade card: {e}")
                    await N.notify(st.user_id, "signal", title, body, "info", data, telegram=not carded)
                    row.alerted = True
                    await s.commit()

    # ── SMC ZONES ────────────────────────────────────────────────────────────
    @staticmethod
    def smc_watch(st) -> list[str]:
        """The volatility indices whose SMC ZONES taps and 5m confirmations alert you: the page's choice (ui value
        "smcAlerts"), by default all of them."""
        vals = ((st.ui or {}).get("values") or {}) if isinstance(st.ui, dict) else {}
        w = vals.get("smcAlerts")
        if isinstance(w, list):
            return [x for x in w if isinstance(x, str) and SMC.has(x)]
        return list(SMC.SYMBOLS)

    async def _smc(self, st):
        """Price tapped a fresh 1H zone (watch the 5m), or the 5m confirmed it (a limit plan): one short alert each."""
        if not (st.alerts and sends_market_alerts()):
            return
        now = time.time()
        for sym in self.smc_watch(st):
            try:
                res = await SMC.scan(sym)
            except Exception as e:
                logger.debug(f"[WICKWALL] smc {sym}: {e}")
                continue
            for a in SMC.alerts(res, now):
                key = f"{st.user_id}:{a['key']}"
                if key in self._smc_sent:
                    continue
                self._smc_sent[key] = now
                if now - self._started < 180 and now - a["time"] > 180:
                    continue          # just restarted: this one was most likely sent before the restart
                title, body = SMC.alert_text(sym, a)
                data = {"symbol": sym, "strategy": "smc", "side": a["side"]}
                if a["kind"] == "tap":
                    data["zone"] = [a["zone"]["bottom"], a["zone"]["top"]]
                else:
                    data.update({k: a["setup"][k] for k in ("entry", "sl", "tp", "tp2")})
                await N.notify(st.user_id, "zone" if a["kind"] == "tap" else "signal", title, body, "info", data)
        for k in [k for k, t in self._smc_sent.items() if now - t > 2 * 86400]:
            self._smc_sent.pop(k, None)

    async def _manage_playbook(self, st):
        """Trades taken from VOL PLAYBOOK setups: breakeven at +1R where the index's setup uses it, and out when the
        setup's day / week is up (the script's time exit)."""
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallTicket
        async with async_session() as s:
            rows = list((await s.execute(select(WickwallTicket).where(
                WickwallTicket.user_id == st.user_id, WickwallTicket.source == "PLAYBOOK",
                WickwallTicket.status == "fired"))).scalars().all())
        for t in rows:
            r = dict(t.result or {})
            if not r.get("managed") or r.get("done"):
                continue
            tks = {int(x) for x in r.get("tickets") or [] if x}
            got = await O.platform_positions({t.symbol})
            if got is None:                                     # the terminal did not answer: try next minute
                continue
            pos = [p for p in got if p["ticket"] in tks]
            note = None
            if not pos:
                r["done"] = True
            elif r.get("exit_by") and time.time() >= float(r["exit_by"]):
                res = [await O.close(p["ticket"], None, comment="PLAYBOOK time exit") for p in pos]
                if all(x.get("success") for x in res):
                    r["done"], r["closed_by"] = True, "time"
                    note = (f"{t.symbol} {t.side}: the setup's {'day' if (PB.setup(t.symbol) or {}).get('hold') == 6 else 'week'} "
                            f"is up, closed at {pos[0]['price']:g} ({sum(p['profit'] for p in pos):+.2f}).")
                else:
                    fails = r.get("close_fails", 0) + 1
                    r["close_fails"] = fails
                    if fails in (1, 10):                          # say so once, and again if it keeps failing
                        err = "; ".join(str(x.get("error")) for x in res if not x.get("success"))
                        note = f"{t.symbol} {t.side}: the time exit could not close it yet ({err}); trying again every minute."
            elif r.get("be") and not r.get("be_done"):
                sgn = 1 if t.side == "BUY" else -1
                entry = float(r.get("fill") or t.entry)
                rr = float(r.get("rr") or abs(t.entry - t.sl))
                if rr > 0 and sgn * (float(pos[0]["price"]) - entry) >= rr:
                    new_sl = entry + sgn * float(r.get("cost") or 0.0)
                    oks = [await O.set_sltp(p["ticket"], new_sl, None) for p in pos]
                    if all(x.get("success") for x in oks):
                        r["be_done"] = True
                        note = f"{t.symbol} {t.side}: +1R reached, stop moved to breakeven {new_sl:g}."
            if r != (t.result or {}):
                async with async_session() as s:
                    row = await s.get(WickwallTicket, t.id)
                    if row is not None:
                        row.result = r
                        await s.commit()
            if note and st.alerts:
                await N.notify(st.user_id, "trade", "VOL PLAYBOOK trade", note, "info", {"symbol": t.symbol})

    async def _manage(self, st):
        """Runner trades: once their TP1 trade has closed at TP1 (or price is past TP1), stop to breakeven + spread.
        A TP1 trade you closed by hand does not move the runner's stop."""
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallTrade
        async with async_session() as s:
            rows = list((await s.execute(select(WickwallTrade).where(
                WickwallTrade.user_id == st.user_id, WickwallTrade.status == "OPEN", WickwallTrade.source == "platform",
                WickwallTrade.leg.in_(("runner", "tp2")), WickwallTrade.tp1_done.is_(False)))).scalars().all())
            for t in rows:
                if not t.tp1 or not t.ticket:
                    continue
                sib = None
                if t.group_id:
                    sib = (await s.execute(select(WickwallTrade).where(
                        WickwallTrade.group_id == t.group_id, WickwallTrade.leg == "tp1"))).scalars().first()
                hit = bool(sib and sib.status == "CLOSED" and sib.outcome == "TP1")
                if not hit and (sib is None or sib.status == "OPEN"):
                    tk = await L.tick(t.symbol)       # backup: price is past TP1 but the TP1 trade is still open
                    if tk:
                        px = tk["bid"] if t.side == "BUY" else tk["ask"]
                        hit = (t.side == "BUY" and px >= t.tp1) or (t.side == "SELL" and px <= t.tp1)
                if not hit:
                    continue
                prof = S.PROFILES.get(S.canonical(t.symbol) or "", {})
                be = t.entry + (prof.get("spread", 0.0) if t.side == "BUY" else -prof.get("spread", 0.0))
                mv = await O.set_sltp(int(t.ticket), be, None)
                if mv.get("success"):
                    t.tp1_done = True
                await s.commit()
                failed_before = t.ticket in self._be_failed
                if not mv.get("success"):
                    self._be_failed.add(t.ticket)
                if st.alerts and not failed_before:     # one message per runner, not one a minute while retrying
                    if mv.get("success"):
                        await N.notify(st.user_id, "trade", f"{t.symbol} {t.side}: TP1 {t.tp1:.2f} taken",
                                       f"The rest of the trade is now at breakeven ({be:.2f}): it cannot lose. Let it run to its target.",
                                       "success", {"symbol": t.symbol, "ticket": t.ticket})
                    else:
                        await N.notify(st.user_id, "trade", f"{t.symbol} {t.side}: TP1 taken, stop NOT moved",
                                       f"Could not move the stop to breakeven ({mv.get('error')}). Retrying every minute; "
                                       f"move it yourself if you can.", "error", {"symbol": t.symbol, "ticket": t.ticket})

    async def _manage_smart(self, st):
        """Smart exit, single-target trades: once price is +1R, stop to breakeven + spread (once)."""
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallTrade
        async with async_session() as s:
            rows = list((await s.execute(select(WickwallTrade).where(
                WickwallTrade.user_id == st.user_id, WickwallTrade.status == "OPEN", WickwallTrade.source == "platform",
                WickwallTrade.exit_mode == "smart", WickwallTrade.leg.is_(None), WickwallTrade.tp1_done.is_(False)))).scalars().all())
            for t in rows:
                if not t.ticket or not t.risk_price:
                    continue
                tk = await L.tick(t.symbol)
                if not tk:
                    continue
                px = tk["bid"] if t.side == "BUY" else tk["ask"]
                if not TK.smart_be_due(t.side, t.entry, t.risk_price, px):
                    continue
                prof = S.PROFILES.get(S.canonical(t.symbol) or "", {})
                be = t.entry + (prof.get("spread", 0.0) if t.side == "BUY" else -prof.get("spread", 0.0))
                mv = await O.set_sltp(int(t.ticket), be, None)
                if mv.get("success"):
                    t.tp1_done = True
                    await s.commit()
                    if st.alerts:
                        await N.notify(st.user_id, "trade", f"{t.symbol} {t.side}: +1R, stop to breakeven",
                                       f"Stop moved to {be:.2f}; the target stays at the next zone. The trade closes early if "
                                       f"the opposite setup confirms.", "success", {"symbol": t.symbol, "ticket": t.ticket})

    async def _smart_close(self, st, sym: str, sig: dict):
        """Smart exit: a confirmed setup the other way closes this market's smart trades at market."""
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallTrade
        async with async_session() as s:
            rows = list((await s.execute(select(WickwallTrade).where(
                WickwallTrade.user_id == st.user_id, WickwallTrade.status == "OPEN", WickwallTrade.source == "platform",
                WickwallTrade.symbol == sym, WickwallTrade.exit_mode == "smart"))).scalars().all())
        for t in rows:
            if not t.ticket or not TK.closes_on(t.side, sig["side"]):
                continue
            res = await O.close(int(t.ticket))
            if st.alerts:
                if res.get("success"):
                    await N.notify(st.user_id, "trade", f"{sym} {t.side} closed: opposite setup",
                                   f"A {sig['side']} setup just confirmed at {sig['entry']:.2f} ({', '.join(sig.get('confirmations') or [])}), "
                                   f"so the trade was closed at market (smart exit).", "info", {"symbol": sym, "ticket": t.ticket})
                else:
                    await N.notify(st.user_id, "trade", f"{sym} {t.side}: could not close on the opposite setup",
                                   f"{res.get('error')}. Close it yourself if you agree.", "error", {"symbol": sym, "ticket": t.ticket})

    async def _journal(self, st):
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallTrade
        syms = list(S.PROFILES)
        try:
            open_pos = [p for p in await O.positions(syms) if p["magic"] in (0, O.WICKWALL_MAGIC)]
        except Exception as e:
            logger.debug(f"[WICKWALL] positions unavailable: {e}")
            return
        off = _server_offset_s()
        open_tickets = {p["ticket"] for p in open_pos}
        async with async_session() as s:
            known = {r.ticket: r for r in (await s.execute(select(WickwallTrade).where(
                WickwallTrade.user_id == st.user_id))).scalars().all() if r.ticket}
            for p in open_pos:
                if p["ticket"] in known:
                    continue
                ts = p["time"] - off
                if p["source"] == "platform" and time.time() - ts < 120:
                    continue                     # the order route writes this one, with its group and levels
                row = WickwallTrade(user_id=st.user_id, ticket=p["ticket"], source=p["source"], symbol=p["symbol"],
                                    side=p["side"], lots=p["lots"], entry=p["entry"], sl=p["sl"] or None,
                                    tp2=p["tp"] or None, open_time=datetime.fromtimestamp(ts, UTC), status="OPEN",
                                    leg=O.COMMENT_LEG.get(p.get("comment") or ""))
                await self._review_entry(s, st.user_id, row, ts)
                s.add(row)
                await s.commit()
                if p["source"] == "mt5":
                    await self._mt5_opened(st, row, p)
            for tkt, row in known.items():
                if row.status != "OPEN" or tkt in open_tickets:
                    continue
                await self._close_row(row)
                await s.commit()
                if st.alerts:
                    await self._closed_card(st, row)

    async def _review_entry(self, s, user_id: str, row, ts: int):
        from backend.wickwall.models import WickwallTrade
        sym = S.canonical(row.symbol)
        prof = S.PROFILES[sym]
        fr = await L.frames(sym)
        zrows = await self.zones_for(user_id, sym)
        _, rejected = user_zone_objects(zrows)
        zones = [z for z in S.active_zones(fr, prof, now=ts) if f"{z['method']}:{z['origin']}" not in rejected]
        zones += zone_dicts(zrows)
        day0 = datetime.fromtimestamp(ts - ts % 86400, UTC)
        losses = (await s.execute(select(func.count(WickwallTrade.id)).where(
            WickwallTrade.user_id == user_id, WickwallTrade.symbol == row.symbol, WickwallTrade.close_time >= day0,
            WickwallTrade.r_result < 0))).scalar_one()
        checks, info = RV.entry_checks(fr, prof, row.side, ts, row.entry, row.sl or 0.0, zones, int(losses))
        row.checks, row.grade, row.zone, row.confirmations = checks, info["grade"], info["zone"], info["confirmations"]
        row.rules_followed = all(c["ok"] is not False for c in checks)
        if row.sl:
            sgn = 1 if row.side == "BUY" else -1
            row.risk_price = sgn * (row.entry - row.sl)
            if row.risk_price > 0 and row.tp1 is None:
                row.tp1 = row.entry + sgn * prof["p1"] * (row.risk_price + prof["spread"] / 2)

    async def _close_row(self, row):
        try:
            import MetaTrader5 as mt5

            from backend.mt5.executor import run_mt5
            deals = await run_mt5(mt5.history_deals_get, position=int(row.ticket)) or []
        except Exception:
            deals = []
        off = _server_offset_s()
        outs = [d for d in deals if getattr(d, "entry", 0) in (1, 3)]
        if outs:
            last = max(outs, key=lambda d: d.time)
            row.exit_price = float(last.price)
            row.close_time = datetime.fromtimestamp(int(last.time) - off, UTC)
            row.pnl = float(sum(d.profit + getattr(d, "commission", 0) + getattr(d, "swap", 0) for d in deals))
            vol_out = sum(float(d.volume) for d in outs) or 1.0
            avg_exit = sum(float(d.price) * float(d.volume) for d in outs) / vol_out
        else:
            row.close_time = datetime.now(UTC)
            avg_exit = row.exit_price or row.entry
        sgn = 1 if row.side == "BUY" else -1
        if row.risk_price and row.risk_price > 0:
            row.r_result = round(sgn * (avg_exit - row.entry) / row.risk_price, 2)
        row.status = "CLOSED"
        try:
            fr = await L.frames(S.canonical(row.symbol))
            checks, outcome = RV.exit_checks(fr, row.side, row.entry, row.sl or 0.0, row.tp1, row.tp2,
                                             int(row.open_time.timestamp()), int(row.close_time.timestamp()),
                                             float(row.exit_price or avg_exit), bool(row.tp1_done), leg=row.leg,
                                             target_name=target_name(row.leg, row.n_tps))
            row.exit_review, row.outcome = checks, outcome
        except Exception as e:
            row.outcome = row.outcome or "CLOSED"
            logger.debug(f"[WICKWALL] exit review failed: {e}")

    async def brief(self, user_id: str) -> dict:
        from backend.news import calendar
        now = datetime.now(UTC)
        out = {"time": now.isoformat(), "symbols": [], "news": []}
        try:
            ev = await calendar.upcoming(days=2)
            for e in ev:
                t = datetime.fromisoformat(str(e.get("time"))).astimezone(UTC)
                if t.date() == now.date():
                    out["news"].append({"title": e.get("title"), "time": t.isoformat(), "kind": e.get("kind")})
        except Exception as e:
            out["news_error"] = str(e)
        for sym, prof in S.PROFILES.items():
            try:
                fr = await L.frames(sym)
                rows = await self.zones_for(user_id, sym)
                _, rejected = user_zone_objects(rows)
                zones = [z for z in S.active_zones(fr, prof) if f"{z['method']}:{z['origin']}" not in rejected]
                zones += zone_dicts(rows)
                d1 = fr[86400]
                ema = d1.c.ewm(span=20).mean().values[-1]
                px = float(fr[300].c.values[-1])
                above = sorted([z for z in zones if z["bottom"] > px], key=lambda z: z["bottom"])[:3]
                below = sorted([z for z in zones if z["top"] < px], key=lambda z: -z["top"])[:3]
                inside = [z for z in zones if z["bottom"] <= px <= z["top"]]
                out["symbols"].append({"symbol": sym, "label": prof["label"], "price": px,
                                       "trend": "up" if d1.c.values[-1] > ema else "down",
                                       "above": above, "below": below, "inside": inside,
                                       "your_zones": len([r for r in rows if r.status == "active" and r.origin == "user"]),
                                       "rejected": len(rejected)})
            except Exception as e:
                out["symbols"].append({"symbol": sym, "error": str(e)})
        return out

    async def _review_if_due(self, st):
        """After the close on a weekday with trades on this server: Claude writes the day's debrief, Telegram says so."""
        from backend.wickwall import debrief as DB
        now = datetime.now(UTC)
        if now.weekday() >= 5:
            return
        hh, mm = (st.review_utc or DB.REVIEW_UTC).split(":")
        day = now.date().isoformat()
        if (now.hour, now.minute) < (int(hh), int(mm)) or st.last_review == day:
            return
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallSettings
        async with async_session() as s:                 # mark first: one attempt a day, even if Claude fails
            row = await s.get(WickwallSettings, st.user_id)
            row.last_review = day
            await s.commit()
        st.last_review = day
        if not await DB.day_rows(st.user_id, day):
            return
        out = await DB.write(st.user_id, day)
        sm = out["summary"]
        if st.alerts:
            await N.notify(st.user_id, "debrief", f"Daily debrief {day} is ready",
                           f"{sm['orders']} trade(s): {sm['wins']} won, {sm['losses']} lost, "
                           f"{'+' if sm['total_r'] >= 0 else ''}{sm['total_r']}R. Read it and add your own notes on the "
                           f"Manual Trading page (Daily debrief).", "info", {"day": day})

    async def _mt5_opened(self, st, row, p):
        """A trade opened in MT5: log it, and say plainly when it broke today's rules (and close it if he chose that)."""
        ds = self._ds.get(st.user_id)
        others = None
        if ds:                      # the state was taken before this trade: judge it against what was already there
            others = D.check(ds, row.symbol, row.side)
        lab = S.PROFILES.get(S.canonical(row.symbol) or "", {}).get("label") or row.symbol
        miss = [c["rule"] for c in (row.checks or []) if c.get("ok") is False]
        lines = [f"{row.side} {row.lots} @ {row.entry:.2f}" + (f", stop {row.sl:.2f}" if row.sl else ", NO STOP LOSS")]
        if miss:
            lines.append("Rules missed: " + ", ".join(miss))
        level = "info"
        if not row.sl:
            level = "warning"
        if others:
            level = "error"
            lines.append("Opened while your rules say stop: " + "; ".join(others))
            if D.rules(st).get("enforce_mt5"):
                res = await O.close(int(row.ticket), comment="WICKWALL rules")
                lines.append("Closed by your rule (hard stop is on)." if res.get("success")
                             else f"Tried to close it (hard stop is on) but could not: {res.get('error')}")
        else:
            lines.append(rules_line(ds, row.symbol))
        lines.append("Write why you took it in the Journal.")
        if st.alerts:
            await N.notify(st.user_id, "journal", f"MT5 trade logged: {lab} {row.side}", "\n".join(lines), level,
                           {"symbol": row.symbol, "side": row.side, "ticket": row.ticket, "rules_broken": others or []})

    async def _closed_card(self, st, row):
        r = row.r_result
        won = (r or 0) > 0.05 or (r is None and (row.pnl or 0) > 0)
        lost = (r is not None and r < -0.05) or (r is None and (row.pnl or 0) < 0)
        lab = S.PROFILES.get(S.canonical(row.symbol) or "", {}).get("label") or row.symbol
        res = (f"{'+' if (r or 0) >= 0 else ''}{r:.2f}R, " if r is not None else "") + (
            f"{'+' if (row.pnl or 0) >= 0 else '-'}${abs(row.pnl or 0):.2f}")
        lines = [f"{row.outcome or 'closed'}: {res}"]
        if row.outcome == "HAND" and not row.exit_reason:
            lines.append("Closed by hand: write why you exited in the Journal.")
        try:
            ds = await D.state(st.user_id, D.rules(st))
            self._ds[st.user_id] = ds
            t = ds["totals"]
            lines.append(f"Today: {t['trades']} trade(s), {t['losses']} loss(es), {'+' if t['r'] >= 0 else ''}{t['r']:.1f}R.")
            if lost and ds["rules"]["cooldown_min"]:
                lines.append(f"Take {ds['rules']['cooldown_min']} minutes away from the screen before the next trade.")
        except Exception as e:
            logger.debug(f"[WICKWALL] rules state: {e}")
        await N.notify(st.user_id, "trade", f"{lab} {row.side} closed", "\n".join(lines),
                       "success" if won else "error" if lost else "info",
                       {"symbol": row.symbol, "ticket": row.ticket, "r": r, "pnl": row.pnl})

    async def _rules_alerts(self, st):
        """One message the first time each limit is reached today: a market done, the day done, a cooling-off."""
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallSettings
        ds = self._ds.get(st.user_id)
        if not ds or not st.alerts:
            return
        sent = st.rules_alerted or {}
        keys = set(sent.get("keys", [])) if sent.get("day") == ds["day"] else set()
        new = []
        if ds["day_locks"] and "day" not in keys:
            new.append(("day", "Trading day stopped", "; ".join(ds["day_locks"]) +
                        ".\nYour rules say you are done for today. Close the platform and write your notes in the Daily debrief."))
        for sym, m in ds["markets"].items():
            lab = S.PROFILES.get(sym, {}).get("label") or sym
            if m["locks"] and f"m:{sym}" not in keys:
                new.append((f"m:{sym}", f"{lab} is done for today", "; ".join(m["locks"]) + "."))
            if m["cooldown_until"] and f"c:{sym}:{m['cooldown_until']}" not in keys:
                new.append((f"c:{sym}:{m['cooldown_until']}", f"Cooling off: {lab}",
                            f"A loss just closed. No new trade until {N.local(m['cooldown_until'])}. Step away from the screen; "
                            f"the next setup will still be there."))
        if not new:
            return
        for k, title, body in new:
            await N.notify(st.user_id, "rules", title, body, "warning", {"key": k})
            keys.add(k)
        async with async_session() as s:
            row = await s.get(WickwallSettings, st.user_id)
            row.rules_alerted = {"day": ds["day"], "keys": sorted(keys)}
            await s.commit()
        st.rules_alerted = {"day": ds["day"], "keys": sorted(keys)}

    async def _brief_if_due(self, st):
        now = datetime.now(UTC)
        if now.weekday() >= 5:
            return
        hh, mm = (st.brief_utc or "06:30").split(":")
        if (now.hour, now.minute) < (int(hh), int(mm)) or st.last_brief == now.date().isoformat():
            return
        from backend.data.database import async_session
        from backend.wickwall.models import WickwallSettings
        b = await self.brief(st.user_id)
        async with async_session() as s:
            row = await s.get(WickwallSettings, st.user_id)
            row.brief = b
            row.last_brief = now.date().isoformat()
            await s.commit()
        lines = brief_message(b).split("\n")
        await N.notify(st.user_id, "brief", "Morning brief", "\n".join(lines[1:]), "info")


def _score(checks) -> str:
    if not checks:
        return "not judged"
    ok = sum(1 for c in checks if c["ok"] is True)
    bad = [c["rule"] for c in checks if c["ok"] is False]
    return f"{ok}/{len(checks)} rules met" + (f"; missed: {', '.join(bad)}" if bad else "")


def signal_message(sym: str, sig: dict) -> str:
    return (f"*WICKWALL {sig['grade']}* {sym} *{sig['side']}* at {sig['entry']:.2f}\n"
            f"Zone: {sig['zone']['method_label']} {sig['zone']['bottom']:.2f}-{sig['zone']['top']:.2f}\n"
            f"Seen: {', '.join(sig['confirmations'])}\n"
            f"SL {sig['sl']:.2f} | TP1 {sig['tp1']:.2f} | TP2 {sig['tp2']:.2f} ({sig['tp2_r']}R)")


def rules_line(ds: dict | None, sym: str) -> str:
    """'Rules today: Gold 1/3 trades, 0/2 losses; day 2/5, +0.4R.'"""
    if not ds:
        return ""
    m = ds["markets"].get(S.canonical(sym) or sym) or {"trades": 0, "losses": 0}
    r, t = ds["rules"], ds["totals"]
    lab = S.PROFILES.get(S.canonical(sym) or "", {}).get("label") or sym
    return (f"Rules today: {lab} {m['trades']}/{r['max_trades_market']} trades, {m['losses']}/{r['max_losses_market']} losses; "
            f"day {t['trades']}/{r['max_trades_day']} trades, {'+' if t['r'] >= 0 else ''}{t['r']:.1f}R.")


def signal_card(sym: str, sig: dict, ds: dict | None) -> tuple[str, str, dict]:
    """A setup alert with what to do and whether today's rules allow it."""
    lab = S.PROFILES.get(sym, {}).get("label") or sym
    d = 2 if sym == "XAUUSD" else 1
    risk = abs(sig["entry"] - sig["sl"])
    lines = [f"Entry about {sig['entry']:.{d}f}, stop {sig['sl']:.{d}f} ({risk:.{d}f} away)",
             f"TP1 {sig['tp1']:.{d}f}, then breakeven; target {sig['tp2']:.{d}f} ({sig['tp2_r']}R)",
             f"Zone: {sig['zone']['method_label']} {sig['zone']['bottom']:.{d}f}-{sig['zone']['top']:.{d}f}",
             f"Seen: {', '.join(sig['confirmations'])}"]
    why = D.check(ds, sym, sig["side"]) if ds else []
    if why:
        lines.append("Your rules say SKIP it: " + "; ".join(why))
    else:
        lines.append(rules_line(ds, sym))
        lines.append("Place it from the Manual Trading page so the stop and targets go on with it.")
    return (f"WICKWALL {sig['grade']}: {lab} {sig['side']}", "\n".join(lines),
            {"symbol": sym, "side": sig["side"], "entry": sig["entry"], "sl": sig["sl"], "tp1": sig["tp1"],
             "tp2": sig["tp2"], "grade": sig["grade"], "skip": why})


def playbook_card(sym: str, sig: dict, res: dict) -> tuple[str, str, dict]:
    """A VOL PLAYBOOK setup alert: levels, the setup, when it ends."""
    from datetime import datetime as _dt
    f = PB.fmt_price
    st = res["setup"]
    risk = abs(sig["entry"] - sig["sl"])
    end = _dt.fromtimestamp(sig["exit_by"], UTC).strftime("%a %d %b %H:%M UTC")
    lines = [f"Entry about {f(sig['entry'])}, stop {f(sig['sl'])} ({f(risk)} away)",
             f"Target {f(sig['tp1'])}" + (f" ({st['tp_r']:g}R)" if st["tp_r"] > 0 else " (next zone)"),
             f"Setup: {st['name']}",
             f"Out by {end} if neither is hit" + ("; breakeven at +1R" if st["be"] else ""),
             f"Direction now: {res['direction']} · {st['grade_note']}",
             "4H candle just closed. An area to act on with a stop, not a certainty."]
    return (f"VOL PLAYBOOK: {sym} {sig['side']}", "\n".join(lines),
            {"symbol": sym, "side": sig["side"], "entry": sig["entry"], "sl": sig["sl"], "tp1": sig["tp1"],
             "tp2": sig["tp2"], "grade": "PB", "skip": [], "strategy": "playbook"})


def brief_message(b: dict) -> str:
    lines = ["*WICKWALL morning brief*"]
    for s in b["symbols"]:
        if s.get("error"):
            lines.append(f"{s['symbol']}: no data ({s['error'][:60]})")
            continue
        zl = lambda zs: ", ".join(f"{z['bottom']:.2f}-{z['top']:.2f}" for z in zs) or "none near"
        lines.append(f"*{s['label']}* {s['price']:.2f}, daily trend {s['trend']}")
        lines.append(f"  sell zones above: {zl(s['above'])}")
        lines.append(f"  buy zones below: {zl(s['below'])}")
    if b.get("news"):
        lines.append("High-impact news today (UTC): " + "; ".join(
            f"{str(n['time'])[11:16]} {n['title']}" for n in b["news"]))
    else:
        lines.append("No high-impact USD news today.")
    lines.append("Mark your zones on the Manual Trading page and I'll check them against the rules.")
    return "\n".join(lines)


def target_name(leg: str | None, n_tps: int | None) -> str:
    """What reaching this trade's own target is called in the journal."""
    if leg == "tp2":
        return "TP2"
    if leg == "runner":
        return "TP3" if (n_tps or 2) >= 3 else "TP2"
    return "TP" if leg is None and n_tps == 1 else "TP2"


async def _send(text: str):
    try:
        from backend.services.telegram import telegram_service
        if telegram_service.configured:
            await telegram_service.send_message(text)
    except Exception as e:
        logger.debug(f"[WICKWALL] telegram: {e}")


wickwall_engine = WickwallEngine()
