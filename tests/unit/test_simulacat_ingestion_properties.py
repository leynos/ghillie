"""Check ingestion invariants across generated activity and catalogue states.

The GraphQL property drives the production client through an HTTP transport
that pages generated issues. The Bronze and registry properties drive their
production services through fresh SQLite databases, avoiding simulator startup
for every Hypothesis example while retaining the integration smoke test.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import json
import secrets
from http import HTTPStatus
from unittest import mock

import httpx
from hypothesis import example, given, settings
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ghillie.bronze import RawEvent, init_bronze_storage
from ghillie.catalogue import init_catalogue_storage
from ghillie.github import GitHubIngestionConfig, GitHubIngestionWorker, ingestion
from ghillie.github.client import GitHubGraphQLClient, GitHubGraphQLConfig
from ghillie.registry.models import RepositoryInfo
from ghillie.silver import init_silver_storage
from tests.unit.estate_test_helpers import (
    build_registry,
    build_service,
    catalogue_document,
    import_catalogue,
)
from tests.unit.github_ingestion_test_helpers import (
    EventSpec,
    FakeGitHubClient,
    make_event,
)

_BASE_TIME = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
_TOKEN = secrets.token_hex(8)
_REPO = RepositoryInfo(
    id="property-repo",
    owner="acme",
    name="demo",
    default_branch="main",
    ingestion_enabled=True,
    documentation_paths=("docs",),
    estate_id=None,
)


def _issue_page_response(
    request: httpx.Request, *, nodes: list[dict[str, object]], page_size: int
) -> httpx.Response:
    """Return the requested slice with stable cursors over sorted nodes."""
    variables = json.loads(request.content)["variables"]
    after = variables["after"]
    start = int(after) + 1 if after is not None else 0
    page = nodes[start : start + page_size]
    edges = [
        {"cursor": str(start + offset), "node": node}
        for offset, node in enumerate(page)
    ]
    return httpx.Response(
        HTTPStatus.OK,
        json={
            "data": {
                "repository": {
                    "issues": {
                        "edges": edges,
                        "pageInfo": {
                            "hasNextPage": start + len(page) < len(nodes),
                            "endCursor": edges[-1]["cursor"] if edges else None,
                        },
                    }
                }
            }
        },
    )


async def _check_issue_pages(
    count: int, cutoff: int, page_size: int, replay_offset: int
) -> None:
    """Compare every page and resumed suffix with a simple timestamp model."""
    nodes: list[dict[str, object]] = [
        {
            "databaseId": index + 1,
            "number": index + 1,
            "title": f"Issue {index}",
            "updatedAt": (_BASE_TIME + dt.timedelta(seconds=index)).isoformat(),
            "state": "OPEN",
        }
        for index in range(count - 1, -1, -1)
    ]

    since = _BASE_TIME + dt.timedelta(seconds=cutoff)
    respond = functools.partial(_issue_page_response, nodes=nodes, page_size=page_size)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = GitHubGraphQLClient(
            GitHubGraphQLConfig(token=_TOKEN, endpoint="https://example.test/graphql"),
            http_client=transport,
        )
        events = [event async for event in client.iter_issues(_REPO, since=since)]
        expected = [str(index + 1) for index in range(count - 1, cutoff, -1)]
        assert [event.source_event_id for event in events] == expected, (
            "Paging must select exactly the issues newer than the watermark"
        )
        assert [event.occurred_at for event in events] == sorted(
            (event.occurred_at for event in events), reverse=True
        ), "Events must arrive newest first"
        resume_at = replay_offset % (len(events) + 1)
        after = events[resume_at - 1].cursor if resume_at else None
        resumed = [
            event async for event in client.iter_issues(_REPO, since=since, after=after)
        ]
        assert resumed == events[resume_at:], (
            "The cursor must resume at the expected suffix"
        )


@settings(max_examples=35, deadline=None)
@given(
    count=st.integers(min_value=0, max_value=250),
    cutoff=st.integers(min_value=-1, max_value=250),
    page_size=st.integers(min_value=1, max_value=110),
    replay_offset=st.integers(min_value=0, max_value=250),
)
def test_issue_pages_exclude_watermark_and_replay_suffix(
    count: int, cutoff: int, page_size: int, replay_offset: int
) -> None:
    """Generated page boundaries preserve order, cutoffs and cursor suffixes."""
    asyncio.run(_check_issue_pages(count, cutoff, page_size, replay_offset))


async def _check_bronze_replay(ids: set[int], age_minutes: int) -> None:
    """Ingest a generated source set twice through the real Bronze worker."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        await init_bronze_storage(engine)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        now = _BASE_TIME + dt.timedelta(days=2)
        occurred_at = now - dt.timedelta(minutes=age_minutes)
        issues = [
            make_event(
                occurred_at,
                EventSpec(
                    event_type="github.issue",
                    source_event_id=str(index),
                    payload={
                        "id": index,
                        "number": index,
                        "title": f"Issue {index}",
                        "repo_owner": _REPO.owner,
                        "repo_name": _REPO.name,
                    },
                ),
            )
            for index in sorted(ids)
        ]
        client = FakeGitHubClient(
            commits=[], pull_requests=[], issues=issues, doc_changes=[]
        )
        worker = GitHubIngestionWorker(
            factory,
            client,
            config=GitHubIngestionConfig(
                initial_lookback=dt.timedelta(days=1), overlap=dt.timedelta(minutes=5)
            ),
        )
        with mock.patch.object(ingestion, "utcnow", return_value=now):
            first = await worker.ingest_repository(_REPO)
            rows = select(RawEvent.id, RawEvent.source_event_id).order_by(RawEvent.id)
            async with factory() as session:
                before = (await session.execute(rows)).all()
            second = await worker.ingest_repository(_REPO)
        assert first.issues_ingested == len(ids), (
            "The first poll must deliver every generated issue"
        )
        assert second.issues_ingested == len(ids), (
            "The overlap must redeliver every generated issue"
        )
        assert len(before) == len(ids), (
            "The initial write must persist each generated issue once"
        )
        assert {source_id for _, source_id in before} == {str(i) for i in ids}, (
            "Every stored source identifier must match a generated issue"
        )
        async with factory() as session:
            assert (await session.execute(rows)).all() == before, (
                "Replay must reuse the original Bronze row identifiers"
            )
    finally:
        await engine.dispose()


