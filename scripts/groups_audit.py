"""
scripts/groups_audit.py - the signal-group business on this instance, read-only.

    cd /opt/algoedge/<inst>/app && PYTHONPATH=. ../venv/bin/python scripts/groups_audit.py [posts=40]

Settings (no secrets), which LLM keys exist (names only, env and the encrypted store), the groups the
bot knows, every route (source -> group), signal counts, the last N posts with their text, LLM drafts,
and failed posts.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    from sqlalchemy import desc, func, select

    from backend.data.database import async_session
    from backend.data.models import APIKey
    from backend.groups import settings as S
    from backend.groups.models import GroupMember, GroupPost, GroupSignal, LLMDraft, SignalGroup, SignalRoute

    print("== env: GROUP_BOT_TOKEN", "set" if os.getenv("GROUP_BOT_TOKEN") else "missing",
          "| keys in env:", [k for k in ("ANTHROPIC_API_KEY", "XAI_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY",
                                         "GROK_API_KEY") if os.getenv(k)])
    async with async_session() as s:
        cfg = await S.load(s)
        try:
            ks = (await s.execute(select(APIKey.user_id, APIKey.provider))).all()
            print("== encrypted key store:", sorted({p for _, p in ks}))
        except Exception as e:  # noqa: BLE001
            print("== encrypted key store: n/a", e)
        show = {k: v for k, v in cfg.items() if k not in ("persona", "faq", "usdt_trc20_address")}
        print("== settings:", show)
        groups = (await s.execute(select(SignalGroup))).scalars().all()
        print(f"== groups ({len(groups)})")
        for g in groups:
            print(f"   id {g.id} chat {g.chat_id} '{g.title}' type {g.chat_type} tier {g.tier!r} bot {g.bot_status} "
                  f"posting {g.posting} can_post {g.can_post} invite {g.can_invite} delete {g.can_delete}")
        routes = (await s.execute(select(SignalRoute))).scalars().all()
        print(f"== routes ({len(routes)})")
        for r in routes:
            cols = {c: getattr(r, c) for c in ("group_id", "source_type", "source_key", "symbol", "enabled", "lifecycle",
                                               "sample_every", "delay_s", "headsups", "paused_reason", "max_losing_streak")
                    if hasattr(r, c)}
            print("  ", cols)
        sig = (await s.execute(select(GroupSignal.kind, GroupSignal.status, func.count()).group_by(
            GroupSignal.kind, GroupSignal.status))).all()
        print("== group signals:", sig)
        posts = (await s.execute(select(GroupPost).order_by(desc(GroupPost.id)).limit(n))).scalars().all()
        print(f"== post kinds (all): {dict(Counter(k for (k,) in (await s.execute(select(GroupPost.kind))).all()))}")
        print(f"== failed posts: {(await s.execute(select(func.count()).where(GroupPost.status == 'FAILED'))).scalar()}")
        for p in (await s.execute(select(GroupPost).where(GroupPost.status == "FAILED").order_by(desc(GroupPost.id)).limit(5))).scalars():
            print(f"   FAILED {p.created_at:%m-%d %H:%M} {p.kind} chat {p.chat_id}: {p.error}")
        print(f"== last {n} posts")
        for p in reversed(posts):
            t = re.sub(r"<[^>]+>", "", p.text or "").replace("\n", " | ")
            print(f"   {p.created_at:%m-%d %H:%M} [{p.status}] {p.kind:9s} chat {p.chat_id}: {t[:260]}")
        drafts = (await s.execute(select(LLMDraft).order_by(desc(LLMDraft.id)).limit(12))).scalars().all()
        print(f"== drafts by status: {dict(Counter(st for (st,) in (await s.execute(select(LLMDraft.status))).all()))}")
        for d in reversed(drafts):
            t = re.sub(r"<[^>]+>", "", d.text or "").replace("\n", " | ")
            print(f"   {d.created_at:%m-%d %H:%M} {d.kind} {d.status}: {t[:200]}")
        mem = (await s.execute(select(GroupMember.status, GroupMember.tier, func.count()).group_by(
            GroupMember.status, GroupMember.tier))).all()
        print("== members:", mem)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
