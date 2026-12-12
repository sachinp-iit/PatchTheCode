from datetime import datetime

import pytest

from patchthecode.agent.orchestrator import Agent
from patchthecode.config import MCPConnection
from patchthecode.domain import Severity
from patchthecode.domain.models import Incident, IncidentSource
from patchthecode.llm.gateway import LLMGateway
from patchthecode.notifications.notifier import LogNotifier, build_notifiers
from patchthecode.security.approver import ChannelApprover
from patchthecode.storage.store import Store
from patchthecode.validation.static import CommandResult, StaticValidator


@pytest.fixture()
def agent(tmp_path):
    gateway = LLMGateway([], timeout_seconds=5)
    store = Store(tmp_path / "test.db")
    return Agent(gateway=gateway, store=store, notifiers=[LogNotifier()])


def _incident(incident_id: str = "t:x:1", fingerprint: str = "fp-1") -> Incident:
    ts = datetime.utcnow()
    return Incident(
        id=incident_id,
        fingerprint=fingerprint,
        source=IncidentSource(kind="logs", system="coralogix"),
        severity=Severity.ERROR,
        title="boom",
        first_seen=ts,
        last_seen=ts,
        raw={"service": "svc"},
    )


class _ScriptedGateway:
    """Emulates the three LLM steps of the pipeline in order."""

    async def complete_json(self, task: str, messages: list[dict[str, str]]) -> dict:
        user = messages[-1]["content"] if messages else ""
        if "AVAILABLE MCP CONNECTORS" in user:
            return {
                "steps": [
                    {"connector": "coralogix_mcp", "tool": "query_logs", "arguments": {"q": "*"}, "purpose": "logs"},
                    {"connector": "github_mcp", "tool": "get_content", "arguments": {"path": "src/svc.py"}, "purpose": "source"},
                ]
            }
        if "Determine the root cause" in user:
            return {
                "hypothesis": "unchecked null provider",
                "confidence": 0.9,
                "repository": "payments",
                "file_path": "src/svc.py",
                "function": "process",
                "explanation": "log spike after deploy",
                "evidence_refs": ["query_logs"],
            }
        if "Generate a minimal fix" in user:
            return {
                "diff": "--- a/src/svc.py\n+++ b/src/svc.py\n@@ -1 +1 @@\n-return None\n+return valid",
                "summary": "guard the provider",
                "files": ["src/svc.py"],
            }
        raise AssertionError(f"unexpected gateway call: task={task} user={user[:80]!r}")


class _FakeMCP:
    def __init__(
        self,
        name: str,
        kind: str,
        tools: list[str],
        pull_state: dict | None = None,
        repositories: list[dict] | None = None,
    ) -> None:
        self.connection = MCPConnection(name=name, kind=kind, transport="stdio", command="npx")
        self.tools = tools
        self.pull_state = pull_state
        self.repositories = repositories or []
        self.calls: list[tuple[str, dict]] = []

    async def list_tools(self) -> list[dict]:
        return [{"name": t} for t in self.tools]

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        self.calls.append((name, arguments or {}))
        if name in {"search_repositories", "search_repository"}:
            return {"content": "", "structured": {"repositories": self.repositories}}
        if name == "query_logs":
            return {
                "content": "NPE log entry",
                "structured": {
                    "hits": [
                        {"text": "NullPointerException in process", "applicationName": "svc", "severity": 5}
                    ]
                },
            }
        if name == "get_content":
            return {"content": "class Svc { def process(self): return None }", "structured": {}}
        if name == "get_file_contents":
            return {"content": "return None", "structured": {"path": "src/svc.py"}}
        if name == "create_branch":
            return {"content": "branch created", "structured": {}}
        if name == "create_commit":
            return {"content": "commit created", "structured": {}}
        if name == "create_pull_request":
            return {"content": "PR created", "structured": {"url": "https://github.com/payments/payments/pull/1", "number": 1}}
        if name == "create_merge_request":
            return {"content": "MR created", "structured": {"url": "https://gitlab.com/groups/payments/-/merge_requests/7", "number": 7}}
        if name == "get_pull_request":
            return {"content": "PR state", "structured": self.pull_state or {"state": "open"}}
        return {"content": f"result of {name}", "structured": {}}


