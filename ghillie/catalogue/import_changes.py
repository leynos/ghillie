"""Track catalogue import effects and apply field changes consistently.

The import service and reconciliation routines share these counters and
assignment helpers. They operate on Python objects without opening a session,
so that callers can use them during dry runs and in isolated tests.
"""

import dataclasses
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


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


def set_if_changed(model: object, attr: str, value: object) -> bool:
    """Update an attribute when the incoming value differs.

    Parameters
    ----------
    model:
        Mutable row.
    attr:
        Existing attribute name.
    value:
        Desired value.

    Returns
    -------
    True when this call wrote a different value.

    """
    current = getattr(model, attr)
    if current == value:
        return False
    setattr(model, attr, value)
    return True


def apply_changes(record: object, fields: cabc.Mapping[str, object]) -> bool:
    """Apply every field even when an earlier assignment already changed the row.

    Parameters
    ----------
    record:
        Row to update.
    fields:
        Desired values keyed by attribute name.

    Returns
    -------
    True if at least one field changed.

    """
    changed = False
    for name, value in fields.items():
        changed |= set_if_changed(record, name, value)
    return changed
