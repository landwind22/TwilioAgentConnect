import asyncio
import importlib.util
import json
import re
import sqlite3
import time
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from voice_agent import dial_status
from voice_agent.config import isolated_mock_settings
from voice_agent.evals.runner import receive_turn_frames
from voice_agent.llm.provider import (
    AnthropicStreamingProvider,
    DeterministicMockLLMProvider,
    GeminiStreamingProvider,
    LLMChunk,
    OpenAIStreamingProvider,
)
from voice_agent.main import create_app
from voice_agent.runtime import drain, orchestrator
from voice_agent.runtime.orchestrator import TurnOrchestrator
from voice_agent.services.twilio_trust import CallerTrustService
from voice_agent.speech import DID_NOT_CATCH
from voice_agent.stores.durable import AuditEvent, SQLiteDurableStore
from voice_agent.stores.hot_state import InMemoryHotStateStore

RELAY = "/ws/conversation-relay"
MAYA = "+15550100100"
CARD = "4111 1111 1111 1111"
LOCAL_APP: dict[str, Any] = {}
TWILIO_APP: dict[str, Any] = {
    "app_env": "staging",
    "operator_api_key": "ops-key",
    "twilio_account_sid": "AC1",
    "twilio_auth_token": "token",
    "twilio_validate_signature": True,
    "twilio_public_domain": "https://voice.example.com",
}
DIALING_APP: dict[str, Any] = {
    "twilio_account_sid": "AC1",
    "twilio_auth_token": "token",
    "twilio_phone_number": "+18005550199",
    "twilio_specialist_phone": "+15550107777",
}


def _app(**overrides: Any) -> Any:
    return create_app(isolated_mock_settings(**overrides))


def _spoken(frames: list[dict[str, Any]]) -> str:
    return "".join(str(f.get("token", "")) for f in frames if f["type"] == "text")


def _setup(call_sid: str) -> dict[str, str]:
    return {
        "type": "setup",
        "sessionId": f"VX_{call_sid}",
        "callSid": call_sid,
        "from": MAYA,
        "to": "+18005550199",
    }


def _start(ws: WebSocketTestSession, call_sid: str) -> str:
    ws.send_json(_setup(call_sid))
    return _spoken(receive_turn_frames(ws)[0])


def _press(ws: WebSocketTestSession, keys: str) -> None:
    for key in keys:
        ws.send_json({"type": "dtmf", "digit": key})


def _verify(ws: WebSocketTestSession) -> str:
    _press(ws, "4821")
    return _spoken(receive_turn_frames(ws)[0])


def _say(ws: WebSocketTestSession, text: str) -> tuple[str, dict[str, Any] | None]:
    ws.send_json({"type": "prompt", "voicePrompt": text, "last": True})
    frames, end = receive_turn_frames(ws)
    return _spoken(frames), end


def _briefing(end: dict[str, Any] | None) -> dict[str, Any]:
    assert end is not None, "the caller was never transferred"
    packet: dict[str, Any] = json.loads(end["handoffData"])
    return packet


def _frames_until_end(ws: WebSocketTestSession) -> list[dict[str, Any]]:
    deadline = time.monotonic() + 8
    frames: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        received, end = receive_turn_frames(ws)
        frames += received
        if end is not None:
            return frames
    raise AssertionError("the caller was never transferred")


