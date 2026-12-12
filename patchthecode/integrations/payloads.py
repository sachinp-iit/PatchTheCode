"""Parsing helpers for real vendor payloads.

Observability vendors encode the same concepts differently: severities are
numbers on one API and words on another, timestamps are ISO strings or epoch
milliseconds, and labels are lists of ``{key, value}`` objects in some
responses and plain maps in others. These helpers keep that variance at the
integration boundary so every normalizer produces the same domain types.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from patchthecode.domain import Severity

_TEXT_SEVERITY = {
    "critical": Severity.CRITICAL,
    "crit": Severity.CRITICAL,
    "fatal": Severity.CRITICAL,
    "emergency": Severity.CRITICAL,
    "emerg": Severity.CRITICAL,
    "alert": Severity.CRITICAL,
    "error": Severity.ERROR,
    "err": Severity.ERROR,
    "high": Severity.ERROR,
    "warning": Severity.WARNING,
    "warn": Severity.WARNING,
    "medium": Severity.WARNING,
    "info": Severity.INFO,
    "information": Severity.INFO,
    "informational": Severity.INFO,
    "notice": Severity.INFO,
    "debug": Severity.INFO,
    "trace": Severity.INFO,
    "verbose": Severity.INFO,
    "low": Severity.INFO,
}

_EPOCH_MILLISECONDS = 1e11


def parse_severity(
    value: Any,
    *,
    numbers: dict[int, Severity],
    default: Severity = Severity.ERROR,
    overflow: Severity = Severity.CRITICAL,
) -> Severity:
    """Map a vendor severity (word, numeric string, or number) to ``Severity``.

    ``numbers`` is the vendor's own numeric scale. Numbers above the highest
    defined value are treated as ``overflow`` because a larger number means a
    more urgent severity, not a less urgent one.
    """
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return default
        if text in _TEXT_SEVERITY:
            return _TEXT_SEVERITY[text]
        try:
            value = int(text)
        except ValueError:
            return default
    if isinstance(value, (int, float)):
        number = int(value)
        if number in numbers:
            return numbers[number]
        if numbers and number > max(numbers):
            return overflow
    return default


def parse_timestamp(value: Any) -> datetime:
    """Parse ISO-8601, epoch seconds, or epoch milliseconds as naive UTC.

    Returns ``datetime.utcnow()`` for missing or unparseable values so a bad
    timestamp never drops an otherwise useful occurrence. Naive UTC matches the
    rest of the pipeline (``datetime.utcnow`` defaults and store timestamps).
    """
    if isinstance(value, datetime):
        return _naive_utc(value)
    if value is None or isinstance(value, bool):
        return datetime.utcnow()
    if isinstance(value, (int, float)):
        return _from_epoch(float(value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return datetime.utcnow()
        try:
            return _naive_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))
        except ValueError:
            try:
                return _from_epoch(float(text))
            except ValueError:
                return datetime.utcnow()
    return datetime.utcnow()


def _from_epoch(value: float) -> datetime:
    seconds = value / 1000 if abs(value) >= _EPOCH_MILLISECONDS else value
    try:
        return datetime.fromtimestamp(seconds, tz=UTC).replace(tzinfo=None)
    except (OverflowError, OSError, ValueError):
        return datetime.utcnow()


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def key_values(value: Any) -> dict[str, Any]:
    """Normalize ``{key, value}`` lists or plain maps into a lowercase map."""
    result: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            result[str(key).strip().lower()] = item
    elif isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                continue
            key = item.get("key") or item.get("name")
            if key is not None:
                result[str(key).strip().lower()] = item.get("value")
    return result


def first_text(payload: dict[str, Any], *keys: str) -> str | None:
    """The first non-empty string under any of ``keys``."""
    for key in keys:
        text = as_text(payload.get(key))
        if text:
            return text
    return None


def first_value(payload: dict[str, Any], *keys: str) -> Any:
    """The first key whose value is present (not ``None``)."""
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return None


def as_text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def merge_json_object(value: Any) -> dict[str, Any]:
    """Parse a JSON-object string (Coralogix ``userData``) when possible."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}
