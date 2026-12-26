"""Transport-independent counts returned by catalogue reconciliation."""

import dataclasses


@dataclasses.dataclass(slots=True)
class CatalogueImportResult:
    """Summary of a catalogue reconciliation run.

    Parameters
    ----------
    estate_key:
        Slug of the estate processed.
    commit_sha:
        Commit SHA used to identify this import attempt.
    projects_created/updated/deleted, components_created/updated/deleted,
    repositories_created/updated/deleted, edges_created/updated/deleted:
        Counters describing reconciliation effects.
    skipped:
        True when the commit was already processed for this estate and work was
        short-circuited.

    """

    estate_key: str
    commit_sha: str | None
    projects_created: int = 0
    projects_updated: int = 0
    projects_deleted: int = 0
    components_created: int = 0
    components_updated: int = 0
    components_deleted: int = 0
    repositories_created: int = 0
    repositories_updated: int = 0
    repositories_deleted: int = 0
    edges_created: int = 0
    edges_updated: int = 0
    edges_deleted: int = 0
    skipped: bool = False
