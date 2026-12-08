"""Helpers for driving the real portal in a mobile browser.

Why a live server and a real browser
------------------------------------
The rest of this suite asserts against JS and CSS *source*. That cannot catch a layout fault:
a table 510px wide inside a 360px card, a button pushed past the right edge, a modal with no
inner scroller. Those are only visible once the stylesheets cascade and the layout runs. So
these helpers start the application under uvicorn in this process -- against the same isolated
SQLite database and the same `get_current_user` override the other tests use -- and drive it
with Playwright.

Signing in
----------
`index.html` loads the Supabase JS client from a CDN and `auth-gate.js` will not start the
portal without a session. `SUPABASE_STUB` installs a stand-in client before any page script
runs, as a non-writable property so the real CDN bundle cannot replace it, and
`open_portal` blocks every off-origin request so a test never depends on the network. The
server-side identity is whatever `tests.conftest.login_user` last set, so a role is chosen in
Python and the browser simply follows.

Nothing here writes to the repository or to any database but the per-run temporary one.
"""
from __future__ import annotations

import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

# The viewport matrix. 320 is the narrowest phone still in use, 430 the widest common one,
# 768 a tablet, and the last entry is the desktop reference the portal was designed at.
VIEWPORTS = [
    ("320x568", 320, 568),
    ("360x740", 360, 740),
    ("375x667", 375, 667),
    ("390x844", 390, 844),
    ("414x896", 414, 896),
    ("430x932", 430, 932),
    ("768x1024", 768, 1024),
    ("1024x768", 1024, 768),
    ("1366x768", 1366, 768),
    ("1440x900", 1440, 900),
    ("1920x1080", 1920, 1080),
]
PHONE_VIEWPORTS = [entry for entry in VIEWPORTS if entry[1] < 768]
DESKTOP_VIEWPORTS = [entry for entry in VIEWPORTS if entry[1] >= 1024]

SUPABASE_STUB = """
Object.defineProperty(window, 'supabase', {configurable: false, writable: false, value: {
  createClient: function () {
    const session = {access_token: 'qa-access-token',
                     user: {email: 'qa@example.invalid', id: 'qa-user'}};
    return {auth: {
      getSession: async () => ({data: {session}, error: null}),
      refreshSession: async () => ({data: {session}, error: null}),
      signOut: async () => ({error: null}),
      signInWithOAuth: async () => ({data: {}, error: null}),
      onAuthStateChange: () => ({data: {subscription: {unsubscribe() {}}}})
    }};
  }
}});
"""


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@contextmanager
def portal_server():
    """The application on a loopback port, in a thread, for the life of one fixture."""
    import uvicorn

    from app.main import app

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 40
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("the portal did not start for the browser tests")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=15)


def chromium(playwright):
    executable = Path(playwright.chromium.executable_path)
    if not executable.exists():
        pytest.skip("Chromium unavailable: run python -m playwright install chromium")
    return playwright.chromium.launch(executable_path=str(executable), args=["--no-sandbox"])


@contextmanager
def open_portal(browser, base_url, width, height, *, wait=1500):
    """A signed-in portal page at one viewport, with every off-origin request blocked.

    Yields (page, errors); `errors` accumulates page errors and console errors as they
    happen, so a test can assert on what a navigation produced.
    """
    host = base_url.split("//", 1)[1]
    context = browser.new_context(viewport={"width": width, "height": height},
                                  is_mobile=width < 768, has_touch=width < 768)
    context.add_init_script(SUPABASE_STUB)
    context.route("**://*/**", lambda route: (
        route.continue_() if host in route.request.url else route.abort()))
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append("pageerror: " + str(error)[:300]))
    page.on("console", lambda message: errors.append("console: " + message.text[:300])
            if message.type == "error" and "net::ERR" not in message.text else None)
    try:
        page.goto(base_url + "/", wait_until="domcontentloaded")
        page.wait_for_selector(".ep-shell", timeout=30000)
        page.wait_for_timeout(wait)
        yield page, errors
    finally:
        context.close()


# ── measurements ────────────────────────────────────────────────────────────────

