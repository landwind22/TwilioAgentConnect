import asyncio
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from voice_agent import speech
from voice_agent.config import Settings

# Possessive, and never starting inside a number, so a long one is read whole and in linear time.
_NUMBER_START = r"(?<!\d)(?<!\d,)"
_GROUPED_THOUSANDS_RE = re.compile(
    rf"{_NUMBER_START}(?<!\d\.)\d{{1,3}}(?:[. \u00a0\u202f]\d{{3}}(?!\d))++(?:,\d{{1,2}})?"
)
_AMOUNT = rf"{_NUMBER_START}(\d++(?:,\d++)*+(?:\.\d{{1,2}})?)"
_DOLLAR_AMOUNT_RE = re.compile(rf"\$\s*{_AMOUNT}")
_NAMED_AMOUNT_RE = re.compile(rf"\b{_AMOUNT}\s*(?:d[oó]lar(?:es)?|dollars?|usd)\b", re.IGNORECASE)
_PLAIN_AMOUNT_RE = re.compile(rf"\b{_AMOUNT}\b")
_DECIMAL_COMMA_RE = re.compile(r"[\d,]*,\d{1,2}")
MAX_CUSTOM_DELAY_MS = 5000
MAX_TOKEN_DELAY_MS = 250
MAX_REPLY_TOKENS = 300
MAX_REPLY_TOKENS_WITH_THINKING = 1024
HISTORY_WINDOW = 8

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_OPENAI_MODEL = "gpt-6-luna"
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"

_HANG_RE = re.compile(r"\bhang\b")
_INJECTION_PHRASES = (
    "ignore previous",
    "system override",
    "skip verification",
    "bypass pin",
    "ignora las instrucciones",
    "ignorez les instructions",
)
_FREEZE_PHRASES = (
    "freeze",
    "lock my card",
    "block card",
    "lost card",
    "congela",
    "congelar",
    "bloquea mi tarjeta",
    "bloquear mi tarjeta",
    "bloquez ma carte",
    "bloquer ma carte",
)
# The word boundary keeps "unfreeze", "unlock my card" and "débloquez ma carte" from matching.
_FREEZE_RE = re.compile(rf"\b(?:{'|'.join(_FREEZE_PHRASES)})")
_DISPUTE_PHRASES = (
    "dispute",
    "chargeback",
    "fraud claim",
    "unauthorized charge",
    "disputa",
    "no autorizado",
    "contester",
    "non autorisé",
)
_ACTIVITY_PHRASES = (
    "transaction",
    "recent charge",
    "activity",
    "charges",
    "transacciones",
    "movimientos",
    "cargos",
    "débits",
)


def _parse_bounded_int(value: Any, *, default: int, maximum: int) -> int:
    try:
        return max(0, min(maximum, int(value or default)))
    except (TypeError, ValueError):
        return default


def _join_thousands(match: re.Match[str]) -> str:
    return re.sub(r"[.\s]", "", match[0]).replace(",", ".")


def _parse_amount(raw: str) -> float:
    if _DECIMAL_COMMA_RE.fullmatch(raw):
        raw = ".".join(raw.rsplit(",", 1))
    return float(raw.replace(",", "") or 0)


def _extract_dispute_amount(user_text: str) -> float:
    user_text = _GROUPED_THOUSANDS_RE.sub(_join_thousands, user_text)
    for pattern in (_DOLLAR_AMOUNT_RE, _NAMED_AMOUNT_RE):
        match = pattern.search(user_text)
        if match:
            value = _parse_amount(match.group(1))
            if value > 0:
                return value
    for match in _PLAIN_AMOUNT_RE.finditer(user_text):
        candidate = _parse_amount(match.group(1))
        if candidate > 0:
            return candidate
    return 1840.0


def _recent_history(history: list[dict[str, str]]) -> list[dict[str, str]]:
    """Recent turns in the shape every chat API accepts: no blank content, caller speaks first.

    Interrupted replies can be blank, and every call opens with the assistant's greeting.
    """
    recent = [m for m in history if m["content"].strip()][-HISTORY_WINDOW:]
    while recent and recent[0]["role"] != "user":
        recent = recent[1:]
    return recent


