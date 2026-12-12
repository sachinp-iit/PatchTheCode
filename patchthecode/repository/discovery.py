"""Resolve a service / incident to a repository location in source control.

Discovery is deliberately conservative: it searches the configured git MCP
connector, scores candidates against the affected service, and only then falls
back to the service name. Branch/commit refs are recovered from deployment
evidence when available. The analyzer still owns the file/function hypothesis;
discovery supplies the repository identity it should reason against.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from patchthecode.domain.models import CodeLocation, Evidence, Incident

logger = logging.getLogger(__name__)

_REF_KEYS = ("commit", "sha", "revision", "deployment_sha", "git_sha")
_BRANCH_KEYS = ("branch", "ref", "target_ref", "head_branch", "base_branch")
_SERVICE_KEYS = ("service", "applicationName", "application_name", "app", "service_name")


class RepositoryDiscovery:
    """Map an incident to a repo/branch/commit.

    Search order:
        1. service name from the incident or its evidence
        2. the git connector's repository search, scored against the service
        3. the service name itself (last-resort fallback used by older setups)
    """

    async def resolve(
        self,
        incident: Incident,
        git_client: Any | None,
        evidence: list[Evidence] | None = None,
        root_cause: Any | None = None,
    ) -> CodeLocation | None:
        if git_client is None:
            return None

        evidence = evidence or []
        service = _service_name(incident, evidence)
        hint = getattr(root_cause, "location", None)
        repository = await self._find_repository(git_client, service, incident)
        if repository is None and hint is not None and _is_real(hint.repository):
            repository = hint.repository
        if repository is None and service:
            repository = service
        if repository is None:
            return None

        branch, commit = _deployment_refs(incident, evidence)
        return CodeLocation(
            repository=repository,
            branch=branch or getattr(hint, "branch", None),
            commit=commit or getattr(hint, "commit", None),
            file_path=getattr(hint, "file_path", None),
            function=getattr(hint, "function", None),
        )

    async def _find_repository(
        self, git_client: Any, service: str | None, incident: Incident
    ) -> str | None:
        search = getattr(git_client, "search_repository", None)
        if not callable(search):
            return None
        queries = []
        if service:
            queries.append(service)
        if not queries:
            queries.append(incident.title)
        for query in dict.fromkeys(query for query in queries if query):
            try:
                results = await search(query)
            except Exception:  # noqa: BLE001 - a failed search falls back conservatively
                logger.warning("repository search failed for %r", query, exc_info=True)
                continue
            candidate = _pick_repository(service, results)
            if candidate is not None:
                logger.info("repository discovery resolved service %r to %r", service, candidate)
                return candidate
        return None


def _service_name(incident: Incident, evidence: list[Evidence]) -> str | None:
    raw = incident.raw or {}
    for key in _SERVICE_KEYS:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for item in evidence:
        found = _find_value(item.content, _SERVICE_KEYS)
        if found:
            return found
    return None


def _find_value(payload: Any, keys: tuple[str, ...]) -> str | None:
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for value in payload.values():
            found = _find_value(value, keys)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _find_value(value, keys)
            if found:
                return found
    return None


def _deployment_refs(incident: Incident, evidence: list[Evidence]) -> tuple[str | None, str | None]:
    raw = incident.raw or {}
    branch = _first_string(raw, _BRANCH_KEYS)
    commit = _first_string(raw, _REF_KEYS)
    for item in evidence:
        if item.kind not in {"list_deployments", "deployment", "deployments"}:
            continue
        branch = branch or _find_value(item.content, _BRANCH_KEYS)
        commit = commit or _find_value(item.content, _REF_KEYS)
    return branch, commit


def _first_string(payload: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _pick_repository(service: str | None, results: Any) -> str | None:
    """Choose the best repository from a vendor search response.

    Accepts the common shapes (``full_name``, ``owner`` + ``name``,
    ``path_with_namespace``) and scores exact service matches above token
    overlap, with archived repositories demoted.
    """
    repos = _repository_rows(results)
    if not repos:
        return None
    if len(repos) == 1:
        return _repository_name(repos[0])
    target = _normalize_service(service) if service else ""
    scored = sorted(
        ((_score_repo(repo, target), index, repo) for index, repo in enumerate(repos)),
        key=lambda item: (-item[0], item[1]),
    )
    best_score, _, best = scored[0]
    if best_score <= 0 and len(repos) > 1:
        return None
    return _repository_name(best)


def _repository_rows(results: Any) -> list[dict[str, Any]]:
    if isinstance(results, dict):
        for key in ("repositories", "items", "projects", "results"):
            value = results.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
        return [results]
    if isinstance(results, list):
        return [row for row in results if isinstance(row, dict)]
    return []


def _repository_name(repo: dict[str, Any]) -> str:
    for key in ("full_name", "path_with_namespace", "name_with_namespace"):
        value = repo.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    name = str(repo.get("name") or repo.get("path") or "").strip()
    owner = repo.get("owner")
    if isinstance(owner, dict):
        owner = owner.get("login") or owner.get("username")
    if isinstance(owner, str) and owner.strip() and name:
        return f"{owner.strip()}/{name}"
    return name


def _normalize_service(service: str | None) -> str:
    if not service:
        return ""
    value = service.lower().strip()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-")


def _score_repo(repo: dict[str, Any], target: str) -> int:
    if not target:
        return 0
    name = _normalize_service(_repository_name(repo))
    short = _normalize_service(str(repo.get("name") or repo.get("path") or ""))
    score = 0
    if name == target or short == target:
        score += 100
    elif name.endswith(f"/{target}") or short.startswith(target) or target.startswith(short):
        score += 60
    tokens = set(target.split("-"))
    name_tokens = set(re.split(r"[^a-z0-9]+", name))
    score += min(30, 10 * len(tokens & name_tokens))
    if repo.get("archived") is True:
        score -= 50
    return score


def _is_real(value: str | None) -> bool:
    return bool(value and value.strip() and value.strip().lower() != "unknown")
