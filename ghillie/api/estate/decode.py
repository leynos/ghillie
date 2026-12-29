"""Decode the catalogue upload before invoking the estate port."""

import asyncio
import dataclasses
import typing as typ

from ghillie.catalogue.loader import parse_catalogue_text
from ghillie.catalogue.validation import CatalogueValidationError
from ghillie.estate.models import CatalogueImportRequest, validate_estate_key_reference
from ghillie.estate.observability import MutationRecorder, record_pre_dispatch_failure
from ghillie.estate.translation import catalogue_rejected
from ghillie.signals import sink

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from ghillie.api.estate.schemas import ImportCatalogueRequest
    from ghillie.catalogue.models import Catalogue


@dataclasses.dataclass(frozen=True, slots=True)
class DecodeDependencies:
    """Collaborators used to decode one import request.

    Parameters
    ----------
    recorder:
        Recorder for the D21 pre-dispatch attempt.
    parser:
        Catalogue parser run outside the event loop.

    """

    recorder: MutationRecorder
    parser: cabc.Callable[[str], Catalogue] = parse_catalogue_text


async def decode_import(
    estate_key: str,
    body: ImportCatalogueRequest,
    *,
    dry_run: bool,
    dependencies: DecodeDependencies | None = None,
) -> CatalogueImportRequest:
    """Decode a catalogue upload and record pre-dispatch failures.

    Parameters
    ----------
    estate_key:
        Key to validate before parsing. The service validates it again for
        direct callers that bypass HTTP.
    body:
        Parsed HTTP request body.
    dry_run:
        Whether the import should only preview changes.
    dependencies:
        Recorder and parser supplied by the HTTP resource. Direct callers may
        omit them to use the default recorder and catalogue parser.

    Returns
    -------
    CatalogueImportRequest
        Validated catalogue and elapsed decode interval for service dispatch.

    Raises
    ------
    InvalidEstateKeyError
        If the estate key is invalid.
    CatalogueRejectedError
        If catalogue validation fails; translated from
        ``CatalogueValidationError``.
    asyncio.CancelledError
        If decoding is cancelled. Cancellation propagates after one D21 line.

    """
    active = (
        dependencies
        if dependencies is not None
        else DecodeDependencies(MutationRecorder())
    )
    active_recorder = active.recorder
    mutation = active_recorder.begin_mutation(
        operation="estate.import",
        estate_key=estate_key,
        commit_sha=body.commit_sha,
        dry_run=dry_run,
    )
    try:
        validate_estate_key_reference(estate_key)
        try:
            with sink.get().span("estate.parse_catalogue"):
                catalogue = await asyncio.to_thread(active.parser, body.catalogue_yaml)
        except CatalogueValidationError as exc:
            raise catalogue_rejected(exc) from exc
    except (Exception, asyncio.CancelledError) as exc:
        record_pre_dispatch_failure(active_recorder, mutation, exc)
        raise
    return CatalogueImportRequest(
        catalogue,
        body.commit_sha,
        body.estate_name,
        dry_run,
        active_recorder.decode_timing(mutation),
    )
