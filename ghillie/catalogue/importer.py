"""Catalogue importer and reconciler.

Usage
-----
Import a catalogue file asynchronously::

    from pathlib import Path
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from ghillie.catalogue import CatalogueImporter, init_catalogue_storage

    engine = create_async_engine("sqlite+aiosqlite:///catalogue.db")
    await init_catalogue_storage(engine)
    importer = CatalogueImporter(async_sessionmaker(engine, expire_on_commit=False))
    await importer.import_path(
        Path("examples/wildside-catalogue.yaml"), commit_sha="abc123"
    )

Run the same import synchronously (CLI / worker startup)::

    importer.run_sync(Path("examples/wildside-catalogue.yaml"), commit_sha="abc123")

The importer:

    * wraps each reconciliation in a **single transaction** to avoid partial writes;
    * is **idempotent per estate + commit_sha**; repeated imports of the same
      commit for the same estate are skipped; and
    * prunes components and edges only within the current estate, and prunes
      repositories only when they are unused across *all* estates.
"""

from .import_actor import import_catalogue_job
from .import_service import CatalogueImporter, SessionFactory, build_importer_from_url
from .reconciliation import CatalogueImportResult

__all__ = [
    "CatalogueImportResult",
    "CatalogueImporter",
    "SessionFactory",
    "build_importer_from_url",
    "import_catalogue_job",
]
