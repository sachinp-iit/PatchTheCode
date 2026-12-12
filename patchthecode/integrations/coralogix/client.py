"""Coralogix integration over an MCP connector.

The actual Coralogix access happens through the configured MCP server that
exposes Coralogix tools (query logs, list deployments, exception groups).
This module knows the expected tool surface, maps results onto
`OccurrenceNormalizer`, and hides Coralogix specifics from the agent core.
Tool names are aligned against the server's advertised tools
(``integrations.names``); ``tool_names`` overrides win.
"""

from __future__ import annotations

from typing import Any

from patchthecode.detection.normalizer import NormalizedOccurrence, OccurrenceNormalizer
from patchthecode.domain import Severity
from patchthecode.integrations.errors import UnknownActionError
from patchthecode.integrations.names import align_tools
from patchthecode.integrations.payloads import (
    as_text,
    first_text,
    first_value,
    key_values,
    merge_json_object,
    parse_severity,
    parse_timestamp,
)
from patchthecode.mcp.client import MCPClient

# Coralogix's numeric severity enum: 1 debug, 2 verbose, 3 info, 4 warning,
# 5 error, 6 critical (0 is unspecified).
_CORALOGIX_SEVERITY = {
    0: Severity.ERROR,
    1: Severity.INFO,
    2: Severity.INFO,
    3: Severity.INFO,
    4: Severity.WARNING,
    5: Severity.ERROR,
    6: Severity.CRITICAL,
}


class CoralogixNormalizer(OccurrenceNormalizer):
    """Map a Coralogix log or exception payload to a NormalizedOccurrence.

    Covers the response shapes returned by Coralogix-backed MCP servers:

    - v1 log results with ``labels``/``metadata`` as ``{key, value}`` lists,
      a JSON ``userData`` blob, epoch timestamps, and numeric severities
    - exception groups with ``exceptionType``/``stackTrace``

    Unknown fields stay in ``raw`` so evidence collection can still use them.
    """

    def normalize(self, payload: dict[str, Any]) -> NormalizedOccurrence:
        data = dict(payload)
        user_data = first_value(data, "userData", "user_data")
        embedded = merge_json_object(user_data)
        if embedded:
            # Top-level fields win over the embedded JSON blob.
            data = {**embedded, **payload}
        labels = {**key_values(payload.get("labels")), **key_values(payload.get("metadata"))}

        exception_type = first_text(
            data, "exceptionType", "exception_type", "errorType", "error_type", "type"
        ) or as_text(labels.get("exceptiontype") or labels.get("exception_type"))
        message = first_text(data, "message", "text") or as_text(data.get("errorMessage"))
        if message is None and isinstance(user_data, str) and not embedded:
            message = as_text(user_data)
        stack_trace = first_text(
            data, "stackTrace", "stacktrace", "stack_trace", "culprit"
        ) or as_text(labels.get("stacktrace") or labels.get("stack_trace"))
        service = first_text(
            data,
            "applicationName",
            "application_name",
            "service",
            "serviceName",
            "service_name",
            "subsystemName",
            "subsystem_name",
        ) or as_text(labels.get("service") or labels.get("applicationname"))
        severity_value = first_value(
            data, "severity", "level", "severityText", "severity_text", "logLevel"
        )
        if severity_value is None:
            severity_value = labels.get("severity")

        return NormalizedOccurrence(
            system="coralogix",
            kind="logs",
            severity=parse_severity(severity_value, numbers=_CORALOGIX_SEVERITY),
            title=first_text(data, "title") or message or exception_type or "coralogix occurrence",
            description=first_text(data, "threadId", "thread_id", "subsystemName", "subsystem_name"),
            exception_type=exception_type,
            message=message,
            stack_trace=stack_trace,
            timestamp=parse_timestamp(
                first_value(
                    data,
                    "timestamp",
                    "time",
                    "@timestamp",
                    "dateCreated",
                    "firstOccurrenceTime",
                    "first_occurrence_time",
                    "lastOccurrenceTime",
                    "last_occurrence_time",
                )
            ),
            service=service,
            raw=payload,
        )


class CoralogixClient:
    """Facade over an MCP-backed Coralogix connector."""

    system = "coralogix"

    def __init__(self, mcp_client: MCPClient, tool_names: dict[str, str] | None = None) -> None:
        self.mcp = mcp_client
        self.normalizer = CoralogixNormalizer()
        self._overrides = dict(tool_names or {})
        self._aligned: dict[str, str] | None = None

    async def _tool_names(self) -> dict[str, str]:
        if self._aligned is None:
            advertised = [str(t.get("name", "")) for t in await self.mcp.list_tools()]
            self._aligned = align_tools(self.system, advertised, self._overrides)
        return self._aligned

    async def list_tools(self) -> list[dict[str, Any]]:
        return await self.mcp.list_tools()

    async def query_logs(self, query: str, time_range: dict[str, str]) -> list[NormalizedOccurrence]:
        """Search logs and normalize every hit.

        Coralogix MCP servers label the result list differently (``hits``,
        ``logs``, ``results``, ``events``); accept all of them.
        """
        names = await self._tool_names()
        result = await self.mcp.call_tool(names["query_logs"], {"query": query, "time_range": time_range})
        structured = result.get("structured") or {}
        hits: list[Any] = next(
            (
                structured[key]
                for key in ("hits", "logs", "results", "events", "data")
                if isinstance(structured.get(key), list)
            ),
            [],
        )
        return [self.normalizer.normalize(hit) for hit in hits if isinstance(hit, dict)]

    async def list_deployments(self, service: str, time_range: dict[str, str]) -> list[dict[str, Any]]:
        """Return deployment events for correlation to code changes."""
        names = await self._tool_names()
        result = await self.mcp.call_tool(
            names["list_deployments"], {"service": service, "time_range": time_range}
        )
        structured = result.get("structured") or {}
        deployments: list[Any] = next(
            (
                structured[key]
                for key in ("deployments", "events", "results")
                if isinstance(structured.get(key), list)
            ),
            [],
        )
        return [item for item in deployments if isinstance(item, dict)]

    async def execute(self, action: str, arguments: dict[str, Any]) -> list[NormalizedOccurrence]:
        """Run a semantic plan action, returning normalized occurrences."""
        if action == "query_logs":
            return await self.query_logs(
                query=str(arguments.get("query", "*")),
                time_range=arguments.get("time_range") or {},
            )
        raise UnknownActionError(f"coralogix facade has no normalized action {action!r}")