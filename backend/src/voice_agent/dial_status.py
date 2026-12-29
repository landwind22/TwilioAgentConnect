from datetime import UTC, datetime, timedelta

MANUAL_JOIN = "manual_join_required"
DIALS_ON_CLAIM = "specialist_dial_configured"
DIAL_RESERVED = "specialist_dial_reserved"
DIALING = "specialist_dialing"
DIAL_FAILED = "specialist_dial_failed"

DIAL_RESERVATION_SECONDS = 30
UNANSWERED_CALL_STATUSES = frozenset({"busy", "no-answer", "failed", "canceled"})


def dial_reservation_cutoff() -> str:
    """A reservation last touched before this was abandoned, for example by a restart."""
    cutoff = datetime.now(UTC) - timedelta(seconds=DIAL_RESERVATION_SECONDS)
    return cutoff.isoformat().replace("+00:00", "Z")