def _wait_until(check: Any, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "condition was not reached in time"
        time.sleep(0.02)


def _room_on_desk(client: TestClient, handoff: dict[str, Any]) -> str:
    claim = client.post(
        f"/api/handoffs/{handoff['handoff_id']}/claim", json={"supervisor_name": "Alice"}
    )
    return str(claim.json()["conference_room"])


def _room(twiml: str) -> str:
    conference = ET.fromstring(twiml).find(".//Conference")
    assert conference is not None and conference.text
    return conference.text


@pytest.mark.parametrize(
    ("signed_url", "accepted"),
    [
        ("wss://voice.example.com/ws/conversation-relay", True),
        ("wss://attacker.example.com/ws/conversation-relay", False),
    ],
)
def test_relay_accepts_only_the_signature_twilio_computes_for_its_wss_url(
    signed_url: str, accepted: bool
) -> None:
    signature = RequestValidator("token").compute_signature(signed_url, {})
    with TestClient(_app(**TWILIO_APP)) as client:
        if accepted:
            with client.websocket_connect(RELAY, headers={"X-Twilio-Signature": signature}) as ws:
                assert _start(ws, "CA_SIGNED")
        else:
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(RELAY, headers={"X-Twilio-Signature": signature}):
                    pass


def test_operator_key_is_not_accepted_in_the_ops_socket_url() -> None:
    with TestClient(_app(operator_api_key="ops-key")) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/ops?api_key=ops-key"):
                pass
        with client.websocket_connect("/ws/ops", headers={"X-API-Key": "ops-key"}):
            pass


@pytest.mark.parametrize("domain", ["voice.example.com", "https://voice.example.com/"])
def test_public_domain_works_with_or_without_a_scheme(domain: str) -> None:
    settings = isolated_mock_settings(twilio_public_domain=domain)
    assert settings.websocket_public_url == "wss://voice.example.com/ws/conversation-relay"
    assert settings.handoff_webhook_url == "https://voice.example.com/webhooks/handoff"


@pytest.mark.parametrize("webhook_first", [True, False])
def test_hanging_up_ends_the_call_at_once_with_one_audit_entry(webhook_first: bool) -> None:
    completed = {"CallSid": "CA_HANGUP", "SessionStatus": "completed"}
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_HANGUP")
            if webhook_first:
                client.post("/webhooks/handoff", data=completed)
            ws.close(code=1000)
            _wait_until(lambda: client.get("/api/calls/CA_HANGUP").json()["status"] == "CLOSED")
        client.post("/webhooks/handoff", data=completed)
        call = client.get("/api/calls/CA_HANGUP").json()
    assert call["ended_at"]
    assert [e["event_type"] for e in call["audit_events"]].count("CALL_ENDED") == 1


@pytest.mark.parametrize("close_code", [1001, 1005, 1006, 1011])
def test_dropped_socket_stays_live_until_the_reconnect_window_closes(close_code: int) -> None:
    app = _app(call_sweep_interval_seconds=0.05)
    with TestClient(app) as client:
        assert client.portal is not None
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_DROP")
            ws.close(code=close_code)
        time.sleep(0.2)
        assert client.get("/api/calls/CA_DROP").json()["status"] == "LIVE"

        client.portal.call(app.state.hot_state.delete_session, "CA_DROP")
        _wait_until(lambda: client.get("/api/calls/CA_DROP").json()["status"] == "CLOSED")
        events = client.get("/api/calls/CA_DROP").json()["audit_events"]
        assert "CALL_ENDED" in {e["event_type"] for e in events}


def test_twilio_completed_callback_ends_a_dropped_call_without_a_transfer() -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_DONE")
            ws.close(code=1006)
        response = client.post(
            "/webhooks/handoff", data={"CallSid": "CA_DONE", "SessionStatus": "completed"}
        )
        assert list(ET.fromstring(response.text)) == []
        assert client.get("/api/calls/CA_DONE").json()["status"] == "CLOSED"
        assert client.get("/api/handoffs").json()["handoffs"] == []


def test_unknown_frame_types_do_not_end_the_call() -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_FUTURE")
            ws.send_json({"type": "something-twilio-adds-later", "value": 1})
            spoken, end = _say(ws, "hello")
            assert spoken and end is None


def test_malformed_frame_transfers_the_caller_and_keeps_card_data_out_of_the_log(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_MALFORMED")
            ws.send_json({"type": "prompt", "voicePrompt": [f"my card is {CARD}"]})
            _, end = receive_turn_frames(ws)
            assert _briefing(end)["reason_code"] == "runtime_error"
    logged = capsys.readouterr()
    assert "relay_ws_error" in logged.out
    assert "4111" not in logged.out + logged.err


def test_partial_transcripts_never_act_on_the_account() -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_PARTIAL")
            _verify(ws)
            ws.send_json({"type": "prompt", "voicePrompt": "freeze my card", "last": False})
            _say(ws, "hello")
        detail = client.get("/api/calls/CA_PARTIAL").json()
    assert not [t for turn in detail["turns"] for t in turn["tool_events"]]


def test_star_clears_a_mistyped_pin_and_a_lone_hash_costs_no_attempt() -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_STAR")
            _press(ws, "#99*")
            assert "Maya Lin" in _verify(ws)
        guardrail = client.get("/api/calls/CA_STAR").json()["guardrail"]
    assert guardrail["identity_verified"] is True
    assert guardrail["failed_verification_attempts"] == 0


def test_keys_pressed_after_verification_cannot_lock_the_caller_out() -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_KEYS")
            _verify(ws)
            _press(ws, "1111" * 3)
            spoken, end = _say(ws, "show my recent transactions")
    assert end is None
    assert "flagged charge" in spoken


def test_card_freeze_interrupted_by_the_caller_is_audited_and_briefed() -> None:
    app = _app()
    with TestClient(app) as client:
        assert client.portal is not None
        write_started = asyncio.Event()
        append_observation = app.state.memory.append_observation

        async def _slow_observation(*args: Any, **kwargs: Any) -> Any:
            write_started.set()
            await asyncio.sleep(0.3)
            return await append_observation(*args, **kwargs)

        app.state.memory.append_observation = _slow_observation
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_BARGE")
            _verify(ws)
            ws.send_json({"type": "prompt", "voicePrompt": "freeze my card", "last": True})
            _wait_until(write_started.is_set)
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": ""})
            _, end = _say(ws, "let me talk to a human")
            assert "freeze_card succeeded" in _briefing(end)["executed_actions"]
        customer = client.portal.call(app.state.durable.get_customer_by_phone, MAYA)
        assert customer["card_status"] == "FROZEN"
        audited = [
            e["metadata"].get("tool_name")
            for e in client.get("/api/calls/CA_BARGE").json()["audit_events"]
        ]
    assert audited.count("freeze_card") == 1


def test_slow_database_does_not_slow_down_the_spoken_reply() -> None:
    app = _app()
    with TestClient(app) as client:
        save_frames = app.state.durable.append_wire_frames

        async def _slow_save(*args: Any) -> None:
            await asyncio.sleep(0.2)
            await save_frames(*args)

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_SLOW_DB")
            _verify(ws)
            app.state.durable.append_wire_frames = _slow_save
            started = time.monotonic()
            ws.send_json({"type": "prompt", "voicePrompt": "Status check", "last": True})
            frames, _ = receive_turn_frames(ws)
            took = time.monotonic() - started
            app.state.durable.append_wire_frames = save_frames
            ws.close(code=1000)
        assert len(frames) > 20
        assert took < len(frames) * 0.2 / 2
        recorded = [
            f["payload"]
            for f in client.get("/api/calls/CA_SLOW_DB").json()["wire_frames"]
            if f["direction"] == "outbound"
        ]
    assert _spoken(recorded).endswith(_spoken(frames))


def test_database_outage_mid_call_still_reaches_a_specialist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app()
    with TestClient(app) as client:

        async def _unavailable(*_: Any, **__: Any) -> Any:
            raise OSError("database unavailable")

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_OUTAGE")
            with monkeypatch.context() as outage:
                for write in (
                    "append_wire_frames",
                    "append_audit_event",
                    "append_turn",
                    "save_handoff_if_absent",
                    "upsert_call",
                    "ping",
                ):
                    outage.setattr(app.state.durable, write, _unavailable)
                _, end = _say(ws, "hello")
                assert client.get("/health/ready").status_code == 503
                assert client.get("/health/accepting").status_code == 200
        assert client.get("/health/ready").status_code == 200

        assert client.get("/api/handoffs").json()["handoffs"] == []
        form = {"CallSid": "CA_OUTAGE", "SessionStatus": "ended", "HandoffData": ""}
        form["HandoffData"] = (end or {}).get("handoffData", "")
        room = _room(client.post("/webhooks/handoff", data=form).text)
        client.post("/webhooks/handoff", data=form)
        queued = client.get("/api/handoffs").json()["handoffs"]
        assert [h["handoff_id"] for h in queued] == [_briefing(end)["handoff_id"]]
        assert client.get("/api/calls/CA_OUTAGE").json()["status"] == "HANDOFF"
        assert room == _room_on_desk(client, queued[0]) == "aegis-handoff-CA_OUTAGE"


def test_relay_failure_puts_the_caller_on_the_desk_with_what_was_done() -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_FAILED")
            _verify(ws)
            _say(ws, "freeze my card")
            ws.close(code=1006)
        form = {"CallSid": "CA_FAILED", "SessionStatus": "failed", "ErrorCode": "64105"}
        room = _room(client.post("/webhooks/handoff", data=form).text)
        (handoff,) = client.get("/api/handoffs").json()["handoffs"]
        assert room == _room_on_desk(client, handoff) == "aegis-handoff-CA_FAILED"
        assert handoff["packet"]["customer_name"] == "Maya Lin"
        assert handoff["packet"]["verification_status"] == "VERIFIED"
        assert handoff["packet"]["executed_actions"] == ["freeze_card succeeded"]
        assert client.get("/api/calls/CA_FAILED").json()["status"] == "HANDOFF"


def test_transfer_survives_a_socket_that_drops_before_twilio_hears_about_it() -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_LOST_END")
            _verify(ws)
            _say(ws, "freeze my card")
            _, promised = _say(ws, "let me talk to a human")
        with client.websocket_connect(RELAY) as ws:
            ws.send_json(
                {
                    "type": "setup",
                    "sessionId": "VX_AGAIN",
                    "callSid": "CA_LOST_END",
                    "from": MAYA,
                    "to": "+18005550199",
                }
            )
            frames, resent = receive_turn_frames(ws)
        assert _spoken(frames) == ""
        assert _briefing(resent) == _briefing(promised)
        room = _room(
            client.post(
                "/webhooks/handoff", data={"CallSid": "CA_LOST_END", "SessionStatus": "failed"}
            ).text
        )
        (row,) = client.get("/api/handoffs").json()["handoffs"]
        call = client.get("/api/calls/CA_LOST_END").json()
        assert room == _room_on_desk(client, row)
    assert row["handoff_id"] == _briefing(promised)["handoff_id"]
    assert (call["status"], call["guardrail"]["identity_verified"]) == ("HANDOFF", True)


def test_dead_socket_closing_late_does_not_undo_what_the_caller_did_since() -> None:
    with TestClient(_app()) as client, ExitStack() as sockets:
        first = client.websocket_connect(RELAY)
        _start(first.__enter__(), "CA_STALE")
        second = sockets.enter_context(client.websocket_connect(RELAY))
        _start(second, "CA_STALE")
        _verify(second)
        _say(second, "freeze my card")
        first.close(code=1006)
        first.__exit__(None, None, None)
        third = sockets.enter_context(client.websocket_connect(RELAY))
        assert "verified session" in _start(third, "CA_STALE")
        _, end = _say(third, "let me talk to a human")
    assert _briefing(end)["verification_status"] == "VERIFIED"
    assert _briefing(end)["executed_actions"] == ["freeze_card succeeded"]


@pytest.mark.parametrize(
    ("service", "slow_step"), [("trust", "assess_caller"), ("durable", "append_wire_frames")]
)
def test_socket_that_dies_during_setup_cannot_take_the_call_back(
    service: str, slow_step: str
) -> None:
    app = _app()
    with TestClient(app) as client, ExitStack() as sockets:
        run_step = getattr(getattr(app.state, service), slow_step)
        lookup_started, reconnected = asyncio.Event(), asyncio.Event()

        async def _slow_first_time(*args: Any) -> Any:
            if not lookup_started.is_set():
                lookup_started.set()
                await reconnected.wait()
            return await run_step(*args)

        setattr(getattr(app.state, service), slow_step, _slow_first_time)
        dead = client.websocket_connect(RELAY)
        dead.__enter__().send_json(
            {
                "type": "setup",
                "sessionId": "VX_DEAD",
                "callSid": "CA_STEAL",
                "from": MAYA,
                "to": "+18005550199",
            }
        )
        _wait_until(lookup_started.is_set)
        dead.close(code=1006)
        live = sockets.enter_context(client.websocket_connect(RELAY))
        _start(live, "CA_STEAL")
        _verify(live)
        assert client.portal is not None
        save_session = app.state.hot_state.save_session
        dead_setup_saved = asyncio.Event()

        async def _save(*args: Any, **kwargs: Any) -> bool:
            saved = bool(await save_session(*args, **kwargs))
            dead_setup_saved.set()
            return saved

        app.state.hot_state.save_session = _save
        client.portal.call(reconnected.set)
        _wait_until(dead_setup_saved.is_set)
        dead.__exit__(None, None, None)
        _, end = _say(live, "let me talk to a human")
    assert _briefing(end)["verification_status"] == "VERIFIED"


def test_operator_can_transfer_a_call_that_is_still_being_set_up() -> None:
    app = _app()
    with TestClient(app) as client, ThreadPoolExecutor() as operator:
        assess_caller = app.state.trust.assess_caller
        lookup_started, transfer_requested = asyncio.Event(), asyncio.Event()

        async def _slow_lookup(*args: Any) -> Any:
            lookup_started.set()
            await transfer_requested.wait()
            return await assess_caller(*args)

        app.state.trust.assess_caller = _slow_lookup
        with client.websocket_connect(RELAY) as ws:
            ws.send_json(
                {
                    "type": "setup",
                    "sessionId": "VX_EARLY",
                    "callSid": "CA_EARLY",
                    "from": MAYA,
                    "to": "+18005550199",
                }
            )
            _wait_until(lookup_started.is_set)
            transfer = operator.submit(client.post, "/api/calls/CA_EARLY/force-handoff")
            time.sleep(0.1)
            assert client.portal is not None
            client.portal.call(transfer_requested.set)
            assert transfer.result(timeout=5).status_code == 200
            frames = _frames_until_end(ws)
    assert _briefing(frames[-1])["reason_code"] == "supervisor_takeover"


def test_transfer_joins_a_handoff_that_was_queued_after_setup() -> None:
    with TestClient(_app()) as client, client.websocket_connect(RELAY) as ws:
        _start(ws, "CA_LATE_ROW")
        client.post("/webhooks/handoff", data={"CallSid": "CA_LATE_ROW", "SessionStatus": "failed"})
        _, end = _say(ws, "let me talk to a human")
        (row,) = client.get("/api/handoffs").json()["handoffs"]
    assert _briefing(end)["handoff_id"] == row["handoff_id"]


def test_transfer_joins_the_open_case_even_when_the_first_lookup_fails() -> None:
    app = _app()
    with TestClient(app) as client, client.websocket_connect(RELAY) as ws:
        _start(ws, "CA_JOIN")
        client.post("/webhooks/handoff", data={"CallSid": "CA_JOIN"})
        (waiting,) = client.get("/api/handoffs").json()["handoffs"]
        get_open_handoff = app.state.durable.get_open_handoff

        async def _fail_once(_: str) -> None:
            app.state.durable.get_open_handoff = get_open_handoff
            raise OSError("database unavailable")

        app.state.durable.get_open_handoff = _fail_once
        client.post("/api/calls/CA_JOIN/force-handoff")
        briefing = _briefing(receive_turn_frames(ws)[1])
        handoffs = client.get("/api/handoffs").json()["handoffs"]
    assert briefing["handoff_id"] == waiting["handoff_id"]
    assert len(handoffs) == 1


@pytest.mark.parametrize("database_up", [True, False])
def test_caller_waits_in_the_room_that_the_desk_shows_for_the_call(database_up: bool) -> None:
    app = _app()
    with TestClient(app) as client:

        async def _unavailable(*_: Any) -> None:
            raise OSError("database unavailable")

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_ROOM")
            opened = _briefing(_say(ws, "let me talk to a human")[1])
        if not database_up:
            app.state.durable.save_handoff_if_absent = _unavailable
        unsaved = json.dumps({**opened, "handoff_id": "HO-UNSAVED"})
        twiml = client.post(
            "/webhooks/handoff", data={"CallSid": "CA_ROOM", "HandoffData": unsaved}
        ).text
        (handoff,) = client.get("/api/handoffs").json()["handoffs"]
        assert handoff["handoff_id"] == opened["handoff_id"]
        assert _room(twiml) == _room_on_desk(client, handoff)


def test_operator_transfer_does_not_wait_on_the_reply_that_is_also_transferring() -> None:
    app = _app()
    with TestClient(app) as client:
        append_turn = app.state.durable.append_turn
        reply_is_saving = asyncio.Event()

        async def _slow_append(
            call_sid: str, turn_id: int, role: str, *args: Any, **kw: Any
        ) -> Any:
            if role == "assistant":
                reply_is_saving.set()
                await asyncio.sleep(0.2)
            return await append_turn(call_sid, turn_id, role, *args, **kw)

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_MUTUAL")
            _verify(ws)
            app.state.durable.append_turn = _slow_append
            ws.send_json(
                {"type": "prompt", "voicePrompt": "dispute the $4,200 charge", "last": True}
            )
            _wait_until(reply_is_saving.is_set)
            started = time.monotonic()
            assert client.post("/api/calls/CA_MUTUAL/force-handoff").status_code == 200
            assert time.monotonic() - started < 2
            _, end = receive_turn_frames(ws)
    assert _briefing(end)["call_sid"] == "CA_MUTUAL"


def test_hung_session_store_does_not_hold_up_a_transfer() -> None:
    app = _app()
    with TestClient(app) as client, client.websocket_connect(RELAY) as ws:
        _start(ws, "CA_HUNG_STORE")
        get_session = app.state.hot_state.get_session

        async def _hang(_: str) -> None:
            await asyncio.sleep(30)

        app.state.hot_state.get_session = _hang
        started = time.monotonic()
        assert client.post("/api/calls/CA_HUNG_STORE/force-handoff").status_code == 200
        assert time.monotonic() - started < 3
        _, end = receive_turn_frames(ws)
        app.state.hot_state.get_session = get_session
    assert _briefing(end)["call_sid"] == "CA_HUNG_STORE"


def test_hung_handoff_lookup_does_not_hold_up_a_transfer() -> None:
    app = _app()
    with TestClient(app) as client, client.websocket_connect(RELAY) as ws:
        _start(ws, "CA_HUNG_LOOKUP")
        _verify(ws)

        async def _hang(_: str) -> None:
            await asyncio.sleep(30)

        app.state.durable.get_open_handoff = _hang
        started = time.monotonic()
        assert client.post("/api/calls/CA_HUNG_LOOKUP/force-handoff").status_code == 200
        assert time.monotonic() - started < 3
        _, end = receive_turn_frames(ws)
    assert _briefing(end)["call_sid"] == "CA_HUNG_LOOKUP"


def test_drain_waits_longer_than_the_slowest_transfer() -> None:
    write_in_progress = isolated_mock_settings().tool_timeout_ms / 1000 + 1
    slowest_transfer = (
        orchestrator.TRANSFER_LOOKUP_BUDGET_SECONDS * 2
        + orchestrator.HANDOFF_QUEUE_BUDGET_SECONDS
        + write_in_progress
    )
    assert drain.HANDOFF_BUDGET_SECONDS > slowest_transfer + 1


@pytest.mark.parametrize(
    "caller_does",
    [
        {"type": "interrupt", "utteranceUntilInterrupt": "I"},
        {"type": "prompt", "voicePrompt": "please explain", "last": True},
    ],
)
def test_promised_transfer_survives_a_second_tool_and_an_interruption(
    caller_does: dict[str, Any],
) -> None:
    app = _app()
    with TestClient(app) as client:
        second_tool_started = asyncio.Event()

        async def _two_tools(**kwargs: Any) -> AsyncIterator[LLMChunk]:
            if "explain" in kwargs["user_text"]:
                yield LLMChunk(type="token", text="Of course.")
                return
            yield LLMChunk(type="tool_call", tool_name="freeze_card", tool_args={})
            second_tool_started.set()
            yield LLMChunk(
                type="tool_call",
                tool_name="get_recent_transactions",
                tool_args={"simulate_delay_ms": 1000},
            )

        async def _fail(_: str) -> None:
            raise OSError("card service unavailable")

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_TWO_TOOLS")
            _verify(ws)
            app.state.durable.freeze_card = _fail
            app.state.llm.stream_turn = _two_tools
            ws.send_json({"type": "prompt", "voicePrompt": "do both", "last": True})
            _wait_until(second_tool_started.is_set)
            ws.send_json(caller_does)
            frames = _frames_until_end(ws)
    assert _briefing(frames[-1])["reason_code"] == "runtime_error"


def test_verified_callers_key_press_starts_a_promised_transfer() -> None:
    app = _app()
    with TestClient(app) as client:
        second_tool_started = asyncio.Event()

        async def _two_tools(**_: Any) -> AsyncIterator[LLMChunk]:
            yield LLMChunk(type="tool_call", tool_name="freeze_card", tool_args={})
            second_tool_started.set()
            await asyncio.sleep(30)

        async def _fail(_: str) -> None:
            raise OSError("card service unavailable")

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_KEY")
            _verify(ws)
            app.state.durable.freeze_card, app.state.llm.stream_turn = _fail, _two_tools
            ws.send_json({"type": "prompt", "voicePrompt": "do both", "last": True})
            _wait_until(second_tool_started.is_set)
            _press(ws, "0")
            frames = _frames_until_end(ws)
    assert _briefing(frames[-1])["reason_code"] == "runtime_error"


def test_failed_freeze_transfers_even_when_its_audit_entry_cannot_be_saved() -> None:
    app = _app()
    with TestClient(app) as client:
        durable = app.state.durable
        append_audit_event = durable.append_audit_event
        freeze_started, caller_spoke = asyncio.Event(), asyncio.Event()

        async def _freeze(_: str) -> None:
            freeze_started.set()
            await caller_spoke.wait()
            raise OSError("card service unavailable")

        async def _audit(call_sid: str, event_type: str, *args: Any, **kwargs: Any) -> None:
            if event_type == "TOOL_ERROR":
                raise OSError("database unavailable")
            await append_audit_event(call_sid, event_type, *args, **kwargs)
            if event_type == "BARGE_IN":
                caller_spoke.set()

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_NO_AUDIT")
            _verify(ws)
            durable.freeze_card, durable.append_audit_event = _freeze, _audit
            ws.send_json({"type": "prompt", "voicePrompt": "freeze my card", "last": True})
            _wait_until(freeze_started.is_set)
            app.state.settings.tool_timeout_ms = 100
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "I am locking"})
            frames = _frames_until_end(ws)
    assert _briefing(frames[-1])["reason_code"] == "runtime_error"


