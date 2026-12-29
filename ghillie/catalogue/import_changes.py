"""Apply field changes consistently across catalogue import stages.

The import service and reconciliation routines share these assignment
helpers. They operate on Python objects without opening a session, so callers
can use them during dry runs and in isolated tests.
"""

import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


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
