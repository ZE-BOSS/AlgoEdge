"""
backend/wickwall/tg_trade.py - tap-to-trade on Telegram: the setup card comes with lot buttons.

    [ BUY 0.05 ] [ BUY 0.10 ] [ BUY 0.20 ]      your usual lots for that market (kept on the Manual Trading page), half, double
    [ Other lots ] [ Skip ]

A lot button asks once more ("Confirm BUY 0.10 Gold at market?") before anything is sent; "Other lots" asks you to
reply with a number. Only the chats configured for the alerts bot can use the buttons, a ticket fires once, and the
order goes through the same checks as the Manual Trading page (tickets.fire -> place_order): today's rules, the stop,
the targets, the journal. VOL PLAYBOOK cards (volatility indices) place the setup's own stop and target after the day's
rules, one trade per index and the index's minimum lot (tickets.playbook_block); they are not journaled.

Runs on the server that sends market alerts (engine.sends_market_alerts), with the alerts bot's token, by long-polling
getUpdates. It stays off when that token is the group bot's (GROUP_BOT_TOKEN) - one bot can only have one reader - or
when WICKWALL_TG_TRADE=0.
"""
from __future__ import annotations

import asyncio
import html
import os
import re
import time

from backend.utils.logger import get_logger

logger = get_logger(__name__)

NUM = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(?:lots?)?\s*$", re.I)
PENDING_S = 300
LABEL = {"XAUUSD": "Gold", "US Tech 100": "US Tech 100"}
EXIT_TXT = {"playbook": "the setup's stop and target; breakeven at +1R and the time exit where the index's setup uses them",
            "plan": "your take-profit plan, breakeven after TP1",
            "smart": "one target at the next zone, breakeven at +1R, out on the next opposite setup",
            "zone": "one target at the next zone"}


def parse(data: str) -> tuple[str, str, float | None] | None:
    """'tt|TOKEN|0.1' -> ('tt', 'TOKEN', 0.1); 'tx|TOKEN' -> ('tx', 'TOKEN', None)."""
    parts = (data or "").split("|")
    if len(parts) < 2 or parts[0] not in ("tt", "tc", "to", "tx", "tn"):
        return None
    lots = None
    if len(parts) >= 3:
        try:
            lots = float(parts[2])
        except ValueError:
            return None
        if lots <= 0 or lots > 100:
            return None
    return parts[0], parts[1], lots


def parse_lots(text: str) -> float | None:
    m = NUM.match(text or "")
    if not m:
        return None
    v = float(m.group(1).replace(",", "."))
    return v if 0 < v <= 100 else None


def ticket_buttons(token: str, side: str, choices: list[float]) -> list[list[dict]]:
    return [[{"text": f"{side} {c:g}", "callback_data": f"tt|{token}|{c:g}"} for c in choices],
            [{"text": "Other lots", "callback_data": f"to|{token}"}, {"text": "Skip", "callback_data": f"tx|{token}"}]]


def confirm_buttons(token: str, lots: float) -> list[list[dict]]:
    return [[{"text": f"✅ Confirm {lots:g} lots", "callback_data": f"tc|{token}|{lots:g}"},
             {"text": "✖ Cancel", "callback_data": f"tn|{token}"}]]


