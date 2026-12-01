"""An expired session must not cost an engineer the record they were standing there filling in.

drafts.js mirrors what was typed into sessionStorage so it survives the sign-in panel replacing
the shell. The guarantees worth pinning are about what it must NOT do: never a photo, never a
password, and never one engineer's words readable by the next person to use a shared phone.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DRAFTS = ROOT / "assets/js/drafts.js"

# A fake page: one storage, one form, and the global-lexical AUTH_IDENTITY auth-gate declares.
HARNESS = """
  const fs = require('fs');
  const store = {};
  class Storage {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; }
    setItem(k, v) { store[k] = String(v); }
    removeItem(k) { delete store[k]; }
  }
  const storage = new Storage();
  Object.defineProperty(storage, 'length', { get: () => Object.keys(store).length });
  global.window = global;
  global.sessionStorage = storage;
  // Object.keys(sessionStorage) is what clearAll() walks; mirror the real object's own keys.
  const realKeys = Object.keys;
  Object.keys = (o) => (o === storage ? Object.keys(store) : realKeys(o));
  let forms = [];
  global.document = { querySelectorAll: () => forms };
  global.AUTH_IDENTITY = { userId: %(user)s };
  eval(fs.readFileSync('./assets/js/drafts.js', 'utf8'));
  const D = global.Solar91Drafts;
  function field(name, value, type) {
    return { name, value, type: type || 'text', disabled: false, checked: false };
  }
  function form(key, fields) {
    const f = {
      _fields: fields,
      getAttribute: (a) => (a === 'data-draft' ? key : null),
      setAttribute: () => {},
      addEventListener: () => {},
      querySelectorAll: () => fields
    };
    return f;
  }
  %(body)s
"""


def _run(body: str, user: str = "'eng-1'") -> dict:
    script = HARNESS % {"user": user, "body": body}
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout
    return json.loads(run.stdout)


def test_what_was_typed_comes_back_after_the_session_expires():
    out = _run("""
      const f = form('issue-raise', [field('problem', 'Inverter 3 tripped at 11:40')]);
      forms = [f];
      D.captureAll();                       // what the 401 path does
      f._fields[0].value = '';              // the shell is torn down and redrawn empty
      const restored = D.restore(f);
      console.log(JSON.stringify({ restored, value: f._fields[0].value, keys: Object.keys(store) }));
    """)
    assert out["restored"] is True
    assert out["value"] == "Inverter 3 tripped at 11:40"
    assert out["keys"] == ["solar91.draft.eng-1.issue-raise"]


def test_a_photo_or_a_password_is_never_written():
    out = _run("""
      forms = [form('issue-raise', [
        field('problem', 'Loose DC cable'),
        field('evidence', 'C:/fakepath/IMG_0421.jpg', 'file'),
        field('pin', 'hunter2', 'password')
      ])];
      D.captureAll();
      console.log(JSON.stringify(JSON.parse(store['solar91.draft.eng-1.issue-raise'])));
    """)
    assert out == {"problem": "Loose DC cable"}


def test_one_engineers_draft_is_not_readable_by_the_next_user_of_the_phone():
    """Keys are namespaced per user id, so a different sign-in simply finds nothing."""
    out = _run("""
      forms = [form('issue-raise', [field('problem', 'String 7 underperforming')])];
      D.captureAll();
      AUTH_IDENTITY.userId = 'eng-2';       // a different engineer signs in on the same phone
      const f = form('issue-raise', [field('problem', '')]);
      const restored = D.restore(f);
      console.log(JSON.stringify({ restored, value: f._fields[0].value, keys: Object.keys(store) }));
    """)
    assert out["restored"] is False
    assert out["value"] == ""
    # The first engineer's entry is still keyed to them, and sign-out sweeps the prefix.
    assert out["keys"] == ["solar91.draft.eng-1.issue-raise"]


def test_nothing_is_stored_for_a_user_who_is_not_identified_yet():
    out = _run("""
      forms = [form('issue-raise', [field('problem', 'anything')])];
      D.captureAll();
      console.log(JSON.stringify({ keys: Object.keys(store) }));
    """, user="null")
    assert out["keys"] == []


def test_a_saved_record_drops_its_draft():
    out = _run("""
      forms = [form('issue-raise', [field('problem', 'Fuse replaced')])];
      D.captureAll();
      const before = Object.keys(store).length;
      D.clear('issue-raise');               // what a successful save does
      console.log(JSON.stringify({ before, after: Object.keys(store).length }));
    """)
    assert out == {"before": 1, "after": 0}


def test_signing_out_leaves_nothing_behind():
    out = _run("""
      D.put('issue-raise', { problem: 'a' });
      D.put('washing-record:r1', { remarks: 'b' });
      store['unrelated.key'] = 'keep me';
      D.clearAll();
      console.log(JSON.stringify({ keys: Object.keys(store) }));
    """)
    assert out["keys"] == ["unrelated.key"]


def test_an_empty_form_does_not_leave_a_stale_draft_behind():
    out = _run("""
      forms = [form('issue-raise', [field('problem', 'typed then cleared')])];
      D.captureAll();
      forms[0]._fields[0].value = '';
      D.captureAll();
      console.log(JSON.stringify({ keys: Object.keys(store) }));
    """)
    assert out["keys"] == []


def test_storage_being_unavailable_never_breaks_the_page():
    """Private mode and a full quota both throw; saving the actual record must still work."""
    out = _run("""
      global.sessionStorage = { getItem() { throw new Error('denied'); },
                                setItem() { throw new Error('denied'); },
                                removeItem() { throw new Error('denied'); } };
      Object.keys = realKeys;
      forms = [form('issue-raise', [field('problem', 'x')])];
      let threw = false;
      try { D.captureAll(); D.restore(forms[0]); D.clear('issue-raise'); D.clearAll(); }
      catch (e) { threw = true; }
      console.log(JSON.stringify({ threw }));
    """)
    assert out["threw"] is False


@pytest.mark.parametrize("page", ["site-issues", "operations-calendar", "pm-tracking"])
def test_drafts_ship_with_the_pages_that_own_a_long_form(page):
    """And with no other page: nothing else can have an entry to lose."""
    modules = (ROOT / "assets/js/modules.js").read_text(encoding="utf-8")
    line = next(ln for ln in modules.splitlines() if ln.strip().startswith(('"%s"' % page, "%s:" % page)))
    assert '"drafts"' in line, page


def test_the_three_forms_clear_their_draft_once_the_record_is_saved():
    issues = (ROOT / "assets/js/site-issues.js").read_text(encoding="utf-8")
    calendar = (ROOT / "assets/js/operations-calendar.js").read_text(encoding="utf-8")
    pm = (ROOT / "assets/js/pm-tracking.js").read_text(encoding="utf-8")
    assert "dropWizardDraft();" in issues
    assert 'Solar91Drafts?.clear("washing-record:" + pending.id)' in calendar
    assert "Solar91Drafts?.clear('pm-checklist:'+a.id)" in pm


def test_the_issue_wizard_never_persists_its_chosen_photos():
    """File objects do not survive JSON, and a photo has no business in session storage."""
    issues = (ROOT / "assets/js/site-issues.js").read_text(encoding="utf-8")
    keep = issues.split("function keepWizardDraft()", 1)[1].split("\n  }", 1)[0]
    assert 'name !== "evidenceFiles"' in keep