async def test_agent_full_flow_blocks_pr_pending_approval(tmp_path):
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": _FakeMCP("github_mcp", "git", ["get_content", "get_file_contents", "create_branch", "create_commit", "create_pull_request"]),
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(gateway=_ScriptedGateway(), store=store, notifiers=[], connectors=connectors)
    report = await agent.handle(_incident(incident_id="full:1", fingerprint="fp-full"))
    assert report.status == "pr_pending_approval"
    assert report.fix is not None
    assert report.fix.diff.startswith("--- a/")
    assert report.fix.root_cause is not None
    assert report.fix.root_cause.location.repository == "payments"
    assert report.root_cause is not None
    assert report.root_cause.location.file_path == "src/svc.py"
    assert report.pull_request is None


async def test_agent_full_flow_opens_pr_when_auto_approved(tmp_path):
    github = _FakeMCP(
        "github_mcp",
        "git",
        ["get_file_contents", "create_branch", "create_commit", "create_pull_request"],
    )
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": github,
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_ScriptedGateway(),
        store=store,
        notifiers=[],
        connectors=connectors,
        auto_pr=True,
    )
    report = await agent.handle(_incident(incident_id="pr:1", fingerprint="fp-pr"))
    assert report.status == "pr_opened"
    assert report.pull_request is not None
    assert report.pull_request.url == "https://github.com/payments/payments/pull/1"
    assert report.pull_request.number == 1

    tool_names = [name for name, _ in github.calls]
    assert "create_branch" in tool_names
    assert "create_commit" in tool_names
    assert "create_pull_request" in tool_names

    commit_args = next(arguments for name, arguments in github.calls if name == "create_commit")
    assert commit_args["branch"].startswith("patchthecode/pr:1-")
    assert commit_args["files"] == [{"path": "src/svc.py", "content": "return valid"}]

    pr_args = next(arguments for name, arguments in github.calls if name == "create_pull_request")
    assert pr_args["head"] == commit_args["branch"]
    assert pr_args["base"] == "main"
    assert "## Root cause" in pr_args["body"]
    assert "## Files changed" in pr_args["body"]
    assert "src/svc.py" in pr_args["body"]


async def test_agent_opens_merge_request_on_gitlab_connector(tmp_path):
    gitlab_mcp = _FakeMCP(
        "gitlab_vendor",
        "git",
        ["get_file_contents", "create_branch", "create_commit", "create_merge_request"],
    )
    gitlab_mcp.connection = MCPConnection(
        name="gitlab_vendor",
        kind="git",
        system="gitlab",
        transport="stdio",
        command="npx",
    )
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "gitlab_vendor": gitlab_mcp,
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_ScriptedGateway(),
        store=store,
        notifiers=[],
        connectors=connectors,
        auto_pr=True,
    )
    report = await agent.handle(_incident(incident_id="mr:1", fingerprint="fp-mr"))
    assert report.status == "pr_opened"
    assert report.pull_request is not None
    assert report.pull_request.number == 7

    tool_names = [name for name, _ in gitlab_mcp.calls]
    assert "create_branch" in tool_names
    assert "create_commit" in tool_names
    assert "create_merge_request" in tool_names
    assert "create_pull_request" not in tool_names

    mr_args = next(arguments for name, arguments in gitlab_mcp.calls if name == "create_merge_request")
    assert mr_args["head"].startswith("patchthecode/mr:1-")


async def test_agent_requests_review_and_posts_summary_when_approval_blocked(tmp_path):
    slack = _FakeMCP("slack_mcp", "communication", ["chat_postMessage"])
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": _FakeMCP(
            "github_mcp",
            "git",
            ["get_file_contents", "create_branch", "create_commit", "create_pull_request"],
        ),
        "slack_mcp": slack,
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_ScriptedGateway(),
        store=store,
        notifiers=build_notifiers(connectors),
        connectors=connectors,
    )
    report = await agent.handle(_incident(incident_id="review:1", fingerprint="fp-review"))
    assert report.status == "pr_pending_approval"

    posts = [arguments["text"] for name, arguments in slack.calls if name == "chat_postMessage"]
    assert len(posts) == 2
    assert any("Please review" in text for text in posts)
    assert any("fp-review" in text for text in posts)