@pytest.mark.parametrize("line_drops_as_the_freeze_starts", [False, True])
def test_reconnect_during_a_card_freeze_goes_to_a_specialist(
    monkeypatch: pytest.MonkeyPatch, line_drops_as_the_freeze_starts: bool
) -> None:
    app = _app()
    run_tool = TurnOrchestrator._run_and_record_tool
    closing: list[asyncio.Task[None]] = []

    def _drop_line_first(self: TurnOrchestrator, turn: Any, spec: Any, args: Any) -> Any:
        if spec.mutates:
            closing.append(asyncio.create_task(self.close(terminal=False)))
        return run_tool(self, turn, spec, args)

    if line_drops_as_the_freeze_starts:
        monkeypatch.setattr(TurnOrchestrator, "_run_and_record_tool", _drop_line_first)
    with TestClient(app) as client, ExitStack() as sockets:
        freeze_started, reconnected = asyncio.Event(), asyncio.Event()

        async def _freeze(_: str) -> None:
            freeze_started.set()
            await reconnected.wait()
            raise OSError("card service unavailable")

        old = sockets.enter_context(client.websocket_connect(RELAY))
        _start(old, "CA_MID_FREEZE")
        _verify(old)
        app.state.durable.freeze_card = _freeze
        old.send_json({"type": "prompt", "voicePrompt": "freeze my card", "last": True})
        _wait_until(freeze_started.is_set)
        new = sockets.enter_context(client.websocket_connect(RELAY))
        new.send_json(_setup("CA_MID_FREEZE"))
        briefing = _briefing(_frames_until_end(new)[-1])
        reconnected.set()
        handoffs = client.get("/api/handoffs").json()["handoffs"]
    assert any(
        "freeze_card outcome unconfirmed" in action for action in briefing["executed_actions"]
    )
    assert [h["call_sid"] for h in handoffs] == ["CA_MID_FREEZE"]


