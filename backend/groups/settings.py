"""
backend/groups/settings.py

The admin-editable settings of the group business, stored as one JSON row.
Missing keys always fall back to DEFAULTS, so a new setting needs no migration.
"""
from __future__ import annotations

import copy
import os
from typing import Any

from backend.groups.models import GroupSettings

PERSONA = """You write Telegram posts for a gold, indices and forex signal room run by Alpha Vantiq Capital.
Sound like the head trader typing on his phone between trades, not like a company or a bot:
- Short lines. Plain words. Talk like a trader: "Gold holding 3,620 support", "buyers stepped in at the lows",
  "waiting for a clean break above 3,650". A little Nigerian warmth is fine ("fam", "my people") but don't overdo it.
- Moves and targets in pips (points for indices and synthetics). Never write R multiples like "+2R".
- At most two emojis. No hashtags. No headings, no bullet lists unless asked, no markdown.
- Never start with the date or "Good morning. Tuesday 01 December." Never say "no signals active",
  "market calendar", "as an AI" or anything that sounds automated. If nothing is happening, say what you are
  watching and why.
Rules you never break:
- Use only the facts given (and the chart if one is attached). Never invent a price, a result, a member or a story.
- Never promise profit or say "sure win", "guaranteed", "100%".
- No personal financial advice. Say "use proper risk management", never a % of balance.
- Never name where signals come from (no strategy names, no other channels, no software or AI names).
- Losses are reported as plainly as wins.
- Under 90 words unless asked. Write the post only, no preamble."""

ADMIN_PERSONA = """You are the social media and content lead for Alpha Vantiq Capital, a trading desk that runs
automated strategies and a Telegram signal room (free General group, paid VIP, VVIP where our bot trades the
client's own MT5 account). You plan content for TikTok, Instagram and X that builds trust and sends people to the
free Telegram group. Be concrete: exact hooks, shot lists, what to screenshot, captions, posting times (Lagos),
and a call to action. No profit promises, no "guaranteed", no fake numbers - use only the facts given."""

FAQ = [
    {"q": "join vip", "a": "Tap /start in a private chat with me and choose Join VIP. You need an MT5 account opened with our partner link and funded with the minimum balance."},
    {"q": "lot size", "a": "Size every trade so hitting the SL is a small loss you can afford. Use proper risk management - the admin can help you work out your lot size."},
    {"q": "what is a pip", "a": "On gold one pip is 0.10 of price, so 3,620 to 3,624 is 40 pips. On forex it's the 4th decimal (2nd on JPY pairs). Indices and synthetics we count in points."},
    {"q": "buy limit", "a": "A buy limit waits below the current price and fills only if price drops to it. Use it when a heads-up gives an entry below the market."},
    {"q": "broker", "a": "Our partner broker link is in the VIP join flow: tap /start in a private chat with me."},
]

DEFAULTS: dict[str, Any] = {
    "brand": "Alpha Vantiq Capital",
    "timezone": "Africa/Lagos",
    "persona": PERSONA,
    "admin_persona": ADMIN_PERSONA,
    "faq": FAQ,
    "llm_provider": "auto",               # auto (first with a key) / anthropic / xai / openai / none
    "llm_model": "",                      # "" = the service's fast model
    "approval": "drafts",                 # drafts (admin approves every LLM post) / auto
    "auto_kinds": ["morning", "afternoon", "night", "education", "vip_promo"],
    "schedule": {                          # local times, weekdays unless days are given ("Mon,Wed,Fri 18:00")
        "morning": "07:30", "afternoon": "13:30", "night": "20:30", "summary": "21:15",
        "weekly": "Fri 21:30", "education": "Sat 11:00", "vip_promo": "Mon,Wed,Fri 18:00", "content": "09:00",
    },
    "review_symbols": ["XAUUSD", "US Tech 100"],  # market reviews (with a chart) cover these
    "strategy_tp_rr": [0.5, 1.0, 2.0, 3.0],  # our own strategies' signals: TPs at these multiples of the stop
    "signal_be_after_tp": 2,              # tell members to move SL to entry after this TP (0 = never)
    "track_signals": True,                # follow each posted signal on live prices: TP / SL / BE posts
    "pending_expiry_hours": 12,           # an unfilled limit signal is cancelled after this long
    "content_every_days": 1,              # content ideas for TikTok / Instagram / X: every N days (0 = off)
    "charts": True,                       # attach chart screenshots to reviews and results
    "moderate": True,                      # delete links / phone numbers / "DM me" from non-admins
    "answer_faq": True,
    "vip_min_balance": 300.0,
    "vip_check": "admin",                  # admin (approve in Telegram) / exness (partner API, when configured)
    "affiliate_links": {},                 # broker -> link
    "vip_months": 1,
    "vvip_levels": {"STARTER": 300.0, "PRO": 500.0, "ELITE": 1000.0},
    "vvip_period_days": 30,
    "usdt_trc20_address": "",           # VVIP payments: USDT on Tron, to this receiving address
    "admin_ids": [],                       # Telegram user ids allowed to command the bot
    "content_alerts": True,
    "admin_contact": "",                   # @username members are sent to for money / account questions
    "portal_url": "https://app.alphavantiqcapital.com/bot",
}


async def load(s) -> dict[str, Any]:
    row = await s.get(GroupSettings, 1)
    data = copy.deepcopy(DEFAULTS)
    if row is not None and isinstance(row.data, dict):
        data.update(row.data)
        saved = dict((row.data or {}).get("schedule") or {})
        if "midday" in saved and "afternoon" not in saved:
            saved["afternoon"] = saved.pop("midday")
        saved.pop("midday", None)
        data["schedule"] = {**DEFAULTS["schedule"], **saved}
        if data.get("llm_provider") == "anthropic" and "llm_provider_set" not in (row.data or {}):
            data["llm_provider"] = "auto"          # the old default: try every provider that has a key
        if (row.data or {}).get("persona", "").startswith("You write short Telegram posts for a trading signal community"):
            data["persona"] = PERSONA              # the old default persona: replaced by the human one
    env_admins = [int(x) for x in os.getenv("GROUP_ADMIN_IDS", "").replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()]
    data["admin_ids"] = sorted(set(int(x) for x in (data.get("admin_ids") or [])) | set(env_admins))
    return data


async def save(s, patch: dict[str, Any]) -> dict[str, Any]:
    row = await s.get(GroupSettings, 1)
    if row is None:
        row = GroupSettings(id=1, data={})
        s.add(row)
    cur = dict(row.data or {})
    for k, v in patch.items():
        if k in DEFAULTS:
            cur[k] = v
    row.data = cur
    await s.flush()
    return await load(s)
