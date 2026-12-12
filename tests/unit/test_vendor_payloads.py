"""Normalizers against realistic vendor payload shapes.

These fixtures mirror the response shapes that Coralogix, Sentry, and
Application Insights (via MCP) actually return: key/value label lists, JSON
``userData`` blobs, numeric severity enums, epoch timestamps, Sentry tag lists,
and Azure Monitor ``tables``/``columns``/``rows`` results.
"""

from datetime import UTC, datetime

from patchthecode.domain import Severity
from patchthecode.integrations.appinsights import AppInsightsClient, AppInsightsNormalizer
from patchthecode.integrations.coralogix import CoralogixClient, CoralogixNormalizer
from patchthecode.integrations.sentry import SentryNormalizer


class _MCP:
    def __init__(self, advertised: list[str], handler) -> None:
        self.advertised = advertised
        self.handler = handler
        self.calls: list[tuple[str, dict]] = []

    async def list_tools(self) -> list[dict]:
        return [{"name": name} for name in self.advertised]

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        self.calls.append((name, arguments or {}))
        return await self.handler(name, arguments or {})


def _utc_naive(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC).replace(tzinfo=None)


# --- Coralogix -------------------------------------------------------------


def test_coralogix_v1_log_with_labels_and_epoch_millis():
    epoch_ms = int(datetime(2024, 10, 18, 12, tzinfo=UTC).timestamp() * 1000)
    occurrence = CoralogixNormalizer().normalize(
        {
            "timestamp": epoch_ms,
            "severity": 5,  # Coralogix: 5 = error
            "text": "java.lang.NullPointerException: provider is null",
            "applicationName": "payments-api",
            "subsystemName": "checkout",
            "labels": [
                {"key": "severity", "value": "Error"},
                {"key": "service", "value": "payments-api"},
            ],
            "metadata": [{"key": "trace_id", "value": "abc123"}],
        }
    )

    assert occurrence.severity == Severity.ERROR
    assert occurrence.service == "payments-api"
    assert occurrence.timestamp == _utc_naive(2024, 10, 18, 12)
    assert occurrence.message.startswith("java.lang.NullPointerException")


def test_coralogix_user_data_json_blob_is_unpacked():
    occurrence = CoralogixNormalizer().normalize(
        {
            "userData": (
                '{"message": "Payment declined", "level": "warning",'
                ' "exceptionType": "PaymentError"}'
            ),
            "applicationName": "checkout-api",
        }
    )

    assert occurrence.severity == Severity.WARNING
    assert occurrence.message == "Payment declined"
    assert occurrence.exception_type == "PaymentError"
    assert occurrence.service == "checkout-api"


def test_coralogix_exception_group_shape():
    occurrence = CoralogixNormalizer().normalize(
        {
            "exceptionType": "java.lang.NullPointerException",
            "message": "provider is null",
            "stackTrace": "at com.acme.Payments.process(Payments.java:42)",
            "firstOccurrenceTime": "2026-10-18T12:00:00Z",
            "severity": "Critical",
            "service": "payments-api",
        }
    )

    assert occurrence.severity == Severity.CRITICAL
    assert occurrence.exception_type == "java.lang.NullPointerException"
    assert occurrence.timestamp == _utc_naive(2026, 10, 18, 12)
    assert occurrence.stack_trace is not None


async def test_coralogix_client_accepts_results_key():
    async def handler(name: str, arguments: dict) -> dict:
        return {
            "content": "ok",
            "structured": {
                "results": [
                    {
                        "severityText": "Error",
                        "text": "boom",
                        "applicationName": "payments-api",
                    }
                ]
            },
        }

    mcp = _MCP(["search_logs"], handler)
    occurrences = await CoralogixClient(mcp).query_logs("*", {})

    assert mcp.calls[0][0] == "search_logs"
    assert len(occurrences) == 1
    assert occurrences[0].severity == Severity.ERROR


# --- Sentry ----------------------------------------------------------------


