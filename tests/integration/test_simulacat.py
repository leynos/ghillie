"""Exercise Ghillie's real activity queries against a seeded loopback server."""

from __future__ import annotations

import datetime as dt
import importlib
import os
from pathlib import Path

import pytest

from ghillie.github.client import GitHubGraphQLClient, GitHubGraphQLConfig
from ghillie.registry.models import RepositoryInfo

_DUMMY_VALUE = "fixture"
_SINCE = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
_REPO = RepositoryInfo(
    id="demo",
    owner="acme",
    name="demo",
    default_branch="main",
    ingestion_enabled=True,
    documentation_paths=("docs",),
    estate_id=None,
)


def _seed() -> dict[str, object]:
    """Put the cutoff first in storage and the oldest live issue on page two."""
    coords = {"owner": _REPO.owner, "repo": _REPO.name}
    recent = (_SINCE + dt.timedelta(days=1)).isoformat()
    return {
        "organizations": [{"login": _REPO.owner}],
        "repositories": [{"owner": _REPO.owner, "name": _REPO.name}],
        "branches": [{**coords, "name": "main"}],
        "refs": [{**coords, "qualifiedName": "main", "object": {"sha": "tip"}}],
        "commits": [
            {
                **coords,
                "sha": "tip",
                "parents": [{"sha": "guide"}],
                "commit": {"committer": {"date": recent}},
                "files": [{"filename": "docs-old/guide.md"}],
            },
            {
                **coords,
                "sha": "guide",
                "commit": {"committer": {"date": recent}},
                "files": [{"filename": "docs/guide.md"}],
            },
        ],
        "issues": [
            {
                **coords,
                "id": offset + 1,
                "number": offset + 1,
                "title": f"Issue {offset}",
                "updated_at": (_SINCE + dt.timedelta(seconds=offset)).isoformat(),
            }
            for offset in range(102)
        ],
        "pullRequests": [
            {
                **coords,
                "id": 103,
                "number": 103,
                "title": "Update guide",
                "user": {"login": "ada"},
                "labels": [{"name": "docs"}],
                "updated_at": recent,
                "draft": True,
                "base": {"ref": "main", "sha": "tip"},
                "head": {"ref": "work", "sha": "guide"},
            }
        ],
    }


async def _check_issues(client: GitHubGraphQLClient) -> None:
    """Replay the page boundary and exclude the exact watermark."""
    issues = [item async for item in client.iter_issues(_REPO, since=_SINCE)]
    assert [item.source_event_id for item in issues] == [
        str(number) for number in range(102, 1, -1)
    ]
    replay = [
        item
        async for item in client.iter_issues(
            _REPO, since=_SINCE, after=issues[-2].cursor
        )
    ]
    assert replay == issues[-1:]


@pytest.mark.asyncio
async def test_github_activity_connections() -> None:
    """Read all four streams without contacting GitHub or mocking HTTP."""
    entrypoint = os.environ.get("GHILLIE_SIMULACAT_CORE")
    if not entrypoint:
        pytest.skip("Set GHILLIE_SIMULACAT_CORE to a built bin/seeded.cjs")
    runner = importlib.import_module("simulacat.orchestration")
    with runner.seeded_graphql(_seed(), Path(entrypoint)) as endpoint:
        config = GitHubGraphQLConfig(token=_DUMMY_VALUE, endpoint=endpoint)
        client = GitHubGraphQLClient(config)
        try:
            await _check_issues(client)
            pulls = [
                item async for item in client.iter_pull_requests(_REPO, since=_SINCE)
            ]
            commits = [item async for item in client.iter_commits(_REPO, since=_SINCE)]
            docs = [
                item
                async for item in client.iter_doc_changes(
                    _REPO, since=_SINCE, documentation_paths=_REPO.documentation_paths
                )
            ]
        finally:
            await client.aclose()
    assert [item.source_event_id for item in pulls] == ["103"]
    assert pulls[0].payload["author_login"] == "ada"
    assert pulls[0].payload["labels"] == ["docs"]
    assert pulls[0].payload["is_draft"] is True
    assert [item.source_event_id for item in commits] == ["tip", "guide"]
    assert [item.source_event_id for item in docs] == ["guide:docs"]
