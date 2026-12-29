import re
from dataclasses import dataclass
from importlib.metadata import version as pkg_version
from typing import Any
from xml.etree import ElementTree as ET

import structlog
from tac import TAC, TACConfig
from tac.channels.voice import VoiceChannel
from tac.channels.voice.conversation_relay.twiml import generate_twiml

from voice_agent.config import Settings
from voice_agent.speech import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES

logger = structlog.get_logger(__name__)

_PROVIDER_NAMES = {
    "elevenlabs": "ElevenLabs",
    "google": "Google",
    "amazon": "Amazon",
    "deepgram": "Deepgram",
}
_ELEVENLABS_VOICE_RE = re.compile(r"[A-Za-z0-9]{20}(-|$)")
_ELEVENLABS_VOICES = {
    "es-US": "uDhfdG2VwEjWZ4JYzggn-flash_v2_5",
    "fr-FR": "a5n9pJUnAhX4fn7lx3uo-flash_v2_5",
}


def _twiml_provider(name: str) -> str:
    return _PROVIDER_NAMES.get(name.lower(), name)


def _voice_for(language: str, settings: Settings) -> str | None:
    """The configured voice speaks the default language; others need a native voice of their own."""
    if language == DEFAULT_LANGUAGE:
        return settings.tts_voice
    if settings.tts_provider.lower() == "elevenlabs":
        return _ELEVENLABS_VOICES.get(language)
    return None


@dataclass(frozen=True)
class TACStatus:
    sdk_version: str
    mode: str
    twilio_configured: bool
    region: str
    stt_provider: str
    stt_fallback_provider: str
    tts_provider: str
    tts_voice: str
    tts_fallback_provider: str
    tts_fallback_voice: str


def _attach_failover_element(
    twiml_xml: str,
    *,
    stt_fallback: str,
    tts_fallback: str,
    tts_fallback_voice: str,
    languages: tuple[str, ...] = SUPPORTED_LANGUAGES,
) -> str:
    root = ET.fromstring(twiml_xml)
    relay = root.find(".//ConversationRelay")
    if relay is None:
        return twiml_xml
    existing = relay.find("Failover")
    if existing is not None:
        relay.remove(existing)
    failover = ET.SubElement(relay, "Failover")
    for code in languages:
        attrib = {
            "code": code,
            "transcriptionProvider": _twiml_provider(stt_fallback),
            "ttsProvider": _twiml_provider(tts_fallback),
        }
        if code == DEFAULT_LANGUAGE and tts_fallback_voice:
            attrib["voice"] = tts_fallback_voice
        ET.SubElement(failover, "Language", attrib=attrib)
    return '<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(root, encoding="unicode")


class TACIntegration:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        if settings.tts_provider.lower() == "elevenlabs" and not _ELEVENLABS_VOICE_RE.match(
            settings.tts_voice
        ):
            logger.warning(
                "tts_voice_not_an_elevenlabs_id",
                tts_voice=settings.tts_voice,
                expected="20-character voice ID, optionally followed by -MODEL",
            )
        self.sdk_version = pkg_version("twilio-agent-connect")
        self.tac: TAC | None = None
        self.voice_channel: VoiceChannel | None = None
        self.mode = "simulator"

        if settings.twilio_configured and settings.twilio_api_key and settings.twilio_api_secret:
            tac_config = TACConfig.model_validate(
                {
                    "account_sid": settings.twilio_account_sid,
                    "auth_token": settings.twilio_auth_token,
                    "api_key": settings.twilio_api_key,
                    "api_secret": settings.twilio_api_secret,
                    "region": settings.region,
                    "phone_number": settings.twilio_phone_number or None,
                    "voice_public_domain": settings.twilio_public_domain,
                    "voice_websocket_path": "/ws/conversation-relay",
                    "voice_action_path": "/webhooks/handoff",
                    "conversation_configuration_id": settings.twilio_conversation_service_sid
                    or None,
                }
            )
            self.tac = TAC(config=tac_config)
            self.voice_channel = VoiceChannel(self.tac)
            self.mode = "live_tac"
        elif settings.twilio_configured:
            self.mode = "twiml_only"

    def build_conversation_relay_twiml(
        self,
        *,
        custom_parameters: dict[str, Any] | None = None,
        use_fallback_stt: bool = False,
    ) -> str:
        stt = _twiml_provider(
            self._settings.stt_fallback_provider
            if use_fallback_stt
            else self._settings.stt_provider
        )
        tts = _twiml_provider(self._settings.tts_provider)
        options: dict[str, Any] = {
            "action_url": self._settings.handoff_webhook_url,
            # No welcomeGreeting: the runtime speaks the recorded-call disclosure on setup, so a
            # TwiML greeting would play it twice and outside the audit trail.
            "tts_provider": tts,
            "voice": self._settings.tts_voice,
            "transcription_provider": stt,
            "interruptible": "any",
            "dtmf_detection": True,
            "ignore_backchannel": True,
            "report_input_during_agent_speech": "any",
            "events": "config-updated",
            "languages": [
                {
                    "code": code,
                    "transcription_provider": stt,
                    "tts_provider": tts,
                    "voice": _voice_for(code, self._settings),
                }
                for code in SUPPORTED_LANGUAGES
            ],
            "custom_parameters": {
                "sttFallbackProvider": self._settings.stt_fallback_provider,
                "ttsFallbackProvider": self._settings.tts_fallback_provider,
                "region": self._settings.region,
                **(custom_parameters or {}),
            },
            # Off by default at Twilio; without it a dropped socket ends the call and the session
            # recovery in TurnOrchestrator.handle_setup never runs.
            "extra": {"applicationReconnect": "true"},
        }
        raw_xml = generate_twiml(
            websocket_url=self._settings.websocket_public_url,
            options=options,
        )
        return _attach_failover_element(
            raw_xml,
            stt_fallback=self._settings.stt_fallback_provider,
            tts_fallback=self._settings.tts_fallback_provider,
            tts_fallback_voice=self._settings.tts_fallback_voice,
        )

    def status(self) -> TACStatus:
        return TACStatus(
            sdk_version=self.sdk_version,
            mode=self.mode,
            twilio_configured=self._settings.twilio_configured,
            region=self._settings.region,
            stt_provider=self._settings.stt_provider,
            stt_fallback_provider=self._settings.stt_fallback_provider,
            tts_provider=self._settings.tts_provider,
            tts_voice=self._settings.tts_voice,
            tts_fallback_provider=self._settings.tts_fallback_provider,
            tts_fallback_voice=self._settings.tts_fallback_voice,
        )