@settings(max_examples=12, deadline=None)
@example(ids={1, 2}, age_minutes=120)
@given(
    ids=st.sets(st.integers(min_value=1, max_value=30), max_size=8),
    age_minutes=st.integers(min_value=1, max_value=120),
)
def test_bronze_replay_writes_each_source_event_once(
    ids: set[int], age_minutes: int
) -> None:
    """Redeliver all issues in the overlap and retain their original Bronze IDs."""
    asyncio.run(_check_bronze_replay(ids, age_minutes))


async def _check_operator_toggles(revisions: list[tuple[bool, bool]]) -> None:
    """Resync varied catalogue revisions after each explicit operator toggle."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        await init_catalogue_storage(engine)
        await init_silver_storage(engine)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        registry = build_registry(factory)
        service = build_service(factory, registry)
        document = catalogue_document(repo_owner=_REPO.owner, repo_name=_REPO.name)
        await import_catalogue(service, catalogue_yaml=document)
        await service.sync_registry("demo", dry_run=False)
        for index, (enabled, has_docs) in enumerate(revisions, start=2):
            await service.set_ingestion(_REPO.owner, _REPO.name, enabled=enabled)
            revised = (
                document.rstrip() + "\n          documentation_paths: [docs]\n"
                if has_docs
                else document
            )
            await import_catalogue(
                service, catalogue_yaml=revised, commit_sha=f"c{index}"
            )
            await service.sync_registry("demo", dry_run=False)
            repo = await registry.get_repository_by_slug(_REPO.slug)
            assert repo is not None, (
                "Each revision must retain the registered repository"
            )
            assert repo.ingestion_enabled is enabled, (
                "Catalogue sync must preserve the last operator toggle"
            )
    finally:
        await engine.dispose()


@settings(max_examples=10, deadline=None)
@given(
    revisions=st.lists(st.tuples(st.booleans(), st.booleans()), min_size=1, max_size=4)
)
def test_catalogue_revisions_preserve_operator_toggles(
    revisions: list[tuple[bool, bool]],
) -> None:
    """Every resync preserves the last manual toggle, including an opt-out."""
    asyncio.run(_check_operator_toggles(revisions))
