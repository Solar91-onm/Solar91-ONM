"""Opening a plant from the Module Cleaning board keeps the month the board is showing.

The board is a month view: its header, its compliance rings and its cycle bars all describe one
month. Clicking a plant tile used to open that plant's cleaning calendar on the CURRENT month, so
a user reviewing October was silently moved to November and saw none of the work they had just
been looking at.

The PM dashboard already solved this (``options.pmCalendarMonth`` in assets/js/navigation.js);
Module Cleaning now carries its month the same way, through ``options.washingMonth``.

The carried month is deliberately ONE-SHOT: it opens the calendar and is then cleared, so a later
re-render (recording cleaning, a live refresh) cannot drag the user back to the board's month
after they have paged to a different one.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "assets" / "js" / "washing-board.js"
NAVIGATION = ROOT / "assets" / "js" / "navigation.js"

EXTRACT = r"""
  const fs=require('fs'),vm=require('vm'),assert=require('assert');
  const source=fs.readFileSync('assets/js/washing-board.js','utf8');
  function extract(name){
    const start=source.indexOf('function '+name+'(');
    assert(start>=0,name+' missing');
    const open=source.indexOf('{',start);let depth=0;
    for(let i=open;i<source.length;i++){
      if(source[i]==='{')depth++;
      else if(source[i]==='}'&&--depth===0)return source.slice(start,i+1);
    }
    throw new Error(name+' is incomplete');
  }
"""


def _node(script: str) -> None:
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True,
                         text=True, encoding="utf-8", timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def _board_call(state: str) -> str:
    """Run openPlantCalendar with the board state given, returning the nav call it made."""
    return EXTRACT + r"""
      const box={};vm.createContext(box);
      vm.runInContext(
        "var calls=[];var global=this;var st=" + %r + ";" +
        "global.Solar91PortalNav={selectPlantPage:function(c,p,r,rec,o){" +
        "  calls.push({code:c,page:p,range:r,opts:o});}};" +
        extract('openPlantCalendar') +
        ";this.open=openPlantCalendar;this.calls=calls;", box);
    """ % state


def test_a_plant_opened_from_the_board_carries_the_boards_month():
    _node(_board_call("{month:'2026-10',selectedMonth:'2026-10'}") + r"""
      box.open('ABH01');
      assert.strictEqual(box.calls.length,1,'no navigation happened');
      const call=box.calls[0];
      assert.strictEqual(call.code,'ABH01');
      assert.strictEqual(call.page,'washing');
      // Compared as JSON: the sandbox builds objects in its own realm, where deepStrictEqual's
      // prototype check would fail on two otherwise identical objects.
      assert.strictEqual(JSON.stringify(call.opts),JSON.stringify({washingMonth:'2026-10'}),
        'the board month was not carried: '+JSON.stringify(call.opts));
    """)


def test_the_month_the_board_actually_shows_wins_over_the_picker_value():
    # st.month is the month the server answered for; st.selectedMonth is the input's value. The
    # board's own filtering uses `st.month || st.selectedMonth`, so the hand-off must agree with it.
    _node(_board_call("{month:'2026-10',selectedMonth:'2026-11'}") + r"""
      box.open('ABH01');
      assert.strictEqual(JSON.stringify(box.calls[0].opts),
        JSON.stringify({washingMonth:'2026-10'}));
    """)


def test_without_a_usable_month_the_calendar_is_opened_on_its_own_default():
    # No month yet (first paint, or a failed load): pass nothing rather than an invalid value, so
    # the calendar falls back to today exactly as it did before this hand-off existed.
    _node(_board_call("{month:'',selectedMonth:''}") + r"""
      box.open('ABH01');
      assert.strictEqual(box.calls.length,1);
      assert.strictEqual(box.calls[0].opts,null,'an empty month must not be carried');
    """)
    _node(_board_call("{month:'nonsense',selectedMonth:''}") + r"""
      box.open('ABH01');
      assert.strictEqual(box.calls[0].opts,null,'a malformed month must not be carried');
    """)


def test_the_board_has_no_second_copy_of_the_navigation_call():
    # Both the card click and the keyboard route must go through the one helper, or they drift.
    board = BOARD.read_text(encoding="utf-8")
    assert board.count("openPlantCalendar(") == 3, "card, keyboard and the helper itself"
    assert 'selectPlantPage(card.getAttribute' not in board
    assert 'selectPlantPage(row.getAttribute' not in board


def test_navigation_validates_the_carried_month_and_uses_it_once():
    navigation = NAVIGATION.read_text(encoding="utf-8")
    # Accepted from the caller only as a real YYYY-MM.
    assert "options.washingMonth" in navigation
    assert 'navState.selectedSubPage === "washing"' in navigation
    # Handed to the calendar, and cleared in the same breath so it cannot apply twice.
    assert 'var washingInitialMonth = calendarType === "washing" ? navState.washingMonth : null;' in navigation
    assert navigation.index("var washingInitialMonth") < navigation.index("navState.washingMonth = null;\n      global.Solar91PortalCalendar.render(")
    assert "? navState.pmCalendarMonth : washingInitialMonth," in navigation
    # PM's own hand-off is untouched.
    assert "options.pmCalendarMonth" in navigation


def test_the_carried_month_survives_back_and_forward():
    # The month lives in the navigation snapshot, so returning to the page by history restores the
    # calendar the user actually had open, not the current month.
    navigation = NAVIGATION.read_text(encoding="utf-8")
    assert "washingMonth: navState.washingMonth" in navigation
    assert 'washingMonth: plantSubPage === "washing" &&' in navigation
    assert "navState.washingMonth = snapshot.washingMonth || null;" in navigation
