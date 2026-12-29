import asyncio
import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from voice_agent.dial_status import (
    DIAL_FAILED,
    DIAL_RESERVED,
    DIALING,
    dial_reservation_cutoff,
)
from voice_agent.evals.runner import compute_percentile, run_eval_suite
from voice_agent.evals.scenarios import GOLDEN_SCENARIOS
from voice_agent.handoff.manager import conference_room
from voice_agent.intelligence import analyze_call
from voice_agent.security.twilio_auth import verify_operator_api_key
from voice_agent.speech import SUPPORTED_LANGUAGES

CALL_LIST_LIMIT = 200

router = APIRouter(prefix="/api", dependencies=[Depends(verify_operator_api_key)])


class ClaimHandoffRequest(BaseModel):
    supervisor_name: str = "On-Duty Fraud Lead"


class DrainRequest(BaseModel):
    draining: bool = True


@router.get("/system/status")
async def get_system_status(request: Request) -> dict[str, Any]:
    state = request.app.state
    calls = await state.durable.list_calls()
    ttft_values = [
        float(c["last_ttft_ms"])
        for c in calls
        if c.get("last_ttft_ms") is not None and c["last_ttft_ms"] > 0
    ]
    p50 = compute_percentile(ttft_values, 0.50)
    p95 = compute_percentile(ttft_values, 0.95)
    handoffs = await state.durable.list_handoffs()
    queued_handoffs = sum(1 for h in handoffs if h["status"] == "QUEUED")
    audit_counts = await state.durable.get_ops_audit_counts()
    pii_redactions_total = sum(
        int((c.get("guardrail") or {}).get("pii_redaction_count") or 0) for c in calls
    )
    budget_ms = int(state.settings.ttft_budget_ms)
    sla_compliance_pct = (
        round(100.0 * sum(1 for v in ttft_values if v <= budget_ms) / len(ttft_values), 1)
        if ttft_values
        else None
    )
    tac_info = state.tac_integration.status()

    return {
        "service": "aegis-voice",
        "region": tac_info.region,
        "tac_sdk_version": tac_info.sdk_version,
        "tac_mode": tac_info.mode,
        "twilio_configured": tac_info.twilio_configured,
        "stt_provider": tac_info.stt_provider,
        "stt_fallback_provider": tac_info.stt_fallback_provider,
        "tts_provider": tac_info.tts_provider,
        "tts_voice": tac_info.tts_voice,
        "llm_provider": state.llm.name,
        "hot_state_backend": "redis" if state.settings.redis_url else "in_memory",
        "durable_backend": (
            "postgresql" if state.settings.database_url.startswith("postgres") else "sqlite"
        ),
        "active_calls": state.drain.active_count,
        "total_calls": len(calls),
        "queued_handoffs": queued_handoffs,
        "handoff_total": len(handoffs),
        "pii_redactions_total": pii_redactions_total,
        "policy_denials_total": int(audit_counts.get("POLICY_DENIED", 0)),
        "provider_failovers_total": int(audit_counts.get("PROVIDER_FAILOVER", 0)),
        "barge_ins_total": int(audit_counts.get("BARGE_IN", 0)),
        "sla_compliance_pct": sla_compliance_pct,
        "draining": state.drain.is_draining,
        "p50_ttft_ms": p50,
        "p95_ttft_ms": p95,
        "ttft_budget_ms": state.settings.ttft_budget_ms,
        "ttft_warn_ms": state.settings.ttft_warn_ms,
        "tool_filler_delay_ms": state.settings.tool_filler_delay_ms,
        "tool_timeout_ms": state.settings.tool_timeout_ms,
    }


