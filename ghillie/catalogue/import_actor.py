"""Configure the Dramatiq broker and cache importers for worker jobs.

Worker jobs resolve a cached CatalogueImporter from import_service and pass
the path and revision to its synchronous entry point. Keep broker setup here
so that reconciliation can run without an actor or a worker process.

The catalogue watcher enqueues import_catalogue_job. Without a configured
broker, registration fails unless pytest is detected or local stub use is
explicitly enabled with GHILLIE_ALLOW_STUB_BROKER.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import dramatiq
from dramatiq.brokers.stub import StubBroker

from .import_service import CatalogueImporter, build_importer_from_url

_IMPORTER_CACHE: dict[tuple[str, str, str | None], CatalogueImporter] = {}


try:  # pragma: no cover - exercised in tests and CLI usage
    _current_broker = dramatiq.get_broker()
except ModuleNotFoundError:
    _current_broker = None

if _current_broker is None:
    allow_stub = os.environ.get("GHILLIE_ALLOW_STUB_BROKER", "")
    running_tests = "pytest" in sys.modules or any(
        key in os.environ
        for key in ["PYTEST_CURRENT_TEST", "PYTEST_XDIST_WORKER", "PYTEST_ADDOPTS"]
    )
    if allow_stub.lower() in {"1", "true", "yes"} or running_tests:
        dramatiq.set_broker(StubBroker())
    else:  # pragma: no cover - guard for prod misconfigurations
        message = (
            "No Dramatiq broker configured. Set GHILLIE_ALLOW_STUB_BROKER=1 for "
            "local/test runs or configure a real broker."
        )
        raise RuntimeError(message)


@dramatiq.actor
def import_catalogue_job(
    catalogue_path: str,
    database_url: str,
    *,
    commit_sha: str | None = None,
    estate: tuple[str, str | None] | None = None,
) -> None:
    """Dramatiq actor for asynchronous catalogue reconciliation.

    Parameters
    ----------
    catalogue_path:
        Absolute path to the catalogue file to import.
    database_url:
        SQLAlchemy URL for the catalogue database.
    commit_sha:
        Optional commit SHA used for idempotency.
    estate:
        Tuple of (estate_key, estate_name) to scope the import.

    Notes
    -----
    Intended for use by background workers; delegates to
    :func:`build_importer_from_url` which must run in synchronous contexts.

    """
    estate_key, estate_name = estate or ("default", None)
    cache_key = (database_url, estate_key, estate_name)
    importer = _IMPORTER_CACHE.get(cache_key)
    if importer is None:
        importer = build_importer_from_url(
            database_url, estate_key=estate_key, estate_name=estate_name
        )
        _IMPORTER_CACHE[cache_key] = importer
    importer.run_sync(Path(catalogue_path), commit_sha=commit_sha)