async def test_agent_opening_pr_when_channel_approver_replies_yes(tmp_path):
    class _YesFacade:
        async def send_message(self, channel: str, text: str) -> bool:
            return True

        async def read_messages(self, channel: str, marker: str | None = None) -> list[dict]:
            return [{"ts": "1", "text": f"{marker} approve", "reactions": []}]

    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": _FakeMCP(
            "github_mcp",
            "git",
            ["get_file_contents", "create_branch", "create_commit", "create_pull_request"],
        ),
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_ScriptedGateway(),
        store=store,
        notifiers=[],
        connectors=connectors,
        approver=ChannelApprover(_YesFacade(), timeout_seconds=2, poll_seconds=0.01),
    )
    report = await agent.handle(_incident(incident_id="ia:1", fingerprint="fp-ia"))
    assert report.status == "pr_opened"
    assert report.pull_request is not None


async def test_agent_keeps_pr_pending_and_skips_duplicate_prompt_when_approval_unanswered(tmp_path):
    class _SilentFacade:
        async def send_message(self, channel: str, text: str) -> bool:
            return True

        async def read_messages(self, channel: str, marker: str | None = None) -> list[dict]:
            return []

    class _SpyNotifier(LogNotifier):
        review_requests = 0

        async def request_review(self, report) -> None:
            _SpyNotifier.review_requests += 1

    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": _FakeMCP(
            "github_mcp",
            "git",
            ["get_file_contents", "create_branch", "create_commit", "create_pull_request"],
        ),
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_ScriptedGateway(),
        store=store,
        notifiers=[_SpyNotifier()],
        connectors=connectors,
        approver=ChannelApprover(_SilentFacade(), timeout_seconds=0.05, poll_seconds=0.01),
    )
    report = await agent.handle(_incident(incident_id="ia:2", fingerprint="fp-ia2"))
    assert report.status == "pr_pending_approval"
    assert _SpyNotifier.review_requests == 0


async def test_agent_fix_unavailable_without_git_connector(tmp_path):
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(gateway=_ScriptedGateway(), store=store, notifiers=[], connectors=connectors)
    report = await agent.handle(_incident(incident_id="nogit:1", fingerprint="fp-nogit"))
    assert report.status == "fix_unavailable"
    assert report.fix is not None
    assert report.fix.summary == "Code snippet unavailable; fix not generated"


async def test_agent_learning_loop_replays_accepted_fix(tmp_path):
    merged = _FakeMCP(
        "github_mcp",
        "git",
        ["get_file_contents", "create_branch", "create_commit", "create_pull_request", "get_pull_request"],
        pull_state={"state": "closed", "merged": True},
    )
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": merged,
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_ScriptedGateway(),
        store=store,
        notifiers=[],
        connectors=connectors,
        auto_pr=True,
    )

    first = await agent.handle(_incident(incident_id="learn:1", fingerprint="fp-learn"))
    assert first.status == "pr_opened"

    updates = await agent.poll_pull_requests()
    assert updates == [
        {
            "incident_id": "learn:1",
            "repository": "payments",
            "url": "https://github.com/payments/payments/pull/1",
            "state": "merged",
        }
    ]

    recurring = await agent.handle(_incident(incident_id="learn:2", fingerprint="fp-learn"))
    assert recurring.status == "already_fixed"
    assert recurring.fix is not None
    assert recurring.fix.summary == "guard the provider"
    assert recurring.pull_request is not None
    assert recurring.pull_request.state == "merged"


async def test_agent_poll_returns_empty_without_git_connector(tmp_path):
    store = Store(tmp_path / "test.db")
    agent = Agent(gateway=LLMGateway([], timeout_seconds=5), store=store, notifiers=[])
    assert await agent.poll_pull_requests() == []


