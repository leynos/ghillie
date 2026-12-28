"""Provide isolated SQLite sessions and row counts for catalogue import tests.

Register session_factory in each consuming module to exercise the importer
independently of the worker backend selected for other application tests.
"""

import asyncio
import typing as typ

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from ghillie.catalogue import (
    ComponentEdgeRecord,
    ComponentRecord,
    ProjectRecord,
    RepositoryRecord,
    init_catalogue_storage,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def session_factory(tmp_path: Path) -> typ.Iterator[async_sessionmaker[AsyncSession]]:
    """Provide an async session factory bound to a temporary SQLite DB."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'catalogue.db'}")
    asyncio.run(init_catalogue_storage(engine))
    factory = async_sessionmaker(engine, expire_on_commit=False)

    yield factory

    asyncio.run(engine.dispose())


def count_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[int, int, int, int]:
    """Return the row counts for projects, components, edges and repositories."""

    async def _inner() -> tuple[int, int, int, int]:
        """Count the catalogue rows in a fresh session."""
        async with session_factory() as session:
            projects = (await session.scalars(select(ProjectRecord))).all()
            components = (await session.scalars(select(ComponentRecord))).all()
            edges = (await session.scalars(select(ComponentEdgeRecord))).all()
            repos = (await session.scalars(select(RepositoryRecord))).all()
            return len(projects), len(components), len(edges), len(repos)

    return asyncio.run(_inner())
