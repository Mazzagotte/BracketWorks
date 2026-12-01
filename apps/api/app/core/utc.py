"""UTC timestamps in API responses.

Datetimes in the database are stored without a time zone and are UTC by convention
(``datetime.now(timezone.utc)`` defaults, ``_utcnow_naive`` comparisons). Sent as a bare
``2026-12-01T15:28:00``, a browser reads that as *local* time, so every timestamp showed up
hours off. Everything that leaves the API is marked UTC here instead.

- ``utc_isoformat`` for values serialized by hand.
- ``UTCDateTime`` for pydantic fields (affects JSON output only; validation is unchanged).
- ``install_utc_json_encoder`` for plain dict responses that FastAPI encodes itself.

Aware datetimes (for example TC registration times in the tournament's zone) keep their own
offset, because the Tournament Central screens show them in the tournament's time zone.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Optional

from pydantic import PlainSerializer


def mark_utc(value: datetime) -> datetime:
    """A naive datetime is UTC by convention; an aware one is left as it is."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def utc_isoformat(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return mark_utc(value).isoformat()


UTCDateTime = Annotated[datetime, PlainSerializer(utc_isoformat, return_type=str, when_used="json")]


def install_utc_json_encoder() -> None:
    """Make FastAPI's encoder mark naive datetimes in dict responses as UTC."""
    from fastapi import encoders

    encoders.ENCODERS_BY_TYPE[datetime] = utc_isoformat
