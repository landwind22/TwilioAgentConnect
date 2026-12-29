import asyncio
import hashlib
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog
from starlette.websockets import WebSocketDisconnect, WebSocketDisconnected

from voice_agent import speech
from voice_agent.config import Settings
from voice_agent.guardrails.fsm import GuardrailEngine, GuardrailState
from voice_agent.handoff.manager import HandoffManager, HandoffPacket
from voice_agent.llm.provider import StreamingLLMProvider
from voice_agent.memory.conversation_memory import CallerMemoryContext, ConversationMemoryClient
from voice_agent.ops.bus import OpsEventBus
from voice_agent.protocol import (
    ConfigUpdatedEvent,
    DtmfEvent,
    EndSessionMessage,
    ErrorEvent,
    InfoEvent,
    InterruptEvent,
    LanguageMessage,
    OutboundRelayMessage,
    PromptEvent,
    SetupEvent,
    TextTokenMessage,
)
from voice_agent.security.redaction import PIIRedactor, RedactionResult, StreamingPIIRedactor
from voice_agent.services.twilio_trust import CallerTrustService
from voice_agent.speech import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES
from voice_agent.stores.durable import AuditEvent, DurableStore, WireFrame
from voice_agent.stores.hot_state import HotStateStore
from voice_agent.telemetry.tracing import span_context
from voice_agent.tools.runner import (
    TimeoutToolRunner,
    ToolOutcome,
    ToolSpec,
    export_tool_schemas,
)

logger = structlog.get_logger(__name__)
SendMessageCallback = Callable[[OutboundRelayMessage], Awaitable[None]]

RECONNECT_WINDOW_SECONDS = 120
HANDOFF_QUEUE_BUDGET_SECONDS = 2.0
TRANSFER_LOOKUP_BUDGET_SECONDS = 0.5

_ESCALATION_KEYWORDS = (
    "human",
    "representative",
    "live agent",
    "real person",
    "supervisor",
    "speak to someone",
    "manager",
    "transfer me",
    "hablar con una persona",
    "hablar con un",
    "hablar con alguien",
    "agente humano",
    "representante",
    "parler à une personne",
    "parler à un",
    "parler avec un",
    "parler à quelqu",
    "un humain",
    "superviseur",
)

_SYSTEM_PROMPT = (
    "You are Aegis Voice, a concise, calm bank fraud protection specialist speaking over a phone call. "
    "Respond in one or two short spoken sentences without markdown. Never ask callers to read card "
    "numbers, CVVs, or SSNs aloud; verification happens strictly via keypad PIN."
)


def _extract_config_updated_event(value: dict[str, Any]) -> ConfigUpdatedEvent:
    raw_session = value.get("session")
    session: dict[str, Any] = raw_session if isinstance(raw_session, dict) else {}
    lang_raw = value.get("language")
    language: str | None = None
    lang_cfg: dict[str, Any] = {}

    raw_session_lang = session.get("ttsLanguage") or session.get("transcriptionLanguage")
    if isinstance(raw_session_lang, str) and raw_session_lang:
        language = raw_session_lang

    if isinstance(lang_raw, str) and lang_raw:
        language = language or lang_raw
    elif isinstance(lang_raw, dict):
        code = lang_raw.get("code")
        if isinstance(code, str) and code:
            if language is None:
                language = code
                lang_cfg = lang_raw
            elif code == language:
                lang_cfg = lang_raw
        elif language and isinstance(lang_raw.get(language), dict):
            lang_cfg = lang_raw[language]
    elif isinstance(lang_raw, list) and language:
        for entry in lang_raw:
            if isinstance(entry, dict) and entry.get("code") == language:
                lang_cfg = entry
                break

    def _pick(key: str) -> str | None:
        raw = session.get(key) or lang_cfg.get(key) or value.get(key)
        return str(raw) if isinstance(raw, str) and raw else None

    return ConfigUpdatedEvent(
        type="config-updated",
        transcriptionProvider=_pick("transcriptionProvider"),
        ttsProvider=_pick("ttsProvider"),
        voice=_pick("voice"),
        language=language,
    )


@dataclass
class _Turn:
    turn_id: int
    started: float = field(default_factory=time.perf_counter)
    redactor: StreamingPIIRedactor = field(default_factory=StreamingPIIRedactor)
    first_token_ms: float | None = None
    tool_ms: float = 0.0
    filler_emitted: bool = False
    spoken: list[str] = field(default_factory=list)
    tool_events: list[dict[str, Any]] = field(default_factory=list)

    def elapsed_ms(self) -> float:
        return round((time.perf_counter() - self.started) * 1000, 2)

    @property
    def reply(self) -> str:
        return "".join(self.spoken).strip()


def _instant_latency(total_ms: float) -> dict[str, Any]:
    return {
        "guardrail_ms": total_ms,
        "llm_ttft_ms": 0.0,
        "tool_ms": 0.0,
        "total_ms": total_ms,
        "filler_emitted": False,
    }


def _unconfirmed(tool_name: str) -> str:
    return f"{tool_name} outcome unconfirmed, check before retrying"


def _describe_action(outcome: ToolOutcome, *, mutates: bool) -> str | None:
    if outcome.ok:
        if outcome.data.get("already_frozen"):
            return f"{outcome.tool_name} already_applied"
        if outcome.data.get("mutated", True):
            return f"{outcome.tool_name} succeeded"
        return f"{outcome.tool_name} no_op"
    if outcome.policy_code in ("TOOL_TIMEOUT", "TOOL_ERROR"):
        if mutates:
            return _unconfirmed(outcome.tool_name)
        return f"{outcome.tool_name} failed"
    return None


