"""The Health panel's cache must remember that it asked, not that it got rows back.

The panel fires four requests on open. Two of them were cached behind a single `loaded` flag that
only the unit-config request ever set, and each cache hit additionally required a NON-EMPTY
result. So a vertical with no configured units, or a portfolio with no open tickets of that type,
counted as a cache miss and refetched on every open -- which is why the panel was quick sometimes
and slow other times with nothing visibly different.

Measured server cost of one open, on the 10x fixture (50 plants, 10,000 issues):
session 5.5 ms, unit-config 14.8 ms, equipment-summary 18.0 ms, open tickets 32.2 ms / 173 KB.
They run in parallel, so the panel waits for the slowest: ~32 ms. The database was never the
problem; the repeated round trips were.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEALTH_JS = (ROOT / "assets/js/inverter-health.js").read_text(encoding="utf-8")
OVERVIEW_JS = (ROOT / "assets/js/overview.js").read_text(encoding="utf-8")


def test_each_cached_answer_tracks_its_own_request():
    """One flag for two independent requests is what made the cache miss unpredictably."""
    assert "equipmentCache.unitsLoaded" in HEALTH_JS
    assert "equipmentCache.issuesLoaded" in HEALTH_JS
    assert "const unitRequest = equipmentCache.unitsLoaded" in HEALTH_JS
    assert "const summaryRequest = equipmentCache.issuesLoaded" in HEALTH_JS


def test_an_empty_answer_is_still_an_answer():
    """No `.length` check may gate a cache hit, or an empty result refetches forever."""
    assert "equipmentCache.loaded && equipmentCache.issues.length" not in HEALTH_JS
    assert "equipmentCache.loaded && (equipmentCache.units.length" not in HEALTH_JS


def test_a_failed_request_is_not_remembered_as_loaded():
    """Otherwise one 403 or timeout caches an error for the rest of the session."""
    units_block = HEALTH_JS.split("const unitRequest")[1].split("const summaryRequest")[0]
    catch_block = units_block.split(".catch(")[1]
    assert "unitsLoaded = true" not in catch_block


def test_both_verticals_keep_their_own_cache():
    """equipment-summary is asked per vertical, so one shared cache would cross the two."""
    assert "let inverters = { units: [], issues: []" in OVERVIEW_JS
    assert "let strings   = { units: [], issues: []" in OVERVIEW_JS
    for name in ("inverters", "strings"):
        line = [l for l in OVERVIEW_JS.splitlines() if l.strip().startswith(f"let {name} ")][0]
        assert "unitsLoaded: false" in line and "issuesLoaded: false" in line


def test_a_ticket_change_drops_the_ticket_totals_but_not_the_unit_configuration():
    """An issue edit cannot change how many inverters a plant has."""
    for refresh, cache in (("refreshInverterHealth", "inverters"), ("refreshStringHealth", "strings")):
        block = OVERVIEW_JS.split(refresh + "()")[1].split("},")[0]
        assert f"{cache}.issuesLoaded = false;" in block
        assert f"{cache}.unitsLoaded = false;" not in block


def test_saving_a_unit_configuration_drops_both():
    """That write changes the units, and the tile totals derived alongside them."""
    block = HEALTH_JS.split('method: "PUT"')[1].split(".catch(")[0]
    assert "equipmentCache.unitsLoaded = false;" in block
    assert "equipmentCache.issuesLoaded = false;" in block
