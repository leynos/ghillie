"""Decode the catalogue upload before invoking the estate port."""

import asyncio
import typing as typ

from ghillie import telemetry
from ghillie.catalogue.loader import parse_catalogue_text
from ghillie.catalogue.validation import CatalogueValidationError
from ghillie.estate.models import CatalogueImportRequest, validate_estate_key_reference
from ghillie.estate.observability import (
    MutationOutcome,
    MutationRecorder,
    failure_details,
)
from ghillie.estate.translation import catalogue_rejected

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ghillie.api.estate.schemas import ImportCatalogueRequest
    from ghillie.catalogue.models import Catalogue


async def decode_import(
    estate_key: str,
    body: ImportCatalogueRequest,
    *,
    dry_run: bool,
    parser: cabc.Callable[[str], Catalogue] = parse_catalogue_text,
) -> CatalogueImportRequest:
    """Record only pre-dispatch failures so D21 holds for every attempt."""
    recorder = MutationRecorder()
    mutation = recorder.begin_mutation(
        operation="estate.import",
        estate_key=estate_key,
        commit_sha=body.commit_sha,
        dry_run=dry_run,
    )
    try:
        validate_estate_key_reference(estate_key)
        try:
            with telemetry.span("estate.parse_catalogue"):
                catalogue = await asyncio.to_thread(parser, body.catalogue_yaml)
        except CatalogueValidationError as exc:
            raise catalogue_rejected(exc) from exc
    except (Exception, asyncio.CancelledError) as exc:
        outcome = (
            MutationOutcome.CANCELLED
            if isinstance(exc, asyncio.CancelledError)
            else MutationOutcome.FAILED
        )
        recorder.record_mutation(
            mutation, outcome=outcome, details=failure_details(exc)
        )
        raise
    return CatalogueImportRequest(catalogue, body.commit_sha, body.estate_name, dry_run)