def _handoff_reason_for(outcome: ToolOutcome, guardrail: GuardrailState) -> str | None:
    if not outcome.requires_handoff:
        return None
    if outcome.policy_code == "POLICY_DENIED":
        return guardrail.handoff_reason_code or "high_risk_account_takeover"
    if outcome.policy_code in ("TOOL_TIMEOUT", "TOOL_ERROR"):
        return "runtime_error"
    if outcome.policy_code == "ESCALATION_REQUIRED":
        if outcome.tool_name == "open_fraud_dispute":
            return "high_value_dispute"
        return "high_risk_account_takeover"
    return "caller_requested_human"


def _names_another_provider(name: object, active: str) -> bool:
    return isinstance(name, str) and name.casefold() != active.casefold()


class TurnOrchestrator:
    def __init__(
        self,
        *,
        settings: Settings,
        hot_state: HotStateStore,
        durable: DurableStore,
        memory: ConversationMemoryClient,
        trust: CallerTrustService,
        llm: StreamingLLMProvider,
        tool_runner: TimeoutToolRunner,
        tools: dict[str, ToolSpec],
        handoff_manager: HandoffManager,
        ops_bus: OpsEventBus,
        send_fn: SendMessageCallback,
    ) -> None:
        self._settings = settings
        self._hot_state = hot_state
        self._durable = durable
        self._memory = memory
        self._trust = trust
        self._llm = llm
        self._tool_runner = tool_runner
        self._tools = tools
        self._handoff = handoff_manager
        self._ops = ops_bus
        self._send = send_fn

        self.call_sid = ""
        self.session_id = ""
        self.caller_phone = ""
        self.caller_masked = ""
        self.customer: dict[str, Any] | None = None
        self.custom_parameters: dict[str, Any] = {}
        self.memory_context = CallerMemoryContext(caller_phone="")
        self.guardrails = GuardrailEngine()

        self._connection_id = uuid.uuid4().hex
        self._owns_session = False
        self.active_turn_id = 0
        self._active_task: asyncio.Task[None] | None = None
        self._writes: dict[asyncio.Task[Any], int] = {}
        self._heard_before_interrupt: dict[int, str] = {}
        self._promised_transfer: str | None = None
        self._unfinished_write: str | None = None
        self._unsaved_frames: list[WireFrame] = []
        self._send_lock = asyncio.Lock()
        self._persist_lock = asyncio.Lock()
        self._dtmf_buffer: list[str] = []
        self._history: list[dict[str, str]] = []
        self._executed_actions: list[str] = []
        self._ttft_samples: list[float] = []
        self._persisted_assistant_turns: set[int] = set()
        self._status = "LIVE"
        self._closed = False
        self._handoff_sent = False
        self._handoff_in_progress = False
        self._handoff_done: asyncio.Event | None = None
        self._handoff_queued = False
        self._pending_handoff_packet: HandoffPacket | None = None
        self._active_language = DEFAULT_LANGUAGE
        self._active_stt_provider = settings.stt_provider
        self._active_tts_provider = settings.tts_provider

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _is_terminal_or_handoff(self) -> bool:
        return self._closed or self._handoff_sent or self._handoff_in_progress

    async def _emit_wire(self, msg: OutboundRelayMessage) -> None:
        payload = msg.model_dump(by_alias=True)
        async with self._send_lock:
            await self._send(msg)
        await self._record_frame("outbound", msg.type, payload)

    async def _record_frame(self, direction: str, frame_type: str, payload: dict[str, Any]) -> None:
        self._unsaved_frames.append(WireFrame(direction, frame_type, payload))
        await self._save_frames()

    async def _save_frames(self) -> None:
        if not self._unsaved_frames or not self.call_sid:
            return
        frames, self._unsaved_frames = self._unsaved_frames, []
        await self._shield_from_barge_in(self._durable.append_wire_frames(self.call_sid, frames))

    async def _shield_from_barge_in[T](self, write: Coroutine[Any, Any, T]) -> T:
        task = asyncio.create_task(write)
        self._writes[task] = self.active_turn_id
        task.add_done_callback(self._writes.pop)
        return await asyncio.shield(task)

    def _is_current(self, turn_id: int) -> bool:
        return turn_id == self.active_turn_id and not self._closed

    def _say(self, phrase: speech.Phrase) -> str:
        return phrase.text(self._active_language)

    async def _emit_token(self, turn_id: int, token: str, *, last: bool = False) -> bool:
        async with self._send_lock:
            if not self._is_current(turn_id):
                return False
            msg = TextTokenMessage(token=token, last=last, interruptible=True)
            await self._send(msg)
            self._unsaved_frames.append(
                WireFrame("outbound", msg.type, msg.model_dump(by_alias=True))
            )
        if last:
            await self._save_frames()
        return True

    async def _save_session(self, ttl_seconds: int) -> bool:
        actions = list(self._executed_actions)
        promised_transfer = self._promised_transfer
        if self._unfinished_write is not None:
            actions.append(_unconfirmed(self._unfinished_write))
            promised_transfer = promised_transfer or "runtime_error"
        return await self._hot_state.save_session(
            self.call_sid,
            {
                "owner": self._connection_id,
                "call_sid": self.call_sid,
                "stage": self.guardrails.state.stage.value,
                "status": self._status,
                "identity_verified": self.guardrails.state.identity_verified,
                "dtmf_buffer_len": len(self._dtmf_buffer),
                "guardrail": self.guardrails.state.model_dump(),
                "executed_actions": actions,
                "active_language": self._active_language,
                "promised_transfer": promised_transfer,
            },
            ttl_seconds=ttl_seconds,
        )

    async def _save_transfer_intent(self) -> None:
        """A reconnect that arrives before this connection closes reads the intent from here."""
        if self._is_terminal_or_handoff() and self._unfinished_write is None:
            return
        try:
            await asyncio.wait_for(
                self._save_session(self._settings.session_ttl_seconds),
                timeout=TRANSFER_LOOKUP_BUDGET_SECONDS,
            )
        except Exception as exc:
            logger.warning(
                "transfer_intent_not_saved",
                call_sid=self.call_sid,
                error_type=type(exc).__name__,
            )

    async def _claim_session(self) -> dict[str, Any] | None:
        held = await self._hot_state.claim_session(
            self.call_sid, self._connection_id, self._settings.session_ttl_seconds
        )
        self._owns_session = True
        return held

    async def _is_superseded(self, *, if_unknown: bool) -> bool:
        """Twilio may reconnect a call before this connection notices that its own socket is dead."""
        if not self._owns_session:
            return False
        try:
            held = await asyncio.wait_for(
                self._hot_state.get_session(self.call_sid), timeout=TRANSFER_LOOKUP_BUDGET_SECONDS
            )
        except Exception as exc:
            logger.error(
                "session_store_unavailable", call_sid=self.call_sid, error_type=type(exc).__name__
            )
            return if_unknown
        return held is not None and held.get("owner") != self._connection_id

    async def _persist_call_state(self, *, ended: bool = False) -> None:
        if not self.call_sid:
            return
        async with self._persist_lock:
            if not ended:
                if self._is_terminal_or_handoff():
                    return
                if not await self._save_session(self._settings.session_ttl_seconds):
                    return
            avg_ttft = (
                round(sum(self._ttft_samples) / len(self._ttft_samples), 2)
                if self._ttft_samples
                else None
            )
            last_ttft = round(self._ttft_samples[-1], 2) if self._ttft_samples else None
            ended_at = datetime.now(UTC).isoformat().replace("+00:00", "Z") if ended else None
            record = {
                "call_sid": self.call_sid,
                "session_id": self.session_id,
                "caller_phone": self.caller_phone,
                "caller_masked": self.caller_masked,
                "customer_id": self.customer["customer_id"] if self.customer else None,
                "customer_name": self.customer["full_name"] if self.customer else None,
                "stage": self.guardrails.state.stage.value,
                "status": self._status,
                "guardrail": self.guardrails.state.model_dump(),
                "avg_ttft_ms": avg_ttft,
                "last_ttft_ms": last_ttft,
                "ended_at": ended_at,
            }
            end_audit = (
                AuditEvent(self.call_sid, "CALL_ENDED", "INFO", "Call ended.")
                if self._status == "CLOSED"
                else None
            )
            await self._durable.upsert_call(record, end_audit)
            if ended:
                await self._hot_state.delete_session(self.call_sid)
        public_record = {k: v for k, v in record.items() if k != "caller_phone"}
        await self._ops.publish("call_updated", public_record)

    async def handle_setup(self, event: SetupEvent) -> None:
        self.call_sid = event.call_sid
        self.session_id = event.session_id
        self.caller_phone = event.from_number
        self.caller_masked = PIIRedactor.redact_phone(event.from_number)
        self.custom_parameters = dict(event.custom_parameters)

        setup_wire = event.model_dump(by_alias=True)
        setup_wire["from"] = self.caller_masked
        existing_session = await self._claim_session()
        await self._record_frame("inbound", "setup", setup_wire)
        waiting = await self._handoff.open_packet(self.call_sid)
        if waiting is not None:
            await self._resume_handoff(waiting)
            return

        if (
            existing_session is not None
            and existing_session.get("status") == "LIVE"
            and isinstance(existing_session.get("guardrail"), dict)
        ):
            self.guardrails = GuardrailEngine(
                GuardrailState.model_validate(existing_session["guardrail"])
            )
            self._executed_actions = [str(a) for a in existing_session.get("executed_actions", [])]
            saved_lang = str(existing_session.get("active_language") or DEFAULT_LANGUAGE)
            if saved_lang in SUPPORTED_LANGUAGES:
                self._active_language = saved_lang
            self.customer = await self._durable.get_customer_by_phone(self.caller_phone)
            self.memory_context = await self._memory.load_context(
                self.caller_phone,
                customer_id=self.customer["customer_id"] if self.customer else None,
            )
            prior = await self._durable.get_call_detail(event.call_sid)
            if prior is not None:
                self._history = [
                    {"role": str(t["role"]), "content": str(t["content"])}
                    for t in prior.get("turns", [])
                ]
                self.active_turn_id = max(
                    (int(t["turn_id"]) for t in prior.get("turns", [])),
                    default=0,
                )
            await self._durable.append_audit_event(
                self.call_sid,
                "SESSION_RECOVERED",
                "INFO",
                "Restored active session state after WebSocket reconnect.",
                metadata={
                    "stage": self.guardrails.state.stage.value,
                    "identity_verified": self.guardrails.state.identity_verified,
                    "restored_turns": len(self._history),
                    "active_language": self._active_language,
                    "connection_type": event.connection_type,
                    "reconnect_attempt": event.reconnect_attempt,
                },
            )
            self._promised_transfer = existing_session.get("promised_transfer")
            if await self._keep_promise():
                return
            self.active_turn_id += 1
            reconnect_greeting = self._say(
                speech.RECONNECT_VERIFIED
                if self.guardrails.state.identity_verified
                else speech.RECONNECT_UNVERIFIED
            )
            self._history.append({"role": "assistant", "content": reconnect_greeting})
            await self._durable.append_turn(
                self.call_sid,
                self.active_turn_id,
                "assistant",
                reconnect_greeting,
                latency=_instant_latency(0.4),
            )
            self._persisted_assistant_turns.add(self.active_turn_id)
            await self._persist_call_state()
            if self._active_language != DEFAULT_LANGUAGE:
                await self._emit_wire(
                    LanguageMessage(
                        ttsLanguage=self._active_language,
                        transcriptionLanguage=self._active_language,
                    )
                )
            await self._emit_token(self.active_turn_id, reconnect_greeting, last=True)
            return

        rate_key = hashlib.sha256(self.caller_phone.encode("utf-8")).hexdigest()[:16]
        rate_count = await self._hot_state.increment_rate_limit(rate_key, window_seconds=60)
        if rate_count > self._settings.rate_limit_max_calls_per_minute:
            await self._durable.append_audit_event(
                self.call_sid,
                "RATE_LIMIT_EXCEEDED",
                "WARN",
                f"Caller {self.caller_masked} exceeded call rate threshold ({rate_count}/min).",
            )
            await self.trigger_warm_handoff("runtime_error", urgency="NORMAL")
            return

        self.customer = await self._durable.get_customer_by_phone(self.caller_phone)
        risk = await self._trust.assess_caller(self.caller_phone, self.customer)
        self.guardrails.set_risk_score(risk.risk_score)
        self.memory_context = await self._memory.load_context(
            self.caller_phone,
            customer_id=self.customer["customer_id"] if self.customer else None,
        )

        await self._durable.append_audit_event(
            self.call_sid,
            "CALL_SETUP",
            "INFO",
            (
                f"Session initialized (risk={risk.risk_score}, sim_swap={risk.sim_swap_risk}, "
                f"memory_source={self.memory_context.source})."
            ),
            metadata={
                "risk_score": risk.risk_score,
                "line_type": risk.line_type,
                "memory_entries": len(self.memory_context.entries),
            },
        )

        self.active_turn_id += 1
        greeting = self._build_opening_greeting()
        self._history.append({"role": "assistant", "content": greeting})
        await self._durable.append_turn(
            self.call_sid,
            self.active_turn_id,
            "assistant",
            greeting,
            latency=_instant_latency(0.4),
        )
        self._persisted_assistant_turns.add(self.active_turn_id)
        self.guardrails.record_disclosure_spoken()
        await self._durable.append_audit_event(
            self.call_sid,
            "DISCLOSURE_SPOKEN",
            "INFO",
            "Mandatory recorded-call fraud protection disclosure delivered.",
        )
        await self._persist_call_state()
        await self._emit_token(self.active_turn_id, greeting, last=True)

    async def _resume_handoff(self, packet: HandoffPacket) -> None:
        call = await self._durable.get_call_detail(self.call_sid) or {}
        self.guardrails = GuardrailEngine(
            GuardrailState.model_validate(call.get("guardrail") or {})
        )
        self.customer = await self._durable.get_customer_by_phone(self.caller_phone)
        self._active_language = packet.language
        self._pending_handoff_packet = packet
        self._handoff_queued = True
        await self.trigger_warm_handoff(packet.reason_code)

    def _build_opening_greeting(self) -> str:
        if self.customer and self.memory_context.entries:
            first_name = str(self.customer["full_name"]).split(" ")[0]
            return (
                f"Hello {first_name}, you have reached Aegis Bank Fraud Protection. "
                "This call is recorded for your security. I see a recent fraud alert on your profile. "
                "Please enter your four-digit PIN on your keypad so I can help secure your account."
            )
        return self._settings.welcome_greeting

    async def cancel_active_turn(self) -> None:
        current = asyncio.current_task()
        if current is not None and self._writes.get(current) == self.active_turn_id:
            return
        task = self._active_task
        self._active_task = None
        if task is not None and task is not current and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def handle_interrupt(self, event: InterruptEvent) -> None:
        if self._is_terminal_or_handoff():
            return
        interrupted_turn = self.active_turn_id
        self.active_turn_id += 1
        await self.cancel_active_turn()
        await self._settle_writes()
        if self._is_terminal_or_handoff():
            return

        heard = PIIRedactor.redact(event.utterance_until_interrupt.strip()).text
        interrupt_wire = event.model_dump(by_alias=True)
        interrupt_wire["utteranceUntilInterrupt"] = heard
        await self._record_frame("inbound", "interrupt", interrupt_wire)
        if interrupted_turn in self._persisted_assistant_turns:
            if self._history and self._history[-1]["role"] == "assistant":
                self._history[-1]["content"] = heard
            self._heard_before_interrupt[interrupted_turn] = heard
            await self._durable.truncate_assistant_turn(self.call_sid, interrupted_turn, heard)
        else:
            self._history.append({"role": "assistant", "content": heard})
            await self._durable.append_turn(
                self.call_sid,
                interrupted_turn,
                "assistant",
                heard,
                interrupted=True,
                utterance_until_interrupt=heard,
                latency={
                    "guardrail_ms": 0.4,
                    "llm_ttft_ms": 0.0,
                    "tool_ms": 0.0,
                    "total_ms": float(event.duration_until_interrupt_ms),
                    "filler_emitted": False,
                },
            )
            self._persisted_assistant_turns.add(interrupted_turn)
        with span_context(
            "barge_in",
            {
                "gen_ai.operation.name": "barge_in",
                "gen_ai.conversation.id": self.call_sid,
                "voice.barge_in": True,
                "voice.interrupt_duration_ms": event.duration_until_interrupt_ms,
            },
        ):
            await self._durable.append_audit_event(
                self.call_sid,
                "BARGE_IN",
                "INFO",
                f"Caller interrupted turn {interrupted_turn} at {event.duration_until_interrupt_ms} ms.",
                metadata={
                    "turn_id": interrupted_turn,
                    "utterance_until_interrupt": heard,
                    "duration_ms": event.duration_until_interrupt_ms,
                },
            )
        await self._ops.publish(
            "barge_in",
            {
                "call_sid": self.call_sid,
                "turn_id": interrupted_turn,
                "utterance_until_interrupt": heard,
                "duration_ms": event.duration_until_interrupt_ms,
            },
        )
        await self._keep_promise()

    async def _keep_promise(self) -> bool:
        if not self._promised_transfer:
            return False
        await self.trigger_warm_handoff(self._promised_transfer)
        return True

    async def handle_dtmf(self, event: DtmfEvent) -> None:
        if self._is_terminal_or_handoff():
            return
        masked_digit = "#" if event.digit == "#" else "*"
        await self._record_frame("inbound", "dtmf", {"type": "dtmf", "digit": masked_digit})
        if await self._keep_promise() or self.guardrails.state.identity_verified:
            return
        reply_cut_off = self._active_task is not None and not self._active_task.done()
        await self.cancel_active_turn()
        if await self._keep_promise():
            return
        if reply_cut_off:
            await self._emit_token(self.active_turn_id, "", last=True)
        if event.digit == "*":
            self._dtmf_buffer.clear()
            await self._persist_call_state()
            return
        if event.digit == "#" and not self._dtmf_buffer:
            return
        self.guardrails.begin_verification()

        if event.digit != "#":
            self._dtmf_buffer.append(event.digit)

        expected_len = 6 if self._settings.twilio_verify_service_sid else 4
        should_verify = event.digit == "#" or len(self._dtmf_buffer) >= expected_len
        if not should_verify:
            await self._persist_call_state()
            return

        code = "".join(self._dtmf_buffer)
        self._dtmf_buffer.clear()

        matched, method = await self._trust.verify_code(
            phone=self.caller_phone,
            code=code,
            customer=self.customer,
        )
        if method == "twilio_verify_unavailable":
            await self._durable.append_audit_event(
                self.call_sid,
                "VERIFY_UNAVAILABLE",
                "ERROR",
                "Verification service unreachable; transferring without penalizing attempts.",
            )
            await self.trigger_warm_handoff("runtime_error", urgency="HIGH")
            return

        decision = self.guardrails.submit_verification_attempt(matched=matched, method=method)
        await self._durable.append_audit_event(
            self.call_sid,
            decision.code,
            "INFO" if matched else "WARN",
            decision.reason,
            metadata={
                "method": method,
                "attempts": self.guardrails.state.failed_verification_attempts,
            },
        )

        self.active_turn_id += 1
        turn_id = self.active_turn_id
        if matched:
            name = f", {self.customer['full_name']}" if self.customer else ""
            reply = self._say(speech.VERIFIED.bind(name=name))
        else:
            reply = self._say(decision.spoken)

        self._history.append({"role": "assistant", "content": reply})
        await self._durable.append_turn(
            self.call_sid,
            turn_id,
            "assistant",
            reply,
            latency=_instant_latency(0.6),
        )
        self._persisted_assistant_turns.add(turn_id)
        await self._persist_call_state()
        await self._emit_token(turn_id, reply, last=True)

        if decision.requires_handoff:
            await self.trigger_warm_handoff("verification_lockout", urgency="HIGH")

    async def handle_prompt(self, event: PromptEvent) -> None:
        if self._is_terminal_or_handoff() or not event.last:
            return
        await self.cancel_active_turn()
        if await self._keep_promise():
            return
        self.active_turn_id += 1
        turn_id = self.active_turn_id
        self._active_task = asyncio.create_task(self._run_prompt_turn(turn_id, event))

    async def _run_prompt_turn(self, turn_id: int, event: PromptEvent) -> None:
        turn = _Turn(turn_id)
        try:
            await self._settle_writes()
            if self._is_terminal_or_handoff():
                return
            safe_prompt = await self._record_prompt(turn_id, event)
            guardrail_ms = turn.elapsed_ms()

            if any(phrase in safe_prompt.lower() for phrase in _ESCALATION_KEYWORDS):
                await self._transfer_on_request(turn, guardrail_ms)
                return

            with span_context(
                "invoke_agent",
                {
                    "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.name": "aegis-fraud-concierge",
                    "gen_ai.conversation.id": self.call_sid,
                },
            ) as agent_span:
                try:
                    async with asyncio.timeout(self._settings.llm_turn_timeout_seconds):
                        if not await self._stream_reply(turn, safe_prompt):
                            return
                except TimeoutError:
                    await self._durable.append_audit_event(
                        self.call_sid,
                        "LLM_TIMEOUT",
                        "ERROR",
                        f"LLM stream exceeded {self._settings.llm_turn_timeout_seconds}s budget; transferring caller.",
                    )
                    await self.trigger_warm_handoff("runtime_error", urgency="HIGH")
                    return

                if not self._is_current(turn_id):
                    return

                total_ms = turn.elapsed_ms()
                final_ttft = turn.first_token_ms if turn.first_token_ms is not None else total_ms
                agent_span.set_attribute("voice.ttft_ms", final_ttft)
                agent_span.set_attribute("voice.pipeline.latency_ms", total_ms)
                agent_span.set_attribute("voice.filler_emitted", turn.filler_emitted)
                self._ttft_samples.append(final_ttft)

            latency = {
                "guardrail_ms": guardrail_ms,
                "llm_ttft_ms": final_ttft,
                "tool_ms": turn.tool_ms,
                "total_ms": total_ms,
                "filler_emitted": turn.filler_emitted,
            }
            await self._shield_from_barge_in(self._finish_turn(turn, safe_prompt, latency))

        except (WebSocketDisconnect, WebSocketDisconnected):
            return
        except Exception as exc:
            logger.warning(
                "turn_failed", call_sid=self.call_sid, error_type=type(exc).__name__, exc_info=True
            )
            await self.trigger_warm_handoff("runtime_error", urgency="HIGH")
            try:
                await self._durable.append_audit_event(
                    self.call_sid,
                    "RUNTIME_ERROR",
                    "ERROR",
                    f"Turn execution failed ({type(exc).__name__}); caller sent to a specialist.",
                )
            except Exception as audit_exc:
                logger.error(
                    "audit_write_failed",
                    call_sid=self.call_sid,
                    error_type=type(audit_exc).__name__,
                )

    async def _finish_turn(self, turn: _Turn, safe_prompt: str, latency: dict[str, Any]) -> None:
        self._history.append({"role": "assistant", "content": turn.reply})
        self._persisted_assistant_turns.add(turn.turn_id)
        try:
            await self._save_frames()
            await self._durable.append_turn(
                self.call_sid,
                turn.turn_id,
                "assistant",
                turn.reply,
                latency=latency,
                tool_events=turn.tool_events,
            )
            heard = self._heard_before_interrupt.get(turn.turn_id)
            if heard is not None:
                await self._durable.truncate_assistant_turn(self.call_sid, turn.turn_id, heard)
            await self._persist_call_state()
        except Exception:
            if self._promised_transfer:
                await self.trigger_warm_handoff(self._promised_transfer, urgency="HIGH")
            raise
        await self._ops.publish(
            "turn_completed",
            {
                "call_sid": self.call_sid,
                "turn_id": turn.turn_id,
                "user_text": safe_prompt,
                "assistant_text": turn.reply,
                "latency": latency,
                "tool_events": turn.tool_events,
            },
        )
        if self._promised_transfer:
            await self.trigger_warm_handoff(self._promised_transfer, urgency="HIGH")
        else:
            await self._emit_token(turn.turn_id, "", last=True)

    async def _record_prompt(self, turn_id: int, event: PromptEvent) -> str:
        redaction = PIIRedactor.redact(event.voice_prompt)
        await self._record_frame(
            "inbound",
            "prompt",
            {
                "type": "prompt",
                "voicePrompt": redaction.text,
                "lang": event.lang,
                "last": event.last,
            },
        )
        await self._record_redactions(redaction.count, redaction.categories)
        self._history.append({"role": "user", "content": redaction.text})
        await self._durable.append_turn(self.call_sid, turn_id, "user", redaction.text)
        return redaction.text

    async def _record_redactions(
        self, count: int, categories: tuple[str, ...], *, where: str = ""
    ) -> None:
        if count <= 0:
            return
        self.guardrails.record_redactions(count)
        await self._durable.append_audit_event(
            self.call_sid,
            "PII_REDACTED",
            "WARN",
            f"Redacted {count} sensitive item(s) ({', '.join(categories)}){where}.",
            metadata={"categories": list(categories), "count": count},
        )

    async def _transfer_on_request(self, turn: _Turn, guardrail_ms: float) -> None:
        self._promised_transfer = "caller_requested_human"
        reply = self._say(speech.HUMAN_REQUESTED)
        self._history.append({"role": "assistant", "content": reply})
        await self._durable.append_turn(
            self.call_sid,
            turn.turn_id,
            "assistant",
            reply,
            latency={**_instant_latency(turn.elapsed_ms()), "guardrail_ms": guardrail_ms},
        )
        self._persisted_assistant_turns.add(turn.turn_id)
        await self._persist_call_state()
        await self._emit_token(turn.turn_id, reply, last=False)
        await self.trigger_warm_handoff(self._promised_transfer, urgency="HIGH")

    def _system_prompt(self) -> str:
        actions = "; ".join(self._executed_actions) or "none"
        return (
            f"{_SYSTEM_PROMPT}\n"
            f"Active caller language: {self._active_language}\n"
            f"Actions already taken on this call: {actions}\n"
            f"Prior context:\n{self.memory_context.prompt_summary()}"
        )

    async def _speak(self, turn: _Turn, text: str) -> bool:
        if turn.first_token_ms is None:
            turn.first_token_ms = turn.elapsed_ms()
        turn.spoken.append(text)
        return await self._emit_token(turn.turn_id, text, last=False)

    async def _speak_redacted(self, turn: _Turn, result: RedactionResult) -> bool:
        await self._record_redactions(result.count, result.categories, where=" in outbound stream")
        return not result.text or await self._speak(turn, result.text)

    async def _stream_reply(self, turn: _Turn, safe_prompt: str) -> bool:
        with span_context(
            "chat",
            {
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": self._llm.name,
                "gen_ai.conversation.id": self.call_sid,
            },
        ):
            async for chunk in self._llm.stream_turn(
                system_prompt=self._system_prompt(),
                history=self._history[:-1],
                user_text=safe_prompt,
                verified=self.guardrails.state.identity_verified,
                custom_parameters=self.custom_parameters,
                tool_schemas=export_tool_schemas(self._tools),
                language=self._active_language,
            ):
                if not self._is_current(turn.turn_id):
                    return False
                if chunk.type == "token" and chunk.text:
                    if not await self._speak_redacted(turn, turn.redactor.feed(chunk.text)):
                        return False
                elif chunk.type == "tool_call" and chunk.tool_name in self._tools:
                    if not await self._speak_redacted(turn, turn.redactor.flush()):
                        return False
                    spec = self._tools[chunk.tool_name]
                    outcome = await self._execute_tool(turn, spec, chunk.tool_args)
                    spoken = PIIRedactor.redact(outcome.spoken_response).text
                    if spoken and not await self._speak(turn, spoken):
                        return False
        if not self._is_current(turn.turn_id):
            return False
        if not await self._speak_redacted(turn, turn.redactor.flush()):
            return False
        if not turn.reply and self._promised_transfer is None:
            return await self._speak(turn, self._say(speech.DID_NOT_CATCH))
        return True

    async def _execute_tool(self, turn: _Turn, spec: ToolSpec, args: dict[str, Any]) -> ToolOutcome:
        run = self._run_and_record_tool(turn, spec, args)
        return await (self._shield_from_barge_in(run) if spec.mutates else run)

    async def _settle_writes(self) -> None:
        pending = self._writes.keys() - {asyncio.current_task()}
        if pending:
            await asyncio.wait(pending, timeout=self._settings.tool_timeout_ms / 1000 + 1)

    async def _run_and_record_tool(
        self, turn: _Turn, spec: ToolSpec, args: dict[str, Any]
    ) -> ToolOutcome:
        async def _emit_filler(phrase: str) -> None:
            if not self._is_current(turn.turn_id):
                return
            turn.filler_emitted = True
            await self._speak(turn, f"{phrase} ")
            await self._durable.append_audit_event(
                self.call_sid,
                "FILLER_EMITTED",
                "INFO",
                f"Spoken filler emitted while waiting on {spec.name}.",
                metadata={"tool": spec.name, "filler": phrase},
            )

        if spec.mutates and spec.handoff_on_failure:
            self._unfinished_write = spec.name
            await self._save_transfer_intent()
        with span_context(
            "execute_tool",
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": spec.name,
                "gen_ai.conversation.id": self.call_sid,
            },
        ) as tool_span:
            outcome = await self._tool_runner.execute(
                spec=spec,
                args=args,
                context={
                    "call_sid": self.call_sid,
                    "caller_phone": self.caller_phone,
                    "customer_id": self.customer["customer_id"] if self.customer else None,
                    "language": self._active_language,
                },
                guardrails=self.guardrails,
                emit_filler=_emit_filler,
            )
            tool_span.set_attribute("aegis.policy.code", outcome.policy_code)
            tool_span.set_attribute("aegis.tool.timed_out", outcome.timed_out)

        action = _describe_action(outcome, mutates=spec.mutates)
        if action is not None:
            self._executed_actions.append(action)
        reason = _handoff_reason_for(outcome, self.guardrails.state)
        self._promised_transfer = reason or self._promised_transfer
        if reason or self._unfinished_write:
            self._unfinished_write = None
            await self._save_transfer_intent()
        turn.tool_ms = round(turn.tool_ms + outcome.duration_ms, 2)
        tool_event = {
            "execution_id": f"exec_{uuid.uuid4().hex[:12]}",
            "tool_name": outcome.tool_name,
            "ok": outcome.ok,
            "mutated": bool(outcome.ok and outcome.data.get("mutated", False)),
            "policy_code": outcome.policy_code,
            "duration_ms": outcome.duration_ms,
            "filler_emitted": outcome.filler_emitted,
            "timed_out": outcome.timed_out,
        }
        turn.tool_events.append(tool_event)
        try:
            await self._durable.append_audit_event(
                self.call_sid,
                outcome.policy_code,
                "INFO" if outcome.ok else ("ERROR" if outcome.timed_out else "WARN"),
                f"Tool {outcome.tool_name}: {outcome.policy_code} ({outcome.duration_ms} ms).",
                metadata=tool_event,
            )
        finally:
            if reason and spec.mutates and not self._is_current(turn.turn_id):
                await self.trigger_warm_handoff(reason, urgency="HIGH")
        return outcome

    async def handle_info(self, event: InfoEvent) -> None:
        if self._is_terminal_or_handoff() or not self.call_sid:
            return
        safe_payload, redacted_count = PIIRedactor.redact_structure(event.model_dump(by_alias=True))
        if redacted_count > 0:
            self.guardrails.record_redactions(redacted_count)
            await self._durable.append_audit_event(
                self.call_sid,
                "PII_REDACTED",
                "WARN",
                f"Redacted {redacted_count} sensitive item(s) from info frame.",
                metadata={"source": "info", "count": redacted_count},
            )
        await self._record_frame("inbound", "info", safe_payload)
        safe_value = safe_payload.get("value")
        if event.name == "configUpdated" and isinstance(safe_value, dict):
            await self.handle_config_updated(
                _extract_config_updated_event(safe_value),
                emit_language_command=False,
            )
            return
        safe_name = str(safe_payload.get("name") or "unnamed")
        await self._durable.append_audit_event(
            self.call_sid,
            "RELAY_INFO",
            "INFO",
            f"ConversationRelay info event: {safe_name}.",
            metadata={"name": safe_name},
        )

    async def handle_config_updated(
        self,
        event: ConfigUpdatedEvent,
        *,
        emit_language_command: bool = True,
    ) -> None:
        if self._is_terminal_or_handoff() or not self.call_sid:
            return
        raw_payload = event.model_dump(by_alias=True, exclude_none=True)
        payload, redacted_count = PIIRedactor.redact_structure(raw_payload)
        if redacted_count > 0:
            self.guardrails.record_redactions(redacted_count)
            await self._durable.append_audit_event(
                self.call_sid,
                "PII_REDACTED",
                "WARN",
                f"Redacted {redacted_count} sensitive item(s) from config-updated frame.",
                metadata={"source": "config-updated", "count": redacted_count},
            )
        await self._record_frame("inbound", "config-updated", payload)

        next_stt = payload.get("transcriptionProvider")
        next_tts = payload.get("ttsProvider")
        stt_changed = _names_another_provider(next_stt, self._active_stt_provider)
        tts_changed = _names_another_provider(next_tts, self._active_tts_provider)
        if stt_changed or tts_changed:
            if stt_changed and isinstance(next_stt, str):
                self._active_stt_provider = next_stt
            if tts_changed and isinstance(next_tts, str):
                self._active_tts_provider = next_tts
            await self._durable.append_audit_event(
                self.call_sid,
                "PROVIDER_FAILOVER",
                "WARN",
                "ConversationRelay switched speech provider cleanly mid-call.",
                metadata=payload,
            )
            await self._ops.publish(
                "provider_failover",
                {"call_sid": self.call_sid, **payload},
            )

        safe_lang = payload.get("language")
        if isinstance(safe_lang, str) and safe_lang:
            if safe_lang not in SUPPORTED_LANGUAGES:
                await self._durable.append_audit_event(
                    self.call_sid,
                    "UNSUPPORTED_LANGUAGE_IGNORED",
                    "WARN",
                    f"Ignored unsupported language code: {safe_lang[:24]}.",
                )
                return
            if safe_lang != self._active_language:
                self._active_language = safe_lang
                await self._persist_call_state()
                await self._durable.append_audit_event(
                    self.call_sid,
                    "LANGUAGE_SWITCHED",
                    "INFO",
                    f"ConversationRelay switched active language to {safe_lang}.",
                    metadata={"language": safe_lang},
                )
                await self._ops.publish(
                    "language_switched",
                    {"call_sid": self.call_sid, "language": safe_lang},
                )
                if emit_language_command:
                    await self._emit_wire(
                        LanguageMessage(
                            ttsLanguage=safe_lang,
                            transcriptionLanguage=safe_lang,
                        )
                    )

    async def handle_error(self, event: ErrorEvent) -> None:
        desc_redacted = PIIRedactor.redact(event.description)
        if desc_redacted.count > 0:
            self.guardrails.record_redactions(desc_redacted.count)
            await self._durable.append_audit_event(
                self.call_sid,
                "PII_REDACTED",
                "WARN",
                f"Redacted {desc_redacted.count} sensitive item(s) from error frame.",
                metadata={"source": "error", "count": desc_redacted.count},
            )
        safe_payload = event.model_dump(by_alias=True)
        safe_payload["description"] = desc_redacted.text
        await self._record_frame("inbound", "error", safe_payload)
        await self._durable.append_audit_event(
            self.call_sid,
            "RELAY_ERROR",
            "ERROR",
            f"ConversationRelay error: {desc_redacted.text}",
        )
        await self.trigger_warm_handoff("runtime_error", urgency="HIGH")

    async def trigger_warm_handoff(self, reason_code: str, urgency: str = "HIGH") -> bool:
        if self._handoff_in_progress and self._handoff_done is not None:
            transfer_waits_for_this_write = asyncio.current_task() in self._writes
            if not transfer_waits_for_this_write:
                await self._handoff_done.wait()
            return self._handoff_sent
        if self._handoff_sent or self._closed or not self.call_sid:
            return self._handoff_sent
        self._handoff_in_progress = True
        self._handoff_done = asyncio.Event()
        try:
            if await self._is_superseded(if_unknown=False):
                return False
            await self.cancel_active_turn()
            await self._settle_writes()
            self.guardrails.request_handoff(reason_code, "")

            if self._pending_handoff_packet is None:
                self._pending_handoff_packet = await self._find_open_packet()
                self._handoff_queued = self._pending_handoff_packet is not None
            if self._pending_handoff_packet is None:
                self._pending_handoff_packet = HandoffManager.build_packet(
                    call_sid=self.call_sid,
                    reason_code=reason_code,
                    caller_masked=self.caller_masked,
                    customer_name=str(self.customer["full_name"]) if self.customer else "",
                    guardrail=self.guardrails.state,
                    memory_entries=self.memory_context.entries,
                    executed_actions=self._executed_actions,
                    recent_turns=self._history,
                    urgency=urgency,
                    language=self._active_language,
                )
            packet = self._pending_handoff_packet
            if not self._handoff_queued:
                try:
                    packet = await asyncio.wait_for(
                        self._shield_from_barge_in(self._handoff.queue(packet)),
                        timeout=HANDOFF_QUEUE_BUDGET_SECONDS,
                    )
                    self._pending_handoff_packet = packet
                    self._handoff_queued = True
                except Exception as exc:
                    # Twilio posts handoffData back to /webhooks/handoff, which queues it again.
                    logger.error(
                        "handoff_queue_failed",
                        call_sid=self.call_sid,
                        handoff_id=packet.handoff_id,
                        error_type=type(exc).__name__,
                    )

            end_msg = EndSessionMessage(handoffData=packet.model_dump_json())
            async with self._send_lock:
                await self._send(end_msg)
            self._handoff_sent = True
            self.guardrails.mark_handoff_in_progress()
            self._status = "HANDOFF"
            try:
                await self._record_frame(
                    "outbound", end_msg.type, end_msg.model_dump(by_alias=True)
                )
                await self._persist_call_state(ended=True)
            except Exception as exc:
                logger.error(
                    "handoff_state_not_saved",
                    call_sid=self.call_sid,
                    error_type=type(exc).__name__,
                )
            finally:
                self._closed = True
            return True
        finally:
            if not self._handoff_sent:
                self._handoff_in_progress = False
            self._handoff_done.set()

    async def _find_open_packet(self) -> HandoffPacket | None:
        try:
            return await asyncio.wait_for(
                self._shield_from_barge_in(self._handoff.open_packet(self.call_sid)),
                timeout=TRANSFER_LOOKUP_BUDGET_SECONDS,
            )
        except Exception as exc:
            logger.error(
                "open_handoff_lookup_failed", call_sid=self.call_sid, error_type=type(exc).__name__
            )
            return None

    async def close(self, *, terminal: bool = True) -> None:
        if self._handoff_in_progress and self._handoff_done is not None:
            await self._handoff_done.wait()
        if self._closed:
            return
        self._closed = True
        await self.cancel_active_turn()
        await self._settle_writes()
        if not self.call_sid:
            return
        try:
            if not terminal and self._status == "LIVE":
                await self._save_session(RECONNECT_WINDOW_SECONDS)
            elif not await self._is_superseded(if_unknown=True):
                if not self._handoff_sent:
                    self.guardrails.close()
                    self._status = "CLOSED"
                await self._persist_call_state(ended=True)
        finally:
            await self._save_frames()
