"""Exercise row updates and edge indexing over generated catalogue changes.

Compare the reconciliation helpers with independent value and link sets so
that an early return or an accidental reversal of a link is observable.
"""

from types import SimpleNamespace

from hypothesis import given
from hypothesis import strategies as st

from ghillie.catalogue.import_changes import apply_changes
from ghillie.catalogue.models import Catalogue, Component, ComponentLink, Project
from ghillie.catalogue.reconciliation import _build_desired_edges
from ghillie.catalogue.storage import ComponentRecord


@given(
    fields=st.dictionaries(
        st.sampled_from(["name", "slug", "owner"]), st.none() | st.text()
    )
)
def test_field_changes_converge(fields: dict[str, str | None]) -> None:
    """Write exactly the requested values and report only actual differences."""
    original = {"name": "", "slug": None, "owner": "original"}
    record = SimpleNamespace(**original)
    expected = original | fields
    assert apply_changes(record, fields) == (expected != original), (
        "change flag should reflect all fields"
    )
    assert vars(record) == expected, "untouched fields must survive the update"
    assert not apply_changes(record, fields), "a second application should be a no-op"


@given(pairs=st.sets(st.tuples(st.integers(0, 4), st.integers(5, 9))))
def test_edge_identity_preserves_direction_and_type(
    pairs: set[tuple[int, int]],
) -> None:
    """Two relationships on the same pair should produce two independent keys."""
    components = [Component(key=f"c{i}", name=f"component {i}") for i in range(10)]
    for source, target in sorted(pairs):
        link = ComponentLink(component=components[target].key)
        components[source].depends_on.append(link)
        components[source].blocked_by.append(link)
    project = Project(key="alpha", name="Alpha", components=components)
    catalogue = Catalogue(version=1, projects=[project])
    rows = {
        component.key: ComponentRecord(id=str(i))
        for i, component in enumerate(components)
    }
    expected = {
        (str(source), str(target), relation)
        for source, target in pairs
        for relation in ("depends_on", "blocked_by")
    }
    assert _build_desired_edges(rows, catalogue).keys() == expected, (
        "edges should retain source, target and relationship"
    )