def test_sentry_issue_with_tag_list_and_first_seen():
    occurrence = SentryNormalizer().normalize(
        {
            "id": "4509",
            "title": "TypeError: unsupported operand type(s)",
            "culprit": "app.checkout.charge",
            "level": "error",
            "metadata": {
                "type": "TypeError",
                "value": "unsupported operand type(s) for +: 'NoneType' and 'int'",
            },
            "firstSeen": "2026-10-18T12:00:00.000Z",
            "lastSeen": "2026-10-18T12:05:00Z",
            "count": "42",
            "project": {"slug": "payments-api"},
            "tags": [
                {"key": "service", "value": "payments-api"},
                {"key": "environment", "value": "prod"},
            ],
        }
    )

    assert occurrence.severity == Severity.ERROR
    assert occurrence.exception_type == "TypeError"
    assert occurrence.service == "payments-api"
    assert occurrence.timestamp == _utc_naive(2026, 10, 18, 12)
    assert occurrence.description == "app.checkout.charge"


def test_sentry_severity_words_and_fallback():
    levels = {
        "debug": Severity.INFO,
        "info": Severity.INFO,
        "warning": Severity.WARNING,
        "error": Severity.ERROR,
        "fatal": Severity.CRITICAL,
        "unknown-level": Severity.ERROR,
    }
    for level, expected in levels.items():
        assert SentryNormalizer().normalize({"level": level}).severity == expected


# --- Application Insights --------------------------------------------------


async def test_appinsights_client_handles_azure_monitor_tables():
    async def handler(name: str, arguments: dict) -> dict:
        return {
            "content": "ok",
            "structured": {
                "tables": [
                    {
                        "columns": [
                            {"name": "timestamp"},
                            {"name": "message"},
                            {"name": "severityLevel"},
                            {"name": "cloud_RoleName"},
                            {"name": "type"},
                            {"name": "outerMessage"},
                        ],
                        "rows": [
                            [
                                "2026-10-18T12:00:00Z",
                                "Unhandled exception",
                                3,
                                "payments-api",
                                "System.NullReferenceException",
                                "Object reference not set to an instance of an object",
                            ]
                        ],
                    }
                ]
            },
        }

    mcp = _MCP(["run_query"], handler)
    occurrences = await AppInsightsClient(mcp).query("exceptions | take 1")

    assert mcp.calls[0][0] == "run_query"
    assert len(occurrences) == 1
    occurrence = occurrences[0]
    assert occurrence.severity == Severity.ERROR
    assert occurrence.exception_type == "System.NullReferenceException"
    assert occurrence.service == "payments-api"
    assert occurrence.message == "Object reference not set to an instance of an object"
    assert occurrence.timestamp == _utc_naive(2026, 10, 18, 12)


def test_appinsights_exceptions_table_fields():
    occurrence = AppInsightsNormalizer().normalize(
        {
            "timestamp": "2026-10-18T12:00:00Z",
            "type": "System.NullReferenceException",
            "outerMessage": "Object reference not set",
            "details": '[{"assembly": "Payments.dll"}]',
            "severityLevel": "Error",  # textual severity, not an int
            "cloud_RoleName": "payments-api",
        }
    )

    assert occurrence.severity == Severity.ERROR
    assert occurrence.exception_type == "System.NullReferenceException"
    assert occurrence.message == "Object reference not set"
    assert occurrence.stack_trace == '[{"assembly": "Payments.dll"}]'


def test_appinsights_verbose_and_information_are_info():
    assert AppInsightsNormalizer().normalize({"severityLevel": 0}).severity == Severity.INFO
    assert AppInsightsNormalizer().normalize({"severityLevel": 1}).severity == Severity.INFO
    assert (
        AppInsightsNormalizer().normalize({"severityLevel": "Information"}).severity
        == Severity.INFO
    )


# --- Shared robustness -----------------------------------------------------


def test_unparseable_timestamps_fall_back_instead_of_crashing():
    assert isinstance(
        CoralogixNormalizer().normalize({"timestamp": "not-a-date"}).timestamp, datetime
    )
    assert isinstance(
        SentryNormalizer().normalize({"dateCreated": "not-a-date"}).timestamp, datetime
    )
    assert isinstance(
        AppInsightsNormalizer().normalize({"timestamp": "not-a-date"}).timestamp, datetime
    )
