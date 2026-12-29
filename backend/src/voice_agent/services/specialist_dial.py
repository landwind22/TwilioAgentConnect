import httpx
import structlog

from voice_agent.config import Settings
from voice_agent.dial_status import (
    DIAL_FAILED,
    DIAL_RESERVED,
    DIALING,
    DIALS_ON_CLAIM,
    MANUAL_JOIN,
)
from voice_agent.handoff.manager import conference_room

logger = structlog.get_logger(__name__)

_NO_ANSWER_ARRIVED = (
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.ReadError,
    httpx.WriteError,
    httpx.RemoteProtocolError,
)


def _may_have_placed_the_call(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.is_server_error
    return isinstance(exc, _NO_ANSWER_ARRIVED)


class SpecialistDialer:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def status(self) -> str:
        cfg = self._settings
        if cfg.twilio_configured and cfg.twilio_phone_number and cfg.twilio_specialist_phone:
            return DIALS_ON_CLAIM
        return MANUAL_JOIN

    async def dial(self, handoff_id: str, call_sid: str, attempt: int) -> str:
        """Returns DIAL_RESERVED when only Twilio's status callback can tell if the call exists."""
        if self.status == MANUAL_JOIN:
            return MANUAL_JOIN
        cfg = self._settings
        twiml = (
            '<Response><Dial><Conference beep="true">'
            f"{conference_room(call_sid)}</Conference></Dial></Response>"
        )
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.post(
                    f"https://api.twilio.com/2010-04-01/Accounts/{cfg.twilio_account_sid}/Calls.json",
                    data={
                        "To": cfg.twilio_specialist_phone,
                        "From": cfg.twilio_phone_number,
                        "Twiml": twiml,
                        "StatusCallback": f"{cfg.specialist_status_webhook_url}/{handoff_id}/{attempt}",
                        "StatusCallbackEvent": ["initiated", "completed"],
                    },
                    auth=(cfg.twilio_account_sid, cfg.twilio_auth_token),
                )
                response.raise_for_status()
        except Exception as exc:
            logger.warning(
                "specialist_dial_failed", handoff_id=handoff_id, error_type=type(exc).__name__
            )
            return DIAL_RESERVED if _may_have_placed_the_call(exc) else DIAL_FAILED
        return DIALING
