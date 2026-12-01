"""
backend/groups/writer.py

Market reviews, engagement posts, admin content ideas and video scripts,
written by an LLM from facts only (and, when there is one, from a chart image).

Providers, each tried in turn when the chosen one has no key or fails:
    anthropic  Claude      ANTHROPIC_API_KEY, or the key saved in Settings > AI
    xai        Grok        XAI_API_KEY / GROK_API_KEY, or the key saved in Settings > AI
    openai     OpenAI      OPENAI_API_KEY, or the key saved in Settings > AI
Keys saved in Settings > AI are stored encrypted (services/api_key_store.py);
the group bot used to read only the environment, so a key saved there was
never used by it.

Images: every provider gets the chart when the task has one (all three read
images); if a model refuses the image the text alone is retried.

With no provider, or when the text trips the claims filter, a plain template
is used - a post never depends on the LLM being up.
"""
from __future__ import annotations

import base64
import json
import os
import re
from typing import Any

import httpx

from backend.groups import templates as T
from backend.utils.logger import get_logger

logger = get_logger(__name__)

BANNED = re.compile(
    r"guarantee|sure[- ]?(win|shot|profit)|100\s*%\s*(win|accura|profit)|no[- ]?loss|"
    r"double your|get rich|passive income|can'?t lose|never lose|easy money|financial freedom|"
    r"\b[+-]?\d+(\.\d+)?\s*R\b|risk 1\s*-\s*2\s*%",
    re.I)
SOURCE_WORDS = re.compile(r"\b(strategy|bot|algo\w*|copy[- ]?trad\w*|channel|telegram group|signal provider|"
                          r"AlgoEdge|VWAP_v1|QL_|RQ_|AV_|Sigma|ORB|Claude|Grok|OpenAI|ChatGPT|AI)\b", re.I)

PROVIDERS = ("anthropic", "xai", "openai")
DEFAULT_MODEL = {"anthropic": "claude-haiku-4-5", "xai": "grok-4", "openai": "gpt-4o-mini"}
_ENV = {"anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_API_KEY"),
        "xai": ("XAI_API_KEY", "GROK_API_KEY"), "openai": ("OPENAI_API_KEY",)}


def clean(text: str, max_len: int = 1200, allow_source_words: bool = False) -> str | None:
    """The model's text, or None when it breaks a rule (then the template is used)."""
    t = (text or "").strip().strip('"').strip()
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)              # markdown bold the model sometimes adds
    t = re.sub(r"^#+\s*", "", t, flags=re.M)
    if not t or len(t) > max_len:
        return None
    if BANNED.search(t) or (not allow_source_words and SOURCE_WORDS.search(t)):
        return None
    return T.e(t)


async def provider_key(provider: str) -> str:
    """The key for a provider: the environment first, then any key saved in Settings > AI."""
    for name in _ENV.get(provider, ()):
        if os.getenv(name, "").strip():
            return os.getenv(name).strip()
    try:
        from sqlalchemy import select

        from backend.data.database import get_session
        from backend.data.models import APIKey
        from backend.services.api_key_store import get_api_key
        async with get_session() as s:
            users = [u for (u,) in (await s.execute(select(APIKey.user_id).where(APIKey.provider == provider))).all()]
        for uid in users:
            k = await get_api_key(uid, provider)
            if k:
                return k
    except Exception as e:  # noqa: BLE001 - no store, no key
        logger.debug(f"[GROUPS] key store: {e}")
    return ""


async def available() -> dict[str, bool]:
    return {p: bool(await provider_key(p)) for p in PROVIDERS}


def _b64(path: str | None) -> str | None:
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            return base64.b64encode(f.read()).decode()
    except OSError:
        return None


async def _anthropic(key: str, system: str, prompt: str, model: str, image: str | None, max_tokens: int) -> str:
    content: list[dict] = []
    if image:
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": image}})
    content.append({"type": "text", "text": prompt})
    async with httpx.AsyncClient(timeout=90) as c:
        r = await c.post("https://api.anthropic.com/v1/messages",
                         headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                         json={"model": model, "max_tokens": max_tokens, "system": system,
                               "messages": [{"role": "user", "content": content}]})
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")