async def test_agent_validates_fix_against_materialized_checkout(tmp_path):
    github = _FakeMCP(
        "github_mcp",
        "git",
        ["get_file_contents", "create_branch", "create_commit", "create_pull_request"],
    )
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": github,
    }

    async def always_pass(command: list[str], cwd) -> CommandResult:
        return CommandResult(0, "")

    store = Store(tmp_path / "test.db")
    validator = StaticValidator(commands={".py": ["check", "{file}"]}, executor=always_pass)
    agent = Agent(
        gateway=_ScriptedGateway(),
        store=store,
        notifiers=[],
        connectors=connectors,
        auto_pr=True,
        static_validator=validator,
    )
    report = await agent.handle(_incident(incident_id="checkout:1", fingerprint="fp-checkout"))
    assert report.status == "pr_opened"
    assert report.validation is not None
    assert report.validation.checks[0]["name"] == "lint:src/svc.py"
    assert report.validation.checks[0]["status"] == "passed"


class _RecordingScriptedGateway(_ScriptedGateway):
    """Scripted gateway that records the prompts it received."""

    fix_prompt = ""
    analysis_prompt = ""
    plan_prompt = ""

    async def complete_json(self, task: str, messages: list[dict[str, str]]) -> dict:
        user = messages[-1]["content"] if messages else ""
        if "Generate a minimal fix" in user:
            _RecordingScriptedGateway.fix_prompt = user
        if "Determine the root cause" in user:
            _RecordingScriptedGateway.analysis_prompt = user
        if "Plan the evidence collection" in user:
            _RecordingScriptedGateway.plan_prompt = user
        return await super().complete_json(task, messages)


async def test_agent_reinvestigation_feeds_rejected_fix_into_next_attempt(tmp_path):
    github = _FakeMCP(
        "github_mcp",
        "git",
        ["get_file_contents", "create_branch", "create_commit", "create_pull_request", "get_pull_request"],
        pull_state={"state": "closed", "merged": False},
    )
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": github,
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_RecordingScriptedGateway(),
        store=store,
        notifiers=[],
        connectors=connectors,
        auto_pr=True,
    )

    first = await agent.handle(_incident(incident_id="rej:1", fingerprint="fp-rej-loop"))
    assert first.status == "pr_opened"

    updates = await agent.poll_pull_requests()
    assert updates == [
        {
            "incident_id": "rej:1",
            "repository": "payments",
            "url": "https://github.com/payments/payments/pull/1",
            "state": "closed",
        }
    ]
    assert store.has_rejections("fp-rej-loop") is True

    second = await agent.handle(_incident(incident_id="rej:2", fingerprint="fp-rej-loop"))
    assert second.status == "pr_opened"
    assert "PREVIOUSLY REJECTED FIXES" in _RecordingScriptedGateway.fix_prompt
    assert "Do not repeat the rejected approach" in _RecordingScriptedGateway.fix_prompt
    assert "guard the provider" in _RecordingScriptedGateway.fix_prompt
    assert "KNOWN HISTORY FROM PREVIOUS ATTEMPTS" in _RecordingScriptedGateway.analysis_prompt
    assert "rejected attempt" in _RecordingScriptedGateway.analysis_prompt


async def test_agent_merged_fix_biases_later_evidence_plans(tmp_path):
    github = _FakeMCP(
        "github_mcp",
        "git",
        ["get_file_contents", "create_branch", "create_commit", "create_pull_request", "get_pull_request"],
        pull_state={"state": "closed", "merged": True},
    )
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": github,
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_RecordingScriptedGateway(),
        store=store,
        notifiers=[],
        connectors=connectors,
        auto_pr=True,
    )

    first = await agent.handle(_incident(incident_id="learn:1", fingerprint="fp-learn"))
    assert first.status == "pr_opened"
    _RecordingScriptedGateway.plan_prompt = ""
    assert await agent.poll_pull_requests()

    await agent.handle(_incident(incident_id="fresh:1", fingerprint="fp-fresh"))
    plan = _RecordingScriptedGateway.plan_prompt
    assert "PREVIOUSLY SUCCESSFUL EVIDENCE" in plan
    assert "coralogix_mcp/query_logs" in plan


