import asyncio
from contextlib import suppress

import structlog

from voice_agent.ops.bus import OpsEventBus
from voice_agent.runtime.drain import DrainController
from voice_agent.stores.durable import DurableStore
from voice_agent.stores.hot_state import HotStateStore

logger = structlog.get_logger(__name__)


class CallLifecycle:
    """Ends calls whose caller is gone, so the console never shows a hung-up call as live.

    A dropped socket stays LIVE while Twilio may still reconnect: its recovery session holds it open.
    The sweep closes it once that session expires. The sweep reads only stored state, so it also
    cleans up after a crashed or redeployed process.
    """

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

    async def end_call(self, call_sid: str, summary: str, *, status: str = "CLOSED") -> bool:
        if not await self._durable.close_live_call(call_sid, status):
            return False
        await self._durable.append_audit_event(call_sid, "CALL_ENDED", "INFO", summary)
        await self._ops_bus.publish("call_updated", {"call_sid": call_sid, "status": status})
        return True

    async def sweep(self) -> int:
        ended = 0
        for call in await self._durable.list_calls(status_filter="LIVE"):
            call_sid = str(call["call_sid"])
            if call_sid in self._drain.active_call_sids:
                continue
            if await self._hot_state.get_session(call_sid) is not None:
                continue
            ended += await self.end_call(call_sid, "Caller disconnected and did not reconnect.")
        return ended

    async def _sweep_forever(self) -> None:
        while True:
            try:
                await self.sweep()
            except Exception as exc:
                logger.warning("call_sweep_failed", error_type=type(exc).__name__)
            await asyncio.sleep(self._interval)
