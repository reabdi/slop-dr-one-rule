"""The single source of "now" for the whole application.

Everything that needs the current time receives a ``Clock``. Production code
uses ``SystemClock``; tests use ``FixedClock`` so results are deterministic.
"""

from __future__ import annotations

import datetime as _dt
from typing import Protocol


class Clock(Protocol):
    def now(self) -> _dt.datetime:
        """Return the current time as a timezone-aware UTC datetime."""
        ...


class SystemClock:
    """Wall-clock time in UTC."""

    def now(self) -> _dt.datetime:
        return _dt.datetime.now(_dt.UTC)


class FixedClock:
    """A clock that only moves when told to. Used in tests and replays."""

    def __init__(self, at: _dt.datetime | None = None) -> None:
        if at is None:
            at = _dt.datetime(2024, 1, 1, 9, 0, tzinfo=_dt.UTC)
        if at.tzinfo is None:
            raise ValueError("FixedClock needs a timezone-aware datetime")
        self._at = at

    def now(self) -> _dt.datetime:
        return self._at

    def advance(self, **delta: float) -> None:
        self._at = self._at + _dt.timedelta(**delta)

    def set(self, at: _dt.datetime) -> None:
        self._at = at


def to_iso(value: _dt.datetime) -> str:
    """Serialise a datetime the way we store it (ISO 8601, UTC)."""
    return value.astimezone(_dt.UTC).isoformat()


def from_iso(value: str) -> _dt.datetime:
    parsed = _dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.UTC)
    return parsed
