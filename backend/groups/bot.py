"""
backend/groups/bot.py

The group bot: one Telegram bot (GROUP_BOT_TOKEN) that runs the General, VIP
and VVIP channels. Runs only on the instance that has the token set.

Loops
  updates      long-polls getUpdates: groups the bot is added to, admin
               commands, the VIP join chat, moderation and FAQ answers in
               groups, approve / skip buttons.
  outbox       sends queued posts in order, threading replies under their
               signal's first post and editing its status line.
  scheduler    morning / midday / summary / weekly / education posts at the
               configured local times; LLM posts become drafts for the admin
               unless approval is "auto" for that kind.
  maintenance  membership expiry and the admin's content alerts (video scripts
               after a big win, a loss streak, the weekly recap).

Admins: Telegram user ids in settings.admin_ids (or GROUP_ADMIN_IDS). An admin
links their Telegram account by sending the bot "/claim <code>", the code
shown on the admin Groups page.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import desc, select

from backend.groups import settings as S
from backend.groups import templates as T
from backend.groups import writer as W
from backend.groups.botapi import BotAPI, BotAPIError
from backend.groups.models import BotKV, GroupMember, GroupPost, GroupSignal, LLMDraft, SignalGroup
from backend.groups.router import group_router
from backend.utils.logger import get_logger

logger = get_logger(__name__)

LINK_RE = re.compile(r"(https?://|www\.|t\.me/|telegram\.me/|wa\.me/|bit\.ly/)", re.I)
PHONE_RE = re.compile(r"(?<!\d)\+?\d[\d\s-]{9,}\d(?!\d)")
DM_RE = re.compile(r"\b(dm me|inbox me|message me|whatsapp|text me|contact me on)\b", re.I)
MONEY_RE = re.compile(r"\b(pay(ment)?|refund|withdraw\w*|deposit\w*|invest\w*|account manag\w*|my money|subscription|renew\w*)\b", re.I)


def _now() -> datetime:
    return datetime.utcnow()


def claim_code(token: str) -> str:
    """The code an admin sends the bot to link their Telegram account."""
    return hashlib.sha256(("claim:" + (token or "")).encode()).hexdigest()[:8].upper()


class GroupBot:
    def __init__(self, api: BotAPI | None = None, session_factory=None):
        self.api = api or BotAPI()
        self._sf = session_factory
        self.tasks: list[asyncio.Task] = []
        self.running = False
        self.username = ""
        self.bot_id = 0
        self.last_error = ""
        self._admin_cache: dict[tuple[int, int], tuple[bool, float]] = {}
        self._strikes: dict[tuple[int, int], int] = {}

    @property
    def sf(self):
        if self._sf is None:
            from backend.data.database import async_session
            return async_session
        return self._sf

    @property
    def enabled(self) -> bool:
        return self.api.configured and os.getenv("ALGOEDGE_AUDIT") != "1"

    # ── lifecycle ─────────────────────────────────────────────────────────────
    async def start(self) -> None:
        if not self.enabled or self.running:
            return
        self.running = True
        group_router.admin_notify = self.notify_admins
        self.tasks = [asyncio.create_task(self._guard(n, f)) for n, f in (
            ("updates", self._updates_loop), ("outbox", self._outbox_loop),
            ("scheduler", self._scheduler_loop), ("maintenance", self._maintenance_loop),
            ("vvip", self._vvip_loop), ("usdt", self._usdt_loop), ("tracker", self._tracker_loop))]
        logger.info("[GROUPBOT] started")

    async def stop(self) -> None:
        self.running = False
        for t in self.tasks:
            t.cancel()
        self.tasks = []
        await self.api.close()

    async def _guard(self, name: str, fn) -> None:
        delay = 5
        while self.running:
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.last_error = f"{name}: {type(e).__name__}: {e}"
                logger.warning(f"[GROUPBOT] {self.last_error}")
                await asyncio.sleep(delay)
                delay = min(delay * 2, 120)

    async def _kv(self, s, key: str, value: str | None = None) -> str:
        row = await s.get(BotKV, key)
        if value is None:
            return row.value if row else ""
        if row is None:
            s.add(BotKV(key=key, value=value))
        else:
            row.value = value
        return value

    # ── admins ────────────────────────────────────────────────────────────────
    async def notify_admins(self, text: str, buttons: list | None = None, photo: str | None = None) -> list[int]:
        """DM every linked admin; also the existing alerts bot, so nothing is
        missed before an admin has claimed the group bot. Returns message ids."""
        ids = []
        async with self.sf() as s:
            cfg = await S.load(s)
        for uid in cfg.get("admin_ids") or []:
            try:
                if photo and os.path.exists(photo):
                    m = await self.api.send_photo(uid, photo, text, buttons=buttons)
                else:
                    m = await self.api.send(uid, text, buttons=buttons)
                ids.append(m.get("message_id"))
            except BotAPIError as e:
                logger.info(f"[GROUPBOT] admin {uid} not reachable: {e.description}")
        if not ids:
            try:
                from backend.services.telegram import telegram_service
                plain = re.sub(r"<[^>]+>", "", text)
                await telegram_service.send_message(telegram_service.escape_markdown(plain))
            except Exception:  # noqa: BLE001
                pass
        return ids

    async def _is_admin_user(self, uid: int) -> bool:
        async with self.sf() as s:
            cfg = await S.load(s)
        return int(uid) in set(cfg.get("admin_ids") or [])

    async def _is_chat_admin(self, chat_id: int, uid: int) -> bool:
        k = (chat_id, uid)
        hit = self._admin_cache.get(k)
        loop_t = asyncio.get_event_loop().time()
        if hit and loop_t - hit[1] < 600:
            return hit[0]
        try:
            m = await self.api.chat_member(chat_id, uid)
            ok = m.get("status") in ("administrator", "creator")
        except BotAPIError:
            ok = False
        ok = ok or await self._is_admin_user(uid)
        self._admin_cache[k] = (ok, loop_t)
        return ok

    # ── updates ───────────────────────────────────────────────────────────────
    async def _updates_loop(self) -> None:
        if not self.bot_id:
            me = await self.api.get_me()
            self.bot_id, self.username = int(me["id"]), me.get("username", "")
            logger.info(f"[GROUPBOT] logged in as @{self.username}")
        async with self.sf() as s:
            off = await self._kv(s, "offset")
        offset = int(off) if off else None
        while self.running:
            ups = await self.api.get_updates(offset, timeout=50)
            for u in ups:
                offset = int(u["update_id"]) + 1
                try:
                    await self.handle_update(u)
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"[GROUPBOT] update {u.get('update_id')} failed: {e}")
            if ups:
                async with self.sf() as s:
                    await self._kv(s, "offset", str(offset))
                    await s.commit()

    async def handle_update(self, u: dict) -> None:
        if "my_chat_member" in u:
            await self.on_my_chat_member(u["my_chat_member"])
        elif "callback_query" in u:
            await self.on_callback(u["callback_query"])
        elif "message" in u:
            m = u["message"]
            if m.get("chat", {}).get("type") == "private":
                await self.on_private(m)
            else:
                await self.on_group_message(m)

    async def on_my_chat_member(self, ev: dict) -> None:
        chat = ev.get("chat") or {}
        new = ev.get("new_chat_member") or {}
        status = new.get("status", "")
        async with self.sf() as s:
            g = (await s.execute(select(SignalGroup).where(SignalGroup.chat_id == int(chat["id"])))).scalars().first()
            if g is None:
                g = SignalGroup(chat_id=int(chat["id"]))
                s.add(g)
            g.title = chat.get("title") or g.title or ""
            g.chat_type = chat.get("type", "")
            g.bot_status = status
            is_admin = status == "administrator"
            g.can_post = is_admin and (new.get("can_post_messages", True) if g.chat_type == "channel" else True)
            g.can_invite = is_admin and bool(new.get("can_invite_users"))
            g.can_delete = is_admin and bool(new.get("can_delete_messages"))
            if status in ("left", "kicked"):
                g.posting = False
            await s.commit()
            gid, title, tier = g.id, g.title, g.tier
        missing = [n for n, ok in (("post", g.can_post), ("invite users", g.can_invite), ("delete messages", g.can_delete)) if not ok]
        if status in ("left", "kicked"):
            await self.notify_admins(f"⚠️ The group bot was removed from <b>{T.e(title)}</b>. Posting there is off.")
        else:
            await self.notify_admins(
                f"🤖 Group bot is now <b>{T.e(status)}</b> in <b>{T.e(title)}</b> (id {chat['id']})."
                + (f"\nMissing rights: {', '.join(missing)}." if missing else "")
                + ("" if tier else "\nSet its tier (General / VIP / VVIP) and switch posting on, on the Groups page."))

    async def on_callback(self, cq: dict) -> None:
        data = cq.get("data") or ""
        uid = int((cq.get("from") or {}).get("id") or 0)
        cid = cq.get("id")
        if data.startswith("join:"):
            await self.api.answer_callback(cid)
            await self.join_step(cq["from"], data.split(":", 1)[1], None)
            return
        if not await self._is_admin_user(uid):
            await self.api.answer_callback(cid, "Admins only")
            return
        kind, act, ident = (data.split(":") + ["", "", ""])[:3]
        if kind == "d":
            msg = await self.decide_draft(int(ident), act)
        elif kind == "m":
            msg = await self.decide_member(int(ident), act)
        else:
            msg = "?"
        await self.api.answer_callback(cid, msg)
        mm = cq.get("message") or {}
        if mm.get("message_id"):
            try:
                await self.api.edit(mm["chat"]["id"], mm["message_id"], (mm.get("text") and T.e(mm["text"]) or "") + f"\n\n<b>{T.e(msg)}</b>", buttons=[])
            except BotAPIError:
                pass

    # ── private chat: admins and the join flow ────────────────────────────────
    async def on_private(self, m: dict) -> None:
        frm = m.get("from") or {}
        uid = int(frm.get("id"))
        text = (m.get("text") or "").strip()
        async with self.sf() as s:
            cfg = await S.load(s)
        if text.startswith("/start L"):
            from backend.groups.vvip import investor_from_token
            inv_id = investor_from_token(text.split(maxsplit=1)[1].strip())
            if inv_id:
                async with self.sf() as s:
                    mem = (await s.execute(select(GroupMember).where(GroupMember.telegram_id == uid))).scalars().first()
                    if mem is None:
                        mem = GroupMember(telegram_id=uid, status="NEW")
                        s.add(mem)
                    mem.user_id = inv_id
                    await s.commit()
                await self.join_step(frm, "vvip", None)
                return
        if text.startswith("/claim"):
            code = text.split(maxsplit=1)[1].strip().upper() if " " in text else ""
            if code and code == claim_code(self.api.token):
                async with self.sf() as s:
                    ids = sorted(set(cfg.get("admin_ids") or []) | {uid})
                    await S.save(s, {"admin_ids": ids})
                    await s.commit()
                await self.api.send(uid, "✅ You're an admin of the group bot now. Send /help for commands.")
            else:
                await self.api.send(uid, "That code isn't right.")
            return
        if uid in set(cfg.get("admin_ids") or []) and text.startswith("/") and not text.startswith("/start"):
            await self.api.send(uid, await self.admin_command(text))
            return
        if text.startswith("/start"):
            arg = text.split(maxsplit=1)[1].strip().lower() if " " in text else ""
            await self.join_step(frm, arg if arg in ("vip", "vvip") else "menu", None)
            return
        await self.join_step(frm, None, text)

    async def admin_command(self, text: str) -> str:
        parts = text.split(maxsplit=2)
        cmd = parts[0].lower()
        async with self.sf() as s:
            groups = (await s.execute(select(SignalGroup))).scalars().all()
            by_tier = {g.tier.lower(): g for g in groups if g.tier}
            if cmd == "/help":
                return ("/status - groups and queue\n/pause general|vip|vvip\n/resume general|vip|vvip\n"
                        "/post general|vip|vvip text - post as the bot\n/reply telegram_id text - answer a member")
            if cmd == "/status":
                q = (await s.execute(select(GroupPost).where(GroupPost.status == "QUEUED"))).scalars().all()
                lines = [f"{g.tier or '(no tier)'}: {T.e(g.title)} - posting {'on' if g.posting else 'off'}, bot {g.bot_status}"
                         for g in groups] or ["No groups yet - add the bot to a group as admin."]
                return "\n".join(lines + [f"Queued posts: {len(q)}"])
            if cmd in ("/pause", "/resume") and len(parts) > 1:
                g = by_tier.get(parts[1].lower())
                if g is None:
                    return "No group with that tier."
                g.posting = cmd == "/resume"
                await s.commit()
                return f"{g.tier} posting {'on' if g.posting else 'off'}."
            if cmd == "/post" and len(parts) > 2:
                g = by_tier.get(parts[1].lower())
                if g is None:
                    return "No group with that tier."
                s.add(GroupPost(chat_id=g.chat_id, kind="admin", text=T.e(parts[2]), status="QUEUED", send_at=_now()))
                await s.commit()
                return f"Queued for {g.tier}."
        if cmd == "/reply" and len(parts) > 2 and parts[1].lstrip("-").isdigit():
            try:
                await self.api.send(int(parts[1]), "💬 <b>Admin:</b> " + T.e(parts[2]))
                return "Sent."
            except BotAPIError as e:
                return f"Not sent: {e.description}"
        return "Unknown command. /help"

    async def join_step(self, frm: dict, action: str | None, text: str | None) -> None:
        uid = int(frm["id"])
        async with self.sf() as s:
            cfg = await S.load(s)
            mem = (await s.execute(select(GroupMember).where(GroupMember.telegram_id == uid))).scalars().first()
            if mem is None:
                mem = GroupMember(telegram_id=uid, status="NEW")
                s.add(mem)
            mem.username = frm.get("username") or mem.username or ""
            mem.name = " ".join(x for x in (frm.get("first_name"), frm.get("last_name")) if x) or mem.name
            reply, buttons, admin_msg = None, None, None

            if action == "menu":
                if mem.status == "ACTIVE":
                    exp = mem.expires_at.strftime("%d %b %Y") if mem.expires_at else "no end date"
                    reply = f"You're an active <b>{T.e(mem.tier)}</b> member (until {exp})."
                else:
                    reply = (f"Welcome to {T.e(cfg['brand'])}. What would you like to do?")
                    buttons = [[{"text": "Join VIP", "callback_data": "join:vip"}],
                               [{"text": "About VVIP (bot trades your account)", "callback_data": "join:vvip"}],
                               [{"text": "Talk to the admin", "callback_data": "join:admin"}]]
                mem.step = ""
            elif action == "vip":
                links = cfg.get("affiliate_links") or {}
                link_lines = "\n".join(f"• {T.e(b)}: {T.e(u)}" for b, u in links.items()) or \
                    "• The admin will send you the partner link."
                reply = (f"<b>Joining VIP</b>\n1. Open an MT5 account through our partner link:\n{link_lines}\n"
                         f"2. Fund it with at least ${cfg['vip_min_balance']:,.0f}.\n"
                         f"3. Send me your MT5 login number here.")
                mem.step, mem.tier = "await_login", "VIP"
                if mem.status in ("NEW", "DENIED", "REMOVED"):
                    mem.status = "ASKED"
            elif action == "vvip":
                lv = cfg.get("vvip_levels") or {}
                reply = ("<b>VVIP: our bot trades your own MT5 account</b>\n"
                         f"• Starter ${lv.get('STARTER', 300):,.0f}: live trading on your account\n"
                         f"• Pro ${lv.get('PRO', 500):,.0f}: plus backtesting\n"
                         f"• Elite ${lv.get('ELITE', 1000):,.0f}: plus strategies that read live exchange order flow\n"
                         f"Price per {cfg['vvip_period_days']} days, paid in USDT (TRC20). Your money stays in your own "
                         f"account; you can pause any time. You get a message here on every trade.")
                buttons = [[{"text": f"Pay {k.title()} ${v:,.0f}", "callback_data": f"join:pay_{k}"}] for k, v in lv.items()] \
                    + [[{"text": "Talk to the admin", "callback_data": "join:admin"}]]
            elif action and action.startswith("pay_"):
                from backend.groups.usdt import invoice_text, new_invoice
                try:
                    inv = await new_invoice(s, cfg, mem, mem.user_id, action[4:])
                    reply = invoice_text(inv, int(cfg.get("vvip_period_days") or 30))
                except ValueError as e:
                    reply = f"Sorry - {e}. Please tap Talk to the admin."
                    buttons = [[{"text": "Talk to the admin", "callback_data": "join:admin"}]]
            elif action == "admin":
                mem.step = "to_admin"
                reply = "Type your message and I'll pass it to the admin. They'll answer you here."
            elif text is not None:
                if mem.step == "await_login":
                    login = re.sub(r"\D", "", text)
                    if 5 <= len(login) <= 12:
                        mem.mt5_login, mem.status, mem.step = login, "PENDING", ""
                        reply = "Thanks. The admin will check your account and send your VIP invite here, usually within a few hours."
                        admin_msg = (f"🙋 VIP request: {T.e(mem.name)} (@{T.e(mem.username or '-')}, id {uid})\n"
                                     f"MT5 login: <b>{login}</b>\nCheck it's under our partner account with at least "
                                     f"${cfg['vip_min_balance']:,.0f}.")
                    else:
                        reply = "That doesn't look like an MT5 login - it's the account number (digits only)."
                elif mem.step == "to_admin":
                    mem.step = ""
                    reply = "Sent to the admin. They'll reply here."
                    admin_msg = (f"💬 From {T.e(mem.name)} (@{T.e(mem.username or '-')}):\n{T.e(text[:1500])}\n\n"
                                 f"Answer with: /reply {uid} your message")
                else:
                    reply = "Tap /start to see the options."
            await s.commit()
            mem_id = mem.id
        if reply:
            await self.api.send(uid, reply, buttons=buttons)
        if admin_msg:
            btns = None
            if "VIP request" in admin_msg:
                btns = [[{"text": "Approve VIP", "callback_data": f"m:ap:{mem_id}"},
                         {"text": "Deny", "callback_data": f"m:dn:{mem_id}"}]]
            await self.notify_admins(admin_msg, buttons=btns)

    async def decide_member(self, member_id: int, act: str) -> str:
        async with self.sf() as s:
            cfg = await S.load(s)
            mem = await s.get(GroupMember, member_id)
            if mem is None:
                return "Member not found"
            if act == "dn":
                mem.status = "DENIED"
                await s.commit()
                await self._dm(mem.telegram_id, "Sorry - we couldn't confirm your account for VIP yet. Tap /start and Talk to the admin if you think that's wrong.")
                return "Denied"
            tier = mem.tier or "VIP"
            groups = (await s.execute(select(SignalGroup).where(SignalGroup.tier == tier))).scalars().all()
            mem.status, mem.tier = "ACTIVE", tier
            mem.expires_at = _now() + timedelta(days=30 * int(cfg.get("vip_months") or 1))
            await s.commit()
        links = []
        for g in groups:
            try:
                links.append(await self.api.invite_link(g.chat_id, f"{tier} {member_id}"))
            except BotAPIError as e:
                logger.warning(f"[GROUPBOT] invite link for {g.title} failed: {e}")
        if not links:
            await self.notify_admins(
                f"⚠️ {T.e(mem.name or mem.username or str(mem.telegram_id))} was approved for {tier}, but there is no "
                f"{tier} group the bot can invite to. Create it on the Groups page (Create group, tier {tier}) - the bot "
                f"is added as admin automatically - then approve again to send the invite.")
            return f"Approved, but no {tier} group with invite rights is set up yet"
        await self._dm(mem.telegram_id, f"🎉 You're in! Your {tier} invite (one use, valid 24 hours):\n" + "\n".join(links))
        return "Approved - invite sent"

    async def _dm(self, uid: int, text: str) -> None:
        try:
            await self.api.send(uid, text)
        except BotAPIError as e:
            logger.info(f"[GROUPBOT] DM to {uid} failed: {e.description}")

    # ── group messages: moderation and FAQ ────────────────────────────────────
    async def on_group_message(self, m: dict) -> None:
        chat_id = int(m["chat"]["id"])
        frm = m.get("from") or {}
        uid = int(frm.get("id") or 0)
        text = m.get("text") or m.get("caption") or ""
        if not uid or frm.get("is_bot") or not text:
            return
        async with self.sf() as s:
            cfg = await S.load(s)
            known = (await s.execute(select(SignalGroup.id).where(SignalGroup.chat_id == chat_id))).first()
        if not known:
            # the "added to group" event can be lost (bot token replaced, updates consumed elsewhere):
            # learn the group from its first message instead
            try:
                me = await self.api.chat_member(chat_id, self.bot_id)
                await self.on_my_chat_member({"chat": m["chat"], "new_chat_member": me})
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[GROUPBOT] could not register chat {chat_id}: {e}")
        if text.startswith("/") and await self._is_admin_user(uid):
            cmd = text.replace(f"@{self.username}", "").split()
            if cmd[0].lower() == "/tier" and len(cmd) > 1 and cmd[1].upper() in ("GENERAL", "VIP", "VVIP"):
                async with self.sf() as s:
                    g = (await s.execute(select(SignalGroup).where(SignalGroup.chat_id == chat_id))).scalars().first()
                    if g is not None:
                        g.tier, g.posting = cmd[1].upper(), bool(g.can_post)
                        await s.commit()
                await self._dm(uid, f"{m['chat'].get('title')}: tier {cmd[1].upper()}, posting "
                                    f"{'on' if g is not None and g.posting else 'off (the bot cannot post there yet)'}.")
                try:
                    await self.api.delete(chat_id, m["message_id"])
                except Exception:  # noqa: BLE001
                    pass
                return
            out = await self.admin_command(" ".join(cmd))
            await self._dm(uid, out)
            return
        if cfg.get("moderate") and (LINK_RE.search(text) or PHONE_RE.search(text) or DM_RE.search(text)):
            if not await self._is_chat_admin(chat_id, uid):
                try:
                    await self.api.delete(chat_id, m["message_id"])
                except BotAPIError:
                    pass
                k = (chat_id, uid)
                self._strikes[k] = self._strikes.get(k, 0) + 1
                if self._strikes[k] >= 3:
                    try:
                        await self.api.restrict(chat_id, uid, 60)
                    except BotAPIError:
                        pass
                    self._strikes[k] = 0
                return
        if not cfg.get("answer_faq"):
            return
        mentioned = self.username and f"@{self.username}".lower() in text.lower()
        replied = ((m.get("reply_to_message") or {}).get("from") or {}).get("id") == self.bot_id
        if not (mentioned or replied or text.rstrip().endswith("?")):
            return
        low = text.lower()
        if MONEY_RE.search(low):
            who = cfg.get("admin_contact") or "the admin"
            await self.api.send(chat_id, f"For anything about payments or your account, please message {T.e(who)} directly.",
                                reply_to=m["message_id"])
            return
        for item in cfg.get("faq") or []:
            if all(w in low for w in str(item.get("q", "")).lower().split()):
                await self.api.send(chat_id, T.e(item.get("a", "")), reply_to=m["message_id"])
                return

    # ── outbox ────────────────────────────────────────────────────────────────
    async def _outbox_loop(self) -> None:
        while self.running:
            n = await self.flush_outbox()
            await asyncio.sleep(0.5 if n else 1.5)

    async def flush_outbox(self, limit: int = 20) -> int:
        """Send due posts. Returns how many were handled."""
        done = 0
        async with self.sf() as s:
            due = (await s.execute(select(GroupPost).where(
                GroupPost.status == "QUEUED", GroupPost.send_at <= _now()).order_by(
                GroupPost.created_at, GroupPost.id).limit(limit))).scalars().all()
            edits_done: set[int] = set()
            for p in due:
                sig = await s.get(GroupSignal, p.signal_id) if p.signal_id else None
                try:
                    if p.kind == "edit":
                        if sig is None or not sig.message_id:
                            continue                         # wait for the signal's own post
                        if sig.id not in edits_done:
                            await self.api.edit(p.chat_id, sig.message_id, sig.text + "\n\n" + T.status_line(p.text))
                            edits_done.add(sig.id)
                        p.status, p.sent_at = "SENT", _now()
                    else:
                        root_kind = p.kind in ("signal", "headsup")
                        reply_to = p.reply_to
                        if sig is not None and not root_kind:
                            if not sig.message_id:
                                continue
                            reply_to = sig.message_id
                        photo = getattr(p, "photo", None)
                        if photo and os.path.exists(photo):
                            msg = await self.api.send_photo(p.chat_id, photo, p.text, reply_to=reply_to,
                                                            buttons=self._post_buttons(p.kind))
                        else:
                            msg = await self.api.send(p.chat_id, p.text, reply_to=reply_to,
                                                      buttons=self._post_buttons(p.kind))
                        p.message_id = msg.get("message_id")
                        p.status, p.sent_at = "SENT", _now()
                        if sig is not None and root_kind and not sig.message_id:
                            sig.message_id = p.message_id
                            if sig.status == "QUEUED":
                                sig.status = "OPEN"
                except BotAPIError as e:
                    p.status, p.error = "FAILED", (e.description or str(e))[:300]
                    logger.warning(f"[GROUPBOT] post {p.id} to {p.chat_id} failed: {p.error}")
                done += 1
            await s.commit()
        return done

    # ── scheduler ─────────────────────────────────────────────────────────────
    async def _scheduler_loop(self) -> None:
        while self.running:
            await self.scheduler_tick()
            await asyncio.sleep(30)

    async def scheduler_tick(self, now: datetime | None = None) -> list[str]:
        async with self.sf() as s:
            cfg = await S.load(s)
        tz = ZoneInfo(cfg.get("timezone") or "Africa/Lagos")
        local = (now or datetime.now(tz)).astimezone(tz)
        fired = []
        for kind, when in (cfg.get("schedule") or {}).items():
            if not when:
                continue
            days, hhmm = (when.rsplit(" ", 1) if " " in when.strip() else (None, when.strip()))
            if days:
                wanted = {d.strip()[:3].title() for d in days.replace(";", ",").split(",") if d.strip()}
                if local.strftime("%a") not in wanted:
                    continue
            elif local.weekday() >= 5 and kind not in ("education", "content"):
                continue
            h, mi = (int(x) for x in hhmm.split(":"))
            if (local.hour, local.minute) < (h, mi) or (local.hour * 60 + local.minute) - (h * 60 + mi) > 20:
                continue
            stamp = local.strftime("%Y-%m-%d")
            async with self.sf() as s:
                last = await self._kv(s, f"sched:{kind}")
                if last == stamp:
                    continue
                if kind == "content":
                    every = int(cfg.get("content_every_days") or 0)
                    if every <= 0:
                        continue
                    if last:
                        try:
                            if (local.date() - datetime.strptime(last, "%Y-%m-%d").date()).days < every:
                                continue
                        except ValueError:
                            pass
                await self._kv(s, f"sched:{kind}", stamp)
                await s.commit()
            await self.scheduled_post(kind, cfg, local)
            fired.append(kind)
        return fired

    async def _groups(self, s, tiers=("GENERAL", "VIP")) -> list[SignalGroup]:
        return (await s.execute(select(SignalGroup).where(SignalGroup.posting.is_(True),
                                                          SignalGroup.tier.in_(tiers)))).scalars().all()

    async def facts(self, local: datetime) -> dict[str, Any]:
        start = (local.replace(hour=0, minute=0, second=0, microsecond=0)).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
        async with self.sf() as s:
            rows = (await s.execute(select(GroupSignal).where(GroupSignal.kind == "SIGNAL",
                                                              GroupSignal.created_at >= start))).scalars().all()
        seen, today = set(), []
        for g in rows:
            k = (g.key, g.symbol, g.side)
            if k in seen:
                continue
            seen.add(k)
            today.append({"symbol": g.symbol, "side": g.side, "status": g.status, "result_r": g.result_r,
                          "result_pips": g.result_pips})
        return {"day": local.strftime("%A"), "our_trades_today": [
            {"market": T.name(r["symbol"]), "side": r["side"], "status": r["status"].lower(),
             "result": T.fmt_pips(r["symbol"], r["result_pips"]) or None} for r in today],
            "open_trades": sum(1 for r in today if r["status"] == "OPEN"), "events": [], "_rows": today}

    REVIEW_TASKS = {
        "morning": ("Write the morning market note for the free group. Say what each market did overnight "
                    "and the levels you are watching today (support, resistance, yesterday's high and low), "
                    "in pips and prices. End with what would make you interested in a trade. 3-6 short lines."),
        "afternoon": ("Write the afternoon check-in before New York opens: how each market moved since the "
                      "morning, whether price is holding or breaking the levels, and what you're waiting for. "
                      "Mention our open trades if any. 3-5 short lines."),
        "night": ("Write the night wrap: how the day went in the markets and for our trades (in pips), "
                  "what you're watching for tomorrow. Calm and honest about losses. 3-5 short lines."),
    }

    async def scheduled_post(self, kind: str, cfg: dict, local: datetime) -> None:
        f = await self.facts(local)
        rows = f.pop("_rows")
        if kind in ("summary", "weekly"):
            if kind == "summary":
                text = T.day_summary(rows, local.strftime("%a %d %b"))
            else:
                async with self.sf() as s:
                    wk = (await s.execute(select(GroupSignal).where(
                        GroupSignal.kind == "SIGNAL", GroupSignal.created_at >= _now() - timedelta(days=7)))).scalars().all()
                text = T.week_summary([{"symbol": g.symbol, "side": g.side, "result_r": g.result_r,
                                        "result_pips": g.result_pips} for g in wk],
                                      local.strftime("week of %d %b"))
            await self._queue_for_groups(kind, text)
            return
        if kind == "content":
            await self.content_ideas(cfg, local)
            return
        photo = None
        if kind in ("morning", "afternoon", "night", "midday"):
            kind = "afternoon" if kind == "midday" else kind
            from backend.groups.review import review_facts
            try:
                rf, photo = await review_facts(list(cfg.get("review_symbols") or []), kind)
            except Exception as e:  # noqa: BLE001
                logger.info(f"[GROUPBOT] review facts: {e}")
                rf, photo = {"markets": []}, None
            if not cfg.get("charts", True):
                photo = None
            f.update(rf)
            text, why = await W.write(cfg, self.REVIEW_TASKS[kind], f, image_path=photo, max_len=900)
            text = text or W.review_fallback(kind, f)
        elif kind == "vip_promo":
            text, why = await W.write(cfg, "Write a short, friendly post inviting free-group members to join VIP: "
                                           "every signal in real time with entry, SL and every TP update. "
                                           "No prices, no promises. 2-3 lines.", {"how_to_join": "tap the button"},
                                      max_len=400)
            text = text or W.fallback(kind, f)
        else:
            tasks = {"education": "Write a short educational post on one basic trading habit (risk management, "
                                  "stop placement, limit orders, patience, not chasing). Pick one. Use a gold example in pips."}
            text, why = await W.write(cfg, tasks.get(kind, kind), f)
            text = text or W.fallback(kind, f)
        if not text:
            return
        tiers = ("GENERAL",) if kind == "vip_promo" else ("GENERAL", "VIP")
        if cfg.get("approval") == "auto" and kind in (cfg.get("auto_kinds") or []):
            await self._queue_for_groups(kind, text, tiers, photo=photo)
            return
        async with self.sf() as s:
            d = LLMDraft(kind=kind, text=text, status="PENDING", facts=f, photo=photo)
            s.add(d)
            await s.commit()
            did = d.id
        ids = await self.notify_admins(f"📝 Draft {kind} post:\n\n{text}",
                                       buttons=[[{"text": "Post it", "callback_data": f"d:ap:{did}"},
                                                 {"text": "Skip", "callback_data": f"d:sk:{did}"}]], photo=photo)
        if ids:
            async with self.sf() as s:
                d = await s.get(LLMDraft, did)
                d.admin_message_id = ids[0]
                await s.commit()

    def _post_buttons(self, kind: str) -> list | None:
        if kind == "vip_promo" and self.username:
            return [[{"text": "Join VIP 🔑", "url": f"https://t.me/{self.username}?start=vip"}]]
        return None

    async def _queue_for_groups(self, kind: str, text: str, tiers=("GENERAL", "VIP"), photo: str | None = None) -> int:
        async with self.sf() as s:
            groups = await self._groups(s, tiers)
            for g in groups:
                s.add(GroupPost(chat_id=g.chat_id, kind=kind, text=text, status="QUEUED", send_at=_now(), photo=photo))
            await s.commit()
        return len(groups)

    async def decide_draft(self, draft_id: int, act: str) -> str:
        async with self.sf() as s:
            d = await s.get(LLMDraft, draft_id)
            if d is None or d.status != "PENDING":
                return "Already handled"
            d.status = "POSTED" if act == "ap" else "SKIPPED"
            await s.commit()
            kind, text, photo = d.kind, d.text, getattr(d, "photo", None)
        if act == "ap":
            tiers = ("GENERAL",) if kind == "vip_promo" else ("GENERAL", "VIP")
            n = await self._queue_for_groups(kind, text, tiers, photo=photo)
            return f"Posted to {n} group(s)"
        return "Skipped"

    # ── the price tracker ─────────────────────────────────────────────────────
    async def _tracker_loop(self) -> None:
        from backend.groups.router import group_router
        while self.running:
            await group_router.track(self._quote, self._result_chart)
            await asyncio.sleep(5)

    async def _quote(self, symbol: str) -> dict | None:
        try:
            from backend.copytrade import mt5ops
            return await mt5ops.quote(symbol)
        except Exception:  # noqa: BLE001
            return None

    async def _result_chart(self, g: GroupSignal) -> str | None:
        async with self.sf() as s:
            cfg = await S.load(s)
        if not cfg.get("charts", True):
            return None
        try:
            from backend.groups.review import trade_chart
            return await trade_chart(g.symbol, g.side, g.entry, g.sl, list(g.tps or []), list(g.tps_hit or []), g.key)
        except Exception:  # noqa: BLE001
            return None

    # ── content ideas for the admin (TikTok / Instagram / X) ─────────────────
    async def content_ideas(self, cfg: dict, local: datetime) -> str:
        async with self.sf() as s:
            wk = (await s.execute(select(GroupSignal).where(
                GroupSignal.kind == "SIGNAL", GroupSignal.created_at >= _now() - timedelta(days=7)))).scalars().all()
            members = (await s.execute(select(GroupMember).where(GroupMember.status == "ACTIVE"))).scalars().all()
        closed = [g for g in wk if g.result_pips is not None]
        best = max(closed, key=lambda g: g.result_pips or 0, default=None)
        facts = {
            "date": local.strftime("%A %d %B"),
            "what_we_have": ["a free Telegram group (General) with signals, market notes with charts and results",
                             "VIP: every signal in real time", "VVIP: our bot trades the client's own MT5 account",
                             "a web dashboard with backtests, live trade journal, strategy lab and order flow"],
            "stage": "starting out: screenshots and screen recordings first, faces on camera later",
            "last_7_days": {"signals": len(wk), "closed": len(closed),
                            "wins": sum(1 for g in closed if (g.result_pips or 0) > 0),
                            "best": {"market": T.name(best.symbol), "side": best.side,
                                     "pips": T.fmt_pips(best.symbol, best.result_pips)} if best and (best.result_pips or 0) > 0 else None},
            "active_members": len(members),
            "goal": "drive people to the free Telegram group",
        }
        task = ("Give today's content plan. For each of TikTok, Instagram and X: 1-2 post ideas with a hook line, "
                "what exactly to show (which screenshot or screen recording: say '📸 Screenshot needed:' or "
                "'🎥 Screen recording needed:' and what is on it - e.g. the signal post and the TP updates, the "
                "backtest page, the trade journal, the chart with entry and targets), the caption, and the best "
                "posting time in Lagos. Add one 1-3 minute video idea with a 5-point outline. Plain text, short "
                "lines, numbered.")
        text, why = await W.write(cfg, task, facts, max_len=3500, max_tokens=1400, for_admin=True)
        if not text:
            text = T.e(
                "Content plan (no AI key set - add one in Settings > AI for full plans)\n"
                "1. TikTok: screen recording of a signal post and its TP updates in the group. Hook: 'This is how a "
                "signal plays out from entry to target.' 📸 Screenshot needed: the signal and each TP hit.\n"
                "2. Instagram carousel: this week's results in pips, one slide per trade, last slide 'Free group link "
                "in bio'. 📸 Screenshot needed: the weekly results post.\n"
                "3. X: one chart with today's levels and a 2-line read. 📸 Screenshot needed: the morning review chart.\n"
                "4. Video (2 min): walk through the dashboard - backtest, journal, live trades - and end on the free group.")
        await self.notify_admins("💡 <b>Content for today</b>\n\n" + text)
        async with self.sf() as s:
            s.add(LLMDraft(kind="content", text=text, status="ADMIN", facts=facts))
            await s.commit()
        return text

    async def _usdt_loop(self) -> None:
        from backend.groups.usdt import check_payments
        while self.running:
            try:
                async with self.sf() as s:
                    cfg = await S.load(s)
                await check_payments(self.sf, cfg, self.api, self.notify_admins)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[GROUPBOT] usdt check: {e}")
            await asyncio.sleep(60)

    async def _client_alert(self, telegram_id: int, text: str) -> None:
        await self.api.send(int(telegram_id), text)

    async def _vvip_loop(self) -> None:
        from backend.groups.vvip import sync_clients
        while self.running:
            await sync_clients(self.sf, self.notify_admins, self._client_alert)
            await asyncio.sleep(60)

    # ── maintenance: expiry and content alerts ────────────────────────────────
    async def _maintenance_loop(self) -> None:
        while self.running:
            await self.maintenance_tick()
            await asyncio.sleep(900)

    async def maintenance_tick(self) -> None:
        await self.expire_members()
        async with self.sf() as s:
            cfg = await S.load(s)
        if cfg.get("content_alerts"):
            await self.content_alerts(cfg)

    async def expire_members(self) -> None:
        now = _now()
        async with self.sf() as s:
            mems = (await s.execute(select(GroupMember).where(GroupMember.status.in_(("ACTIVE", "WARNED")),
                                                              GroupMember.expires_at.isnot(None)))).scalars().all()
            for m in mems:
                if m.expires_at <= now:
                    groups = (await s.execute(select(SignalGroup).where(SignalGroup.tier == m.tier))).scalars().all()
                    for g in groups:
                        try:
                            await self.api.remove_member(g.chat_id, m.telegram_id)
                        except BotAPIError as e:
                            logger.info(f"[GROUPBOT] remove {m.telegram_id} from {g.title}: {e.description}")
                    m.status = "REMOVED"
                    await self._dm(m.telegram_id, f"Your {m.tier} access has ended. Tap /start to renew.")
                elif m.status == "ACTIVE" and m.expires_at - now <= timedelta(days=7):
                    m.status = "WARNED"
                    await self._dm(m.telegram_id, f"Heads-up: your {m.tier} access ends on {m.expires_at:%d %b}. "
                                                  f"Tap /start and Talk to the admin to renew.")
            await s.commit()

    async def content_alerts(self, cfg: dict) -> list[str]:
        sent = []
        async with self.sf() as s:
            done = set((await self._kv(s, "content_done")).split(",")) - {""}
            closed = (await s.execute(select(GroupSignal).where(
                GroupSignal.kind == "SIGNAL", GroupSignal.status == "CLOSED",
                GroupSignal.closed_at >= _now() - timedelta(hours=24)).order_by(desc(GroupSignal.closed_at)))).scalars().all()
            last3 = (await s.execute(select(GroupSignal).where(GroupSignal.kind == "SIGNAL", GroupSignal.status == "CLOSED")
                                     .order_by(desc(GroupSignal.closed_at)).limit(3))).scalars().all()
        moments = []
        for g in closed:
            if (g.result_r or 0) >= 3 and f"win:{g.key}" not in done:
                moments.append((f"win:{g.key}", "A big win to show",
                                {"market": T.name(g.symbol), "side": g.side, "entry": g.entry, "stop": g.sl,
                                 "targets": g.tps, "targets_hit": g.tps_hit, "result": T.fmt_pips(g.symbol, g.result_pips)}))
        if len(last3) == 3 and all((g.result_r or 0) < -0.05 for g in last3):
            key = "streak:" + ",".join(str(g.id) for g in last3)
            if key not in done:
                moments.append((key, "Explaining a losing streak (trust is won on losses)",
                                {"last_three": [{"market": T.name(g.symbol), "side": g.side,
                                                 "result": T.fmt_pips(g.symbol, g.result_pips)} for g in last3]}))
        for key, moment, facts in moments:
            text, _ = await W.write(cfg, f"Write a 60-second video script for the admin: {moment}. Hook line, 3-5 talking "
                                         f"points with the numbers (in pips), what to show on screen (say '📸 Screenshot "
                                         f"needed:' and what), and a closing line inviting viewers to the free group.",
                                    facts, max_len=2500, max_tokens=900, for_admin=True)
            text = text or W.script_fallback(moment, facts)
            async with self.sf() as s:
                s.add(LLMDraft(kind="script", text=text, status="ADMIN", facts=facts))
                done.add(key)
                await self._kv(s, "content_done", ",".join(sorted(done)[-200:]))
                await s.commit()
            await self.notify_admins(f"🎬 <b>Worth a video now:</b> {T.e(moment)}\n\n{text}")
            sent.append(key)
        return sent

    # ── status for the admin page ─────────────────────────────────────────────
    def status(self) -> dict:
        return {"configured": self.api.configured, "running": self.running, "username": self.username,
                "last_error": self.last_error, "claim_code": claim_code(self.api.token) if self.api.configured else ""}


group_bot = GroupBot()
