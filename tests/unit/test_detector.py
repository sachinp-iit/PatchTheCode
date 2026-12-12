"""Detection: severity gating and aggregation of production occurrences."""

from datetime import datetime, timedelta

from patchthecode.detection.detector import IncidentDetector, severity_rank
from patchthecode.detection.normalizer import NormalizedOccurrence
from patchthecode.domain import Severity


def _occurrence(
    *,
    title: str = "NullPointerException in process",
    message: str | None = None,
    severity: Severity = Severity.ERROR,
    timestamp: datetime | None = None,
    system: str = "coralogix",
    exception_type: str | None = "java.lang.NullPointerException",
) -> NormalizedOccurrence:
    return NormalizedOccurrence(
        system=system,
        kind="logs",
        severity=severity,
        title=title,
        description=None,
        exception_type=exception_type,
        message=message,
        stack_trace=None,
        timestamp=timestamp or datetime(2026, 10, 18, 12, 0, 0),
        service="payments-api",
        raw={},
    )


def test_severity_rank_orders_least_to_most_urgent():
    assert severity_rank(Severity.INFO) < severity_rank(Severity.WARNING)
    assert severity_rank(Severity.WARNING) < severity_rank(Severity.ERROR)
    assert severity_rank(Severity.ERROR) < severity_rank(Severity.CRITICAL)


def test_detector_keeps_warnings_by_default_and_drops_info():
    detector = IncidentDetector()
    incidents = detector.detect(
        [
            _occurrence(title="disk pressure", severity=Severity.WARNING),
            _occurrence(title="cache warmed", severity=Severity.INFO),
        ]
    )
    assert [incident.title for incident in incidents] == ["disk pressure"]
    assert incidents[0].severity == Severity.WARNING


def test_detector_honors_configured_minimum_severity():
    detector = IncidentDetector(Severity.ERROR)
    incidents = detector.detect(
        [
            _occurrence(title="disk pressure", severity=Severity.WARNING),
            _occurrence(title="worker crashed", severity=Severity.CRITICAL),
        ]
    )
    assert [incident.title for incident in incidents] == ["worker crashed"]


def test_detector_accepts_severity_strings_and_falls_back_on_invalid_values():
    assert IncidentDetector("critical").min_severity == Severity.CRITICAL
    assert IncidentDetector("not-a-severity").min_severity == Severity.WARNING


def test_detector_collapses_one_fingerprint_into_one_incident():
    detector = IncidentDetector()
    start = datetime(2026, 10, 18, 12, 0, 0)
    incidents = detector.detect(
        [
            _occurrence(message="order 12345 failed", timestamp=start),
            _occurrence(message="order 67890 failed", timestamp=start + timedelta(minutes=4)),
            _occurrence(title="connection reset", exception_type="java.net.SocketException"),
        ]
    )

    assert len(incidents) == 2
    first = next(incident for incident in incidents if "NullPointerException" in incident.title)
    assert first.occurrences == 2
    assert first.first_seen == start
    assert first.last_seen == start + timedelta(minutes=4)
    assert first.source.system == "coralogix"


def test_detector_uses_latest_occurrence_as_representative():
    detector = IncidentDetector()
    start = datetime(2026, 10, 18, 12, 0, 0)
    incidents = detector.detect(
        [
            _occurrence(title="old title", message="same bug", timestamp=start),
            _occurrence(title="new title", message="same bug", timestamp=start + timedelta(hours=1)),
        ]
    )
    assert incidents[0].title == "new title"


def test_issue_feed_uses_detector_to_gate_warnings():
    from patchthecode.agent.issues import McpIssueFeed

    class _Facade:
        system = "coralogix"

        async def execute(self, action: str, arguments: dict) -> list[NormalizedOccurrence]:
            return [
                _occurrence(title="slow query", severity=Severity.WARNING),
                _occurrence(title="debug trace", severity=Severity.INFO),
            ]

    async def _run():
        feed = McpIssueFeed(_Facade(), detector=IncidentDetector(Severity.WARNING))
        return await feed.fetch()

    import asyncio

    incidents = asyncio.run(_run())
    assert [incident.title for incident in incidents] == ["slow query"]
