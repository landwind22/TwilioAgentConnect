import re
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from voice_agent import speech
from voice_agent.guardrails.fsm import GuardrailState
from voice_agent.ops.bus import OpsEventBus
from voice_agent.security.redaction import PIIRedactor
from voice_agent.stores.durable import AuditEvent, DurableStore


class HandoffPacket(BaseModel):
    handoff_id: str
    call_sid: str
    reason_code: str
    urgency: str = "HIGH"
    caller_masked: str
    customer_name: str
    verification_status: str
    risk_score: int
    memory_summary: str
    executed_actions: list[str] = Field(default_factory=list)
    recent_turns: list[dict[str, str]] = Field(default_factory=list)
    recommended_next_step: str
    language: str = speech.DEFAULT_LANGUAGE
    created_at: str


# <Say> can fail on a voice and language pair Twilio does not list, so both are always named.
_SAY_ATTRIBUTES = {
    "es-US": ' voice="Polly.Lupe-Neural" language="es-US"',
    "fr-FR": ' voice="Polly.Lea-Neural" language="fr-FR"',
}
_UNSAFE_ROOM_CHARS_RE = re.compile(r"[^A-Za-z0-9_-]+")


def conference_room(call_sid: str) -> str:
    """Named after the call, so the caller and the desk agree even when the case was not saved."""
    return f"aegis-handoff-{_UNSAFE_ROOM_CHARS_RE.sub('-', call_sid)[:40]}"


def _recommend_next_step(reason_code: str) -> str:
    recommendations = {
        "high_value_dispute": "Confirm merchant details and finalize high-value dispute above $2,500 automated limit.",
        "verification_lockout": "Perform manual step-up KYC verification before disclosing account data.",
        "high_risk_account_takeover": "Complete SIM-swap and account takeover protocol prior to any card action.",
        "drain_deadline": "Resume caller conversation seamlessly; this server node is draining for deploy.",
        "runtime_error": "Apologize for the brief interruption and resume from the verified actions below.",
        "supervisor_takeover": "Supervisor requested live takeover from the command center.",
        "caller_requested_human": "Greet caller by name without repeating prior questions and resolve open request.",
    }
    return recommendations.get(
        reason_code, "Review executed actions and continue assisting the caller warmly."
    )


def _actions_from_audit(newest_first: list[dict[str, Any]]) -> list[str]:
    return [
        f"{event['metadata']['tool_name']} "
        + ("succeeded" if event["metadata"].get("ok") else str(event["event_type"]).lower())
        for event in reversed(newest_first)
        if (event.get("metadata") or {}).get("execution_id")
    ]


class HandoffManager:
    def __init__(self, durable: DurableStore, ops_bus: OpsEventBus) -> None:
        self._durable = durable
        self._ops_bus = ops_bus

    @staticmethod
    def build_packet(
        *,
        call_sid: str,
        reason_code: str,
        caller_masked: str,
        customer_name: str,
        guardrail: GuardrailState,
        memory_entries: list[dict[str, Any]],
        executed_actions: list[str],
        recent_turns: list[dict[str, Any]],
        urgency: str = "HIGH",
        handoff_id: str | None = None,
        language: str = speech.DEFAULT_LANGUAGE,
    ) -> HandoffPacket:
        safe_memory = (
            "; ".join(
                PIIRedactor.redact(str(entry.get("summary", ""))).text
                for entry in memory_entries[:3]
            )
            or "No prior cross-channel history."
        )
        return HandoffPacket(
            handoff_id=handoff_id or f"HO-{uuid.uuid4().hex[:8].upper()}",
            call_sid=call_sid,
            reason_code=reason_code,
            urgency=urgency,
            caller_masked=caller_masked,
            customer_name=customer_name or "Unidentified Caller",
            verification_status="VERIFIED" if guardrail.identity_verified else "UNVERIFIED",
            risk_score=guardrail.risk_score,
            memory_summary=safe_memory,
            executed_actions=[PIIRedactor.redact(action).text for action in executed_actions],
            recent_turns=[
                {
                    "role": str(turn.get("role", "")),
                    "content": PIIRedactor.redact(str(turn.get("content", ""))).text,
                }
                for turn in recent_turns[-6:]
            ],
            recommended_next_step=_recommend_next_step(reason_code),
            language=language,
            created_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        )

    async def queue(self, packet: HandoffPacket) -> HandoffPacket:
        """Returns the case the caller waits under, which another connection may have opened."""
        record = {
            "handoff_id": packet.handoff_id,
            "call_sid": packet.call_sid,
            "reason_code": packet.reason_code,
            "urgency": packet.urgency,
            "status": "QUEUED",
            "claimed_by": None,
            "packet": packet.model_dump(),
            "created_at": packet.created_at,
        }
        audit = AuditEvent(
            call_sid=packet.call_sid,
            event_type="HANDOFF_INITIATED",
            severity="WARN",
            summary=f"Warm handoff {packet.handoff_id} queued ({packet.reason_code}).",
            metadata={"handoff_id": packet.handoff_id, "urgency": packet.urgency},
        )
        held = await self._durable.save_handoff_if_absent(record, audit)
        if held is not None:
            return HandoffPacket.model_validate(held["packet"])
        await self._ops_bus.publish("handoff_created", record)
        return packet

    async def open_packet(self, call_sid: str) -> HandoffPacket | None:
        handoff = await self._durable.get_open_handoff(call_sid)
        return HandoffPacket.model_validate(handoff["packet"]) if handoff else None

    async def queue_without_briefing(
        self, *, call_sid: str, reason_code: str, caller_masked: str
    ) -> HandoffPacket:
        waiting = await self.open_packet(call_sid)
        if waiting is not None:
            return waiting
        detail = await self._durable.get_call_detail(call_sid) or {}
        packet = self.build_packet(
            call_sid=call_sid,
            reason_code=reason_code,
            caller_masked=str(detail.get("caller_masked") or caller_masked),
            customer_name=str(detail.get("customer_name") or ""),
            guardrail=GuardrailState.model_validate(detail.get("guardrail") or {}),
            memory_entries=list(detail.get("memory_entries") or []),
            executed_actions=_actions_from_audit(list(detail.get("audit_events") or [])),
            recent_turns=list(detail.get("turns") or []),
            handoff_id=call_sid,
        )
        return await self.queue(packet)

    @staticmethod
    def parse_packet(handoff_data: str) -> HandoffPacket | None:
        try:
            return HandoffPacket.model_validate_json(handoff_data)
        except ValidationError:
            return None

    @staticmethod
    def conference_twiml(call_sid: str, language: str = speech.DEFAULT_LANGUAGE) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response>"
            f"<Say{_SAY_ATTRIBUTES.get(language, '')}>"
            f"{speech.HANDOFF_ANNOUNCEMENT.text(language)}</Say>"
            "<Dial>"
            '<Conference beep="false" endConferenceOnExit="true">'
            f"{conference_room(call_sid)}</Conference>"
            "</Dial>"
            "</Response>"
        )