def test_reconnect_after_a_successful_freeze_resumes_the_call() -> None:
    app = _app()
    with TestClient(app) as client, ExitStack() as sockets:
        stream_turn = app.state.llm.stream_turn
        frozen = asyncio.Event()

        async def _stream(**kwargs: Any) -> AsyncIterator[LLMChunk]:
            async for chunk in stream_turn(**kwargs):
                yield chunk
            frozen.set()
            await asyncio.sleep(30)

        old = sockets.enter_context(client.websocket_connect(RELAY))
        _start(old, "CA_FROZEN")
        _verify(old)
        app.state.llm.stream_turn = _stream
        old.send_json({"type": "prompt", "voicePrompt": "freeze my card", "last": True})
        _wait_until(frozen.is_set)
        new = sockets.enter_context(client.websocket_connect(RELAY))
        assert "Welcome back" in _start(new, "CA_FROZEN")
        assert client.get("/api/handoffs").json()["handoffs"] == []


def test_freeze_that_ends_after_the_call_is_over_does_not_bring_its_session_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app()
    with TestClient(app) as client:
        assert client.portal is not None
        freeze_started, call_over, saved = asyncio.Event(), asyncio.Event(), asyncio.Event()
        append_audit_event = app.state.durable.append_audit_event

        async def _freeze(_: str) -> None:
            freeze_started.set()
            await call_over.wait()
            raise OSError("card service unavailable")

        async def _append_audit_event(*args: Any, **kwargs: Any) -> None:
            await append_audit_event(*args, **kwargs)
            if call_over.is_set():
                saved.set()

        async def _do_not_wait(_: TurnOrchestrator) -> None:
            return None

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_OVER")
            _verify(ws)
            app.state.durable.freeze_card = _freeze
            app.state.durable.append_audit_event = _append_audit_event
            monkeypatch.setattr(TurnOrchestrator, "_settle_writes", _do_not_wait)
            ws.send_json({"type": "prompt", "voicePrompt": "freeze my card", "last": True})
            _wait_until(freeze_started.is_set)
            ws.close(code=1000)
            _wait_until(lambda: client.get("/api/calls/CA_OVER").json()["status"] == "CLOSED")
        client.portal.call(call_over.set)
        _wait_until(saved.is_set)
        assert client.portal.call(app.state.hot_state.get_session, "CA_OVER") is None


def test_key_press_that_cuts_off_a_reply_also_ends_it_for_the_listener() -> None:
    app = _app()
    with TestClient(app) as client, client.websocket_connect(RELAY) as ws:
        _start(ws, "CA_CUT_OFF")

        async def _stream(**_: Any) -> AsyncIterator[LLMChunk]:
            yield LLMChunk(type="token", text="First, enter ")
            await asyncio.sleep(30)

        app.state.llm.stream_turn = _stream
        ws.send_json({"type": "prompt", "voicePrompt": "hello", "last": True})
        assert ws.receive_json()["token"] == "First, enter "
        _press(ws, "4821")
        rest_of_reply = _spoken(receive_turn_frames(ws)[0])
        answer = _spoken(receive_turn_frames(ws)[0]) if not rest_of_reply else ""
    assert rest_of_reply == ""
    assert "Maya" in answer


def test_promised_transfer_survives_a_dropped_connection() -> None:
    app = _app()
    with TestClient(app) as client:
        durable = app.state.durable
        append_turn = durable.append_turn
        promised = asyncio.Event()

        async def _fail(_: str) -> None:
            raise OSError("card service unavailable")

        async def _slow_reply(
            call_sid: str, turn_id: int, role: str, *args: Any, **kwargs: Any
        ) -> None:
            if role == "assistant":
                promised.set()
                await asyncio.sleep(0.5)
            await append_turn(call_sid, turn_id, role, *args, **kwargs)

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_PROMISED")
            _verify(ws)
            durable.freeze_card, durable.append_turn = _fail, _slow_reply
            ws.send_json({"type": "prompt", "voicePrompt": "freeze my card", "last": True})
            _wait_until(promised.is_set)
            ws.close(code=1006)
        durable.append_turn = append_turn
        with client.websocket_connect(RELAY) as ws:
            ws.send_json(_setup("CA_PROMISED"))
            frames = _frames_until_end(ws)
        handoffs = client.get("/api/handoffs").json()["handoffs"]
    assert _briefing(frames[-1])["reason_code"] == "runtime_error"
    assert [h["call_sid"] for h in handoffs] == ["CA_PROMISED"]


