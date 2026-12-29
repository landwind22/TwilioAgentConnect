import asyncio
from contextlib import suppress

import structlog

from voice_agent.ops.bus import OpsEventBus
from voice_agent.runtime.drain import DrainController
from voice_agent.stores.durable import AuditEvent, DurableStore
from voice_agent.stores.hot_state import HotStateStore

logger = structlog.get_logger(__name__)


class CallLifecycle:
    def __init__(
        self,
        durable: DurableStore,
        hot_state: HotStateStore,
        drain: DrainController,
        ops_bus: OpsEventBus,
        *,
        sweep_interval_seconds: float,
    ) -> None:
        self._durable = durable
        self._hot_state = hot_state
        self._drain = drain
        self._ops_bus = ops_bus
        self._interval = sweep_interval_seconds
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._sweep_forever())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def end_call(
        self,
        call_sid: str,
        summary: str,
        *,
        status: str = "CLOSED",
        unchanged_since: str | None = None,
    ) -> bool:
        audit = AuditEvent(call_sid, "CALL_ENDED", "INFO", summary)
        if not await self._durable.close_live_call(status, audit, unchanged_since=unchanged_since):
            return False
        await self._ops_bus.publish("call_updated", {"call_sid": call_sid, "status": status})
        return True

    async def sweep(self) -> int:
        ended = 0
        for call in await self._durable.list_calls(status_filter="LIVE"):
            call_sid = str(call["call_sid"])
            if call_sid in self._drain.active_call_sids:
                continue
            may_still_reconnect = await self._hot_state.get_session(call_sid) is not None
            if may_still_reconnect:
                continue
            ended += await self.end_call(
                call_sid,
                "Caller disconnected and did not reconnect.",
                unchanged_since=str(call["updated_at"]),
            )
        return ended

    async def _sweep_forever(self) -> None:
        while True:
            try:
                await self.sweep()
            except Exception as exc:
                logger.warning("call_sweep_failed", error_type=type(exc).__name__)
            await asyncio.sleep(self._interval)
