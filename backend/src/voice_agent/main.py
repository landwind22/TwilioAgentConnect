import asyncio
import hmac
import json
import logging
import os
import re
import signal
import threading
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

import structlog
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.datastructures import FormData
from starlette.websockets import WebSocketDisconnected
from structlog.typing import EventDict, Processor, WrappedLogger

from voice_agent.api.routes import router as api_router
from voice_agent.config import Settings
from voice_agent.dial_status import DIAL_FAILED, DIALING, UNANSWERED_CALL_STATUSES
from voice_agent.handoff.manager import HandoffManager, conference_room
from voice_agent.llm.provider import create_llm_provider
from voice_agent.memory.conversation_memory import create_memory_client
from voice_agent.ops.bus import OpsEventBus
from voice_agent.protocol import (
    INBOUND_EVENT_TYPES,
    ConfigUpdatedEvent,
    DtmfEvent,
    ErrorEvent,
    InfoEvent,
    InterruptEvent,
    OutboundRelayMessage,
    PromptEvent,
    SetupEvent,
    parse_inbound_event,
)
from voice_agent.runtime.drain import DrainController, HandoffHandler
from voice_agent.runtime.lifecycle import CallLifecycle
from voice_agent.runtime.orchestrator import TurnOrchestrator
from voice_agent.security.redaction import PIIRedactor
from voice_agent.security.twilio_auth import verify_twilio_request, verify_twilio_websocket
from voice_agent.services.specialist_dial import SpecialistDialer
from voice_agent.services.twilio_trust import CallerTrustService
from voice_agent.stores.durable import create_durable_store
from voice_agent.stores.hot_state import create_hot_state_store
from voice_agent.tac_bridge import TACIntegration
from voice_agent.tools.fraud_pack import build_fraud_domain_pack
from voice_agent.tools.runner import TimeoutToolRunner

logger = structlog.get_logger(__name__)

_LOG_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response/>'
# uvicorn reports a lost connection as 1005, so only 1000 proves that the caller hung up.
CALLER_HUNG_UP_CLOSE_CODE = 1000
DEPENDENCY_CHECK_TIMEOUT_SECONDS = 2.0
HANDOFF_WEBHOOK_BUDGET_SECONDS = 4.0
_CALL_SID_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")