def test_nothing_is_spoken_after_a_late_transfer() -> None:
    app = _app(tool_timeout_ms=100)
    with TestClient(app) as client:
        durable, llm = app.state.durable, app.state.llm
        upsert_call, stream_turn = durable.upsert_call, llm.stream_turn
        freeze_started, explaining = asyncio.Event(), asyncio.Event()
        words_streamed = 0

        async def _freeze_that_is_slow_to_cancel(_: str) -> None:
            freeze_started.set()
            try:
                await asyncio.sleep(30)
            finally:
                await explaining.wait()

        async def _slow_end(call: dict[str, Any], *args: Any) -> None:
            if call["ended_at"]:
                await asyncio.sleep(0.3)
            await upsert_call(call, *args)

        async def _stream(**kwargs: Any) -> AsyncIterator[LLMChunk]:
            nonlocal words_streamed
            if "explain" not in kwargs["user_text"]:
                async for chunk in stream_turn(**kwargs):
                    yield chunk
                return
            for _ in range(300):
                words_streamed += 1
                yield LLMChunk(type="token", text="still ")
                explaining.set()
                await asyncio.sleep(0.01)

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_AFTER_END")
            _verify(ws)
            durable.freeze_card = _freeze_that_is_slow_to_cancel
            durable.upsert_call, llm.stream_turn = _slow_end, _stream
            ws.send_json({"type": "prompt", "voicePrompt": "freeze my card", "last": True})
            _wait_until(freeze_started.is_set)
            ws.send_json({"type": "prompt", "voicePrompt": "please explain", "last": True})
            frames = _frames_until_end(ws)
            words_before_end = words_streamed
            time.sleep(0.2)
            assert words_streamed == words_before_end
    assert "still" in _spoken(frames)


def test_freeze_that_fails_after_the_caller_speaks_over_it_still_transfers() -> None:
    app = _app(tool_filler_delay_ms=50)
    with TestClient(app) as client:
        freeze_started, caller_spoke = asyncio.Event(), asyncio.Event()

        async def _freeze(_: str) -> None:
            freeze_started.set()
            await caller_spoke.wait()
            raise OSError("card service unavailable")

        app.state.durable.freeze_card = _freeze
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_OVER")
            _verify(ws)
            ws.send_json({"type": "prompt", "voicePrompt": "freeze my card", "last": True})
            _wait_until(freeze_started.is_set)
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "I am locking"})
            assert client.portal is not None
            client.portal.call(caller_spoke.set)
            _, end = receive_turn_frames(ws)
    assert _briefing(end)["executed_actions"] == [
        "freeze_card outcome unconfirmed, check before retrying"
    ]


def test_promised_transfer_survives_a_barge_in_and_a_failed_save() -> None:
    app = _app()
    with TestClient(app) as client:
        reply_is_saving, interrupted = asyncio.Event(), asyncio.Event()
        append_turn = app.state.durable.append_turn

        async def _fail_once(call_sid: str, turn_id: int, role: str, *args: Any, **kw: Any) -> Any:
            if role == "assistant" and not reply_is_saving.is_set():
                reply_is_saving.set()
                await interrupted.wait()
                raise OSError("database unavailable")
            return await append_turn(call_sid, turn_id, role, *args, **kw)

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_LOST_SAVE")
            _verify(ws)
            app.state.durable.append_turn = _fail_once
            ws.send_json(
                {"type": "prompt", "voicePrompt": "dispute the $4,200 charge", "last": True}
            )
            _wait_until(reply_is_saving.is_set)
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "A dispute of"})
            assert client.portal is not None
            client.portal.call(interrupted.set)
            _, end = receive_turn_frames(ws)
    assert _briefing(end)["reason_code"] == "high_value_dispute"


def test_barge_in_cannot_cancel_a_transfer_the_caller_was_promised() -> None:
    app = _app()
    with TestClient(app) as client:
        append_turn = app.state.durable.append_turn
        reply_is_saving = asyncio.Event()

        async def _slow_append(
            call_sid: str, turn_id: int, role: str, *args: Any, **kw: Any
        ) -> Any:
            if role == "assistant":
                reply_is_saving.set()
                await asyncio.sleep(0.2)
            return await append_turn(call_sid, turn_id, role, *args, **kw)

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_PROMISE")
            _verify(ws)
            app.state.durable.append_turn = _slow_append
            ws.send_json(
                {"type": "prompt", "voicePrompt": "dispute the $4,200 charge", "last": True}
            )
            _wait_until(reply_is_saving.is_set)
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "A dispute of"})
            _, end = receive_turn_frames(ws)
        replies = [
            turn["content"]
            for turn in client.get("/api/calls/CA_PROMISE").json()["turns"]
            if turn["role"] == "assistant"
        ]
    assert _briefing(end)["reason_code"] == "high_value_dispute"
    assert len(replies) == len(set(replies)) == 3


@pytest.mark.parametrize("failing", ["freeze_card", "append_audit_event"])
def test_failed_freeze_or_failed_filler_never_leaves_a_false_promise(failing: str) -> None:
    app = _app(tool_filler_delay_ms=50)
    with TestClient(app) as client:
        durable = app.state.durable
        freeze_card, append_audit_event = durable.freeze_card, durable.append_audit_event

        async def _freeze(customer_id: str) -> Any:
            if failing == "freeze_card":
                raise OSError("card service unavailable")
            await asyncio.sleep(0.2)
            return await freeze_card(customer_id)

        async def _audit(call_sid: str, event_type: str, *args: Any, **kwargs: Any) -> Any:
            if failing == "append_audit_event" and event_type == "FILLER_EMITTED":
                raise OSError("database unavailable")
            return await append_audit_event(call_sid, event_type, *args, **kwargs)

        durable.freeze_card, durable.append_audit_event = _freeze, _audit
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_FREEZE")
            _verify(ws)
            _, end = _say(ws, "freeze my card")
            if failing == "append_audit_event":
                assert end is None
                _, end = _say(ws, "let me talk to a human")
    expected = {
        "freeze_card": "freeze_card outcome unconfirmed, check before retrying",
        "append_audit_event": "freeze_card succeeded",
    }
    assert _briefing(end)["executed_actions"] == [expected[failing]]


def test_empty_model_reply_is_not_silence() -> None:
    app = _app()

    async def _nothing(**_: Any) -> AsyncIterator[LLMChunk]:
        yield LLMChunk(type="tool_call", tool_name="a_tool_that_does_not_exist")
        yield LLMChunk(type="done")

    with TestClient(app) as client:
        app.state.llm.stream_turn = _nothing
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_EMPTY")
            assert _say(ws, "hello") == (DID_NOT_CATCH.en, None)


@pytest.mark.parametrize(
    ("language", "freeze", "ask_pin", "frozen", "human", "announcement"),
    [
        (
            "es-US",
            "Por favor, congela mi tarjeta ahora",
            "Ingrese su PIN",
            "está congelada",
            "Quiero hablar con una persona",
            "Le comunico ahora",
        ),
        (
            "fr-FR",
            "Bloquez ma carte maintenant, s'il vous plaît",
            "code PIN à quatre chiffres",
            "est bloquée",
            "Je veux parler à une personne",
            "Je vous mets en relation",
        ),
    ],
)
def test_caller_is_served_and_transferred_in_their_language(
    language: str, freeze: str, ask_pin: str, frozen: str, human: str, announcement: str
) -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, f"CA_{language[:2]}")
            ws.send_json({"type": "config-updated", "language": language})
            assert ws.receive_json()["type"] == "language"

            assert ask_pin in _say(ws, freeze)[0]
            assert "Maya Lin" in _verify(ws)
            assert frozen in _say(ws, freeze)[0]
            _, end = _say(ws, human)
        assert _briefing(end)["language"] == language
        twiml = client.post(
            "/webhooks/handoff", data={"HandoffData": (end or {})["handoffData"]}
        ).text
    say = ET.fromstring(twiml).find("Say")
    assert say is not None and say.text
    assert say.attrib["language"] == language
    assert say.text.startswith(announcement)


def test_twiml_lets_twilio_reconnect_and_leaves_the_greeting_to_the_runtime() -> None:
    with TestClient(_app()) as client:
        relay = ET.fromstring(client.post("/twiml").text).find(".//ConversationRelay")
        assert relay is not None
        with client.websocket_connect(RELAY) as ws:
            assert "recorded" in _start(ws, "CA_GREETING")
    assert "welcomeGreeting" not in relay.attrib
    assert relay.attrib["applicationReconnect"] == "true"
    voices = [language.attrib["voice"] for language in relay.findall("Language")]
    assert len(set(voices)) == 3
    assert all(re.fullmatch(r"[A-Za-z0-9]{20}-flash_v2_5", voice) for voice in voices)