# Elements whose VISIBLE edge runs past the right edge of the viewport AND that no ancestor
# scrolls sideways for them. A wide register inside its own scroller is allowed (and is the
# documented design); content clipped by an `overflow: hidden` page is not. An element whose
# surplus is already hidden by a nearer ancestor is not reaching past the page at all.
OVERFLOW = """
() => {
  const vw = window.innerWidth;
  const clipped = [];
  const seen = new Set();
  document.querySelectorAll('body *').forEach(el => {
    const style = getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return;
    const box = el.getBoundingClientRect();
    if (!box.width && !box.height) return;
    // What is actually on screen, not what the box claims. An element wider than its parent is
    // not reaching past the page if the parent already hides the surplus -- the welcome splash's
    // animated sweep slides inside a 96px mask with `overflow: hidden`, so its box crosses the
    // right edge while nothing of it is ever drawn there.
    let right = box.right;
    for (let host = el.parentElement; host && host !== document.documentElement;
         host = host.parentElement) {
      const hostStyle = getComputedStyle(host);
      if (hostStyle.overflowX === 'hidden' || hostStyle.overflowX === 'clip') {
        right = Math.min(right, host.getBoundingClientRect().right);
      }
    }
    const over = Math.round(right - vw);
    if (over <= 1) return;
    let host = el.parentElement;
    while (host && host !== document.body) {
      const hostStyle = getComputedStyle(host);
      if ((hostStyle.overflowX === 'auto' || hostStyle.overflowX === 'scroll') &&
          host.scrollWidth > host.clientWidth) return;
      host = host.parentElement;
    }
    const key = el.tagName + '.' + String(el.className || '').slice(0, 60);
    if (seen.has(key)) return;
    seen.add(key);
    clipped.push({element: key, over: over, width: Math.round(box.width)});
  });
  const main = document.querySelector('.ep-page__inner');
  return {
    documentOverflow: document.documentElement.scrollWidth - vw,
    viewport: vw,
    mainHeight: main ? Math.round(main.getBoundingClientRect().height) : 0,
    mainTextLength: main ? main.innerText.trim().length : 0,
    clipped: clipped.sort((a, b) => b.over - a.over).slice(0, 6)
  };
}
"""

MODAL_FIT = """
(selector) => {
  const node = document.querySelector(selector);
  if (!node) return {missing: true, selector: selector};
  const box = node.getBoundingClientRect();
  const scroller = [node, ...node.querySelectorAll('*')].find(child => {
    const style = getComputedStyle(child);
    return (style.overflowY === 'auto' || style.overflowY === 'scroll') &&
           child.scrollHeight > child.clientHeight + 1;
  });
  const controls = [...node.querySelectorAll('button, [type=submit], a[href]')].filter(control => {
    const style = getComputedStyle(control);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    return control.getBoundingClientRect().width > 0;
  });
  const offscreen = controls.filter(control => {
    const r = control.getBoundingClientRect();
    return r.right > window.innerWidth + 1 || r.left < -1;
  }).map(control => (control.textContent || '').trim().slice(0, 30));
  const small = controls.filter(control => control.getBoundingClientRect().height < 36)
    .map(control => (control.textContent || '').trim().slice(0, 24) + ' h=' +
                    Math.round(control.getBoundingClientRect().height));
  return {
    width: Math.round(box.width), height: Math.round(box.height),
    viewportWidth: window.innerWidth, viewportHeight: window.innerHeight,
    fitsWidth: box.right <= window.innerWidth + 1 && box.left >= -1,
    fitsHeight: Math.round(box.height) <= window.innerHeight + 1,
    hasInnerScroller: !!scroller,
    pageLocked: getComputedStyle(document.documentElement).overflow === 'hidden',
    offscreenControls: offscreen, shortControls: small.slice(0, 8)
  };
}
"""


