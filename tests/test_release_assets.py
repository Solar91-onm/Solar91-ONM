"""A deployable page must reference assets that actually exist in this source tree."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / 'frontend/templates/index.html'


def _on_disk(url_path: str) -> Path:
    """/assets/... is served from assets/; /static/... from frontend/static/."""
    clean = url_path.split('?', 1)[0]
    if clean.startswith('/assets/'):
        return ROOT / 'assets' / clean[len('/assets/'):]
    return ROOT / 'frontend' / 'static' / clean[len('/static/'):]


def test_local_css_js_and_brand_assets_exist():
    page = PAGE.read_text(encoding='utf8')
    assets = set(re.findall(r'''(?:src|href)=["'](/(?:assets|static)/[^"']+)["']''', page))
    assert assets
    missing = [name for name in sorted(assets) if not _on_disk(name).is_file()]
    assert not missing, missing
    # Every script is listed once. The portal is a small, explicit set of modules,
    # not the 50-file layered bundle it replaced.
    js = re.findall(r'<script defer src="(/(?:assets|static)/js/[^\"]+)"', page)
    assert len(js) == len(set(js)), 'a script is listed twice'
    assert len(js) >= 10


SECRET_MARKERS = ('sk_live', 'sk_test', 'service_role', 'sb_secret_', 'SUPABASE_SERVICE_ROLE_KEY')


def test_homepage_does_not_embed_production_tokens():
    page = PAGE.read_text(encoding='utf8')
    assert 'SUPABASE_SERVICE_ROLE_KEY' not in page
    assert 'database_url' not in page.lower()
    for secret in SECRET_MARKERS:
        assert secret not in page


def test_nothing_shipped_to_the_browser_carries_or_builds_a_storage_credential():
    """Thumbnails are read straight from Storage now, with a signed URL the server produced.

    That URL is the whole credential, and it is the only one the browser may ever hold: no file
    served to a browser may carry a key, and none may try to sign or authenticate a Storage read
    for itself.
    """
    shipped = sorted((ROOT / 'assets/js').rglob('*.js')) + sorted((ROOT / 'frontend/static/js').rglob('*.js'))
    assert shipped
    for path in shipped:
        source = path.read_text(encoding='utf8')
        for secret in SECRET_MARKERS:
            assert secret not in source, f'{path.name} ships {secret}'

    evidence = (ROOT / 'assets/js/photo-evidence.js').read_text(encoding='utf8')
    # The signed URL is handed to an <img>; it is never fetched with a key or a header of ours,
    # and the page never builds a Storage URL or signature itself.
    assert 'image.src = url;' in evidence
    assert 'apikey' not in evidence
    assert 'object/sign' not in evidence and 'createSignedUrl' not in evidence
    # The batch endpoint answers with URLs; the bytes no longer travel as base64 in that JSON.
    assert 'item.url' in evidence
    assert ';base64,' not in evidence


def test_boot_splash_has_no_empty_form_label():
    page = PAGE.read_text(encoding='utf8')
    assert '<label aria-label="Filter dashboard by equipment"></label>' not in page


def test_the_google_signin_button_is_the_only_control_on_the_panel():
    # Google sign-in has nothing to type, so there is no field to autofill. The button itself
    # must stay a real submit control inside the form, and big enough to tap on a phone.
    auth = (ROOT / 'frontend/static/js/auth-gate.js').read_text(encoding='utf8')
    assert 'id="s91-google" type="submit"' in auth
    assert 'Continue with Google' in auth
    assert 'min-height:48px' in auth
    assert 'autocomplete="one-time-code"' not in auth
    assert 'type="email"' not in auth
