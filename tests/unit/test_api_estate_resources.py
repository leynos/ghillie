"""HTTP resource behaviour for estate listing, import, and synchronization.

The resources are exercised against a fake :class:`EstateManagement` port so
these tests describe only the transport contract: paths, query parsing, strict
booleans, request bodies, and response shapes. Translation of domain failures
is covered by ``test_api_estate_errors.py``; repository listing and ingestion
toggles are covered by ``test_api_repository_resources.py``.
"""

import asyncio
import datetime as dt
import http
import json
import typing as typ
from unittest import mock

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from ghillie.api.app import AppDependencies, create_app
from ghillie.catalogue.loader import parse_catalogue_text
from ghillie.estate.models import EstateSummary, PageRequest
from tests.helpers.femtologging_capture import capture_femto_logs
from tests.unit.estate_test_helpers import (
    FakeEstateManagement,
    build_estate_client,
    catalogue_document,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import falcon.testing

_MAX_REQUEST_BODY_BYTES = 1024 * 1024


@pytest.fixture
def service() -> FakeEstateManagement:
    """Return a fresh fake port."""
    return FakeEstateManagement()


@pytest.fixture
def client(service: FakeEstateManagement) -> falcon.testing.TestClient:
    """Build a client over the fake port."""
    return build_estate_client(service)


# ---------------------------------------------------------------------------
# GET /estates
# ---------------------------------------------------------------------------


def test_list_estates_returns_the_documented_envelope(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """The default listing returns every documented field."""
    result = client.simulate_get("/estates")

    assert result.status_code == http.HTTPStatus.OK, "expected 200 from /estates"
    assert service.page_requests == [PageRequest()], "default page request expected"
    assert result.json == {
        "items": [
            {
                "key": "demo",
                "name": "Demo",
                "description": "A demo estate",
                "last_import": {
                    "commit_sha": "c1",
                    "imported_at": "2024-07-07T12:00:00Z",
                },
            }
        ],
        "limit": 50,
        "offset": 0,
        "has_more": False,
        "next_offset": None,
    }, "documented envelope expected"


def test_list_estates_parses_pagination(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """Limit and offset reach the port as integers."""
    result = client.simulate_get("/estates", params={"limit": "2", "offset": "3"})

    assert result.status_code == http.HTTPStatus.OK, "expected 200 from /estates"
    assert service.page_requests == [PageRequest(limit=2, offset=3)], (
        "limit and offset should reach the service"
    )
    assert result.json["limit"] == 2, "limit should echo the request"
    assert result.json["offset"] == 3, "offset should echo the request"


def test_list_estates_renders_a_null_last_import(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """An estate that has never been imported has a null ``last_import``."""
    service.estate_items = (
        EstateSummary(
            key="fresh",
            name="Fresh",
            description=None,
            last_import_commit_sha=None,
            last_imported_at=None,
        ),
    )

    result = client.simulate_get("/estates")

    assert result.status_code == http.HTTPStatus.OK, "expected 200 from /estates"
    assert result.json["items"][0]["last_import"] is None, "last import should be null"
    assert result.json["items"][0]["description"] is None, "description should be null"


def test_list_estates_normalizes_a_naive_timestamp(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """A timestamp read back without a zone still serializes as ``date-time``.

    SQLite drops ``tzinfo`` on round-trip, so a self-hosted deployment would
    otherwise emit an ISO string without an offset and break every client
    validating against the OpenAPI ``format: date-time`` contract.
    """
    service.estate_items = (
        EstateSummary(
            key="demo",
            name="Demo",
            description=None,
            last_import_commit_sha="c1",
            last_imported_at=dt.datetime(2026, 2, 1, 12, 30),  # noqa: DTZ001 - models the naive SQLite read.
        ),
    )

    result = client.simulate_get("/estates")

    assert result.status_code == http.HTTPStatus.OK, "expected 200 from /estates"
    assert result.json["items"][0]["last_import"]["imported_at"] == (
        "2026-02-01T12:30:00Z"
    ), "a naive timestamp should be serialized as UTC"


def test_list_estates_offset_past_end_is_empty(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """An offset past the last estate returns an empty last page."""
    service.estate_items = ()

    result = client.simulate_get("/estates", params={"offset": "25"})

    assert result.status_code == http.HTTPStatus.OK, "expected 200 from /estates"
    assert result.json["items"] == [], "empty page should have no items"
    assert result.json["has_more"] is False, "empty page should not have more"
    assert result.json["next_offset"] is None, "no next offset on last page"


@pytest.mark.parametrize("value", ["abc", "1.5", ""])
def test_list_estates_rejects_a_non_integer_limit(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
    value: str,
) -> None:
    """A limit that is not an integer is invalid input."""
    result = client.simulate_get("/estates", params={"limit": value})

    assert result.status_code == http.HTTPStatus.BAD_REQUEST, (
        "expected 400 for a bad limit"
    )
    assert result.json["code"] == "invalid_input", "code should be invalid_input"
    assert result.json["field"] == "limit", "error should name the limit field"
    assert service.page_requests == [], "invalid input should not reach the service"


def test_list_estates_rejects_a_repeated_query_parameter(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """A repeated pagination parameter is ambiguous and rejected."""
    result = client.simulate_get("/estates?limit=1&limit=2")

    assert result.status_code == http.HTTPStatus.BAD_REQUEST, (
        "expected 400 for a repeated limit"
    )
    assert result.json["code"] == "invalid_input", "code should be invalid_input"
    assert result.json["field"] == "limit", "error should name the limit field"
    assert service.page_requests == [], "invalid input should not reach the service"


# ---------------------------------------------------------------------------
# POST /estates/{estate_key}/catalogue-import
# ---------------------------------------------------------------------------


_IMPORT_BODY = {
    "commit_sha": "c1",
    "estate_name": "Demo",
    "catalogue_yaml": catalogue_document(),
}


def test_cancellation_during_decode_never_dispatches_import(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """Record one cancelled parse without entering the estate service."""

    async def cancel(_parser: object, _document: str) -> typ.Never:
        """Simulate cancellation while the parser is off the event loop."""
        raise asyncio.CancelledError

    with (
        mock.patch("ghillie.api.estate.decode.asyncio.to_thread", cancel),
        capture_femto_logs("ghillie.estate.observability") as logs,
    ):
        with pytest.raises(asyncio.CancelledError):
            client.simulate_post("/estates/demo/catalogue-import", json=_IMPORT_BODY)
        logs.wait_for_timeout()
    assert service.imports == [], "cancelled decoding must not dispatch an import"
    lines = [
        record.message for record in logs.records if "estate.import" in record.message
    ]
    assert len(lines) == 1, "cancelled decoding needs one terminal D21 record"
    assert "outcome=cancelled" in lines[0], "record must name cancellation"


def test_import_returns_the_documented_envelope(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """A successful import echoes counts and the skip state."""
    result = client.simulate_post(
        "/estates/demo/catalogue-import",
        json=_IMPORT_BODY,
    )

    assert result.status_code == http.HTTPStatus.OK, (
        "expected 200 from catalogue-import"
    )
    assert service.imports == [
        {
            "estate_key": "demo",
            "catalogue": parse_catalogue_text(catalogue_document()),
            "commit_sha": "c1",
            "estate_name": "Demo",
            "dry_run": False,
        }
    ], "import arguments should reach the service"
    assert result.json == {
        "estate_key": "demo",
        "commit_sha": "c1",
        "state": "succeeded",
        "dry_run": False,
        "skipped": False,
        "skipped_reason": None,
        "registry_sync_required": True,
        "projects": {"created": 1, "updated": 0, "deleted": 0},
        "components": {"created": 2, "updated": 0, "deleted": 1},
        "repositories": {"created": 1, "updated": 0, "deleted": 0},
        "edges": {"created": 1, "updated": 0, "deleted": 0},
    }, "documented import envelope expected"


def test_import_accepts_a_null_estate_name(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """``estate_name`` is optional and may be null."""
    result = client.simulate_post(
        "/estates/demo/catalogue-import",
        json={
            "commit_sha": "c1",
            "estate_name": None,
            "catalogue_yaml": catalogue_document(),
        },
    )

    assert result.status_code == http.HTTPStatus.OK, (
        "expected 200 from catalogue-import"
    )
    assert service.imports[0]["estate_name"] is None, "estate name should be null"


def test_import_parses_dry_run(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """``?dry_run=true`` reaches the port and clears registry sync."""
    result = client.simulate_post(
        "/estates/demo/catalogue-import",
        params={"dry_run": "true"},
        json=_IMPORT_BODY,
    )

    assert result.status_code == http.HTTPStatus.OK, (
        "expected 200 from catalogue-import"
    )
    assert service.imports[0]["dry_run"] is True, "dry run should reach the service"
    assert result.json["dry_run"] is True, "response should be a dry run"
    assert result.json["registry_sync_required"] is False, "no registry sync on dry run"


def test_import_rejects_a_non_boolean_dry_run(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """Only ``true`` and ``false`` are boolean query values."""
    result = client.simulate_post(
        "/estates/demo/catalogue-import",
        params={"dry_run": "yes"},
        json=_IMPORT_BODY,
    )

    assert result.status_code == http.HTTPStatus.BAD_REQUEST, (
        "expected 400 for a bad boolean"
    )
    assert result.json["code"] == "invalid_input", "code should be invalid_input"
    assert result.json["field"] == "dry_run", "error should name dry_run"
    assert service.imports == [], "invalid input should not reach the service"


def test_import_rejects_an_unsupported_media_type(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """A non-JSON body is rejected before it is read."""
    result = client.simulate_post(
        "/estates/demo/catalogue-import",
        body=b"version: 1",
        headers={"Content-Type": "text/yaml"},
    )

    assert result.status_code == http.HTTPStatus.UNSUPPORTED_MEDIA_TYPE, (
        "expected 415 for a YAML body"
    )
    assert result.json["code"] == "unsupported_media_type", "unsupported media type"
    assert service.imports == [], "invalid input should not reach the service"


def test_import_rejects_a_body_over_the_limit_by_content_length(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """The declared Content-Length trips the size check before reading."""
    result = client.simulate_post(
        "/estates/demo/catalogue-import",
        body=b"x" * (_MAX_REQUEST_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )

    assert result.status_code == http.HTTPStatus.CONTENT_TOO_LARGE, (
        "expected 413 for an oversized body"
    )
    assert result.json["code"] == "payload_too_large", "expected payload_too_large code"
    assert result.json["max_bytes"] == _MAX_REQUEST_BODY_BYTES, "max bytes should match"
    assert service.imports == [], "invalid input should not reach the service"


def _import_body_of_size(size: int, *, unit: str = "é\n#") -> bytes:
    """Return a JSON import body whose serialized form is exactly *size* bytes.

    The padding mixes a multibyte character with a JSON-escaped newline, so the
    body's character count is well below its byte count. A limit enforced on
    characters instead of bytes would therefore accept an oversized body.
    """
    body = {"commit_sha": "c1", "catalogue_yaml": catalogue_document() + "#"}
    padding = size - len(json.dumps(body, ensure_ascii=False).encode())
    assert padding >= 0, "the requested size must fit the envelope"
    assert unit, "padding must make progress"
    unit_bytes = len(json.dumps(unit, ensure_ascii=False).encode()) - 2
    repeats, remainder = divmod(padding, unit_bytes)
    body["catalogue_yaml"] += unit * repeats + "x" * remainder
    encoded = json.dumps(body, ensure_ascii=False).encode()
    assert len(encoded) == size, "the helper must hit the requested byte size"
    return encoded


@given(
    text=st.text(alphabet='é水🌲\\"\n# ', max_size=16),
    size=st.integers(min_value=2048, max_value=4096),
)
def test_import_body_padding_preserves_byte_length(text: str, size: int) -> None:
    """Exercise UTF-8 and JSON escaping together at arbitrary byte boundaries."""
    unit = f"é\n#{text}"
    encoded = _import_body_of_size(size, unit=unit)
    assert len(encoded) == size, "padding must count encoded bytes"
    assert unit in json.loads(encoded)["catalogue_yaml"], "padding must survive JSON"


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_body_limit_boundary(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
    offset: int,
) -> None:
    """O5: the server accepts exactly the bodies at or under the byte limit."""
    size = _MAX_REQUEST_BODY_BYTES + offset
    body = _import_body_of_size(size)
    assert len(body.decode()) < size, "multibyte padding must separate bytes and chars"

    result = client.simulate_post(
        "/estates/demo/catalogue-import",
        body=body,
        headers={"Content-Type": "application/json"},
    )

    if offset <= 0:
        assert result.status_code == http.HTTPStatus.OK, result.text
        assert service.imports, "an accepted body should reach the service"
    else:
        assert result.status_code == http.HTTPStatus.CONTENT_TOO_LARGE, (
            "expected 413 one byte over the limit"
        )
        assert result.json["code"] == "payload_too_large", "expected the size code"
        assert service.imports == [], "an oversized body should not reach the service"


@pytest.mark.asyncio
async def test_import_rejects_a_streamed_body_over_the_limit() -> None:
    """A chunked body is stopped after one byte over the limit."""
    service = FakeEstateManagement()
    app = create_app(AppDependencies(estate_service=service))
    # Falcon annotates the ASGI scope more narrowly than httpx's transport
    # protocol expects, though the runtime contract is identical.
    transport = httpx.ASGITransport(app=typ.cast("typ.Any", app))

    async def oversize() -> cabc.AsyncIterator[bytes]:
        """Stream a body one byte past the configured request limit."""
        yield b"x" * (_MAX_REQUEST_BODY_BYTES + 1)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/estates/demo/catalogue-import",
            content=oversize(),
            headers={"Content-Type": "application/json"},
        )

    assert response.status_code == http.HTTPStatus.CONTENT_TOO_LARGE, (
        "expected 413 for a streamed body"
    )
    assert response.json()["code"] == "payload_too_large", "expected payload_too_large"
    assert response.json()["max_bytes"] == _MAX_REQUEST_BODY_BYTES, (
        "max bytes should match"
    )
    assert service.imports == [], "invalid input should not reach the service"


@pytest.mark.asyncio
async def test_import_accepts_a_body_split_across_chunks() -> None:
    """A chunked upload is assembled completely before it is decoded.

    Falcon's stream returns as much as the requested size allows, even when
    the transport delivers the body in many small ASGI events. This pins that
    behaviour so a future reader cannot silently decode only the first chunk.
    """
    service = FakeEstateManagement()
    app = create_app(AppDependencies(estate_service=service))
    transport = httpx.ASGITransport(app=typ.cast("typ.Any", app))
    body = json.dumps(_IMPORT_BODY).encode()

    async def chunks() -> cabc.AsyncIterator[bytes]:
        """Stream the encoded import body eight bytes at a time."""
        for start in range(0, len(body), 8):
            yield body[start : start + 8]

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/estates/demo/catalogue-import",
            content=chunks(),
            headers={"Content-Type": "application/json"},
        )

    assert response.status_code == http.HTTPStatus.OK, response.text
    assert service.imports == [
        {
            "estate_key": "demo",
            "catalogue": parse_catalogue_text(catalogue_document()),
            "commit_sha": "c1",
            "estate_name": "Demo",
            "dry_run": False,
        }
    ], "the whole chunked body should reach the service"


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (b"{", "application/json"),
        (b"", "application/json"),
        (b'{"commit_sha": "c1"}', "application/json"),
        (b'{"commit_sha": null, "catalogue_yaml": "x"}', "application/json"),
        (b'{"commit_sha": "", "catalogue_yaml": "x"}', "application/json"),
        (
            b'{"commit_sha": "c1", "catalogue_yaml": "x", "extra": 1}',
            "application/json",
        ),
        (
            b'{"commit_sha": "c1", "catalogue_yaml": "x", "estate_name": ""}',
            "application/json",
        ),
    ],
)
def test_import_rejects_a_malformed_or_incomplete_body(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
    body: bytes,
    content_type: str,
) -> None:
    """Malformed, missing, null, unknown, and over-long fields are 400."""
    result = client.simulate_post(
        "/estates/demo/catalogue-import",
        body=body,
        headers={"Content-Type": content_type},
    )

    assert result.status_code == http.HTTPStatus.BAD_REQUEST, (
        "expected 400 for a malformed body"
    )
    assert result.json["code"] == "invalid_input", "code should be invalid_input"
    assert service.imports == [], "invalid input should not reach the service"


# ---------------------------------------------------------------------------
# POST /estates/{estate_key}/registry-sync
# ---------------------------------------------------------------------------


def test_sync_returns_the_documented_envelope(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """A sync echoes counts, conflicted slugs, and the disabled preview."""
    result = client.simulate_post("/estates/demo/registry-sync")

    assert result.status_code == http.HTTPStatus.OK, "expected 200 from registry-sync"
    assert service.syncs == [{"estate_key": "demo", "dry_run": False}], (
        "sync call should reach the service"
    )
    assert result.json == {
        "estate_key": "demo",
        "state": "succeeded",
        "dry_run": False,
        "repositories_created": 1,
        "repositories_updated": 2,
        "repositories_deactivated": 0,
        "repositories_conflicted": ["other/estate-repo"],
        "repositories_left_disabled": ["org/alpha"],
        "repositories_left_disabled_count": 1,
    }, "documented sync envelope expected"


def test_sync_parses_dry_run(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """A dry-run sync is forwarded to the port."""
    result = client.simulate_post(
        "/estates/demo/registry-sync", params={"dry_run": "true"}
    )

    assert result.status_code == http.HTTPStatus.OK, "expected 200 from registry-sync"
    assert service.syncs == [{"estate_key": "demo", "dry_run": True}], (
        "dry-run sync should reach the service"
    )
    assert result.json["dry_run"] is True, "response should be a dry run"


@pytest.mark.parametrize("value", ["1", "TRUE", "on", ""])
def test_sync_rejects_a_non_boolean_dry_run(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
    value: str,
) -> None:
    """Boolean query values are strict and lower-case."""
    result = client.simulate_post(
        "/estates/demo/registry-sync", params={"dry_run": value}
    )

    assert result.status_code == http.HTTPStatus.BAD_REQUEST, (
        "expected 400 for a bad boolean"
    )
    assert result.json["code"] == "invalid_input", "code should be invalid_input"
    assert service.syncs == [], "invalid input should not reach the service"


# ---------------------------------------------------------------------------
# Unknown query parameter combinations
# ---------------------------------------------------------------------------


def test_unknown_extra_query_parameter_is_ignored(
    client: falcon.testing.TestClient,
    service: FakeEstateManagement,
) -> None:
    """Unknown query parameters do not change the documented behaviour."""
    result = client.simulate_get("/estates", params={"unknown": "value"})

    assert result.status_code == http.HTTPStatus.OK, "expected 200 from /estates"
    assert service.page_requests == [PageRequest()], "default page request expected"