@router.get("/system/twiml-preview")
async def get_twiml_preview(request: Request) -> dict[str, Any]:
    state = request.app.state
    tac_info = state.tac_integration.status()
    return {
        "twiml": state.tac_integration.build_conversation_relay_twiml(),
        "websocket_url": state.settings.websocket_public_url,
        "handoff_webhook_url": state.settings.handoff_webhook_url,
        "tac_mode": tac_info.mode,
        "tac_sdk_version": tac_info.sdk_version,
        "stt_provider": tac_info.stt_provider,
        "stt_fallback_provider": tac_info.stt_fallback_provider,
        "tts_provider": tac_info.tts_provider,
        "tts_voice": tac_info.tts_voice,
        "tts_fallback_provider": tac_info.tts_fallback_provider,
        "tts_fallback_voice": tac_info.tts_fallback_voice,
        "languages": list(SUPPORTED_LANGUAGES),
    }


@router.get("/calls")
async def list_calls(request: Request, status_filter: str | None = None) -> dict[str, Any]:
    calls = await request.app.state.durable.list_calls(
        status_filter=status_filter, limit=CALL_LIST_LIMIT
    )
    return {"calls": calls}


@router.get("/calls/{call_sid}")
async def get_call_detail(call_sid: str, request: Request) -> dict[str, Any]:
    state = request.app.state
    detail: dict[str, Any] | None = await state.durable.get_call_detail(call_sid)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Call not found.")
    all_wire_frames = await state.durable.list_all_wire_frames(call_sid)
    has_handoff_record = await state.durable.has_handoff_for_call(call_sid)
    is_active = call_sid in state.drain.active_call_sids
    has_recovery_session = (await state.hot_state.get_session(call_sid)) is not None
    detail["intelligence"] = analyze_call(
        detail,
        ttft_budget_ms=state.settings.ttft_budget_ms,
        all_wire_frames=all_wire_frames,
        is_active=is_active,
        has_recovery_session=has_recovery_session,
        has_handoff_record=has_handoff_record,
    )
    return detail


@router.post("/calls/{call_sid}/force-handoff")
async def force_handoff(call_sid: str, request: Request) -> dict[str, Any]:
    triggered = await request.app.state.drain.trigger_handoff(call_sid)
    if not triggered:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Call is not currently active.",
        )
    return {"call_sid": call_sid, "handoff_triggered": True}


@router.get("/handoffs")
async def list_handoffs(request: Request) -> dict[str, Any]:
    handoffs = await request.app.state.durable.list_handoffs()
    return {
        "handoffs": [
            _with_dial_details(item, request) if item["status"] == "CLAIMED" else item
            for item in handoffs
        ]
    }


def _with_dial_details(handoff: dict[str, Any], request: Request) -> dict[str, Any]:
    dial_status = handoff["dial_status"] or request.app.state.specialist_dialer.status
    if dial_status == DIAL_RESERVED:
        abandoned = handoff["updated_at"] < dial_reservation_cutoff()
        dial_status = DIAL_FAILED if abandoned else DIALING
    return {
        **handoff,
        "dial_status": dial_status,
        "conference_room": conference_room(handoff["call_sid"]),
    }


@router.post("/handoffs/{handoff_id}/claim")
async def claim_handoff(
    handoff_id: str, body: ClaimHandoffRequest, request: Request
) -> dict[str, Any]:
    durable = request.app.state.durable
    updated: dict[str, Any] | None = await durable.update_handoff_status(
        handoff_id,
        status="CLAIMED",
        claimed_by=body.supervisor_name,
        allowed_from_statuses=("QUEUED",),
    )
    if updated is None:
        existing = await durable.list_handoffs()
        if any(h["handoff_id"] == handoff_id for h in existing):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Handoff is no longer in QUEUED status.",
            )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Handoff not found.")
    await _ring_specialist(handoff_id, updated["call_sid"], request)
    current: dict[str, Any] = await durable.get_handoff(handoff_id) or updated
    return _with_dial_details(current, request)


