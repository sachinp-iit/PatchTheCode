from datetime import datetime

from patchthecode.domain import Severity
from patchthecode.domain.models import CodeLocation, Evidence, Incident, IncidentSource
from patchthecode.investigation.analyzer import INSUFFICIENT_HYPOTHESIS, RootCauseAnalyzer


class _FakeGateway:
    def __init__(self, data: dict | None = None, raise_error: bool = False) -> None:
        self.data = data
        self.raise_error = raise_error

    async def complete_json(self, task: str, messages: list[dict[str, str]]) -> dict:
        if self.raise_error:
            raise RuntimeError("model down")
        if self.data is None:
            raise RuntimeError("no data")
        return self.data


def _incident() -> Incident:
    ts = datetime.utcnow()
    return Incident(
        id="t:1",
        fingerprint="fp",
        source=IncidentSource(kind="logs", system="coralogix"),
        severity=Severity.ERROR,
        title="boom",
        first_seen=ts,
        last_seen=ts,
        raw={"service": "payments-api"},
    )


def _evidence() -> list[Evidence]:
    return [
        Evidence(
            kind="query_logs",
            source_system="coralogix_mcp",
            content={"text": "NullPointerException at PaymentService.processPayment"},
        )
    ]


async def test_no_evidence_returns_insufficient_without_calling_gateway():
    analyzer = RootCauseAnalyzer(gateway=_FakeGateway(data={"ok": True}))
    cause = await analyzer.analyze(_incident(), [])
    assert cause.hypothesis == INSUFFICIENT_HYPOTHESIS
    assert cause.confidence == 0.0
    assert cause.location.repository == "unknown"


async def test_llm_result_parsed_into_root_cause():
    data = {
        "hypothesis": "Unchecked null payment provider",
        "confidence": 0.9,
        "repository": "payments",
        "file_path": "src/main/java/PaymentService.java",
        "function": "processPayment",
        "branch": "main",
        "commit": "abc123",
        "explanation": "Logs spike after deploy v2.8.4",
        "evidence_refs": ["query_logs"],
    }
    analyzer = RootCauseAnalyzer(gateway=_FakeGateway(data=data))
    cause = await analyzer.analyze(_incident(), _evidence())
    assert cause.hypothesis == "Unchecked null payment provider"
    assert cause.confidence == 0.9
    assert cause.location == CodeLocation(
        repository="payments",
        branch="main",
        commit="abc123",
        file_path="src/main/java/PaymentService.java",
        function="processPayment",
    )
    assert cause.evidence_refs == ["query_logs"]


async def test_gateway_failure_falls_back_to_insufficient():
    analyzer = RootCauseAnalyzer(gateway=_FakeGateway(raise_error=True))
    cause = await analyzer.analyze(_incident(), _evidence())
    assert cause.hypothesis == INSUFFICIENT_HYPOTHESIS
    assert cause.location.repository == "unknown"


async def test_missing_fields_default_and_confidence_clamped():
    data = {"hypothesis": "h", "confidence": 5.0, "explanation": "e"}
    analyzer = RootCauseAnalyzer(gateway=_FakeGateway(data=data))
    cause = await analyzer.analyze(_incident(), _evidence())
    assert cause.confidence == 1.0
    assert cause.location.repository == "unknown"
    assert cause.location.file_path is None


async def test_invalid_payload_falls_back_to_insufficient():
    analyzer = RootCauseAnalyzer(gateway=_FakeGateway(data={"hypothesis": {}}))  # non-string hypothesis
    cause = await analyzer.analyze(_incident(), _evidence())
    assert cause.hypothesis == INSUFFICIENT_HYPOTHESIS


async def test_non_empty_non_string_hypothesis_is_rejected():
    analyzer = RootCauseAnalyzer(gateway=_FakeGateway(data={"hypothesis": {"text": "x"}}))
    cause = await analyzer.analyze(_incident(), _evidence())
    assert cause.hypothesis == INSUFFICIENT_HYPOTHESIS


async def test_confidence_gate_blocks_low_confidence_root_causes():
    data = {
        "hypothesis": "maybe a null pointer?",
        "confidence": 0.3,
        "repository": "payments",
        "file_path": "src/pay.py",
        "explanation": "weak signal",
    }
    analyzer = RootCauseAnalyzer(gateway=_FakeGateway(data=data), min_confidence=0.6)
    cause = await analyzer.analyze(_incident(), _evidence())
    assert cause.hypothesis == INSUFFICIENT_HYPOTHESIS
    assert "below the required 60%" in cause.explanation
    assert cause.location.repository == "unknown"


async def test_confidence_gate_allows_confident_root_causes():
    data = {"hypothesis": "null provider", "confidence": 0.8, "explanation": "clear"}
    analyzer = RootCauseAnalyzer(gateway=_FakeGateway(data=data), min_confidence=0.6)
    cause = await analyzer.analyze(_incident(), _evidence())
    assert cause.hypothesis == "null provider"
    assert cause.confidence == 0.8


async def test_evidence_refs_filter_non_strings():
    data = {
        "hypothesis": "h",
        "confidence": 0.9,
        "explanation": "e",
        "evidence_refs": ["query_logs", 4, {"bad": True}],
    }
    analyzer = RootCauseAnalyzer(gateway=_FakeGateway(data=data))
    cause = await analyzer.analyze(_incident(), _evidence())
    assert cause.evidence_refs == ["query_logs"]


class _RecordingGateway(_FakeGateway):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.messages: list[dict[str, str]] | None = None

    async def complete_json(self, task: str, messages: list[dict[str, str]]) -> dict:
        self.messages = messages
        return await super().complete_json(task, messages)


async def test_history_embedded_in_root_cause_prompt_when_provided():
    gateway = _RecordingGateway(data={"hypothesis": "h", "confidence": 0.9, "explanation": "e"})
    analyzer = RootCauseAnalyzer(gateway=gateway)
    await analyzer.analyze(
        _incident(),
        _evidence(),
        history={
            "fingerprint": "fp",
            "recurrences": 3,
            "last_title": "boom",
            "merged": {"summary": "guard the provider", "pr": "https://x/pull/1"},
            "rejections": [
                {"summary": "drop the table", "reason": "breaks prod", "diff": "-x", "created_at": "t"}
            ],
        },
    )
    content = gateway.messages[0]["content"]
    assert "KNOWN HISTORY FROM PREVIOUS ATTEMPTS" in content
    assert "recurred 3 time(s)" in content
    assert "accepted fix" in content
    assert "rejected attempt (breaks prod): drop the table" in content


async def test_no_history_omits_history_section():
    gateway = _RecordingGateway(data={"hypothesis": "h", "confidence": 0.9, "explanation": "e"})
    analyzer = RootCauseAnalyzer(gateway=gateway)
    await analyzer.analyze(_incident(), _evidence())
    assert "KNOWN HISTORY" not in gateway.messages[0]["content"]