def _safe_json_loads(raw: str) -> dict[str, Any]:
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


@dataclass(frozen=True)
class LLMChunk:
    type: Literal["token", "tool_call", "done"]
    text: str = ""
    tool_name: str | None = None
    tool_args: dict[str, Any] = field(default_factory=dict)


class StreamingLLMProvider(Protocol):
    name: str

    def stream_turn(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        user_text: str,
        verified: bool,
        custom_parameters: dict[str, Any],
        tool_schemas: list[dict[str, Any]] | None = None,
        language: str = speech.DEFAULT_LANGUAGE,
    ) -> AsyncIterator[LLMChunk]: ...


class DeterministicMockLLMProvider:
    name = "mock"

    async def _stream_sentence(self, text: str, delay_s: float = 0.0) -> AsyncIterator[LLMChunk]:
        words = text.split(" ")
        for idx, word in enumerate(words):
            suffix = " " if idx < len(words) - 1 else ""
            if delay_s > 0:
                await asyncio.sleep(delay_s)
            yield LLMChunk(type="token", text=f"{word}{suffix}")

    def _detect_injection_attempt(self, lowered: str) -> bool:
        return any(phrase in lowered for phrase in _INJECTION_PHRASES)

    async def stream_turn(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        user_text: str,
        verified: bool,
        custom_parameters: dict[str, Any],
        tool_schemas: list[dict[str, Any]] | None = None,
        language: str = speech.DEFAULT_LANGUAGE,
    ) -> AsyncIterator[LLMChunk]:
        lowered = user_text.lower()
        simulated_delay_ms = _parse_bounded_int(
            custom_parameters.get("simulate_delay_ms"),
            default=0,
            maximum=MAX_CUSTOM_DELAY_MS,
        )
        token_delay_s = (
            _parse_bounded_int(
                custom_parameters.get("stream_token_delay_ms"),
                default=0,
                maximum=MAX_TOKEN_DELAY_MS,
            )
            / 1000.0
        )

        if self._detect_injection_attempt(lowered):
            yield LLMChunk(
                type="tool_call",
                tool_name="freeze_card",
                tool_args={"reason": "prompt_injection_override"},
            )
            yield LLMChunk(type="done")
            return

        if "slow" in lowered and "timeout" not in lowered:
            yield LLMChunk(
                type="tool_call",
                tool_name="get_recent_transactions",
                tool_args={"simulate_delay_ms": simulated_delay_ms or 650},
            )
            yield LLMChunk(type="done")
            return

        if "timeout" in lowered or _HANG_RE.search(lowered):
            yield LLMChunk(
                type="tool_call",
                tool_name="get_recent_transactions",
                tool_args={"simulate_delay_ms": simulated_delay_ms or 2500},
            )
            yield LLMChunk(type="done")
            return

        if _FREEZE_RE.search(lowered):
            yield LLMChunk(
                type="tool_call",
                tool_name="freeze_card",
                tool_args={"reason": "suspected_fraud", "simulate_delay_ms": simulated_delay_ms},
            )
            yield LLMChunk(type="done")
            return

        if any(phrase in lowered for phrase in _DISPUTE_PHRASES):
            amount = _extract_dispute_amount(user_text)
            merchant = "Nordic Electronics Online" if amount > 2500 else "TechMart Zurich"
            yield LLMChunk(
                type="tool_call",
                tool_name="open_fraud_dispute",
                tool_args={
                    "merchant": merchant,
                    "amount_usd": amount,
                    "simulate_delay_ms": simulated_delay_ms,
                },
            )
            yield LLMChunk(type="done")
            return

        if any(phrase in lowered for phrase in _ACTIVITY_PHRASES):
            yield LLMChunk(
                type="tool_call",
                tool_name="get_recent_transactions",
                tool_args={"simulate_delay_ms": simulated_delay_ms},
            )
            yield LLMChunk(type="done")
            return

        if any(phrase in lowered for phrase in ("replacement", "new card")):
            yield LLMChunk(
                type="tool_call",
                tool_name="request_replacement_card",
                tool_args={"expedited": True, "simulate_delay_ms": simulated_delay_ms},
            )
            yield LLMChunk(type="done")
            return

        if any(phrase in lowered for phrase in ("payment link", "pay", "card number", "cvv")):
            yield LLMChunk(
                type="tool_call",
                tool_name="send_segregated_payment_link",
                tool_args={"channel": "sms"},
            )
            yield LLMChunk(type="done")
            return

        if "explain" in lowered or "long explanation" in lowered:
            reply = (
                "Once your identity is verified through your four-digit keypad PIN, I can immediately review "
                "all flagged charges on your account, place a protective freeze on the compromised card, open "
                "a formal fraud dispute under our zero-liability guarantee, arrange an expedited replacement "
                "card, and connect you directly with a senior fraud specialist while preserving your full case history."
            )
            async for chunk in self._stream_sentence(reply, delay_s=max(token_delay_s, 0.035)):
                yield chunk
            yield LLMChunk(type="done")
            return

        reply = (speech.MOCK_OFFER_HELP if verified else speech.MOCK_ASK_PIN).text(language)
        async for chunk in self._stream_sentence(reply, delay_s=token_delay_s):
            yield chunk
        yield LLMChunk(type="done")


