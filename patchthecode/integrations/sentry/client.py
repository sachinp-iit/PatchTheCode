"""Sentry integration over an MCP connector.

Maps Sentry issue/event hits onto ``NormalizedOccurrence``. The exact tool
surface of a Sentry MCP server is a runtime detail: names are resolved against
the server's advertised tools (``integrations.names``) with the official
``@sentry/mcp-server`` variants preferred; ``tool_names`` overrides win.
"""

from __future__ import annotations

from typing import Any

from patchthecode.detection.normalizer import NormalizedOccurrence, OccurrenceNormalizer
from patchthecode.integrations.errors import UnknownActionError
from patchthecode.integrations.names import align_tools
from patchthecode.integrations.payloads import (
    as_text,
    first_text,
    first_value,
    key_values,
    parse_severity,
    parse_timestamp,
)
from patchthecode.mcp.client import MCPClient


class SentryNormalizer(OccurrenceNormalizer):
    """Map a Sentry issue or event to a NormalizedOccurrence.

    Sentry issue payloads carry ``tags`` as a list of ``{key, value}`` objects
    and timestamps under ``firstSeen``/``lastSeen``; events carry
    ``dateCreated``. Both shapes are handled here.
    """

    def normalize(self, payload: dict[str, Any]) -> NormalizedOccurrence:
        metadata = payload.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        tags = key_values(payload.get("tags"))
        project = payload.get("project")
        project_slug = as_text(project.get("slug")) if isinstance(project, dict) else None
        level = first_value(payload, "level", "severity")
        exception_type = as_text(metadata.get("type")) or first_text(
            payload, "type", "exceptionType", "exception_type"
        )
        metadata_value = as_text(metadata.get("value"))
        message = first_text(payload, "message") or metadata_value
        title = (
            first_text(payload, "title")
            or message
            or exception_type
            or f"{payload.get('type', 'sentry')} occurrence"
        )
        service = (
            as_text(tags.get("service") or tags.get("service.name") or tags.get("service_name"))
            or first_text(payload, "service", "serviceName", "service_name")
            or project_slug
        )
        return NormalizedOccurrence(
            system="sentry",
            kind="errors",
            severity=parse_severity(level, numbers={}),
            title=title,
            description=first_text(payload, "culprit", "transaction"),
            exception_type=exception_type,
            message=message,
            stack_trace=first_text(payload, "stacktrace", "stackTrace") or metadata_value,
            timestamp=parse_timestamp(
                first_value(payload, "dateCreated", "timestamp", "firstSeen", "lastSeen")
            ),
            service=service,
            raw=payload,
        )


class SentryClient:
    """Facade over an MCP-backed Sentry connector."""

    system = "sentry"

    def __init__(self, mcp_client: MCPClient, tool_names: dict[str, str] | None = None) -> None:
        self.mcp = mcp_client
        self.normalizer = SentryNormalizer()
        self._overrides = dict(tool_names or {})
        self._aligned: dict[str, str] | None = None

    async def _tool_names(self) -> dict[str, str]:
        if self._aligned is None:
            advertised = [str(t.get("name", "")) for t in await self.mcp.list_tools()]
            self._aligned = align_tools(self.system, advertised, self._overrides)
        return self._aligned

    async def list_tools(self) -> list[dict[str, Any]]:
        return await self.mcp.list_tools()

    async def search_issues(self, query: str) -> list[NormalizedOccurrence]:
        """Search issues and normalize each hit."""
        names = await self._tool_names()
        result = await self.mcp.call_tool(names["search_issues"], {"query": query})
        structured = result.get("structured") or {}
        hits: list[Any] = next(
            (
                structured[key]
                for key in ("issues", "results", "data")
                if isinstance(structured.get(key), list)
            ),
            [],
        )
        return [self.normalizer.normalize(hit) for hit in hits if isinstance(hit, dict)]

    async def list_events(self, issue_id: str) -> list[NormalizedOccurrence]:
        """Fetch events for an issue and normalize them."""
        names = await self._tool_names()
        result = await self.mcp.call_tool(names["list_events"], {"issue_id": issue_id})
        structured = result.get("structured") or {}
        hits: list[Any] = next(
            (
                structured[key]
                for key in ("events", "results", "data")
                if isinstance(structured.get(key), list)
            ),
            [],
        )
        return [self.normalizer.normalize(hit) for hit in hits if isinstance(hit, dict)]

    async def execute(self, action: str, arguments: dict[str, Any]) -> list[NormalizedOccurrence]:
        """Run a semantic plan action, returning normalized occurrences."""
        if action == "search_issues":
            return await self.search_issues(query=str(arguments.get("query", "")))
        if action == "list_events":
            return await self.list_events(issue_id=str(arguments.get("issue_id", "")))
        raise UnknownActionError(f"sentry facade has no normalized action {action!r}")