async def _openai_style(url: str, key: str, system: str, prompt: str, model: str, image: str | None,
                        max_tokens: int) -> str:
    user: Any = prompt
    if image:
        user = [{"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image}"}}]
    async with httpx.AsyncClient(timeout=120) as c:
        r = await c.post(url, headers={"Authorization": f"Bearer {key}"},
                         json={"model": model, "max_tokens": max_tokens,
                               "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""


async def raw(provider: str, system: str, prompt: str, model: str = "", image_path: str | None = None,
              max_tokens: int = 500) -> str:
    key = await provider_key(provider)
    if not key:
        raise RuntimeError(f"no {provider} key")
    model = model or os.getenv(f"{provider.upper()}_MODEL", "") or DEFAULT_MODEL[provider]
    image = _b64(image_path)
    for img in ([image, None] if image else [None]):
        try:
            if provider == "anthropic":
                return await _anthropic(key, system, prompt, model, img, max_tokens)
            url = "https://api.x.ai/v1/chat/completions" if provider == "xai" else "https://api.openai.com/v1/chat/completions"
            return await _openai_style(url, key, system, prompt, model, img, max_tokens)
        except httpx.HTTPStatusError as e:
            if img is not None and e.response.status_code in (400, 404, 415, 422):
                logger.info(f"[GROUPS] {provider} {model}: image refused, retrying with text only")
                continue
            raise
    raise RuntimeError("no answer")


def _order(settings: dict) -> list[str]:
    pref = (settings.get("llm_provider") or "auto").lower()
    if pref == "none":
        return []
    first = [pref] if pref in PROVIDERS else []
    return first + [p for p in PROVIDERS if p not in first]


async def write(settings: dict, task: str, facts: dict[str, Any], *, image_path: str | None = None,
                max_len: int = 1200, max_tokens: int = 500, for_admin: bool = False) -> tuple[str | None, str]:
    """(clean text or None, which provider answered or why not). `for_admin` posts (content ideas,
    video scripts) may name the platform and the software; member posts may not."""
    order = _order(settings)
    if not order:
        return None, "llm off"
    system = settings.get("persona") or ""
    if for_admin:
        system = settings.get("admin_persona") or system
    prompt = f"Task: {task}\n\nFacts (the only facts you may use):\n{json.dumps(facts, default=str, indent=1)}"
    if image_path:
        prompt += "\n\nThe attached chart shows the same market; you may describe what is visible on it."
    model = settings.get("llm_model") or ""
    why = []
    for p in order:
        try:
            out = await raw(p, system, prompt, model if p == order[0] else "", image_path, max_tokens)
        except Exception as e:  # noqa: BLE001
            why.append(f"{p}: {type(e).__name__}: {str(e)[:120]}")
            continue
        text = clean(out, max_len=max_len, allow_source_words=for_admin)
        if text:
            return text, p
        why.append(f"{p}: text failed the rules filter")
    return None, "; ".join(why)[:400]


# ── fallbacks (no LLM) ────────────────────────────────────────────────────────

def review_fallback(kind: str, facts: dict[str, Any]) -> str:
    """A plain market note from the numbers when no LLM answers."""
    hello = {"morning": "Good morning fam ☀️", "afternoon": "Afternoon check-in 📊", "night": "Evening wrap 🌙"}.get(kind, "Market check")
    lines = [hello]
    for m in facts.get("markets") or []:
        move = m.get("change_pips_label") or ""
        lvl = []
        if m.get("resistance"):
            lvl.append(f"resistance {T.px(m['resistance'])}")
        if m.get("support"):
            lvl.append(f"support {T.px(m['support'])}")
        lines.append(f"{m['name']} at {T.px(m['price'])}{(', ' + move + ' today') if move else ''}. "
                     + ("Watching " + " and ".join(lvl) + "." if lvl else ""))
    ev = facts.get("events") or []
    if ev:
        lines.append("News to watch: " + ", ".join(T.e(x) for x in ev[:4]) + ".")
    lines.append(T.RISK_LINE)
    return T.e("\n".join(lines)).replace("&amp;", "&")


def fallback(kind: str, facts: dict[str, Any]) -> str:
    if kind in ("morning", "afternoon", "night", "midday"):
        return review_fallback("afternoon" if kind == "midday" else kind, facts)
    if kind == "education":
        return ("📚 <b>Quick lesson: the buy limit</b>\nA buy limit waits below the market and fills only if price "
                "comes down to it. When we post an entry below the current price, set a buy limit and you "
                "don't have to watch the chart.")
    if kind == "vip_promo":
        return ("🔥 Want every signal, not just the ones posted here?\nVIP gets all our setups in real time, "
                "with entries, SL and every TP update. Tap the button below to join.")
    return ""


def script_fallback(moment: str, facts: dict[str, Any]) -> str:
    """A plain video outline for the admin when no LLM is available."""
    lines = [f"🎬 Video idea: {moment}", "Talking points:"]
    for k, v in facts.items():
        lines.append(f"• {k.replace('_', ' ')}: {v}")
    lines.append("📸 Screenshot needed: the trade on the chart (entry, SL and the targets hit).")
    lines.append("Close: invite viewers to the free group and explain how VIP works.")
    return T.e("\n".join(lines))
