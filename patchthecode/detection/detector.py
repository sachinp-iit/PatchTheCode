"""Detect incidents from normalized production occurrences.

Integration normalizers produce individual log/error/trace occurrences. This
module is the detection front door: it filters informational noise, keeps
warnings and errors, collapses occurrences that share a fingerprint, and
aggregates each group into one ``Incident`` with accurate timing and counts.

Keeping detection separate from the transport (webhook, file inbox, MCP issue
feed) means every source applies the same severity policy and dedupe rules.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from patchthecode.detection.fingerprint import fingerprint
from patchthecode.detection.normalizer import NormalizedOccurrence, build_incident
from patchthecode.domain import Severity
from patchthecode.domain.models import Incident

logger = logging.getLogger(__name__)

_SEVERITY_RANK = {
    Severity.INFO: 0,
    Severity.WARNING: 1,
    Severity.ERROR: 2,
    Severity.CRITICAL: 3,
}


def severity_rank(severity: Severity) -> int:
    """Order severities from least to most urgent."""
    return _SEVERITY_RANK.get(severity, 0)


class IncidentDetector:
    """Turn raw occurrences into deduplicated, severity-gated incidents.

    A production problem is anything at or above ``min_severity`` (warnings by
    default). Every further occurrence of the same fingerprint updates the
    incident's count and time window instead of creating another incident, so
    the rest of the pipeline never investigates the same bug twice.
    """

    def __init__(self, min_severity: Severity | str = Severity.WARNING) -> None:
        self.min_severity = _coerce_severity(min_severity)

    def detects(self, occurrence: NormalizedOccurrence) -> bool:
        """Whether an occurrence is urgent enough to become an incident."""
        return severity_rank(occurrence.severity) >= severity_rank(self.min_severity)

    def detect(self, occurrences: Iterable[NormalizedOccurrence]) -> list[Incident]:
        """Filter, group, and aggregate occurrences into incidents.

        Groups are emitted in first-seen order so detection output is stable
        for tests and for operators reading a watch cycle.
        """
        grouped: dict[str, list[NormalizedOccurrence]] = {}
        order: list[str] = []
        ignored = 0
        for occurrence in occurrences:
            if not self.detects(occurrence):
                ignored += 1
                continue
            value = fingerprint(occurrence).value
            if value not in grouped:
                grouped[value] = []
                order.append(value)
            grouped[value].append(occurrence)

        incidents = [self._build(value, grouped[value]) for value in order]
        if ignored:
            logger.debug(
                "detection ignored %d occurrence(s) below severity %s",
                ignored,
                self.min_severity.value,
            )
        return incidents

    def _build(self, fingerprint_value: str, hits: list[NormalizedOccurrence]) -> Incident:
        first_seen = min(hit.timestamp for hit in hits)
        last_seen = max(hit.timestamp for hit in hits)
        representative = max(hits, key=lambda hit: hit.timestamp)
        return build_incident(
            occurrence=representative,
            fingerprint_value=fingerprint_value,
            occurrences=len(hits),
            first_seen=first_seen,
            last_seen=last_seen,
        )


def _coerce_severity(value: Severity | str) -> Severity:
    if isinstance(value, Severity):
        return value
    try:
        return Severity(str(value).strip().lower())
    except ValueError:
        logger.warning("unknown detection severity %r; falling back to warning", value)
        return Severity.WARNING