def _lambda_room(event: dict[str, Any]) -> str:
    source = Path(__file__).parents[2] / "infra/aws/terraform/lambda_failover.py"
    spec = importlib.util.spec_from_file_location("lambda_failover", source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return _room(module.lambda_handler(event, None)["body"])


def test_failover_lambda_never_puts_two_callers_in_one_room() -> None:
    assert _lambda_room({"body": "CallSid=CA123&From=%2B1555"}) == "aegis-handoff-CA123"
    assert _lambda_room({}) != _lambda_room({})


def test_force_handoff_reports_a_transfer_that_did_not_happen() -> None:
    app = _app()

    async def _caller_already_gone(_: str) -> bool:
        return False

    with TestClient(app) as client:
        app.state.drain.register("CA_GONE", _caller_already_gone)
        response = client.post("/api/calls/CA_GONE/force-handoff")
        app.state.drain.unregister("CA_GONE")
    assert response.status_code == 404


def test_second_evaluation_run_is_refused_while_one_is_running() -> None:
    app = _app()
    with TestClient(app) as client:
        assert client.portal is not None
        client.portal.call(app.state.eval_run_lock.acquire)
        assert client.post("/api/evals/run").status_code == 409
        client.portal.call(app.state.eval_run_lock.release)
        assert client.post("/api/evals/run").status_code == 200


def test_drain_lifts_itself_only_where_no_real_calls_arrive() -> None:
    with TestClient(_app(demo_drain_resume_seconds=1)) as client:
        body = client.post("/api/admin/drain", json={"draining": True}).json()
        assert (body["draining"], body["resumes_in_seconds"]) == (True, 1)
        _wait_until(lambda: client.get("/health/ready").status_code == 200)

    with TestClient(_app(**TWILIO_APP)) as client:
        body = client.post(
            "/api/admin/drain", json={"draining": True}, headers={"X-API-Key": "ops-key"}
        ).json()
        assert (body["draining"], body["resumes_in_seconds"]) == (True, None)


@pytest.mark.parametrize(
    ("twilio_status", "dial_status"),
    [
        (201, "specialist_dialing"),
        (400, "specialist_dial_failed"),
        (None, "specialist_dial_failed"),
    ],
)
def test_claiming_a_handoff_rings_the_specialist_into_the_callers_room(
    monkeypatch: pytest.MonkeyPatch, twilio_status: int | None, dial_status: str
) -> None:
    calls: list[dict[str, str]] = []

    async def _twilio(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        calls.append(kwargs["data"])
        if twilio_status is None:
            raise RuntimeError("client failed before sending")
        return httpx.Response(twilio_status, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", _twilio)
    app = _app(
        twilio_account_sid="AC1",
        twilio_auth_token="token",
        twilio_phone_number="+18005550199",
        twilio_specialist_phone="+15550107777",
    )
    with TestClient(app) as client:
        client.post("/webhooks/handoff", data={"CallSid": "CA_RING", "SessionStatus": "failed"})
        claimed = client.post("/api/handoffs/CA_RING/claim", json={"supervisor_name": "Ops"})
        again = client.post("/api/handoffs/CA_RING/claim", json={"supervisor_name": "Ops"})
        (listed,) = client.get("/api/handoffs").json()["handoffs"]
        redial = client.post("/api/handoffs/CA_RING/dial")
    assert claimed.json()["dial_status"] == listed["dial_status"] == dial_status
    assert again.status_code == 409
    assert redial.status_code == (200 if dial_status == "specialist_dial_failed" else 409)
    assert len(calls) == (2 if dial_status == "specialist_dial_failed" else 1)
    call = calls[0]
    assert (call["To"], call["From"]) == ("+15550107777", "+18005550199")
    assert _room(call["Twiml"]) == claimed.json()["conference_room"]


def test_simultaneous_redials_ring_the_specialist_once() -> None:
    app = _app()
    with TestClient(app) as client:
        client.post("/webhooks/handoff", data={"CallSid": "CA_CLICKS", "SessionStatus": "failed"})
        rung: list[str] = []
        ringing = asyncio.Event()

        async def _dial(handoff_id: str, _call_sid: str, _attempt: int) -> str:
            rung.append(handoff_id)
            ringing.set()
            await asyncio.sleep(0.2)
            return "specialist_dialing"

        async def _claim_and_redial() -> list[int]:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                claim = asyncio.create_task(
                    http.post("/api/handoffs/CA_CLICKS/claim", json={"supervisor_name": "Ada"})
                )
                await ringing.wait()
                redials = [http.post("/api/handoffs/CA_CLICKS/dial") for _ in range(3)]
                responses = await asyncio.gather(claim, *redials)
                return [response.status_code for response in responses]

        app.state.specialist_dialer.dial = _dial
        assert client.portal is not None
        statuses = client.portal.call(_claim_and_redial)
    assert statuses == [200, 409, 409, 409]
    assert rung == ["CA_CLICKS"]


async def test_late_write_cannot_reopen_a_call_that_was_handed_off() -> None:
    store = SQLiteDurableStore(":memory:")
    await store.init_schema()
    call = {
        "call_sid": "CA_DONE",
        "session_id": "VX_DONE",
        "caller_phone": MAYA,
        "caller_masked": "***0100",
        "stage": "HANDOFF_IN_PROGRESS",
        "status": "HANDOFF",
        "guardrail": {},
        "ended_at": "2026-12-29T00:00:00Z",
    }
    await store.upsert_call(call)
    await store.upsert_call({**call, "stage": "LISTENING", "status": "LIVE", "ended_at": None})
    saved = await store.get_call_detail("CA_DONE")
    await store.close()
    assert saved is not None
    assert (saved["status"], saved["ended_at"]) == ("HANDOFF", "2026-12-29T00:00:00Z")


@pytest.mark.parametrize(
    ("call_status", "dial_status", "redial_status"),
    [
        ("no-answer", "specialist_dial_failed", 200),
        ("busy", "specialist_dial_failed", 200),
        ("completed", "specialist_dialing", 409),
    ],
)
def test_specialist_who_never_answered_can_be_called_again(
    monkeypatch: pytest.MonkeyPatch, call_status: str, dial_status: str, redial_status: int
) -> None:
    placed: list[dict[str, str]] = []

    async def _twilio(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        placed.append(kwargs["data"])
        return httpx.Response(201, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", _twilio)
    app = _app(
        **TWILIO_APP,
        twilio_phone_number="+18005550199",
        twilio_specialist_phone="+15550107777",
    )
    operator = {"X-API-Key": "ops-key"}

    def _from_twilio(client: TestClient, url: str, form: dict[str, str]) -> httpx.Response:
        signature = RequestValidator("token").compute_signature(url, form)
        return client.post(
            httpx.URL(url).path, data=form, headers={"X-Twilio-Signature": signature}
        )

    with TestClient(app) as client:
        failed_relay = {"CallSid": "CA_NOANS", "SessionStatus": "failed"}
        _from_twilio(client, "https://voice.example.com/webhooks/handoff", failed_relay)
        client.post("/api/handoffs/CA_NOANS/claim", json={}, headers=operator)
        callback = placed[0]["StatusCallback"]
        ended = {"CallSid": "CA_SPECIALIST", "CallStatus": call_status}
        forged = client.post(httpx.URL(callback).path, data=ended)
        assert _from_twilio(client, callback, ended).status_code == 204
        (row,) = client.get("/api/handoffs", headers=operator).json()["handoffs"]
        redial = client.post("/api/handoffs/CA_NOANS/dial", headers=operator)
    assert forged.status_code == 403
    assert row["dial_status"] == dial_status
    assert redial.status_code == redial_status


def test_call_and_handoff_are_never_saved_without_their_audit_entry() -> None:
    app = _app()
    with TestClient(app) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_AUDIT")
            _verify(ws)
            ws.close(code=1006)

        async def _fail(*_: Any, **__: Any) -> None:
            raise OSError("database unavailable")

        app.state.durable.append_audit_event = _fail
        client.post("/webhooks/handoff", data={"CallSid": "CA_AUDIT", "SessionStatus": "failed"})
        call = client.get("/api/calls/CA_AUDIT").json()
    assert {"HANDOFF_INITIATED", "CALL_ENDED"} <= {e["event_type"] for e in call["audit_events"]}
    assert (call["status"], call["guardrail"]["stage"]) == ("HANDOFF", "HANDOFF_IN_PROGRESS")


def test_sweep_leaves_a_call_that_reconnected_while_it_was_looking() -> None:
    app = _app()
    with TestClient(app) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_SWEEP")
            ws.close(code=1006)
        durable, hot_state = app.state.durable, app.state.hot_state
        get_session = hot_state.get_session
        assert client.portal is not None
        client.portal.call(hot_state.delete_session, "CA_SWEEP")

        async def _reconnects_after_the_check(call_sid: str) -> None:
            assert await get_session(call_sid) is None
            call = await durable.get_call_detail(call_sid)
            await durable.upsert_call({**call, "caller_phone": MAYA})

        hot_state.get_session = _reconnects_after_the_check
        assert client.portal.call(app.state.lifecycle.sweep) == 0
        assert client.get("/api/calls/CA_SWEEP").json()["status"] == "LIVE"
        hot_state.get_session = get_session
        assert client.portal.call(app.state.lifecycle.sweep) == 1
        call = client.get("/api/calls/CA_SWEEP").json()
    assert (call["status"], call["guardrail"]["stage"]) == ("CLOSED", "CLOSED")


def test_reply_saved_after_the_interruption_still_shows_what_the_caller_heard() -> None:
    app = _app(tool_timeout_ms=100)
    with TestClient(app) as client:
        durable = app.state.durable
        append_turn, truncate = durable.append_turn, durable.truncate_assistant_turn
        reply_is_saving, interruption_recorded = asyncio.Event(), asyncio.Event()

        async def _slow_append(
            call_sid: str, turn_id: int, role: str, *args: Any, **kw: Any
        ) -> Any:
            if role == "assistant":
                reply_is_saving.set()
                await interruption_recorded.wait()
            return await append_turn(call_sid, turn_id, role, *args, **kw)

        async def _truncate(*args: Any) -> None:
            await truncate(*args)
            interruption_recorded.set()

        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_LATE_REPLY")
            durable.append_turn, durable.truncate_assistant_turn = _slow_append, _truncate
            ws.send_json({"type": "prompt", "voicePrompt": "hello", "last": True})
            _wait_until(reply_is_saving.is_set)
            ws.send_json({"type": "interrupt", "utteranceUntilInterrupt": "For your"})
            _wait_until(interruption_recorded.is_set)
            _say(ws, "let me talk to a human")
        turns = client.get("/api/calls/CA_LATE_REPLY").json()["turns"]
    (cut_short,) = [turn for turn in turns if turn["interrupted"]]
    assert cut_short["content"] == "For your"


@pytest.mark.parametrize(
    ("said", "tool", "amount"),
    [
        ("Bloquez ma carte", "freeze_card", None),
        ("Débloquez ma carte", None, None),
        ("please unfreeze my card", None, None),
        ("unlock my card", None, None),
        ("Je veux contester 12,50 USD", "open_fraud_dispute", 12.5),
        ("disputa de 1.250,00 dólares", "open_fraud_dispute", 1250.0),
        ("Je veux contester 4 200,00 dollars", "open_fraud_dispute", 4200.0),
        ("dispute 12.50 200 days after the charge", "open_fraud_dispute", 12.5),
        ("dispute the $4,200 charge", "open_fraud_dispute", 4200.0),
        ("dispute $0,000,000,000,100,000.00", "open_fraud_dispute", 100000.0),
        ("dispute 0 000 000 000 100 000 dollars", "open_fraud_dispute", 100000.0),
        (
            f"dispute $0{'\u202f000' * 8}\u202f001\u202f000\u202f000",
            "open_fraud_dispute",
            1000000.0,
        ),
    ],
)
async def test_demo_model_understands_the_opposite_request_and_local_amounts(
    said: str, tool: str | None, amount: float | None
) -> None:
    chunks = [
        chunk
        async for chunk in DeterministicMockLLMProvider().stream_turn(
            system_prompt="", history=[], user_text=said, verified=True, custom_parameters={}
        )
    ]
    calls = [chunk for chunk in chunks if chunk.type == "tool_call"]
    assert [chunk.tool_name for chunk in calls] == ([tool] if tool else [])
    if amount is not None:
        assert calls[0].tool_args["amount_usd"] == amount


def test_dial_cut_off_by_a_restart_can_be_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app()
    with TestClient(app) as client:
        client.post("/webhooks/handoff", data={"CallSid": "CA_CUT", "SessionStatus": "failed"})

        async def _cancelled(*_: Any) -> str:
            raise asyncio.CancelledError

        async def _answered(*_: Any) -> str:
            return "specialist_dialing"

        app.state.specialist_dialer.dial = _cancelled
        with suppress(BaseException):
            client.post("/api/handoffs/CA_CUT/claim", json={"supervisor_name": "Ada"})
        app.state.specialist_dialer.dial = _answered
        too_early = client.post("/api/handoffs/CA_CUT/dial")
        (during,) = client.get("/api/handoffs").json()["handoffs"]
        monkeypatch.setattr(dial_status, "DIAL_RESERVATION_SECONDS", -1)
        (abandoned,) = client.get("/api/handoffs").json()["handoffs"]
        redial = client.post("/api/handoffs/CA_CUT/dial")
    assert (too_early.status_code, during["dial_status"]) == (409, "specialist_dialing")
    assert abandoned["dial_status"] == "specialist_dial_failed"
    assert (redial.status_code, redial.json()["dial_status"]) == (200, "specialist_dialing")


def test_claim_reports_a_handoff_that_someone_else_resolved_meanwhile() -> None:
    app = _app()
    with TestClient(app) as client:
        client.post("/webhooks/handoff", data={"CallSid": "CA_GONE", "SessionStatus": "failed"})
        reserve = app.state.durable.reserve_handoff_dial

        async def _resolved_first(handoff_id: str) -> int | None:
            await app.state.durable.update_handoff_status(handoff_id, status="RESOLVED")
            attempt: int | None = await reserve(handoff_id)
            return attempt

        app.state.durable.reserve_handoff_dial = _resolved_first
        claimed = client.post("/api/handoffs/CA_GONE/claim", json={"supervisor_name": "Ada"}).json()
    assert claimed["status"] == "RESOLVED"
    assert claimed["dial_status"] != "specialist_dialing"


def test_hung_session_store_does_not_close_a_call_that_may_have_moved() -> None:
    app = _app()
    with TestClient(app) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_MOVED")
            gave_up = asyncio.Event()

            async def _hang(_: str) -> None:
                try:
                    await asyncio.sleep(30)
                finally:
                    gave_up.set()

            get_session, app.state.hot_state.get_session = app.state.hot_state.get_session, _hang
            ws.close(code=1000)
            _wait_until(gave_up.is_set)
            time.sleep(0.2)
        app.state.hot_state.get_session = get_session
        assert client.portal is not None
        assert client.portal.call(get_session, "CA_MOVED") is not None
        assert client.get("/api/calls/CA_MOVED").json()["status"] == "LIVE"


async def test_claimed_session_refuses_saves_from_the_connection_it_replaced() -> None:
    store = InMemoryHotStateStore()
    assert await store.save_session("CA_OWN", {"owner": "old", "verified": True})
    assert await store.claim_session("CA_OWN", "new", 60) == {"owner": "old", "verified": True}
    assert not await store.save_session("CA_OWN", {"owner": "old", "verified": False})
    assert await store.get_session("CA_OWN") == {"owner": "new", "verified": True}


def test_unclaimed_handoff_cannot_ring_the_specialist() -> None:
    with TestClient(_app()) as client:
        client.post("/webhooks/handoff", data={"CallSid": "CA_IDLE", "SessionStatus": "failed"})
        client.post("/webhooks/specialist-status/CA_IDLE/0", data={"CallStatus": "busy"})
        (idle,) = client.get("/api/handoffs").json()["handoffs"]
        assert idle["dial_status"] is None
        client.post("/webhooks/handoff", data={"CallSid": "CA_WAIT", "SessionStatus": "failed"})
        assert client.post("/api/handoffs/CA_WAIT/dial").status_code == 409
        assert client.post("/api/handoffs/CA_NONE/dial").status_code == 404


def test_twilio_echoing_our_own_providers_is_not_a_failover() -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect(RELAY) as ws:
            _start(ws, "CA_ECHO")
            session = {"transcriptionProvider": "Deepgram", "ttsProvider": "ElevenLabs"}
            ws.send_json({"type": "info", "name": "configUpdated", "value": {"session": session}})
            _say(ws, "hello")
        audit = client.get("/api/calls/CA_ECHO").json()["audit_events"]
    assert "PROVIDER_FAILOVER" not in {event["event_type"] for event in audit}


async def test_failed_twilio_lookup_keeps_the_callers_number_out_of_the_logs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def _unavailable(self: httpx.AsyncClient, url: str, **_: Any) -> httpx.Response:
        return httpx.Response(503, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", _unavailable)
    _app(**TWILIO_APP)
    settings = isolated_mock_settings(**TWILIO_APP)
    risk = await CallerTrustService(settings).assess_caller(MAYA, None)
    assert risk.source == "lookup_error_fallback"
    logged = capsys.readouterr().out
    assert "twilio_lookup_failed" in logged
    assert MAYA.removeprefix("+") not in logged


async def test_database_from_an_earlier_release_is_upgraded_in_place(tmp_path: Path) -> None:
    path = tmp_path / "aegis.db"
    store = SQLiteDurableStore(str(path))
    await store.init_schema()
    await store.close()
    with sqlite3.connect(path) as connection:
        connection.execute("ALTER TABLE handoffs DROP COLUMN dial_status")
        connection.execute("ALTER TABLE handoffs DROP COLUMN dial_attempt")
    store = SQLiteDurableStore(str(path))
    await store.init_schema()
    assert await store.list_handoffs() == []
    assert await store.reserve_handoff_dial("missing") is None
    await store.close()


@pytest.mark.parametrize(
    ("error", "call_status", "expected"),
    [
        (httpx.ReadTimeout("no answer from Twilio"), None, "specialist_dialing"),
        (httpx.ReadTimeout("no answer from Twilio"), "initiated", "specialist_dialing"),
        (httpx.ReadTimeout("no answer from Twilio"), "busy", "specialist_dial_failed"),
        (httpx.ConnectError("Twilio not reached"), None, "specialist_dial_failed"),
        (503, None, "specialist_dialing"),
    ],
)
def test_specialist_is_not_rung_twice_when_twilios_answer_is_lost(
    monkeypatch: pytest.MonkeyPatch, error: Exception | int, call_status: str | None, expected: str
) -> None:
    placed: list[dict[str, Any]] = []

    async def _twilio(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        placed.append(kwargs["data"])
        if isinstance(error, int):
            return httpx.Response(error, request=httpx.Request("POST", url))
        raise error

    monkeypatch.setattr(httpx.AsyncClient, "post", _twilio)
    app = _app(**DIALING_APP)
    with TestClient(app) as client:
        client.post("/webhooks/handoff", data={"CallSid": "CA_LOST", "SessionStatus": "failed"})
        claimed = client.post("/api/handoffs/CA_LOST/claim", json={"supervisor_name": "Ada"})
        assert claimed.status_code == 200
        if call_status:
            callback = httpx.URL(placed[0]["StatusCallback"]).path
            assert client.post(callback, data={"CallStatus": call_status}).status_code == 204
        if call_status == "initiated":
            monkeypatch.setattr(dial_status, "DIAL_RESERVATION_SECONDS", -1)
        (row,) = client.get("/api/handoffs").json()["handoffs"]
        redial = client.post("/api/handoffs/CA_LOST/dial")
    assert "initiated" in placed[0]["StatusCallbackEvent"]
    assert row["dial_status"] == expected
    assert redial.status_code == (200 if expected == "specialist_dial_failed" else 409)


def test_late_result_of_an_earlier_specialist_call_does_not_end_the_current_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    placed: list[dict[str, Any]] = []

    async def _twilio(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        placed.append(kwargs["data"])
        return httpx.Response(201, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", _twilio)
    with TestClient(_app(**DIALING_APP)) as client:
        client.post("/webhooks/handoff", data={"CallSid": "CA_LATE", "SessionStatus": "failed"})
        client.post("/api/handoffs/CA_LATE/claim", json={"supervisor_name": "Ada"})
        first = httpx.URL(placed[0]["StatusCallback"]).path
        client.post(first, data={"CallStatus": "no-answer"})
        assert client.post("/api/handoffs/CA_LATE/dial").status_code == 200
        client.post(first, data={"CallStatus": "no-answer"})
        (row,) = client.get("/api/handoffs").json()["handoffs"]
        third = client.post("/api/handoffs/CA_LATE/dial")
    assert (row["dial_status"], third.status_code, len(placed)) == ("specialist_dialing", 409, 2)


@pytest.mark.parametrize(
    "failure", [sqlite3.OperationalError("disk full"), asyncio.CancelledError()]
)
async def test_handoff_is_not_saved_when_its_audit_entry_fails(failure: BaseException) -> None:
    store = SQLiteDurableStore(":memory:")
    await store.init_schema()
    handoff = {
        "handoff_id": "HO-1",
        "call_sid": "CA_TX",
        "reason_code": "runtime_error",
        "urgency": "HIGH",
        "status": "QUEUED",
        "packet": {},
    }
    audit = AuditEvent("CA_TX", "HANDOFF_INITIATED", "WARN", "Queued.")
    connection = await store._get_conn()
    execute = connection.execute

    lookups: list[asyncio.Task[Any]] = []

    async def _fail_audit(sql: str, *args: Any) -> Any:
        if "audit_events" in sql:
            lookups.append(asyncio.create_task(store.get_open_handoff("CA_TX")))
            await asyncio.sleep(0.05)
            raise failure
        return await execute(sql, *args)

    connection.execute = _fail_audit  # type: ignore[assignment, method-assign]
    with pytest.raises(type(failure)):
        await store.save_handoff_if_absent(handoff, audit)
    connection.execute = execute  # type: ignore[method-assign]
    assert await lookups[0] is None
    await store.append_memory(MAYA, "Another writer commits.")
    assert await store.list_handoffs() == []
    assert await store.save_handoff_if_absent(handoff, audit) is None
    assert len(await store.list_handoffs()) == 1
    await store.close()


async def test_a_call_keeps_the_case_it_already_has() -> None:
    store = SQLiteDurableStore(":memory:")
    await store.init_schema()

    async def _save(call_sid: str, handoff_id: str) -> str | None:
        held = await store.save_handoff_if_absent(
            {
                "handoff_id": handoff_id,
                "call_sid": call_sid,
                "reason_code": "runtime_error",
                "urgency": "HIGH",
                "status": "QUEUED",
                "packet": {},
            },
            AuditEvent(call_sid, "HANDOFF_INITIATED", "WARN", "Queued."),
        )
        return held["handoff_id"] if held else None

    assert await _save("CA_1", "HO-A") is None
    assert await _save("CA_1", "HO-B") == "HO-A"
    await store.update_handoff_status("HO-A", status="RESOLVED")
    assert await _save("CA_1", "HO-A") == "HO-A"
    assert await _save("CA_1", "HO-B") is None

    connection = await store._get_conn()
    await connection.execute("UPDATE handoffs SET status = 'QUEUED'")
    assert await _save("CA_1", "HO-B") == "HO-B"
    assert await _save("CA_1", "HO-C") == "HO-A"
    await store.close()


CALL_HISTORY = [
    {"role": "assistant", "content": "You have reached fraud protection."},
    {"role": "user", "content": "Hello"},
    {"role": "assistant", "content": ""},
]


async def _drain_turn(provider: Any) -> None:
    async for _ in provider.stream_turn(
        system_prompt="sys",
        history=CALL_HISTORY,
        user_text="Lock my card",
        verified=True,
        custom_parameters={},
        tool_schemas=[{"name": "freeze_card", "description": "", "parameters": {}}],
    ):
        pass


async def _no_events() -> AsyncIterator[Any]:
    for event in ():
        yield event


async def test_model_requests_match_what_the_current_default_models_accept() -> None:
    sent: dict[str, dict[str, Any]] = {}

    def _capture(name: str) -> Any:
        async def _call(**kwargs: Any) -> AsyncIterator[Any]:
            sent[name] = kwargs
            return _no_events()

        return _call

    class _MessageStream:
        async def __aenter__(self) -> AsyncIterator[Any]:
            return _no_events()

        async def __aexit__(self, *_: Any) -> None:
            return None

    def _anthropic_stream(**kwargs: Any) -> _MessageStream:
        sent["anthropic"] = kwargs
        return _MessageStream()

    openai = OpenAIStreamingProvider(api_key="fake")
    openai._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_capture("openai")))
    )
    gemini = GeminiStreamingProvider(api_key="fake")
    gemini._client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=_capture("gemini")))
    )
    anthropic = AnthropicStreamingProvider(api_key="fake")
    anthropic._client = SimpleNamespace(messages=SimpleNamespace(stream=_anthropic_stream))
    for provider in (openai, gemini, anthropic):
        await _drain_turn(provider)

    assert "temperature" not in json.dumps(sent, default=str)
    assert sent["openai"]["reasoning_effort"] == "none"
    assert "max_tokens" not in sent["openai"]
    assert sent["anthropic"]["thinking"] == {"type": "disabled"}
    assert sent["anthropic"]["messages"] == [
        {"role": "user", "content": "Hello"},
        {"role": "user", "content": "Lock my card"},
    ]