class _DiscoveryGateway(_ScriptedGateway):
    """Analyzer that omits the repository, forcing discovery to fill it."""

    analysis_prompt = ""

    async def complete_json(self, task: str, messages: list[dict[str, str]]) -> dict:
        user = messages[-1]["content"] if messages else ""
        if "Determine the root cause" in user:
            _DiscoveryGateway.analysis_prompt = user
            return {
                "hypothesis": "unchecked null provider",
                "confidence": 0.9,
                "repository": "unknown",
                "file_path": "src/svc.py",
                "function": "process",
                "explanation": "log spike after deploy",
                "evidence_refs": ["query_logs"],
            }
        return await super().complete_json(task, messages)


async def test_agent_discovers_repository_and_feeds_the_analyzer_prompt(tmp_path):
    github = _FakeMCP(
        "github_mcp",
        "git",
        ["get_file_contents", "create_branch", "create_commit", "create_pull_request"],
        repositories=[{"full_name": "acme/payments-api"}],
    )
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": github,
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_DiscoveryGateway(),
        store=store,
        notifiers=[],
        connectors=connectors,
    )
    incident = _incident(incident_id="discover:1", fingerprint="fp-discover")
    incident.raw = {"service": "payments-api"}

    report = await agent.handle(incident)

    assert report.root_cause is not None
    assert report.root_cause.location.repository == "acme/payments-api"
    assert "REPOSITORY DISCOVERY HINT" in _DiscoveryGateway.analysis_prompt
    assert "acme/payments-api" in _DiscoveryGateway.analysis_prompt


class _LowConfidenceGateway(_ScriptedGateway):
    async def complete_json(self, task: str, messages: list[dict[str, str]]) -> dict:
        user = messages[-1]["content"] if messages else ""
        if "Determine the root cause" in user:
            return {
                "hypothesis": "possible null provider",
                "confidence": 0.2,
                "repository": "payments",
                "file_path": "src/svc.py",
                "function": "process",
                "explanation": "weak signal",
            }
        return await super().complete_json(task, messages)


async def test_agent_does_not_fix_low_confidence_root_causes(tmp_path):
    connectors = {
        "coralogix_mcp": _FakeMCP("coralogix_mcp", "observability", ["query_logs"]),
        "github_mcp": _FakeMCP(
            "github_mcp",
            "git",
            ["get_file_contents", "create_branch", "create_commit", "create_pull_request"],
        ),
    }
    store = Store(tmp_path / "test.db")
    agent = Agent(
        gateway=_LowConfidenceGateway(),
        store=store,
        notifiers=[],
        connectors=connectors,
        auto_pr=True,
    )

    report = await agent.handle(_incident(incident_id="weak:1", fingerprint="fp-weak"))

    assert report.status == "low_confidence"
    assert report.fix is None
    assert report.pull_request is None


async def test_agent_short_circuits_duplicates(agent):
    first = await agent.handle(_incident())
    assert first.status == "no_evidence"
    second = await agent.handle(_incident())
    assert second.status == "duplicate"


async def test_agent_dedupes_same_fingerprint_from_a_different_source(agent):
    first = await agent.handle(_incident(incident_id="sentry:errors:1", fingerprint="fp-cross"))
    assert first.status == "no_evidence"

    repeated = _incident(incident_id="coralogix:logs:1", fingerprint="fp-cross")
    repeated.occurrences = 4
    second = await agent.handle(repeated)

    assert second.status == "duplicate"
    assert second.incident.id == "sentry:errors:1"
    assert second.incident.occurrences == 5
    assert agent.store.get_incident("coralogix:logs:1") is None


async def test_agent_upserts_occurrence_counts(agent):
    one = _incident()
    agent.store.upsert_incident(one)
    repeat = _incident()
    repeat.occurrences = 5
    merged = agent.store.upsert_incident(repeat)
    assert merged.occurrences == 6