def _redact_log_values(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    cleaned, _count = PIIRedactor.redact_structure(dict(event_dict))
    return dict(cleaned)


def _form_text(form: FormData, key: str) -> str:
    value = form.get(key)
    return value if isinstance(value, str) else ""


def _form_call_sid(form: FormData) -> str:
    call_sid = _form_text(form, "CallSid")
    return call_sid if _CALL_SID_RE.fullmatch(call_sid) else ""


def _form_caller(form: FormData) -> str:
    caller = _form_text(form, "From")
    return PIIRedactor.redact_phone(caller) if caller else "Unknown Caller"


def configure_logging(log_level: str, *, json_logs: bool = False) -> int:
    level = _LOG_LEVELS.get(log_level.strip().upper(), logging.INFO)
    logging.getLogger().setLevel(level)
    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(logger_name).setLevel(level)
    # httpx logs full request URLs at INFO, and Twilio Lookup URLs contain the caller's number.
    logging.getLogger("httpx").setLevel(max(level, logging.WARNING))
    renderer: Processor = (
        structlog.processors.JSONRenderer()
        if json_logs
        else structlog.dev.ConsoleRenderer(exception_formatter=structlog.dev.plain_traceback)
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            _redact_log_values,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=False,
    )
    return level


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    configure_logging(cfg.log_level, json_logs=cfg.app_env != "local")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if cfg.app_env != "local" and not cfg.operator_api_key:
            raise RuntimeError("OPERATOR_API_KEY must be set when APP_ENV is not local.")
        if cfg.app_env != "local" and cfg.twilio_configured and not cfg.twilio_validate_signature:
            raise RuntimeError(
                "TWILIO_VALIDATE_SIGNATURE must be true when Twilio credentials are configured outside local."
            )
        durable = create_durable_store(cfg.database_url)
        hot_state = create_hot_state_store(cfg.redis_url)
        await durable.init_schema(seed_demo=(cfg.app_env == "local"))
        memory = create_memory_client(cfg, durable)
        trust = CallerTrustService(cfg)
        llm = create_llm_provider(cfg)
        ops_bus = OpsEventBus(redis_url=cfg.redis_url)
        drain = DrainController(redis_url=cfg.redis_url)
        await ops_bus.start()
        await drain.start()
        tac_integration = TACIntegration(cfg)
        handoff_manager = HandoffManager(durable, ops_bus)
        tool_runner = TimeoutToolRunner(
            filler_delay_ms=cfg.tool_filler_delay_ms,
            default_timeout_ms=cfg.tool_timeout_ms,
        )
        tools = build_fraud_domain_pack(
            durable=durable,
            memory=memory,
            default_timeout_ms=cfg.tool_timeout_ms,
        )

        app.state.settings = cfg
        app.state.durable = durable
        app.state.hot_state = hot_state
        app.state.memory = memory
        app.state.trust = trust
        app.state.llm = llm
        app.state.ops_bus = ops_bus
        app.state.drain = drain
        app.state.tac_integration = tac_integration
        app.state.handoff_manager = handoff_manager
        app.state.tool_runner = tool_runner
        app.state.tools = tools
        app.state.specialist_dialer = SpecialistDialer(cfg)
        app.state.eval_run_lock = asyncio.Lock()
        lifecycle = CallLifecycle(
            durable,
            hot_state,
            drain,
            ops_bus,
            sweep_interval_seconds=cfg.call_sweep_interval_seconds,
        )
        app.state.lifecycle = lifecycle
        lifecycle.start()

        loop = asyncio.get_running_loop()
        previous_sigterm: Any = None
        installed_sigterm = threading.current_thread() is threading.main_thread()

        def _handle_sigterm(signum: int, frame: Any) -> None:
            drain.start_drain()

            def _drain_then_delegate() -> None:
                async def _sequence() -> None:
                    await drain.wait_or_handoff(timeout_seconds=cfg.drain_timeout_seconds)
                    if callable(previous_sigterm):
                        previous_sigterm(signum, frame)
                    elif previous_sigterm == signal.SIG_DFL:
                        signal.signal(signal.SIGTERM, signal.SIG_DFL)
                        os.kill(os.getpid(), signum)

                loop.create_task(_sequence())

            if drain.active_count > 0 and not loop.is_closed():
                loop.call_soon_threadsafe(_drain_then_delegate)
            elif callable(previous_sigterm):
                previous_sigterm(signum, frame)
            elif previous_sigterm == signal.SIG_DFL:
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                os.kill(os.getpid(), signum)

        if installed_sigterm:
            previous_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)

        try:
            yield
        finally:
            await drain.wait_or_handoff(timeout_seconds=cfg.drain_timeout_seconds)
            if installed_sigterm and previous_sigterm is not None:
                signal.signal(signal.SIGTERM, previous_sigterm)
            await lifecycle.stop()
            await drain.close()
            await ops_bus.close()
            await hot_state.close()
            await durable.close()

    app = FastAPI(
        title="Aegis Voice — Twilio Agent Connect Runtime",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def security_headers_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if cfg.app_env != "local":
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    app.include_router(api_router)

    @app.get("/health/live")
    async def health_live() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/health/accepting")
    async def health_accepting(request: Request) -> JSONResponse:
        """For load balancers. A shared database outage must not get every node replaced mid-call."""
        draining = request.app.state.drain.is_draining
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE if draining else status.HTTP_200_OK,
            content={"accepting": not draining},
        )

    @app.get("/health/ready")
    async def health_ready(request: Request) -> JSONResponse:
        drain: DrainController = request.app.state.drain
        if drain.is_draining:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "draining", "active_calls": drain.active_count},
            )
        state = request.app.state
        for dependency, store in (("database", state.durable), ("session_store", state.hot_state)):
            try:
                await asyncio.wait_for(store.ping(), timeout=DEPENDENCY_CHECK_TIMEOUT_SECONDS)
            except Exception as exc:
                logger.error(
                    "dependency_unavailable",
                    dependency=dependency,
                    error_type=type(exc).__name__,
                )
                return JSONResponse(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    content={"status": "unavailable", "dependency": dependency},
                )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "ready", "active_calls": drain.active_count},
        )

    async def _conference_without_briefing(
        call_sid: str, reason_code: str, caller_masked: str
    ) -> Response:
        twiml = HandoffManager.conference_twiml(call_sid)
        try:
            async with asyncio.timeout(HANDOFF_WEBHOOK_BUDGET_SECONDS):
                packet = await app.state.handoff_manager.queue_without_briefing(
                    call_sid=call_sid, reason_code=reason_code, caller_masked=caller_masked
                )
                twiml = HandoffManager.conference_twiml(packet.call_sid, packet.language)
                await app.state.lifecycle.end_call(
                    call_sid, "Caller moved to the specialist queue.", status="HANDOFF"
                )
        except Exception as exc:
            logger.error("handoff_queue_failed", call_sid=call_sid, error_type=type(exc).__name__)
        return Response(content=twiml, media_type="application/xml")

    @app.post("/twiml")
    async def twiml_voice_webhook(request: Request) -> Response:
        await verify_twilio_request(request, request.app.state.settings)
        if request.app.state.drain.is_draining:
            form = await request.form()
            call_sid = _form_call_sid(form) or f"drain-{uuid.uuid4().hex[:8]}"
            return await _conference_without_briefing(
                call_sid, "drain_deadline", _form_caller(form)
            )
        twiml_xml = request.app.state.tac_integration.build_conversation_relay_twiml()
        return Response(content=twiml_xml, media_type="application/xml")

    @app.post("/webhooks/handoff")
    async def handoff_action_webhook(request: Request) -> Response:
        """Where Twilio goes when the relay session ends, for any reason."""
        await verify_twilio_request(request, request.app.state.settings)
        form = await request.form()
        handoff_data = _form_text(form, "HandoffData")
        call_sid = _form_call_sid(form)

        if _form_text(form, "SessionStatus") == "completed" and not handoff_data:
            try:
                async with asyncio.timeout(HANDOFF_WEBHOOK_BUDGET_SECONDS):
                    await app.state.lifecycle.end_call(call_sid, "Caller hung up.")
            except Exception as exc:
                logger.error("call_end_failed", call_sid=call_sid, error_type=type(exc).__name__)
            return Response(content=EMPTY_TWIML, media_type="application/xml")

        packet = HandoffManager.parse_packet(handoff_data)
        if packet is None:
            call_sid = call_sid or f"relay-{uuid.uuid4().hex[:8]}"
            return await _conference_without_briefing(call_sid, "runtime_error", _form_caller(form))

        try:
            async with asyncio.timeout(HANDOFF_WEBHOOK_BUDGET_SECONDS):
                packet = await app.state.handoff_manager.queue(packet)
                await app.state.lifecycle.end_call(
                    packet.call_sid, "Caller moved to the specialist queue.", status="HANDOFF"
                )
        except Exception as exc:
            logger.error(
                "handoff_queue_failed",
                call_sid=packet.call_sid,
                handoff_id=packet.handoff_id,
                error_type=type(exc).__name__,
            )
        return Response(
            content=HandoffManager.conference_twiml(packet.call_sid, packet.language),
            media_type="application/xml",
        )

    @app.post("/webhooks/specialist-status/{handoff_id}/{attempt}")
    async def specialist_status_webhook(
        handoff_id: str, attempt: int, request: Request
    ) -> Response:
        """Twilio posts here when it starts the call to the specialist and when the call is over."""
        await verify_twilio_request(request, request.app.state.settings)
        unanswered = _form_text(await request.form(), "CallStatus") in UNANSWERED_CALL_STATUSES
        handoff = await app.state.durable.settle_handoff_dial(
            handoff_id, attempt, DIAL_FAILED if unanswered else DIALING
        )
        if handoff is not None:
            await app.state.ops_bus.publish(
                "handoff_updated",
                {**handoff, "conference_room": conference_room(handoff["call_sid"])},
            )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.websocket("/ws/ops")
    async def ops_websocket(websocket: WebSocket) -> None:
        settings = websocket.app.state.settings
        expected_key = settings.operator_api_key
        if not expected_key and settings.app_env != "local":
            await websocket.close(code=1008)
            return
        if expected_key:
            provided_key = websocket.headers.get("X-API-Key", "")
            ticket = websocket.query_params.get("ticket", "")
            authorized = bool(provided_key and hmac.compare_digest(provided_key, expected_key))
            if not authorized and ticket:
                authorized = await websocket.app.state.hot_state.consume_ticket(ticket)
            if not authorized:
                await websocket.close(code=1008)
                return
        ops_bus: OpsEventBus = websocket.app.state.ops_bus
        evicted = await ops_bus.connect(websocket)
        evict_task = asyncio.create_task(evicted.wait())
        receive_task: asyncio.Task[str] | None = None
        try:
            while not evicted.is_set():
                receive_task = asyncio.create_task(websocket.receive_text())
                done, _ = await asyncio.wait(
                    (receive_task, evict_task),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if receive_task in done:
                    completed_receive = receive_task
                    receive_task = None
                    completed_receive.result()
                if evict_task in done:
                    break
        except WebSocketDisconnect:
            pass
        finally:
            for task in (receive_task, evict_task):
                if task is None:
                    continue
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError, WebSocketDisconnect, Exception):
                        await task
                elif not task.cancelled():
                    with suppress(Exception):
                        task.exception()
            await ops_bus.disconnect(websocket)

    @app.websocket("/ws/conversation-relay")
    async def conversation_relay_websocket(websocket: WebSocket) -> None:
        state = websocket.app.state
        if not verify_twilio_websocket(websocket, state.settings):
            await websocket.close(code=1008)
            return
        await websocket.accept()

        async def _send_message(msg: OutboundRelayMessage) -> None:
            await websocket.send_json(msg.model_dump(by_alias=True))

        orchestrator = TurnOrchestrator(
            settings=state.settings,
            hot_state=state.hot_state,
            durable=state.durable,
            memory=state.memory,
            trust=state.trust,
            llm=state.llm,
            tool_runner=state.tool_runner,
            tools=state.tools,
            handoff_manager=state.handoff_manager,
            ops_bus=state.ops_bus,
            send_fn=_send_message,
        )

        registered_sid = f"pending:{uuid.uuid4().hex[:8]}"
        setup_in_progress = False
        setup_done = asyncio.Event()
        pending_drain_reason: str | None = None
        closing = False

        async def _on_handoff(reason_code: str) -> bool:
            nonlocal pending_drain_reason
            pending_drain_reason = reason_code
            if not setup_in_progress and not setup_done.is_set():
                with suppress(Exception):
                    await websocket.close(code=1001)
                return False
            if setup_in_progress:
                await setup_done.wait()
            return not closing and await orchestrator.trigger_warm_handoff(reason_code)

        registered_handler: HandoffHandler = _on_handoff
        state.drain.register(registered_sid, registered_handler)
        may_reconnect = False
        try:
            while True:
                raw_text = await websocket.receive_text()
                if len(raw_text.encode("utf-8")) > state.settings.max_ws_frame_bytes:
                    if orchestrator.call_sid:
                        await state.durable.append_audit_event(
                            orchestrator.call_sid,
                            "WS_FRAME_TOO_LARGE",
                            "WARN",
                            "Rejected oversized inbound WebSocket frame.",
                            metadata={"size_bytes": len(raw_text.encode("utf-8"))},
                        )
                    await websocket.close(code=1009)
                    return
                payload = json.loads(raw_text)
                if isinstance(payload, dict) and payload.get("type") not in INBOUND_EVENT_TYPES:
                    logger.warning("relay_frame_ignored", call_sid=orchestrator.call_sid)
                    if orchestrator.call_sid:
                        await state.durable.append_audit_event(
                            orchestrator.call_sid,
                            "UNKNOWN_FRAME_IGNORED",
                            "WARN",
                            "Ignored a ConversationRelay frame of a type this version does not know.",
                        )
                    continue
                event = parse_inbound_event(payload)

                if isinstance(event, SetupEvent):
                    if pending_drain_reason is not None or closing:
                        break
                    setup_done.clear()
                    setup_in_progress = True
                    state.drain.register(event.call_sid, registered_handler)
                    if registered_sid != event.call_sid:
                        state.drain.unregister(registered_sid, registered_handler)
                    registered_sid = event.call_sid
                    try:
                        await orchestrator.handle_setup(event)
                    finally:
                        setup_in_progress = False
                        setup_done.set()
                    if not closing and (
                        state.drain.is_draining or pending_drain_reason is not None
                    ):
                        await orchestrator.trigger_warm_handoff(
                            pending_drain_reason or "drain_deadline"
                        )
                elif isinstance(event, PromptEvent):
                    await orchestrator.handle_prompt(event)
                elif isinstance(event, InterruptEvent):
                    await orchestrator.handle_interrupt(event)
                elif isinstance(event, DtmfEvent):
                    await orchestrator.handle_dtmf(event)
                elif isinstance(event, InfoEvent):
                    await orchestrator.handle_info(event)
                elif isinstance(event, ConfigUpdatedEvent):
                    await orchestrator.handle_config_updated(event)
                elif isinstance(event, ErrorEvent):
                    await orchestrator.handle_error(event)
        except WebSocketDisconnect as exc:
            may_reconnect = exc.code != CALLER_HUNG_UP_CLOSE_CODE
        except (asyncio.CancelledError, WebSocketDisconnected):
            may_reconnect = True
        except Exception as exc:
            logger.warning(
                "relay_ws_error",
                call_sid=orchestrator.call_sid,
                error_type=type(exc).__name__,
                invalid_fields=(
                    [".".join(map(str, e["loc"])) for e in exc.errors(include_input=False)]
                    if isinstance(exc, ValidationError)
                    else []
                ),
            )
            await orchestrator.trigger_warm_handoff("runtime_error", urgency="HIGH")
        finally:
            closing = True
            state.drain.unregister(registered_sid, registered_handler)
            await orchestrator.close(terminal=not may_reconnect)

    return app
