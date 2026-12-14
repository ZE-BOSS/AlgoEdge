"""
backend/services/llm_service.py

LLM analysis service: Claude + OpenAI + Gemini providers.
Source: TradingBot_MasterPlan-2.md Section 9
"""

from typing import Any

from backend.utils.logger import get_logger

logger = get_logger(__name__)

# Why an SDK did not load, kept so "not available" can say so. "Install the
# SDK" was the only message, and the measured cause on 2026-10-16 was an SDK
# that WAS installed with a compiled dependency (`jiter`) stripped out of the
# venv by Windows Application Control.
IMPORT_ERRORS: dict[str, str] = {}

try:
    import anthropic
    HAS_ANTHROPIC = True
except ImportError as _e:
    HAS_ANTHROPIC = False
    IMPORT_ERRORS["anthropic"] = f"{type(_e).__name__}: {_e}"

try:
    import openai
    HAS_OPENAI = True
except ImportError as _e:
    HAS_OPENAI = False
    IMPORT_ERRORS["openai"] = f"{type(_e).__name__}: {_e}"

try:
    from google import genai
    HAS_GEMINI = True
except ImportError as _e:
    HAS_GEMINI = False
    IMPORT_ERRORS["gemini"] = f"{type(_e).__name__}: {_e}"


# The longest a provider call may hold a request before it is abandoned.
LLM_CALL_TIMEOUT_S = 900


async def _off_loop(coro):
    """Run a provider coroutine on its OWN event loop in a worker thread.

    The Anthropic SDK verifies TLS with `truststore`, which on Windows builds
    the certificate chain through a BLOCKING CryptoAPI call inside the async
    handshake - on the caller's event loop. Measured 2026-10-16: one analysis
    request sat in `_get_and_verify_cert_chain` for 12+ minutes, and because it
    was the API's loop, every endpoint (health included) hung with it. On the
    VPS that loop also serves the live dashboard. A worker thread with its own
    loop confines a slow handshake to the one request that caused it; the
    timeout stops that request from waiting forever.
    """
    import asyncio
    try:
        return await asyncio.wait_for(asyncio.to_thread(asyncio.run, coro),
                                      timeout=LLM_CALL_TIMEOUT_S)
    except asyncio.TimeoutError as exc:
        raise RuntimeError(f"the provider did not answer within {LLM_CALL_TIMEOUT_S}s") from exc


class LLMUnavailable(RuntimeError):
    """The provider could not produce an answer: missing SDK or key, budget
    refusal, or an API error. Raised only in `strict` mode, so a caller that
    shows or STORES the result never mistakes an error message for analysis."""


# Default models per provider.
#
# Two Anthropic ids here were wrong before Phase 13 and would have failed at
# call time: the default was pinned to `claude-sonnet-4-20250514`, and the fast
# model to `claude-haiku-4-5-20250514` — a date-suffixed variant of an id that
# does not take a date suffix, so every fast-path request would have 404'd. The
# current ids are complete as written; do not append dates to them.
DEFAULT_MODELS = {
    "anthropic": "claude-opus-5",
    "openai": "gpt-4o",
    "gemini": "gemini-1.5-pro",
}

FAST_MODELS = {
    "anthropic": "claude-haiku-4-5",
    "openai": "gpt-4o-mini",
    "gemini": "gemini-1.5-flash",
}

