import httpx
import structlog

from voice_agent.config import Settings
from voice_agent.dial_status import DIAL_FAILED, DIALING, DIALS_ON_CLAIM, MANUAL_JOIN
from voice_agent.handoff.manager import conference_room

logger = structlog.get_logger(__name__)


class SpecialistDialer:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def status(self) -> str:
        cfg = self._settings
        if cfg.twilio_configured and cfg.twilio_phone_number and cfg.twilio_specialist_phone:
            return DIALS_ON_CLAIM
        return MANUAL_JOIN

    async def dial(self, handoff_id: str) -> str:
        if self.status == MANUAL_JOIN:
            return MANUAL_JOIN
        cfg = self._settings
        twiml = (
            '<Response><Dial><Conference beep="true">'
            f"{conference_room(handoff_id)}</Conference></Dial></Response>"
        )
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.post(
                    f"https://api.twilio.com/2010-04-01/Accounts/{cfg.twilio_account_sid}/Calls.json",
                    data={
                        "To": cfg.twilio_specialist_phone,
                        "From": cfg.twilio_phone_number,
                        "Twiml": twiml,
                        "StatusCallback": f"{cfg.specialist_status_webhook_url}/{handoff_id}",
                    },
                    auth=(cfg.twilio_account_sid, cfg.twilio_auth_token),
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning(
                "specialist_dial_failed", handoff_id=handoff_id, error_type=type(exc).__name__
            )
            return DIAL_FAILED
        return DIALING
