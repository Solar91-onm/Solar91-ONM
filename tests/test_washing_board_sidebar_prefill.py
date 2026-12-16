"""Module Cleaning sidebar dot -> washing board navigation.

sidebar-notifications.js sets `global.Solar91WashingBoardPrefill = { ..., status: "awaiting" }`
when the Module Cleaning dot is clicked, meaning to open the board pre-filtered to "Not approved"
(the entries nobody has decided on yet -- see entryStatusMatches in washing-board.js). Its own
comment claimed "washing-board.js needs no changes to honour them", but `show()` never read
`prefill.status` at all, so whatever entry-status filter was left over from an earlier visit (e.g.
a previously-selected "Entry submitted") stayed in effect instead -- exactly what was reported
live: the sidebar showed a "Not approved" count, but clicking it opened the board still filtered
to "Entry submitted".

These drive the real `show()` function (extracted from the source, not reimplemented) through a
minimal stand-in for its dependencies, so a regression here is caught without a live page.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(body: str) -> None:
    script = r"""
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
      global.freshBoard = function(entryStatus, response){
        const box={setTimeout:setTimeout,Promise:Promise,Object:Object,Array:Array,Number:Number,String:String};
        box.global = box;
        box.token = 0;
        box.ui = {search:"",status:"__all",plant:"__all",cycle:"__all",date:"__all",
                  entryStatus:entryStatus,sort:"plant",complianceCycle:"auto",
                  compliancePeriod:"week",view:"cards"};
        box.st = {today:"",selectedMonth:"",month:"",loading:false,error:"",
                  extraEntries:null,extraNotice:"",rows:[],summary:{}};
        box.loadViewPreference = function(){};
        box.clearDayActivity = function(){};
        box.monthKey = function(){ return "2026-12"; };
        box.render = function(){};
        box.monthSpanDays = function(){ return 31; };
        box.rowsWithUnconfiguredPlants = function(responseBody){ return responseBody.plants||[]; };
        box.isExtraEntry = function(){ return false; };
        box.loadDayActivity = function(){};
        box.response = response;
        box.api = function(){ return { request: function(){ return Promise.resolve(box.response); } }; };
        vm.createContext(box);
        vm.runInContext(extract('show')+';this.show=show;', box);
        return box;
      };
    """ + body
    run = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr or run.stdout


def test_a_status_only_prefill_is_applied_and_defaults_the_date_to_today():
    """The Module Cleaning dot's prefill names no date (it is not scoped to one day), so the
    board must fill in today's once the server names it -- otherwise "Not approved" is selected
    but, with no date chosen, the filter has nothing to compare against and matches nothing."""
    _run("""
      const box = global.freshBoard("recorded", { today: "2026-12-16", plants: [], summary: {} });
      box.global.Solar91WashingBoardPrefill = { plant: "__all", cycle: "all", status: "awaiting" };
      box.show({ isConnected: true });
      setTimeout(() => {
        assert.strictEqual(box.ui.entryStatus, "awaiting", "status from the prefill must win");
        assert.strictEqual(box.ui.date, "2026-12-16", "today must be filled in so the filter can match");
      }, 20);
    """)


def test_a_prefill_without_a_status_resets_a_stale_filter_instead_of_keeping_it():
    """Opening the board from a plain row click (no status asked for) must not inherit whatever
    entry-status filter a previous visit left selected -- that is exactly how "Not approved" was
    reported as opening to "Entry submitted" instead: nothing ever cleared the old selection."""
    _run("""
      const box = global.freshBoard("recorded", { today: "2026-12-16", plants: [], summary: {} });
      box.global.Solar91WashingBoardPrefill = { plant: "__all", cycle: "all" };
      box.show({ isConnected: true });
      setTimeout(() => {
        assert.strictEqual(box.ui.entryStatus, "__all", "a prefill with no status must reset the filter");
        assert.strictEqual(box.ui.date, "__all", "no date was asked for either");
      }, 20);
    """)


def test_an_explicit_prefill_date_is_kept_rather_than_overridden_by_today():
    """The Dashboard's own ticket-count click already names both a status and the date it is
    counting for; that date must win over defaulting to today."""
    _run("""
      const box = global.freshBoard("__all", { today: "2026-12-16", plants: [], summary: {} });
      box.global.Solar91WashingBoardPrefill = {
        plant: "__all", cycle: "all", status: "recorded", date: "2026-11-01"
      };
      box.show({ isConnected: true });
      setTimeout(() => {
        assert.strictEqual(box.ui.entryStatus, "recorded");
        assert.strictEqual(box.ui.date, "2026-11-01", "an explicit date must not be overridden by today");
      }, 20);
    """)


def test_no_prefill_at_all_leaves_the_filters_exactly_as_they_were():
    """Returning to the page with no prefill (e.g. the back button) must not reset anything --
    only a prefill asks for a specific state."""
    _run("""
      const box = global.freshBoard("recorded", { today: "2026-12-16", plants: [], summary: {} });
      box.global.Solar91WashingBoardPrefill = null;
      box.show({ isConnected: true });
      setTimeout(() => {
        assert.strictEqual(box.ui.entryStatus, "recorded", "no prefill means no change");
      }, 20);
    """)


def test_an_unrecognised_prefill_status_is_ignored_rather_than_applied_verbatim():
    """A prefill status outside the board's own vocabulary (e.g. a caller's "overdue", which the
    entry-status filter has no such option for) must fall back to "All statuses" instead of being
    written into ui.entryStatus verbatim, where it would select nothing and look broken."""
    _run("""
      const box = global.freshBoard("recorded", { today: "2026-12-16", plants: [], summary: {} });
      box.global.Solar91WashingBoardPrefill = { plant: "__all", cycle: "all", status: "overdue" };
      box.show({ isConnected: true });
      setTimeout(() => {
        assert.strictEqual(box.ui.entryStatus, "__all");
      }, 20);
    """)
