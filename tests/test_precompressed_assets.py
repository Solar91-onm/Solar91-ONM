"""Serving precompressed assets: right bytes, right headers, and never where it would be wrong.

The build stage writes `<file>.br` and `<file>.gz` beside each asset. These checks create those
siblings in the real asset tree for the duration of one test and remove them again, so they exercise
the mounted application rather than a stand-in.
"""
from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from app.core.staticfiles import _accepts

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "assets" / "js" / "format.js"
URL = "/assets/js/format.js"


@pytest.fixture
def siblings():
    """A .gz sibling of a real asset, removed afterwards whatever happens."""
    original = TARGET.read_bytes()
    gz = TARGET.with_name(TARGET.name + ".gz")
    assert not gz.exists(), "the working tree already holds build output; remove build artefacts first"
    gz.write_bytes(gzip.compress(original, 9))
    try:
        yield original, gz
    finally:
        gz.unlink(missing_ok=True)


def test_a_client_that_accepts_gzip_gets_the_precompressed_sibling(client, siblings):
    original, gz = siblings
    response = client.get(URL, headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers.get("Content-Encoding") == "gzip"
    assert "Accept-Encoding" in response.headers.get("Vary", "")
    # httpx decodes Content-Encoding, so this proves the bytes round-trip to the original file.
    assert response.content == original
    # The media type describes the JavaScript, not the ".gz" filename.
    assert "javascript" in response.headers.get("Content-Type", "")


def test_a_client_that_accepts_nothing_gets_the_plain_file(client, siblings):
    original, _gz = siblings
    response = client.get(URL, headers={"Accept-Encoding": "identity"})
    assert response.status_code == 200
    assert response.headers.get("Content-Encoding") is None
    assert response.content == original


def test_a_range_request_is_never_answered_from_a_compressed_sibling(client, siblings):
    """A byte range refers to the uncompressed resource; a slice of the .gz would be nonsense."""
    response = client.get(URL, headers={"Accept-Encoding": "gzip", "Range": "bytes=0-9"})
    assert response.status_code in (200, 206)
    assert response.headers.get("Content-Encoding") is None


def test_an_asset_with_no_sibling_is_served_exactly_as_before(client):
    response = client.get(URL, headers={"Accept-Encoding": "gzip, br"})
    assert response.status_code == 200
    assert response.content == TARGET.read_bytes()


def test_the_cache_policy_for_assets_is_unchanged(client, siblings):
    """Precompression must not touch the content-hash cache rule."""
    from app.core.assets import asset_hash_for_url

    digest = asset_hash_for_url(URL)
    assert digest, "the asset hash must still resolve for the original path"
    hashed = client.get(f"{URL}?v={digest}", headers={"Accept-Encoding": "gzip"})
    assert hashed.headers.get("Cache-Control") == "public, max-age=31536000, immutable"
    stale = client.get(f"{URL}?v=deadbeefdead", headers={"Accept-Encoding": "gzip"})
    assert stale.headers.get("Cache-Control") == "public, max-age=0, must-revalidate"


@pytest.mark.parametrize("header,encoding,expected", [
    ("gzip", "gzip", True),
    ("br, gzip", "br", True),
    ("br;q=0, gzip", "br", False),
    ("gzip;q=0", "gzip", False),
    ("*", "br", True),
    ("identity", "gzip", False),
    ("", "gzip", False),
    ("GZIP", "gzip", True),
    ("deflate, gzip;q=1.0", "gzip", True),
])
def test_accept_encoding_is_read_the_way_the_rfc_means_it(header, encoding, expected):
    assert _accepts(header, encoding) is expected
