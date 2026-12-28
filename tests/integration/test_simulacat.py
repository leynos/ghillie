"""Validate activity ingestion and catalogue sync against pinned Simulacat.

The activity scenario checks pagination, cursor replay, watermarks, pull
metadata, default-branch ancestry and documentation paths. The catalogue
scenario checks incremental Bronze writes and preservation of manual opt-outs.
Both exercise the ``ghillie.github`` GraphQL client and ingestion worker with
``ghillie.bronze`` and ``tests.unit.estate_test_helpers``. CI builds the pinned
Simulacat revisions in ``.github/workflows/ci.yml`` for the loopback server.
"""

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


def _seed_commits(coords: dict[str, str], recent: str) -> list[dict[str, object]]:
    """Include default-branch history, an exact cutoff and a side-branch orphan."""
    return [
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
            "parents": [{"sha": "boundary"}],
            "commit": {"committer": {"date": recent}},
            "files": [{"filename": "docs/guide.md"}],
        },
        {
            **coords,
            "sha": "boundary",
            "commit": {"committer": {"date": _SINCE.isoformat()}},
            "files": [{"filename": "docs/boundary.md"}],
        },
        {
            **coords,
            "sha": "orphan",
            "commit": {
                "committer": {"date": (_SINCE + dt.timedelta(days=2)).isoformat()}
            },
            "files": [{"filename": "docs/orphan.md"}],
        },
    ]


def _seed_pull_requests(coords: dict[str, str], recent: str) -> list[dict[str, object]]:
    """Include draft, non-draft and exact-watermark pull requests."""
    return [
        {
            **coords,
            "id": 102,
            "number": 102,
            "title": "Old guide",
            "updated_at": _SINCE.isoformat(),
            "draft": False,
            "base": {"ref": "main", "sha": "tip"},
            "head": {"ref": "old", "sha": "boundary"},
        },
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
        },
        {
            **coords,
            "id": 104,
            "number": 104,
            "title": "Review guide",
            "updated_at": (_SINCE + dt.timedelta(days=1, hours=1)).isoformat(),
            "draft": False,
            "base": {"ref": "main", "sha": "tip"},
            "head": {"ref": "review", "sha": "guide"},
        },
    ]


def _seed(issue_count: int) -> dict[str, object]:
    """Put cutoffs and an orphan in storage to expose incorrect filtering."""
    coords = {"owner": _REPO.owner, "repo": _REPO.name}
    recent = (_SINCE + dt.timedelta(days=1)).isoformat()
    return {
        "organizations": [{"login": _REPO.owner}],
        "users": [{"login": "ada", "organizations": []}],
        "repositories": [{"owner": _REPO.owner, "name": _REPO.name}],
        "branches": [{**coords, "name": "main"}, {**coords, "name": "side"}],
        "refs": [
            {**coords, "qualifiedName": "main", "object": {"sha": "tip"}},
            {**coords, "qualifiedName": "side", "object": {"sha": "orphan"}},
        ],
        "commits": _seed_commits(coords, recent),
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
        "pullRequests": _seed_pull_requests(coords, recent),
    }


async def _check_issues(client: GitHubGraphQLClient) -> None:
    """Replay the page boundary and exclude the exact watermark."""
    issues = [item async for item in client.iter_issues(_REPO, since=_SINCE)]
    assert [item.source_event_id for item in issues] == [
        str(number) for number in range(102, 1, -1)
    ], "Paging must return every eligible issue in descending order"
    replay = [
        item
        async for item in client.iter_issues(
            _REPO, since=_SINCE, after=issues[-2].cursor
        )
    ]
    assert replay == issues[-1:], (
        "Resuming at the page boundary must return only the last issue"
    )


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
    assert [item.source_event_id for item in pulls] == ["104", "103"], (
        "Only pull requests newer than the watermark should be present"
    )
    assert pulls[0].payload["is_draft"] is False, (
        "The newest pull request is ready for review"
    )
    assert pulls[1].payload["author_login"] == "ada", (
        "The simulator must preserve the draft author"
    )
    assert pulls[1].payload["labels"] == ["docs"], (
        "The draft must retain its documentation label"
    )
    assert pulls[1].payload["is_draft"] is True, (
        "The older pull request must remain a draft"
    )
    assert [item.source_event_id for item in commits] == ["tip", "guide"], (
        "Only recent ancestors of the default branch qualify"
    )
    assert [item.source_event_id for item in docs] == ["guide:docs"], (
        "Only the recent documentation commit should produce a change"
    )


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
    assert repo is not None, "The imported repository must be visible"
    assert repo.documentation_paths == ("docs",), (
        "The catalogue must retain its documentation path"
    )
    await _check_persisted_activity(session_factory, activity_client, repo)

    await service.set_ingestion(repo.owner, repo.name, enabled=False)
    preserved = await service.sync_registry("demo", dry_run=False)
    assert preserved.repositories_left_disabled == (repo.slug,), (
        "Sync must report the operator-disabled repository"
    )
    disabled = await registry.get_repository_by_slug(repo.slug)
    assert disabled is not None, "The disabled repository must still exist"
    assert not disabled.ingestion_enabled, "Sync must preserve the operator's decision"


async def _revise_catalogue(service: EstateManagementService) -> None:
    """Add a documentation path to an existing repository in a second revision."""
    document = catalogue_document(repo_owner=_REPO.owner, repo_name=_REPO.name)
    await import_catalogue(service, catalogue_yaml=document)
    created = await service.sync_registry("demo", dry_run=False)
    assert created.repositories_created == 1, (
        "The first sync must create exactly one repository"
    )
    revised = document.rstrip() + "\n          documentation_paths: [docs]\n"
    updated = await import_catalogue(service, catalogue_yaml=revised, commit_sha="c2")
    assert updated.repositories.updated == 1, (
        "Reimport must update the existing catalogue entry"
    )
    synced = await service.sync_registry("demo", dry_run=False)
    assert synced.repositories_updated == 1, (
        "Sync must update that repository without duplicating it"
    )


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
        pull_requests_ingested=2,
        issues_ingested=1,
        doc_changes_ingested=1,
    ), "First ingestion must count the eligible events by stream"
    assert await worker.ingest_repository(repo) == GitHubIngestionResult(
        repo_slug=repo.slug
    ), "The exact watermark must exclude every previously ingested event"
    assert await count_rows(session_factory, RawEvent) == 6, (
        "The second ingestion must preserve the six Bronze rows"
    )