class TapTradeBot:
    def __init__(self):
        self.api = None
        self._task: asyncio.Task | None = None
        self.offset: int | None = None
        self.pending: dict[str, tuple[str, float]] = {}    # chat id -> (token, since) waiting for a typed lot size
        self.last_error: str | None = None

    def enabled(self) -> bool:
        from backend.services.telegram import telegram_service
        if os.getenv("WICKWALL_TG_TRADE", "1") == "0" or not telegram_service.configured:
            return False
        return telegram_service.bot_token != os.getenv("GROUP_BOT_TOKEN", "").strip()

    def _bot(self):
        from backend.groups.botapi import BotAPI
        from backend.services.telegram import telegram_service
        if self.api is None or self.api.token != telegram_service.bot_token:
            self.api = BotAPI(token=telegram_service.bot_token)
        return self.api

    def start(self):
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="wickwall-tg-trade")

    def stop(self):
        if self._task:
            self._task.cancel()

    def _allowed(self, chat_id) -> bool:
        from backend.services.telegram import telegram_service
        return str(chat_id) in telegram_service.chat_ids

    async def send_ticket(self, title: str, body: str, token: str, side: str, choices: list[float]) -> bool:
        """The setup card with lot buttons, to every alerts chat. False if it could not be sent (caller falls back)."""
        from backend.services.telegram import telegram_service
        if not self.enabled():
            return False
        text = f"<b>{html.escape(title)}</b>\n{html.escape(body)}\n\nTap a lot size to place it now (asks to confirm)."
        sent = False
        for cid in telegram_service.chat_ids:
            try:
                await self._bot().send(int(cid), text, buttons=ticket_buttons(token, side, choices))
                sent = True
            except Exception as e:
                self.last_error = str(e)
                logger.warning(f"[WICKWALL] tap-to-trade card to {cid}: {e}")
        return sent

    async def _loop(self):
        await asyncio.sleep(15)
        while True:
            try:
                if not self.enabled():
                    await asyncio.sleep(60)
                    continue
                ups = await self._bot().get_updates(self.offset, timeout=40)
                for u in ups:
                    self.offset = int(u["update_id"]) + 1
                    try:
                        await self.on_update(u)
                    except Exception as e:
                        logger.warning(f"[WICKWALL] tap-to-trade update: {e}")
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.last_error = str(e)
                logger.debug(f"[WICKWALL] tap-to-trade poll: {e}")
                await asyncio.sleep(10)

    async def on_update(self, u: dict) -> None:
        if "callback_query" in u:
            await self.on_callback(u["callback_query"])
        elif "message" in u:
            await self.on_message(u["message"])

    async def _describe(self, token: str):
        from backend.wickwall import tickets as TK
        t = await TK.get(token)
        if not t:
            return None, None
        exit_mode, _ = TK.default_exit(t.symbol)
        return t, exit_mode

    async def on_callback(self, cq: dict) -> None:
        from backend.wickwall import tickets as TK
        msg = cq.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        api = self._bot()
        if not self._allowed(chat_id):
            await api.answer_callback(cq["id"], "Not allowed from this chat.")
            return
        p = parse(cq.get("data", ""))
        if not p:
            await api.answer_callback(cq["id"])
            return
        act, token, lots = p
        t, exit_mode = await self._describe(token)
        if not t:
            await api.answer_callback(cq["id"], "That setup is gone.")
            return
        lab = LABEL.get(t.symbol, t.symbol)
        if act == "tx":
            await TK.skip(token)
            await api.answer_callback(cq["id"], "Skipped")
            await api.edit(chat_id, msg["message_id"], f"{html.escape(msg.get('text') or '')}\n\n<i>Skipped.</i>", buttons=[])
        elif act == "to":
            self.pending[str(chat_id)] = (token, time.time())
            await api.answer_callback(cq["id"])
            await api.send(int(chat_id), f"How many lots for {lab} {t.side}? Reply with a number, e.g. 0.15")
        elif act == "tn":
            await api.answer_callback(cq["id"], "Cancelled")
            await api.edit(chat_id, msg["message_id"], html.escape(msg.get("text") or ""),
                           buttons=ticket_buttons(token, t.side, TK.lot_choices(await TK.user_lots(t.user_id, t.symbol),
                                                                                TK.min_lot(t.symbol))))
        elif act == "tt":
            await api.answer_callback(cq["id"])
            await api.edit(chat_id, msg["message_id"],
                           f"Confirm <b>{t.side} {lots:g} lots {html.escape(lab)}</b> at market?\n"
                           f"Stop {t.sl:g}. Exit: {EXIT_TXT.get(exit_mode, exit_mode)}.",
                           buttons=confirm_buttons(token, lots))
        elif act == "tc":
            await api.answer_callback(cq["id"], "Placing...")
            res = await TK.fire(token, lots, via="telegram")
            await api.edit(chat_id, msg["message_id"], self.result_text(t, lab, lots, res), buttons=[])

    async def on_message(self, m: dict) -> None:
        chat_id = str((m.get("chat") or {}).get("id"))
        if chat_id not in self.pending or not self._allowed(chat_id):
            return
        token, since = self.pending[chat_id]
        if time.time() - since > PENDING_S:
            self.pending.pop(chat_id, None)
            return
        lots = parse_lots(m.get("text", ""))
        if lots is None:
            await self._bot().send(int(chat_id), "Send just the number of lots, e.g. 0.15")
            return
        self.pending.pop(chat_id, None)
        t, exit_mode = await self._describe(token)
        if not t:
            return
        lab = LABEL.get(t.symbol, t.symbol)
        await self._bot().send(int(chat_id), f"Confirm <b>{t.side} {lots:g} lots {html.escape(lab)}</b> at market?\n"
                                             f"Stop {t.sl:g}. Exit: {EXIT_TXT.get(exit_mode, exit_mode)}.",
                               buttons=confirm_buttons(token, lots))

    @staticmethod
    def result_text(t, lab: str, lots: float, res: dict) -> str:
        if not res.get("ok"):
            return f"❌ Not placed: {html.escape(str(res.get('error')))}"
        tickets = ", ".join(str(x) for x in (res.get("tickets") or []) if x)
        warn = "; ".join(res.get("warnings") or [])
        return (f"✅ <b>{t.side} {lots:g} lots {html.escape(lab)}</b> placed (#{tickets}).\n"
                f"Exit: {EXIT_TXT.get(res.get('exit_mode'), res.get('exit_mode'))}." + (f"\n⚠️ {html.escape(warn)}" if warn else ""))


tap_trade_bot = TapTradeBot()