@router.post("/handoffs/{handoff_id}/dial")
async def dial_specialist_again(handoff_id: str, request: Request) -> dict[str, Any]:
    durable = request.app.state.durable
    handoff = await durable.get_handoff(handoff_id)
    if handoff is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Handoff not found.")
    if not await _ring_specialist(handoff_id, handoff["call_sid"], request):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a claimed handoff whose specialist has not been called can be dialed.",
        )
    return _with_dial_details(await durable.get_handoff(handoff_id), request)


async def _ring_specialist(handoff_id: str, call_sid: str, request: Request) -> bool:
    state = request.app.state
    attempt = await state.durable.reserve_handoff_dial(handoff_id)
    if attempt is None:
        return False
    outcome = await state.specialist_dialer.dial(handoff_id, call_sid, attempt)
    if outcome == DIAL_RESERVED:
        handoff = await state.durable.get_handoff(handoff_id)
    else:
        handoff = await state.durable.settle_handoff_dial(handoff_id, attempt, outcome)
    if handoff is not None:
        await state.ops_bus.publish("handoff_updated", _with_dial_details(handoff, request))
    return True


@router.post("/handoffs/{handoff_id}/resolve")
async def resolve_handoff(handoff_id: str, request: Request) -> dict[str, Any]:
    durable = request.app.state.durable
    updated: dict[str, Any] | None = await durable.update_handoff_status(
        handoff_id,
        status="RESOLVED",
        allowed_from_statuses=("QUEUED", "CLAIMED"),
    )
    if updated is None:
        existing = await durable.list_handoffs()
        if any(h["handoff_id"] == handoff_id for h in existing):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Handoff is already resolved.",
            )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Handoff not found.")
    await request.app.state.ops_bus.publish("handoff_updated", updated)
    return updated


@router.get("/evals/scenarios")
async def list_eval_scenarios() -> dict[str, Any]:
    return {
        "scenarios": [
            {
                "scenario_id": s.scenario_id,
                "title": s.title,
                "category": s.category,
                "description": s.description,
                "expected_assertions": list(s.expected_assertions),
                "max_ttft_ms": s.max_ttft_ms,
            }
            for s in GOLDEN_SCENARIOS
        ]
    }


@router.post("/evals/run")
async def trigger_eval_run(request: Request) -> dict[str, Any]:
    running: asyncio.Lock = request.app.state.eval_run_lock
    if running.locked():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="An evaluation run is already in progress."
        )
    async with running:
        report = await run_eval_suite()
    await request.app.state.durable.save_eval_run(report)
    await request.app.state.ops_bus.publish(
        "eval_completed",
        {"run_id": report["run_id"], "passed": report["passed"], "total": report["total"]},
    )
    return report


@router.get("/evals/runs")
async def list_eval_runs(request: Request) -> dict[str, Any]:
    runs = await request.app.state.durable.list_eval_runs(limit=20)
    return {"runs": runs}


@router.post("/ops/ws-ticket")
async def create_ops_ws_ticket(request: Request) -> dict[str, Any]:
    token = secrets.token_urlsafe(32)
    await request.app.state.hot_state.issue_ticket(token, ttl_seconds=30)
    return {"ticket": token, "expires_in": 30}


@router.post("/admin/drain")
async def set_drain_state(body: DrainRequest, request: Request) -> dict[str, Any]:
    state = request.app.state
    drain = state.drain

    def _drain_state() -> dict[str, Any]:
        return {"draining": drain.is_draining, "active_calls": drain.active_count}

    async def _publish() -> None:
        await state.ops_bus.publish("drain_changed", _drain_state())

    resumes_in_seconds: int | None = None
    if not body.draining:
        drain.cancel_drain()
    elif state.settings.twilio_configured:
        drain.start_drain()
    else:
        resumes_in_seconds = state.settings.demo_drain_resume_seconds
        drain.start_temporary_drain(resumes_in_seconds, _publish)
    await _publish()
    return {**_drain_state(), "resumes_in_seconds": resumes_in_seconds}