# A fuller layout report than OVERFLOW: everything the mobile audit has to answer for on one
# screen, measured from the rendered boxes rather than from the stylesheets.
#
#   overlaps          two in-flow siblings that both carry text and whose boxes intersect.
#                     Siblings only, and only when neither is positioned: that is what a title
#                     colliding with its action button, or a date running into the next column,
#                     actually looks like in the box tree, and it keeps deliberate stacking
#                     (badges, backdrops, decorations) out of the report.
#   clippedByAncestor an element cut off by an ancestor that hides the overflow instead of
#                     scrolling it. Information the user cannot reach by any gesture.
#   scrollTraps       a box with more content than fits sideways whose own overflow-x is not
#                     scrollable -- a wide register that cannot be scrolled rather than one that
#                     can. The documented table pattern (scroller around the table) is allowed.
#   tinyText          visible text under 11px: unreadable at arm's length in daylight.
#   smallTargets      visible controls whose tap target is under 40px tall or 24px wide,
#                     counting an ::after that deliberately enlarges the hit area.
#   stickyOverlap     a sticky or fixed bar sitting on top of page content, measured only
#                     while the document is scrolled to the top.
LAYOUT = r"""
() => {
  const vw = window.innerWidth, vh = window.innerHeight;
  const name = el => {
    const cls = String(el.className || '').split(/\s+/).filter(Boolean).slice(0, 2).join('.');
    return el.tagName.toLowerCase() + (cls ? '.' + cls : '');
  };
  const label = el => (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 40);
  const shown = el => {
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return null;
    const box = el.getBoundingClientRect();
    if (box.width < 1 && box.height < 1) return null;
    return {st, box};
  };
  // The sr-only pattern -- a 1px box with the overflow clipped -- is how this portal keeps a
  // table header available to a screen reader while each row renders as a labelled card. Its
  // children are outside its box by design, so neither it nor they are a layout fault.
  const srOnly = el => {
    const box = el.getBoundingClientRect();
    if (box.width <= 2 || box.height <= 2) return true;
    const st = getComputedStyle(el);
    return st.clip !== 'auto' || (st.clipPath !== 'none' && st.clipPath.includes('inset(50%'));
  };
  const dedupe = (rows, key, cap) => {
    const seen = new Set(), out = [];
    for (const row of rows) { const k = key(row); if (seen.has(k)) continue; seen.add(k); out.push(row); }
    return out.slice(0, cap);
  };

  const all = [...document.querySelectorAll('body *')];
  const overlaps = [], clippedByAncestor = [], scrollTraps = [], tinyText = [], smallTargets = [];
  const stickyOverlap = [];

  // ---- text leaves, for overlap and type size -------------------------------------------
  const leaves = [];
  for (const el of all) {
    const v = shown(el); if (!v) continue;
    const ownText = [...el.childNodes]
      .filter(n => n.nodeType === 3 && n.textContent.trim()).length > 0;
    if (ownText) leaves.push({el, box: v.box, st: v.st});
    // The 11px floor is a mobile rule: mobile-polish.css section 1 sets it, and the desktop
    // registers are deliberately denser.
    // `font-size: 0` is how the portal hides a badge's words on a narrow screen and leaves
    // its icon: invisible by intent, not text too small to read.
    const fs = parseFloat(v.st.fontSize);
    if (ownText && vw < 768 && fs > 0 && fs < 11 && label(el))
      tinyText.push({element: name(el), size: v.st.fontSize, text: label(el)});
  }

  const byParent = new Map();
  for (const leaf of leaves) {
    const parent = leaf.el.parentElement;
    if (!parent) continue;
    if (!byParent.has(parent)) byParent.set(parent, []);
    byParent.get(parent).push(leaf);
  }
  for (const [parent, group] of byParent) {
    for (let i = 0; i < group.length; i++) {
      for (let j = i + 1; j < group.length; j++) {
        const a = group[i], b = group[j];
        if (a.st.position !== 'static' || b.st.position !== 'static') continue;
        const dx = Math.min(a.box.right, b.box.right) - Math.max(a.box.left, b.box.left);
        const dy = Math.min(a.box.bottom, b.box.bottom) - Math.max(a.box.top, b.box.top);
        if (dx > 2 && dy > 2)
          overlaps.push({parent: name(parent), a: name(a.el) + ' "' + label(a.el) + '"',
                         b: name(b.el) + ' "' + label(b.el) + '"',
                         overlap: Math.round(dx) + 'x' + Math.round(dy)});
      }
    }
  }

  // ---- clipping and scroll traps --------------------------------------------------------
  for (const el of all) {
    const v = shown(el); if (!v) continue;
    const {st, box} = v;

    const hiddenX = st.overflowX === 'hidden' || st.overflowX === 'clip';
    const scrollsX = st.overflowX === 'auto' || st.overflowX === 'scroll';
    if (el.scrollWidth > el.clientWidth + 2 && el.clientWidth > 0 && !scrollsX
        && st.display !== 'inline' && el !== document.body && !srOnly(el))
      scrollTraps.push({element: name(el), content: el.scrollWidth, box: el.clientWidth,
                        overflowX: st.overflowX});

    let host = el.parentElement;
    while (host && host !== document.documentElement) {
      const hs = getComputedStyle(host);
      const hb = host.getBoundingClientRect();
      if ((hs.overflowX === 'hidden' || hs.overflowX === 'clip') && hb.width > 0) {
        if (srOnly(host)) break;
        const over = Math.round(box.right - hb.right);
        if (over > 2 && label(el)) {
          clippedByAncestor.push({element: name(el), text: label(el),
                                  clippedBy: name(host), over: over});
        }
        break;
      }
      if (hs.overflowX === 'auto' || hs.overflowX === 'scroll') break;
      host = host.parentElement;
    }
  }

  // ---- tap targets ----------------------------------------------------------------------
  // An icon control pinned inside a row cannot grow its box without covering the text beside
  // it, so the portal grows the hit area instead: an ::after pinned past the control's edges.
  // That is a real tap target even though getBoundingClientRect cannot see it.
  const hitAreaExpanded = el => {
    const after = getComputedStyle(el, '::after');
    if (!after || after.content === 'none' || after.position !== 'absolute') return 0;
    const inset = ['top', 'right', 'bottom', 'left']
      .map(side => parseFloat(after[side])).filter(n => !Number.isNaN(n));
    if (!inset.length) return 0;
    return Math.max(0, -Math.min(...inset)) * 2;
  };
  // Only at touch widths. The portal holds controls to 44px inside `@media (max-width: 760px)`
  // and deliberately keeps the denser desktop sizing above it, where the pointer is a mouse.
  const touch = vw < 768;
  for (const el of (touch ? document.querySelectorAll(
        'button, a[href], select, input:not([type=hidden]), summary, [role=button]') : [])) {
    const v = shown(el); if (!v) continue;
    const {box} = v;
    if (box.right < 0 || box.left > vw || box.bottom < 0 || box.top > vh * 3) continue;
    // A checkbox or radio inside a label is tapped through the label, which is the target the
    // person actually hits; the native control stays its platform size.
    const tick = el.matches('input[type=checkbox], input[type=radio]');
    const owner = tick ? (el.closest('label') || el.labels?.[0]) : null;
    const target = owner ? owner.getBoundingClientRect() : box;
    const grown = hitAreaExpanded(el);
    const height = target.height + grown, width = target.width + grown;
    if (height < 40 || width < 24)
      smallTargets.push({element: name(el), text: label(el) || el.getAttribute('aria-label') || '',
                         size: Math.round(box.width) + 'x' + Math.round(box.height),
                         hitArea: Math.round(width) + 'x' + Math.round(height)});
  }

  // ---- sticky / fixed bars over content -------------------------------------------------
  // Only at the top of the document: once the page is scrolled, a sticky bar covering content
  // is exactly what it is for, so measuring then reports normal behaviour as a fault.
  for (const el of (window.scrollY > 1 ? [] : all)) {
    const v = shown(el); if (!v) continue;
    if (v.st.position !== 'sticky' && v.st.position !== 'fixed') continue;
    if (v.box.height < 8 || v.box.height > vh * 0.9) continue;
    for (const leaf of leaves) {
      if (el.contains(leaf.el) || leaf.el.contains(el)) continue;
      if (leaf.st.position !== 'static') continue;
      const dx = Math.min(v.box.right, leaf.box.right) - Math.max(v.box.left, leaf.box.left);
      const dy = Math.min(v.box.bottom, leaf.box.bottom) - Math.max(v.box.top, leaf.box.top);
      if (dx > 4 && dy > 4) {
        stickyOverlap.push({bar: name(el), covers: name(leaf.el) + ' "' + label(leaf.el) + '"',
                            overlap: Math.round(dx) + 'x' + Math.round(dy)});
        break;
      }
    }
  }

  const main = document.querySelector('.ep-page__inner');
  return {
    viewport: vw,
    documentOverflow: document.documentElement.scrollWidth - vw,
    mainTextLength: main ? main.innerText.trim().length : 0,
    overlaps: dedupe(overlaps, r => r.parent + '|' + r.a + '|' + r.b, 8),
    clippedByAncestor: dedupe(clippedByAncestor.sort((a, b) => b.over - a.over),
                              r => r.element + '|' + r.clippedBy, 8),
    scrollTraps: dedupe(scrollTraps.sort((a, b) => (b.content - b.box) - (a.content - a.box)),
                        r => r.element, 8),
    tinyText: dedupe(tinyText, r => r.element + '|' + r.size, 8),
    smallTargets: dedupe(smallTargets, r => r.element + '|' + r.size, 10),
    stickyOverlap: dedupe(stickyOverlap, r => r.bar + '|' + r.covers, 6)
  };
}
"""


