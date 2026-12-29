import asyncio
from typing import Any

import structlog

from voice_agent import speech
from voice_agent.guardrails.fsm import RiskTier
from voice_agent.memory.conversation_memory import ConversationMemoryClient
from voice_agent.stores.durable import DurableStore
from voice_agent.tools.runner import ToolSpec

logger = structlog.get_logger(__name__)
MAX_SIMULATED_DELAY_MS = 5000
OBSERVATION_TIMEOUT_SECONDS = 0.4


def build_fraud_domain_pack(
    durable: DurableStore,
    memory: ConversationMemoryClient,
    default_timeout_ms: int = 1800,
) -> dict[str, ToolSpec]:
    async def _maybe_delay(args: dict[str, Any]) -> None:
        raw_delay = args.get("simulate_delay_ms", 0) or 0
        try:
            delay_ms = max(0, min(MAX_SIMULATED_DELAY_MS, int(raw_delay)))
        except (TypeError, ValueError):
            delay_ms = 0
        if delay_ms > 0:
            await asyncio.sleep(delay_ms / 1000.0)

    async def get_recent_transactions(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        await _maybe_delay(args)
        customer_id = str(ctx.get("customer_id") or "")
        txs = await durable.list_transactions(customer_id)
        flagged = [tx for tx in txs if tx.get("status") == "FLAGGED"]
        language = ctx.get("language")
        if not flagged:
            spoken = speech.NO_FLAGGED_CHARGES.text(language)
        else:
            details = ", ".join(
                speech.FLAGGED_CHARGE.bind(
                    amount=f"{float(tx['amount_usd']):,.2f}",
                    merchant=tx["merchant"],
                    location=tx["location"],
                ).text(language)
                for tx in flagged[:2]
            )
            spoken = speech.FLAGGED_CHARGES.bind(count=len(flagged), details=details).text(language)
        return {"transactions": txs, "flagged_count": len(flagged), "spoken_response": spoken}

    async def _log_observation(
        caller_phone: str,
        summary: str,
        *,
        customer_id: str,
        tags: list[str],
    ) -> bool:
        try:
            await asyncio.wait_for(
                memory.append_observation(
                    caller_phone,
                    summary,
                    customer_id=customer_id,
                    channel="voice",
                    tags=tags,
                ),
                timeout=OBSERVATION_TIMEOUT_SECONDS,
            )
            return True
        except Exception as exc:
            logger.warning("memory_observation_failed", error_type=type(exc).__name__, tags=tags)
            return False

    async def freeze_card(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        await _maybe_delay(args)
        customer_id = str(ctx.get("customer_id") or "")
        caller_phone = str(ctx.get("caller_phone") or "")
        updated = await durable.freeze_card(customer_id)
        if updated is None:
            return {
                "mutated": False,
                "spoken_response": speech.NO_ACTIVE_CARD.text(ctx.get("language")),
                "requires_handoff": True,
            }
        already_frozen = bool(updated.get("already_frozen", False))
        last4 = updated["card_last4"]
        observation_logged = await _log_observation(
            caller_phone,
            f"Card ending in {last4} frozen during voice call {ctx.get('call_sid', '')}.",
            customer_id=customer_id,
            tags=["card_frozen", "protective_action"],
        )
        return {
            "card_last4": last4,
            "card_status": updated["card_status"],
            "already_frozen": already_frozen,
            "mutated": not already_frozen,
            "observation_logged": observation_logged,
            "spoken_response": speech.CARD_FROZEN.bind(last4=last4).text(ctx.get("language")),
        }

    async def open_fraud_dispute(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        await _maybe_delay(args)
        customer_id = str(ctx.get("customer_id") or "")
        caller_phone = str(ctx.get("caller_phone") or "")
        call_sid = str(ctx.get("call_sid") or "")
        merchant = str(args.get("merchant") or "TechMart Zurich")
        amount = float(args.get("amount_usd") or 1840.0)
        dispute = await durable.create_dispute(
            call_sid=call_sid,
            customer_id=customer_id,
            merchant=merchant,
            amount_usd=amount,
            tx_id=args.get("tx_id"),
        )
        observation_logged = await _log_observation(
            caller_phone,
            f"Opened dispute {dispute['dispute_id']} for ${amount:,.2f} at {merchant}.",
            customer_id=customer_id,
            tags=["dispute_opened"],
        )
        confirmation = (
            speech.DISPUTE_OPENED if observation_logged else speech.DISPUTE_OPENED_SYNC_PENDING
        )
        return {
            "dispute": dispute,
            "mutated": not bool(dispute.get("idempotent_replay", False)),
            "observation_logged": observation_logged,
            "spoken_response": confirmation.bind(
                dispute_id=dispute["dispute_id"], amount=f"{amount:,.2f}", merchant=merchant
            ).text(ctx.get("language")),
        }

    async def request_replacement_card(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        await _maybe_delay(args)
        expedited = bool(args.get("expedited", True))
        return {
            "expedited": expedited,
            "queued": False,
            "mutated": False,
            "requires_handoff": True,
            "spoken_response": speech.REPLACEMENT_UNAVAILABLE.text(ctx.get("language")),
        }

    async def send_segregated_payment_link(
        args: dict[str, Any], ctx: dict[str, Any]
    ) -> dict[str, Any]:
        await _maybe_delay(args)
        return {
            "channel": "sms",
            "pci_segregated": True,
            "sms_sent": False,
            "mutated": False,
            "requires_handoff": True,
            "spoken_response": speech.PAYMENT_LINK_UNAVAILABLE.text(ctx.get("language")),
        }

    async def escalate_to_specialist(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        return {
            "requires_handoff": True,
            "spoken_response": speech.ESCALATING.text(ctx.get("language")),
        }

    specs = [
        ToolSpec(
            name="get_recent_transactions",
            description="Retrieve recent posted and flagged transactions for the verified caller.",
            risk_tier=RiskTier.READ_SENSITIVE,
            timeout_ms=default_timeout_ms,
            filler_phrase=speech.FILLER_TRANSACTIONS,
            spoken_fallback=speech.FALLBACK_TRANSACTIONS,
            handler=get_recent_transactions,
            input_schema={
                "type": "object",
                "properties": {
                    "simulate_delay_ms": {"type": "integer"},
                },
            },
        ),
        ToolSpec(
            name="freeze_card",
            description="Immediately freeze the caller's active card.",
            risk_tier=RiskTier.WRITE_REVERSIBLE,
            timeout_ms=min(default_timeout_ms, 1500),
            filler_phrase=speech.FILLER_FREEZE,
            spoken_fallback=speech.FALLBACK_FREEZE,
            handler=freeze_card,
            handoff_on_failure=True,
            input_schema={
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                },
            },
        ),
        ToolSpec(
            name="open_fraud_dispute",
            description="Open a fraud dispute for an unauthorized charge (<= $2,500 automated limit).",
            risk_tier=RiskTier.WRITE_HIGH_IMPACT,
            timeout_ms=default_timeout_ms,
            filler_phrase=speech.FILLER_DISPUTE,
            spoken_fallback=speech.FALLBACK_DISPUTE,
            handler=open_fraud_dispute,
            input_schema={
                "type": "object",
                "properties": {
                    "merchant": {"type": "string"},
                    "amount_usd": {"type": "number"},
                    "tx_id": {"type": "string"},
                },
                "required": ["merchant", "amount_usd"],
            },
        ),
        ToolSpec(
            name="request_replacement_card",
            description="Queue an expedited replacement card to the verified address on file.",
            risk_tier=RiskTier.WRITE_REVERSIBLE,
            timeout_ms=min(default_timeout_ms, 1600),
            filler_phrase=speech.FILLER_REPLACEMENT,
            spoken_fallback=speech.FALLBACK_REPLACEMENT,
            handler=request_replacement_card,
            handoff_on_failure=True,
            input_schema={
                "type": "object",
                "properties": {
                    "expedited": {"type": "boolean"},
                },
            },
        ),
        ToolSpec(
            name="send_segregated_payment_link",
            description="Send an encrypted SMS link outside the voice channel for PCI-sensitive entry.",
            risk_tier=RiskTier.WRITE_REVERSIBLE,
            timeout_ms=min(default_timeout_ms, 1500),
            filler_phrase=speech.FILLER_PAYMENT_LINK,
            spoken_fallback=speech.FALLBACK_PAYMENT_LINK,
            handler=send_segregated_payment_link,
            input_schema={
                "type": "object",
                "properties": {
                    "channel": {"type": "string"},
                },
            },
        ),
        ToolSpec(
            name="escalate_to_specialist",
            description="Initiate a warm conference handoff with structured redacted context.",
            risk_tier=RiskTier.READ_PUBLIC,
            timeout_ms=800,
            filler_phrase=speech.SILENT,
            spoken_fallback=speech.FALLBACK_ESCALATE,
            handler=escalate_to_specialist,
            handoff_on_failure=True,
        ),
    ]
    return {spec.name: spec for spec in specs}
