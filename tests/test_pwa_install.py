"""Installable-portal guarantees: the manifest and the offline service worker.

The photo-intelligence UI tests were removed with the frontend bundle they
exercised; the photo API keeps its own tests (test_photo_live_api.py,
test_photo_paging.py, test_photo_webp_pipeline.py).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MANIFEST = ROOT / "frontend/static/pwa/manifest.webmanifest"
SW = ROOT / "frontend/static/pwa/sw.js"


def _manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def test_pwa_manifest_identity_and_icons_resolve():
    manifest = _manifest()
    assert manifest["start_url"] == "/" and manifest["scope"] == "/" and manifest["display"] == "standalone"
    assert "SOLAR 91" in manifest["name"]
    for icon in manifest["icons"] + [i for s in manifest["shortcuts"] for i in s["icons"]]:
        # /static/pwa/... is served from frontend/static/pwa/...
        assert (ROOT / "frontend" / "static" / icon["src"][len("/static/"):]).is_file(), icon["src"]


def test_desktop_install_hints_are_present():
    """Without these a desktop install opens a second window and loses standalone fallback."""
    manifest = _manifest()
    assert manifest["launch_handler"] == {"client_mode": "navigate-existing"}
    assert manifest["display_override"] == ["standalone", "minimal-ui"]


def test_every_shortcut_points_at_a_route_the_portal_can_actually_open():
    """A shortcut URL is only real if app.js knows how to act on that hash.

    The Calendar shortcut used to be decorative: the hash was read solely to decide whether to
    override a one-plant launch, so tapping it opened the dashboard like any other launch.
    """
    manifest = _manifest()
    urls = [s["url"] for s in manifest["shortcuts"]]
    assert urls == ["/#/calendar", "/#/pm"]

    app = (ROOT / "assets/js/app.js").read_text(encoding="utf-8")
    routes = re.search(r"var LAUNCH_ROUTES = \{(.*?)\};", app, re.S)
    assert routes, "app.js must declare the hashes a shortcut may use"
    known = set(re.findall(r'"(#/[a-z-]+)"', routes.group(1)))
    for url in urls:
        assert url[1:] in known, f"{url} has no entry in LAUNCH_ROUTES"


def test_service_worker_caches_the_shell_and_nothing_private():
    """The worker may keep static assets. It must never keep plant data, a page or a token.

    Everything the portal serves is same-origin, so the guarantee rests on an allow-list of
    paths rather than on blocking known-private ones: a path that is not named is never
    written to a cache at all.
    """
    sw = SW.read_text(encoding="utf-8")

    # Exactly one cache, named by a constant, so activate can delete every other one.
    assert re.search(r"const CACHE = 's91-shell-[^']+'", sw)
    assert sw.count("caches.open(") == 1 and "caches.open(CACHE)" in sw
    assert "caches.delete(name)" in sw and "name !== CACHE" in sw

    # Only the static shell is storable.
    allowed = re.search(r"function isShellAsset\(url\) \{(.*?)\n\}", sw, re.S)
    assert allowed, "the storable paths must be stated in one place"
    assert set(re.findall(r"startsWith\('([^']+)'\)", allowed.group(1))) == {"/assets/", "/static/pwa/"}
    assert "if (!isShellAsset(url)) return;" in sw

    # Nothing carrying user data may be cached, by path or by method.
    assert "/api/" not in sw
    assert "request.method !== 'GET'" in sw
    # Pages stay network-first: a cached one would show another engineer's plant.
    assert "request.mode === 'navigate'" in sw
    navigate = sw.split("request.mode === 'navigate'", 1)[1].split("return;", 1)[0]
    assert "cache" not in navigate.lower()
