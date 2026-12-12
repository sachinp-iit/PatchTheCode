"""Azure Application Insights integration over an MCP connector.

App Insights data arrives as log/trace/exception query results; the
normalizer maps a single row onto ``NormalizedOccurrence`` so the detection
pipeline can reason about it like any other system's occurrence. Tool names
are aligned against the server's advertised tools (``integrations.names``);
``tool_names`` overrides win.
"""

from __future__ import annotations

from typing import Any

from patchthecode.detection.normalizer import NormalizedOccurrence, OccurrenceNormalizer
from patchthecode.domain import Severity
from patchthecode.integrations.errors import UnknownActionError
from patchthecode.integrations.names import align_tools
from patchthecode.integrations.payloads import (
    first_text,
    first_value,
    parse_severity,
    parse_timestamp,
)
from patchthecode.mcp.client import MCPClient

# Application Insights severity: 0 verbose, 1 information, 2 warning,
# 3 error, 4 critical.
_APPINSIGHTS_SEVERITY = {
    0: Severity.INFO,
    1: Severity.INFO,
    2: Severity.WARNING,
    3: Severity.ERROR,
    4: Severity.CRITICAL,
}


class AppInsightsNormalizer(OccurrenceNormalizer):
    """Map an App Insights trace/exception row to a NormalizedOccurrence.

    Handles both the flat ``rows`` shape and the Azure Monitor
    ``tables``/``columns``/``rows`` shape, numeric or textual severities, and
    exceptions-table fields (``type``, ``outerMessage``, ``details``).
    """

    def normalize(self, payload: dict[str, Any]) -> NormalizedOccurrence:
        exception_type = first_text(payload, "exceptionType", "exception_type", "type")
        message = first_text(payload, "outerMessage", "message", "innermostMessage")
        title = message or exception_type or first_text(payload, "name") or "appinsights occurrence"
        return NormalizedOccurrence(
            system="appinsights",
            kind="traces",
            severity=parse_severity(
                first_value(payload, "severityLevel", "severity_level", "severity"),
                numbers=_APPINSIGHTS_SEVERITY,
            ),
            title=title,
            description=first_text(payload, "operation_Name", "operationName", "operation_name"),
            exception_type=exception_type,
            message=message,
            stack_trace=first_text(
                payload,
                "stackTrace",
                "stack_trace",
                "details",
                "outerExceptionMessage",
                "innermostMessage",
            ),
            timestamp=parse_timestamp(first_value(payload, "timestamp", "time", "@timestamp")),
            service=first_text(
                payload, "cloud_RoleName", "cloud_roleName", "service", "serviceName", "service_name"
            ),
            raw=payload,
        )


def _rows(structured: dict[str, Any], *preferred: str) -> list[dict[str, Any]]:
    """Extract row dicts from flat or Azure Monitor table-shaped results."""
    for key in preferred:
        value = structured.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
    tables = structured.get("tables")
    if isinstance(tables, list):
        return _table_rows(tables)
    return []


def _table_rows(tables: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for table in tables:
        if not isinstance(table, dict):
            continue
        columns = [
            str(column.get("name"))
            for column in table.get("columns", []) or []
            if isinstance(column, dict) and column.get("name") is not None
        ]
        for row in table.get("rows", []) or []:
            if isinstance(row, dict):
                rows.append(row)
            elif isinstance(row, list) and columns:
                rows.append(dict(zip(columns, row, strict=False)))
    return rows


class AppInsightsClient:
    """Facade over an MCP-backed Application Insights connector."""

    system = "appinsights"

    def __init__(self, mcp_client: MCPClient, tool_names: dict[str, str] | None = None) -> None:
        self.mcp = mcp_client
        self.normalizer = AppInsightsNormalizer()
        self._overrides = dict(tool_names or {})
        self._aligned: dict[str, str] | None = None

    async def _tool_names(self) -> dict[str, str]:
        if self._aligned is None:
            advertised = [str(t.get("name", "")) for t in await self.mcp.list_tools()]
            self._aligned = align_tools(self.system, advertised, self._overrides)
        return self._aligned

    async def list_tools(self) -> list[dict[str, Any]]:
        return await self.mcp.list_tools()

    async def query(self, query: str) -> list[NormalizedOccurrence]:
        """Run a KQL-style query and normalize every returned row."""
        names = await self._tool_names()
        result = await self.mcp.call_tool(names["query"], {"query": query})
        rows = _rows(result.get("structured") or {}, "rows")
        return [self.normalizer.normalize(row) for row in rows]

    async def list_exceptions(self, operation_id: str | None = None) -> list[NormalizedOccurrence]:
        """Fetch recent exceptions for an operation, normalized."""
        names = await self._tool_names()
        arguments: dict[str, Any] = {}
        if operation_id:
            arguments["operation_id"] = operation_id
        result = await self.mcp.call_tool(names["list_exceptions"], arguments)
        rows = _rows(result.get("structured") or {}, "events", "rows")
        return [self.normalizer.normalize(row) for row in rows]

    async def execute(self, action: str, arguments: dict[str, Any]) -> list[NormalizedOccurrence]:
        """Run a semantic plan action, returning normalized occurrences."""
        if action == "query":
            return await self.query(query=str(arguments.get("query", "")))
        if action == "list_exceptions":
            return await self.list_exceptions(
                operation_id=arguments.get("operation_id") or arguments.get("operationId")
            )
        raise UnknownActionError(f"appinsights facade has no normalized action {action!r}")