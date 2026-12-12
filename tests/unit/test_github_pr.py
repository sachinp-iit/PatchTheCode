"""PR generation refuses to open a review with no committed change."""

import pytest

from patchthecode.domain.models import PullRequestData
from patchthecode.integrations.errors import PullRequestError
from patchthecode.integrations.github import GitHubClient


class _MCP:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def list_tools(self) -> list[dict]:
        return [
            {"name": name}
            for name in (
                "get_file_contents",
                "create_branch",
                "create_commit",
                "create_pull_request",
            )
        ]

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        self.calls.append((name, arguments or {}))
        if name == "get_file_contents":
            return {"content": "return None", "structured": {}}
        return {"content": "ok", "structured": {}}


def _data(diff: str, files: list[str]) -> PullRequestData:
    return PullRequestData(
        repository="acme/pay",
        title="fix",
        description="body",
        head_branch="patchthecode/1",
        base_branch="main",
        files=files,
        diff=diff,
    )


async def test_open_pull_request_rejects_a_diff_that_matches_no_file():
    mcp = _MCP()
    client = GitHubClient(mcp)
    diff = "--- a/src/other.py\n+++ b/src/other.py\n@@ -1 +1 @@\n-x\n+y\n"

    with pytest.raises(PullRequestError, match="no changes could be applied"):
        await client.open_pull_request(_data(diff, ["src/svc.py"]))

    assert all(
        name not in {"create_branch", "create_commit", "create_pull_request"}
        for name, _ in mcp.calls
    )


async def test_open_pull_request_rejects_when_no_files_are_listed():
    mcp = _MCP()
    client = GitHubClient(mcp)
    diff = "--- a/src/svc.py\n+++ b/src/svc.py\n@@ -1 +1 @@\n-x\n+y\n"

    with pytest.raises(PullRequestError):
        await client.open_pull_request(_data(diff, []))

    assert mcp.calls == []
