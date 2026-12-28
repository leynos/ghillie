"""Exercise Ghillie's real activity queries against a seeded loopback server."""

from __future__ import annotations

import datetime as dt
import importlib
import os
import typing as typ
from pathlib import Path

import pytest
import pytest_asyncio

from ghillie.bronze import RawEvent
from ghillie.github import (
    GitHubIngestionConfig,
    GitHubIngestionResult,
    GitHubIngestionWorker,
    ingestion,
)
from ghillie.github.client import GitHubGraphQLClient, GitHubGraphQLConfig
from ghillie.registry.models import RepositoryInfo
from tests.unit.estate_test_helpers import (
    build_registry,
    build_service,
    catalogue_document,
    count_rows,
    import_catalogue,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from ghillie.estate.service import EstateManagementService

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


def _seed(issue_count: int) -> dict[str, object]:
    """Put the cutoff first in storage to expose incorrect ordering."""
    coords = {"owner": _REPO.owner, "repo": _REPO.name}
    recent = (_SINCE + dt.timedelta(days=1)).isoformat()
    return {
        "organizations": [{"login": _REPO.owner}],
        "users": [{"login": "ada", "organizations": []}],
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
            for offset in range(issue_count)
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


def _run_time() -> dt.datetime:
    """Place the first worker watermark at the seed's exact boundary."""
    return _SINCE + dt.timedelta(days=2)


@pytest_asyncio.fixture
async def activity_client(
    request: pytest.FixtureRequest,
) -> cabc.AsyncIterator[GitHubGraphQLClient]:
    """Own a real loopback client and listener for each scenario."""
    entrypoint = os.environ.get("GHILLIE_SIMULACAT_CORE")
    if not entrypoint:
        pytest.skip("Set GHILLIE_SIMULACAT_CORE to a built bin/seeded.cjs")
    runner = importlib.import_module("simulacat.orchestration")
    with runner.seeded_graphql(_seed(request.param), Path(entrypoint)) as endpoint:
        config = GitHubGraphQLConfig(token=_DUMMY_VALUE, endpoint=endpoint)
        client = GitHubGraphQLClient(config)
        try:
            yield client
        finally:
            await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("activity_client", [102], indirect=True)
async def test_github_activity_connections(
    activity_client: GitHubGraphQLClient,
) -> None:
    """Read all four streams without contacting GitHub or mocking HTTP."""
    client = activity_client
    await _check_issues(client)
    pulls = [item async for item in client.iter_pull_requests(_REPO, since=_SINCE)]
    commits = [item async for item in client.iter_commits(_REPO, since=_SINCE)]
    docs = [
        item
        async for item in client.iter_doc_changes(
            _REPO, since=_SINCE, documentation_paths=_REPO.documentation_paths
        )
    ]
    assert [item.source_event_id for item in pulls] == ["103"]
    assert pulls[0].payload["author_login"] == "ada"
    assert pulls[0].payload["labels"] == ["docs"]
    assert pulls[0].payload["is_draft"] is True
    assert [item.source_event_id for item in commits] == ["tip", "guide"]
    assert [item.source_event_id for item in docs] == ["guide:docs"]


@pytest.mark.asyncio
@pytest.mark.parametrize("activity_client", [2], indirect=True)
async def test_catalogue_sync_drives_incremental_ingestion(
    session_factory: async_sessionmaker[AsyncSession],
    activity_client: GitHubGraphQLClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Import twice, collect activity once and preserve a manual opt-out."""
    monkeypatch.setattr(ingestion, "utcnow", _run_time)
    registry = build_registry(session_factory)
    service = build_service(session_factory, registry)
    await _revise_catalogue(service)
    repo = await registry.get_repository_by_slug(_REPO.slug)
    assert repo is not None
    assert repo.documentation_paths == ("docs",)
    await _check_persisted_activity(session_factory, activity_client, repo)

    await service.set_ingestion(repo.owner, repo.name, enabled=False)
    preserved = await service.sync_registry("demo", dry_run=False)
    assert preserved.repositories_left_disabled == (repo.slug,)
    disabled = await registry.get_repository_by_slug(repo.slug)
    assert disabled is not None
    assert not disabled.ingestion_enabled


async def _revise_catalogue(service: EstateManagementService) -> None:
    """Add a documentation path to an existing repository in a second revision."""
    document = catalogue_document(repo_owner=_REPO.owner, repo_name=_REPO.name)
    await import_catalogue(service, catalogue_yaml=document)
    created = await service.sync_registry("demo", dry_run=False)
    assert created.repositories_created == 1
    revised = document.rstrip() + "\n          documentation_paths: [docs]\n"
    updated = await import_catalogue(service, catalogue_yaml=revised, commit_sha="c2")
    assert updated.repositories.updated == 1
    synced = await service.sync_registry("demo", dry_run=False)
    assert synced.repositories_updated == 1


async def _check_persisted_activity(
    session_factory: async_sessionmaker[AsyncSession],
    activity_client: GitHubGraphQLClient,
    repo: RepositoryInfo,
) -> None:
    """Verify Bronze persists all streams and a second poll adds no rows."""
    worker = GitHubIngestionWorker(
        session_factory,
        activity_client,
        config=GitHubIngestionConfig(
            initial_lookback=dt.timedelta(days=2),
            overlap=dt.timedelta(0),
            catalogue_session_factory=session_factory,
        ),
    )
    first = await worker.ingest_repository(repo)
    assert first == GitHubIngestionResult(
        repo_slug=repo.slug,
        commits_ingested=2,
        pull_requests_ingested=1,
        issues_ingested=1,
        doc_changes_ingested=1,
    )
    assert await worker.ingest_repository(repo) == GitHubIngestionResult(
        repo_slug=repo.slug
    )
    assert await count_rows(session_factory, RawEvent) == 5