# Environment variables consulted when no key is passed to the constructor.
#
# CLAUDE_API_KEY is included because that is what the shipped `.env` actually
# uses, and the mismatch was silent: the key was present, valid and 108
# characters of `sk-ant-...`, resolve_key() returned "" because it only looked
# for the other two names, and every request failed authentication with nothing
# in the logs to say the key had simply been looked up under the wrong name.
_KEY_ENV = {
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_API_KEY"),
    "openai": ("OPENAI_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
}

# ── Model registry ───────────────────────────────────────────────────────
#
# `max_output` is each model's REAL ceiling, not a house cap. You asked for max
# tokens uncapped, and this is what "uncapped" actually means per model — there
# is no single number that is simultaneously correct for Opus 5 (128K) and
# Haiku 4.5 (64K), so the ceiling is looked up rather than assumed.
#
# The 128K ceilings are only safe because `_call_anthropic` streams. The SDK
# requires streaming at that size: a non-streaming request with max_tokens set
# this high will hit the HTTP timeout before the model finishes. Do not
# "simplify" that call back to messages.create().
#
# `supports_thinking` gates the adaptive-thinking parameter: Haiku 4.5 predates
# it and returns an error if it is sent. `supports_effort` gates
# output_config.effort for the same reason.
ANTHROPIC_MODELS: dict[str, dict] = {
    "claude-opus-5": {
        "label": "Claude Opus 5",
        "tier": "flagship",
        "context": 1_000_000,
        "max_output": 128_000,
        "input_per_mtok": 5.00,
        "output_per_mtok": 25.00,
        "supports_thinking": True,
        "supports_effort": True,
        "note": "Best general analysis. Thinking on by default.",
    },
    "claude-fable-5": {
        "label": "Claude Fable 5",
        "tier": "frontier",
        "context": 1_000_000,
        "max_output": 128_000,
        "input_per_mtok": 10.00,
        "output_per_mtok": 50.00,
        "supports_thinking": True,
        "supports_effort": True,
        "note": "Most capable. Thinking always on; highest cost.",
    },
    "claude-opus-4-8": {
        "label": "Claude Opus 4.8",
        "tier": "flagship",
        "context": 1_000_000,
        "max_output": 128_000,
        "input_per_mtok": 5.00,
        "output_per_mtok": 25.00,
        "supports_thinking": True,
        "supports_effort": True,
        "note": "Previous Opus generation.",
    },
    "claude-sonnet-5": {
        "label": "Claude Sonnet 5",
        "tier": "balanced",
        "context": 1_000_000,
        "max_output": 128_000,
        "input_per_mtok": 3.00,
        "output_per_mtok": 15.00,
        "supports_thinking": True,
        "supports_effort": True,
        "note": "Good cost/quality balance for bulk analysis.",
    },
    "claude-sonnet-4-6": {
        "label": "Claude Sonnet 4.6",
        "tier": "balanced",
        "context": 1_000_000,
        "max_output": 128_000,
        "input_per_mtok": 3.00,
        "output_per_mtok": 15.00,
        "supports_thinking": True,
        "supports_effort": True,
        "note": "Previous Sonnet generation.",
    },
    "claude-haiku-4-5": {
        "label": "Claude Haiku 4.5",
        "tier": "fast",
        "context": 200_000,
        "max_output": 64_000,
        "input_per_mtok": 1.00,
        "output_per_mtok": 5.00,
        # Predates adaptive thinking and output_config.effort — sending either
        # is an API error, not a silently ignored field.
        "supports_thinking": False,
        "supports_effort": False,
        "note": "Cheapest and fastest. Use for high-volume or simple checks.",
    },
}

# Effort levels, in the order the UI should present them. `high` is the API
# default; `max` trades cost for correctness.
EFFORT_LEVELS = ["low", "medium", "high", "xhigh", "max"]
DEFAULT_EFFORT = "high"

# Fallback ceiling for a provider/model with no registry entry. Deliberately
# generous — the point of this change is to stop truncating answers.
FALLBACK_MAX_TOKENS = 32_000


def resolve_max_tokens(provider: str, model: str, requested: int | None = None) -> int:
    """
    The output ceiling for one request.

    `requested` lets a caller ask for LESS (a cheap quick answer) but never
    more than the model can actually produce — an over-large max_tokens is a
    400, not a bigger answer.
    """
    if provider == "anthropic":
        ceiling = ANTHROPIC_MODELS.get(model, {}).get("max_output", FALLBACK_MAX_TOKENS)
    else:
        ceiling = FALLBACK_MAX_TOKENS
    # ...and never above the budget's per-call ceiling. The model ceiling (128K)
    # predates llm_budget (32K per call), and the budget REFUSES a request over
    # its ceiling - so every call that did not name a smaller max_tokens (the
    # Journal and Backtester "Analyse") was refused outright. Capping here keeps
    # the guard and makes the default request one it accepts.
    from backend.services.llm_budget import llm_budget
    ceiling = min(ceiling, int(llm_budget.max_tokens_per_call))
    if requested and requested > 0:
        return min(requested, ceiling)
    return ceiling


def model_info(provider: str, model: str) -> dict:
    if provider == "anthropic":
        return ANTHROPIC_MODELS.get(model, {})
    return {}


def _join(system: str | None, prompt: str) -> str:
    """Fold a system prompt into a single-prompt provider's input."""
    return f"{system}\n\n{prompt}" if system else prompt


class LLMService:
    """Multi-provider LLM analysis service."""

    def __init__(self, api_keys: dict[str, str] | None = None, caller: str = "unknown"):
        self.api_keys = api_keys or {}
        # [P3.12] Tags this service's spend in the daily budget breakdown, so
        # "which instrument / which feature is expensive" is answerable rather
        # than a single undifferentiated total.
        self.caller = caller

    def resolve_key(self, provider: str) -> str:
        """
        Find a provider's key: explicit constructor argument first, then the
        environment.

        The environment fallback matters because every call site constructs
        `LLMService()` with no arguments, so before this the key was always the
        empty string and every request failed authentication.
        """
        explicit = self.api_keys.get(provider)
        if explicit:
            return explicit
        import os
        for name in _KEY_ENV.get(provider, ()):
            val = os.environ.get(name)
            if val:
                return val
        return ""

    def available_providers(self) -> dict[str, dict]:
        """Which providers are installed AND have a usable key."""
        installed = {"anthropic": HAS_ANTHROPIC, "openai": HAS_OPENAI, "gemini": HAS_GEMINI}
        return {
            name: {
                "installed": ok,
                "import_error": IMPORT_ERRORS.get(name, ""),
                "configured": bool(self.resolve_key(name)),
                "default_model": DEFAULT_MODELS[name],
                "fast_model": FAST_MODELS[name],
                # The full catalogue, so the frontend can offer a real model
                # picker with context/ceiling/price rather than a hardcoded
                # two-entry dropdown.
                "models": self.models_for(name),
            }
            for name, ok in installed.items()
        }

    @staticmethod
    def models_for(provider: str) -> list[dict]:
        """
        Selectable models for a provider, cheapest-capable last.

        Only Anthropic has a curated registry — that is the provider this
        platform actually runs on, and inventing per-model ceilings for the
        others would be guessing. The other two report their default and fast
        ids so the picker still has something valid to show.
        """
        if provider == "anthropic":
            return [
                {"id": mid, **meta} for mid, meta in ANTHROPIC_MODELS.items()
            ]
        seen, out = set(), []
        for mid in (DEFAULT_MODELS.get(provider), FAST_MODELS.get(provider)):
            if mid and mid not in seen:
                seen.add(mid)
                out.append({
                    "id": mid,
                    "label": mid,
                    "tier": "default" if mid == DEFAULT_MODELS.get(provider) else "fast",
                    "max_output": FALLBACK_MAX_TOKENS,
                    "supports_thinking": False,
                    "supports_effort": False,
                })
        return out

    async def analyze_trade(
        self,
        trade: Any,
        provider: str = "anthropic",
        model: str | None = None,
    ) -> str:
        """
        Analyze a single trade post-close.
        Source: TradingBot_MasterPlan-2.md Section 9.2 — Single Trade Analysis
        """
        prompt = self._build_trade_prompt(trade)
        model = model or DEFAULT_MODELS.get(provider, "")
        return await self._call_provider(provider, model, prompt)

    async def analyze_series(
        self,
        trades: list,
        provider: str = "anthropic",
        model: str | None = None,
    ) -> str:
        """Analyze a series of recent trades."""
        prompt = self._build_series_prompt(trades)
        model = model or DEFAULT_MODELS.get(provider, "")
        return await self._call_provider(provider, model, prompt)

    async def custom_question(
        self,
        question: str,
        context_data: dict | None = None,
        provider: str = "anthropic",
    ) -> str:
        """Answer a custom user question about their trading data."""
        prompt = f"Trading context:\n{context_data}\n\nUser question: {question}"
        model = DEFAULT_MODELS.get(provider, "")
        return await self._call_provider(provider, model, prompt)

    def _build_trade_prompt(self, trade: Any) -> str:
        """Build structured prompt for single trade analysis."""
        return f"""Analyze this completed trade:

Symbol: {getattr(trade, 'symbol', 'N/A')}
Direction: {getattr(trade, 'direction', 'N/A')}
Entry: {getattr(trade, 'entry_price', 0)}
Exit: {getattr(trade, 'exit_price', 0)}
Stop Loss: {getattr(trade, 'stop_loss', 0)}
Take Profit: {getattr(trade, 'take_profit', 0)}
P&L: {getattr(trade, 'pnl', 0)}
Risk/Reward: {getattr(trade, 'risk_reward', 0)}
Exit Reason: {getattr(trade, 'exit_reason', 'N/A')}

Provide:
1. Entry quality score (1-10) and reasoning
2. SMC confluence assessment
3. Trade management review (BE, trailing, partial closes)
4. One specific actionable takeaway
5. Risk flag if any parameter violated best practices"""

    def _build_series_prompt(self, trades: list) -> str:
        """Build prompt for trade series analysis."""
        summary = "\n".join([
            f"Trade {i+1}: {t.get('symbol')} {t.get('direction')} P&L={t.get('pnl', 0):.2f}"
            for i, t in enumerate(trades)
        ])
        return f"""Analyze this series of {len(trades)} trades:\n\n{summary}\n
Provide:
1. Pattern detection across the series
2. Session performance breakdown
3. Correlation between confluence score and outcomes
4. Specific parameter adjustment recommendations"""

    async def _call_provider(
        self,
        provider: str,
        model: str,
        prompt: str,
        system: str | None = None,
        max_tokens: int | None = None,
        effort: str | None = None,
        strict: bool = False,
        tools: list | None = None,
    ) -> str:
        """Route to the correct LLM provider. `tools` (Anthropic only): server tools such as web search.

        Without `strict`, a failure comes back as a sentence, which is what the
        older callers display. With it, the failure RAISES `LLMUnavailable`:
        the analysis route used to return that sentence as HTTP 200 and save
        it to the history as if it were an answer.
        """
        def fail(msg: str) -> str:
            if strict:
                raise LLMUnavailable(msg)
            return msg

        self._last_refusal = False
        try:
            if provider == "anthropic" and HAS_ANTHROPIC:
                out = await _off_loop(self._call_anthropic(
                    model, prompt, system=system, max_tokens=max_tokens, effort=effort, tools=tools
                ))
                if strict and self._last_refusal:
                    raise LLMUnavailable(out)
                return out
            # OpenAI/Gemini keep their existing single-prompt shape; `system`
            # is prepended rather than sent as a separate field.
            elif provider == "openai" and HAS_OPENAI:
                return await _off_loop(self._call_openai(
                    model, _join(system, prompt), max_tokens=max_tokens))
            elif provider == "gemini" and HAS_GEMINI:
                return await _off_loop(self._call_gemini(model, _join(system, prompt)))
            else:
                why = IMPORT_ERRORS.get(provider)
                return fail(f"Provider '{provider}' is not available"
                            + (f" - its SDK failed to import ({why})." if why
                               else ". Install the SDK."))
        except LLMUnavailable:
            raise
        except Exception as e:
            logger.error(f"LLM call failed ({provider}): {e}")
            return fail(f"Analysis failed: {e!s}")

    async def _call_anthropic(
        self,
        model: str,
        prompt: str,
        system: str | None = None,
        max_tokens: int | None = None,
        effort: str | None = None,
        tools: list | None = None,
    ) -> str:
        """
        Call the Claude API. `tools`: Anthropic server tools (e.g. web search), run by the API itself.

        Streaming rather than a plain create(): analysis prompts carry a whole
        backtest's diagnostics and the answers are long, and a non-streaming
        request at this `max_tokens` risks hitting the SDK's HTTP timeout.
        `get_final_message()` collapses the stream back to one message, so the
        caller sees no difference.

        Adaptive thinking is on because these are genuinely analytical questions
        — "why is this strategy's expectancy negative" is not a lookup.
        """
        # Set while the return value is an explanation rather than an answer,
        # so `_call_provider(strict=True)` raises instead of passing it on.
        self._last_refusal = True
        key = self.resolve_key("anthropic")
        if not key:
            return (
                "No Anthropic API key configured. Add one in Settings -> AI, or "
                "set ANTHROPIC_API_KEY in the "
                "backend environment — the key stays server-side and is never "
                "sent to the browser."
            )
        # [P3.12] Budget gate. Enforced HERE, at the point of spend, rather than
        # in whichever caller happens to remember — the Phase 3 agent design is
        # 8 instruments on a 15-minute trigger, and the expensive failures
        # (a retry loop, a double-firing scheduler, a context builder that stops
        # truncating) are exactly the ones no caller would guard against.
        from backend.services.llm_budget import BudgetExceeded, llm_budget
        _requested = resolve_max_tokens("anthropic", model, max_tokens)
        try:
            llm_budget.check("anthropic", model, _requested)
        except BudgetExceeded as e:
            logger.error(f"[LLM] refused: {e}")
            return f"LLM call refused — {e}"

        client = anthropic.AsyncAnthropic(api_key=key)
        info = model_info("anthropic", model)
        kwargs: dict = {
            "model": model,
            # The model's own ceiling, not a house cap. Safe only because this
            # call streams — see resolve_max_tokens' note.
            "max_tokens": resolve_max_tokens("anthropic", model, max_tokens),
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        # Haiku 4.5 predates adaptive thinking and output_config.effort;
        # sending either is an API error, not a silently ignored field.
        if info.get("supports_thinking", not model.startswith("claude-haiku")):
            # display="summarized" because the default on the 5-family is
            # "omitted", which makes a long analysis look like a dead UI.
            kwargs["thinking"] = {"type": "adaptive", "display": "summarized"}
        if info.get("supports_effort", False):
            kwargs["output_config"] = {"effort": effort or DEFAULT_EFFORT}

        async with client.messages.stream(**kwargs) as stream:
            message = await stream.get_final_message()

        # [P3.12] Book the actual spend from the API's own usage figures, not an
        # estimate of the prompt — thinking tokens and cache reads only show up
        # here, and they are most of the cost on the 5-family.
        try:
            _u = getattr(message, "usage", None)
            _st = llm_budget.record(
                "anthropic", model,
                int(getattr(_u, "input_tokens", 0) or 0),
                int(getattr(_u, "output_tokens", 0) or 0),
                caller=self.caller,
            )
            logger.info(f"[LLM] {model} {getattr(_u, 'input_tokens', 0)}in/"
                        f"{getattr(_u, 'output_tokens', 0)}out | day "
                        f"${_st['cost_usd']:.4f}/${_st['daily_cost_cap_usd']:.2f}")
        except Exception as _e:  # never let accounting kill a completed call
            logger.warning(f"[LLM_BUDGET] spend not recorded: {_e}")

        if getattr(message, "stop_reason", None) == "refusal":
            detail = getattr(message, "stop_details", None)
            return f"The model declined this request ({getattr(detail, 'category', 'unspecified')})."

        self._last_refusal = False
        return "".join(b.text for b in message.content if b.type == "text")

    async def _call_openai(self, model: str, prompt: str, max_tokens: int | None = None) -> str:
        """Call OpenAI API."""
        client = openai.AsyncOpenAI(api_key=self.resolve_key("openai"))
        response = await client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=resolve_max_tokens("openai", model, max_tokens),
        )
        return response.choices[0].message.content

    async def _call_gemini(self, model: str, prompt: str) -> str:
        """Call Google Gemini API."""
        client = genai.Client(api_key=self.resolve_key("gemini"))
        response = await client.aio.models.generate_content(
            model=model,
            contents=prompt
        )
        return response.text