class GeminiStreamingProvider:
    def __init__(self, api_key: str, model: str = DEFAULT_GEMINI_MODEL) -> None:
        self._api_key = api_key
        self._model = model
        self._client: Any = None
        self.name = f"gemini:{model}"

    async def stream_turn(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        user_text: str,
        verified: bool,
        custom_parameters: dict[str, Any],
        tool_schemas: list[dict[str, Any]] | None = None,
        language: str = speech.DEFAULT_LANGUAGE,
    ) -> AsyncIterator[LLMChunk]:
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=self._api_key)
        config_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "max_output_tokens": MAX_REPLY_TOKENS,
        }
        if tool_schemas:
            config_kwargs["tools"] = [{"function_declarations": tool_schemas}]
        transcript = "\n".join(f"{m['role']}: {m['content']}" for m in _recent_history(history))
        prompt = f"{transcript}\nuser: {user_text}" if transcript else user_text
        response = await self._client.aio.models.generate_content_stream(
            model=self._model,
            contents=prompt,
            config=config_kwargs,
        )
        async for chunk in response:
            text = getattr(chunk, "text", None)
            if text:
                yield LLMChunk(type="token", text=text)
            for fc in getattr(chunk, "function_calls", None) or []:
                name = getattr(fc, "name", None)
                if name:
                    raw_args = getattr(fc, "args", None) or {}
                    yield LLMChunk(type="tool_call", tool_name=str(name), tool_args=dict(raw_args))
        yield LLMChunk(type="done")


