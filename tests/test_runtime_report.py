"""Reject healthy but incomplete packaged report responses."""

from http import HTTPStatus

import pytest

from tests.e2e.runtime_image import check_report


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("report_id", ""),
        ("report_id", True),
        ("repository", "acme/other"),
        ("status", "unknown"),
        ("model", "different"),
    ],
)
def test_incomplete_report(field: str, value: object) -> None:
    """A single metadata mismatch invalidates a successful HTTP response."""
    report: dict[str, object] = {
        "report_id": "generated",
        "repository": "acme/widgets",
        "status": "on_track",
        "model": "mock-v1",
    }
    check_report(HTTPStatus.OK, report)
    with pytest.raises(AssertionError):
        check_report(HTTPStatus.OK, {**report, field: value})


@pytest.mark.parametrize("status", [HTTPStatus.NOT_FOUND, HTTPStatus.NO_CONTENT])
def test_report_requires_content(status: HTTPStatus) -> None:
    """A missing route and an empty reporting window both fail full smoke."""
    with pytest.raises(AssertionError, match="report route"):
        check_report(status, {})
