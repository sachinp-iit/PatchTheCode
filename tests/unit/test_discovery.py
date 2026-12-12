"""Automatic repository discovery: service -> repo/branch/commit."""

from datetime import datetime

from patchthecode.domain import Severity
from patchthecode.domain.models import CodeLocation, Evidence, Incident, IncidentSource, RootCause
from patchthecode.repository.discovery import RepositoryDiscovery


class _Git:
    def __init__(self, results=None, error: bool = False) -> None:
        self.results = results or []
        self.error = error
        self.queries: list[str] = []

    async def search_repository(self, query: str) -> list[dict]:
        self.queries.append(query)
        if self.error:
            raise RuntimeError("search down")
        return self.results


def _incident(raw: dict | None = None) -> Incident:
    ts = datetime.utcnow()
    return Incident(
        id="t:discover:1",
        fingerprint="fp-discover",
        source=IncidentSource(kind="logs", system="coralogix"),
        severity=Severity.ERROR,
        title="NullPointerException in PaymentService.processPayment",
        first_seen=ts,
        last_seen=ts,
        raw=raw if raw is not None else {"service": "payments-api"},
    )


async def test_discovers_repository_by_service_name():
    git = _Git(
        [
            {"full_name": "acme/payments-api"},
            {"full_name": "acme/billing-worker"},
        ]
    )
    location = await RepositoryDiscovery().resolve(_incident(), git)

    assert location is not None
    assert location.repository == "acme/payments-api"
    assert git.queries == ["payments-api"]


async def test_discovery_scores_owner_name_with_underscores():
    git = _Git(
        [
            {"full_name": "acme/legacy-payments"},
            {"full_name": "acme/payments_api"},
        ]
    )
    location = await RepositoryDiscovery().resolve(_incident({"service": "payments_api"}), git)
    assert location is not None
    assert location.repository == "acme/payments_api"


async def test_discovery_demotes_archived_repository():
    git = _Git(
        [
            {"full_name": "acme/payments-api", "archived": True},
            {"full_name": "acme/payments-api-v2"},
        ]
    )
    location = await RepositoryDiscovery().resolve(_incident(), git)
    assert location is not None
    assert location.repository == "acme/payments-api-v2"


async def test_discovery_uses_single_result_even_without_a_name_match():
    git = _Git([{"full_name": "acme/unrelated-repo"}])
    location = await RepositoryDiscovery().resolve(_incident({"service": "orders"}), git)
    assert location is not None
    assert location.repository == "acme/unrelated-repo"


async def test_discovery_falls_back_to_service_name_when_search_is_empty():
    location = await RepositoryDiscovery().resolve(_incident(), _Git([]))
    assert location is not None
    assert location.repository == "payments-api"


async def test_discovery_extracts_branch_and_commit_from_deployment_evidence():
    evidence = [
        Evidence(
            kind="list_deployments",
            source_system="coralogix_mcp",
            content={
                "deployments": [
                    {
                        "service": "payments-api",
                        "branch": "release/2.8",
                        "commit": "abc1234",
                    }
                ]
            },
        )
    ]
    git = _Git([{"full_name": "acme/payments-api"}])

    location = await RepositoryDiscovery().resolve(_incident(), git, evidence)

    assert location is not None
    assert location.branch == "release/2.8"
    assert location.commit == "abc1234"


async def test_discovery_uses_incident_service_from_evidence():
    evidence = [
        Evidence(
            kind="query_logs",
            source_system="coralogix_mcp",
            content={"occurrences": [{"service": "checkout-api"}]},
        )
    ]
    git = _Git([{"full_name": "acme/checkout-api"}])

    location = await RepositoryDiscovery().resolve(_incident({}), git, evidence)

    assert location is not None
    assert location.repository == "acme/checkout-api"
    assert git.queries == ["checkout-api"]


async def test_discovery_preserves_analyzer_file_and_function():
    hint = RootCause(
        location=CodeLocation(repository="acme/payments-api", file_path="src/pay.py", function="charge"),
        hypothesis="null config",
        explanation="evidence",
        confidence=0.9,
    )
    git = _Git([{"full_name": "acme/payments-api"}])

    location = await RepositoryDiscovery().resolve(_incident(), git, root_cause=hint)

    assert location is not None
    assert location.repository == "acme/payments-api"
    assert location.file_path == "src/pay.py"
    assert location.function == "charge"


async def test_discovery_returns_none_without_a_git_connector():
    assert await RepositoryDiscovery().resolve(_incident(), None) is None


async def test_discovery_survives_search_failure_and_falls_back_to_service():
    location = await RepositoryDiscovery().resolve(_incident(), _Git(error=True))
    assert location is not None
    assert location.repository == "payments-api"