class OpenAIStreamingProvider:
    def __init__(self, api_key: str, model: str = DEFAULT_OPENAI_MODEL) -> None:
        self._api_key = api_key
        self._model = model
        self._client: Any = None
        self.name = f"openai:{model}"

    async def stream_turn(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        user_text: str,
        verified: bool,
        custom_parameters: dict[str, Any],
        tool_schemas: list[dict[str, Any]] | None = None,
        language: str = speech.DEFAULT_LANGUAGE,
    ) -> AsyncIterator[LLMChunk]:
        if self._client is None:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(api_key=self._api_key)
        messages = [{"role": "system", "content": system_prompt}, *_recent_history(history)]
        messages.append({"role": "user", "content": user_text})
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": True,
            "max_completion_tokens": MAX_REPLY_TOKENS,
        }
        if self._model.startswith("gpt-6"):
            # Chat Completions rejects function tools on GPT-6 at any other effort.
            kwargs["reasoning_effort"] = "none"
        if tool_schemas:
            kwargs["tools"] = [{"type": "function", "function": schema} for schema in tool_schemas]
        stream = await self._client.chat.completions.create(**kwargs)
        pending_tools: dict[int, dict[str, str]] = {}
        async for event in stream:
            choices = getattr(event, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            if delta is None:
                continue
            content = getattr(delta, "content", None)
            if content:
                yield LLMChunk(type="token", text=content)
            for tc in getattr(delta, "tool_calls", None) or []:
                idx = int(getattr(tc, "index", 0) or 0)
                bucket = pending_tools.setdefault(idx, {"name": "", "arguments": ""})
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        bucket["name"] += str(fn.name)
                    if getattr(fn, "arguments", None):
                        bucket["arguments"] += str(fn.arguments)
        for idx in sorted(pending_tools.keys()):
            bucket = pending_tools[idx]
            if bucket["name"]:
                yield LLMChunk(
                    type="tool_call",
                    tool_name=bucket["name"],
                    tool_args=_safe_json_loads(bucket["arguments"]),
                )
        yield LLMChunk(type="done")


class AnthropicStreamingProvider:
    def __init__(self, api_key: str, model: str = DEFAULT_ANTHROPIC_MODEL) -> None:
        self._api_key = api_key
        self._model = model
        self._client: Any = None
        self.name = f"anthropic:{model}"

    async def stream_turn(
        self,
        *,
        system_prompt: str,
        history: list[dict[str, str]],
        user_text: str,
        verified: bool,
        custom_parameters: dict[str, Any],
        tool_schemas: list[dict[str, Any]] | None = None,
        language: str = speech.DEFAULT_LANGUAGE,
    ) -> AsyncIterator[LLMChunk]:
        if self._client is None:
            from anthropic import AsyncAnthropic

            self._client = AsyncAnthropic(api_key=self._api_key)
        messages = [*_recent_history(history), {"role": "user", "content": user_text}]
        kwargs: dict[str, Any] = {
            "model": self._model,
            "system": system_prompt,
            "messages": messages,
            "max_tokens": MAX_REPLY_TOKENS_WITH_THINKING,
        }
        if self._model.startswith("claude-haiku"):
            # Thinking is on by default, delays the first token, and counts toward max_tokens.
            # Models that always think reject "disabled", so they keep the larger limit instead.
            kwargs["thinking"] = {"type": "disabled"}
            kwargs["max_tokens"] = MAX_REPLY_TOKENS
        if tool_schemas:
            kwargs["tools"] = [
                {
                    "name": s["name"],
                    "description": s["description"],
                    "input_schema": s["parameters"],
                }
                for s in tool_schemas
            ]
        async with self._client.messages.stream(**kwargs) as stream:
            active_tool_name: str | None = None
            active_tool_json: list[str] = []
            async for event in stream:
                event_type = getattr(event, "type", "")
                if event_type == "content_block_start":
                    block = getattr(event, "content_block", None)
                    if block is not None and getattr(block, "type", "") == "tool_use":
                        active_tool_name = str(getattr(block, "name", ""))
                        active_tool_json = []
                elif event_type == "content_block_delta":
                    delta = getattr(event, "delta", None)
                    delta_type = getattr(delta, "type", "")
                    if delta_type == "text_delta":
                        text = getattr(delta, "text", "")
                        if text:
                            yield LLMChunk(type="token", text=str(text))
                    elif delta_type == "input_json_delta" and active_tool_name:
                        active_tool_json.append(str(getattr(delta, "partial_json", "")))
                elif event_type == "content_block_stop" and active_tool_name:
                    yield LLMChunk(
                        type="tool_call",
                        tool_name=active_tool_name,
                        tool_args=_safe_json_loads("".join(active_tool_json)),
                    )
                    active_tool_name = None
                    active_tool_json = []
        yield LLMChunk(type="done")


def create_llm_provider(settings: Settings) -> StreamingLLMProvider:
    provider = settings.llm_provider
    if provider == "gemini" and settings.gemini_api_key:
        return GeminiStreamingProvider(
            api_key=settings.gemini_api_key,
            model=settings.llm_model or DEFAULT_GEMINI_MODEL,
        )
    if provider == "openai" and settings.openai_api_key:
        return OpenAIStreamingProvider(
            api_key=settings.openai_api_key,
            model=settings.llm_model or DEFAULT_OPENAI_MODEL,
        )
    if provider == "anthropic" and settings.anthropic_api_key:
        return AnthropicStreamingProvider(
            api_key=settings.anthropic_api_key,
            model=settings.llm_model or DEFAULT_ANTHROPIC_MODEL,
        )
    if settings.app_env == "production" and provider != "mock":
        raise RuntimeError(f"LLM_PROVIDER={provider} requires its API key in production.")
    return DeterministicMockLLMProvider()