def measure_layout(page) -> dict:
    return page.evaluate(LAYOUT)


def measure_overflow(page) -> dict:
    return page.evaluate(OVERFLOW)


def measure_modal(page, selector: str) -> dict:
    return page.evaluate(MODAL_FIT, selector)


def select_view(page, page_id: str, section: str | None = None) -> str:
    return page.evaluate(
        """args => {
            if (!window.Solar91PortalNav) return 'navigation is not loaded';
            try { window.Solar91PortalNav.selectView(args[0], null, args[1]); return 'ok'; }
            catch (error) { return String(error); }
        }""", [page_id, section])


def select_plant_page(page, site_code: str, page_id: str) -> str:
    return page.evaluate(
        """args => {
            if (!window.Solar91PortalNav) return 'navigation is not loaded';
            try { window.Solar91PortalNav.selectPlantPage(args[0], args[1]); return 'ok'; }
            catch (error) { return String(error); }
        }""", [site_code, page_id])


def click_nav(page, target: str) -> str:
    """Open a top-level page the way a person does: by its sidebar button."""
    return page.evaluate(
        """target => {
            const button = document.querySelector('[data-nav="' + target + '"]');
            if (!button) return 'missing';
            if (button.hasAttribute('hidden')) return 'not permitted';
            button.click();
            return 'ok';
        }""", target)
