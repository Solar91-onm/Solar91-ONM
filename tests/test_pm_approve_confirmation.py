"""Approving a PM asks first, and an approval given by mistake can be taken back on screen.

Approve PM was one press away from counting an activity as completed and moving the month's
sequence on, with nothing between the press and the decision. It now asks. The activity it
approved is no longer a dead end either: the panel offers an explained withdrawal that puts the
record back in the queue without touching a single recorded answer or photograph.
"""
from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (browser fixture)

ROOT = Path(__file__).resolve().parents[1]

# One activity, served in whichever state the test needs. `confirms` records every confirm()
# question the page asked and answers them with `allow`.
STUBS = """({status, role, canReview, canUnapprove}) => {
  window.Solar91PortalFormat={escape:v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;')
    .replaceAll('>','&gt;').replaceAll('"','&quot;')};
  window.Solar91PortalNav={getState:()=>({activeView:'plant-sub',selectedPlant:'P1',
    selectedSubPage:'pm',pmCalendarOpen:true})};
  window.posts=[];window.confirms=[];window.allow=true;
  window.confirm=(text)=>{window.confirms.push(text);return window.allow;};
  const checklist=[{id:'k1',task:'Check display',result:'OK',note:''}];
  const activity={id:'a1',plant_id:'p1',equipment:'Inverter',equipment_id:'INV 1',
    date:'2026-12-01',status,label:status,can_submit:false,checklist,
    checks:checklist.map(c=>c.task),checklistItemIds:['k1'],submitted_name:'Site Engineer',
    inspected_on:'2026-12-01',permission:'None',raised_issues:{},can_raise_issues:false,
    can_review:canReview,can_unapprove:canUnapprove,reviewed_name:'Head',reviewed_at:'2026-12-02'};
  const body={month:'2026-12',today:'2026-12-03',role,
    plants:[{id:'p1',site_code:'P1',name:'Test plant',configured:true}],
    activities:[activity],legacy:[],categories:['Inverter'],covered:['Inverter']};
  window.Solar91PortalAPI={request:(url,opt)=>{
    if(opt?.method==='POST'){posts.push([url,opt.body]);return Promise.resolve({status:'Pending approval'});}
    return Promise.resolve(JSON.parse(JSON.stringify(body)));}};
}"""


def _panel(browser, *, status, role, can_review=False, can_unapprove=False):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.set_default_timeout(5000)
    page.set_content('<main id="host"></main>')
    for css in ("tokens.css", "pm-tracking.css"):
        page.add_style_tag(path=str(ROOT / "assets/css" / css))
    page.evaluate(STUBS, {"status": status, "role": role,
                          "canReview": can_review, "canUnapprove": can_unapprove})
    page.add_script_tag(path=str(ROOT / "assets/js/pm-tracking.js"))
    page.evaluate("Solar91PMTracking.show(document.getElementById('host'),"
                  "{siteCode:'P1',calendar:true,initialMonth:'2026-12',eventId:'a1'})")
    return page


def test_approving_asks_before_it_is_sent(chromium):
    page = _panel(chromium, status="Pending approval", role="O&M Head", can_review=True)
    try:
        page.get_by_role("button", name="Approve PM").click()
        asked = page.evaluate("window.confirms")
        assert len(asked) == 1, "approving went through without asking"
        assert "Approve this PM record?" in asked[0]
        assert "INV 1" in asked[0], "the question names the activity being approved"
        assert "counted as completed" in asked[0]
        assert page.evaluate("window.posts")[0][1]["action"] == "approve"
    finally:
        page.close()


def test_declining_the_question_sends_nothing(chromium):
    page = _panel(chromium, status="Pending approval", role="O&M Head", can_review=True)
    try:
        page.evaluate("window.allow = false")
        page.get_by_role("button", name="Approve PM").click()
        assert page.evaluate("window.confirms").__len__() == 1
        assert page.evaluate("window.posts") == [], "saying no still approved the PM"
    finally:
        page.close()


def test_returning_for_correction_is_not_gated_by_the_question(chromium):
    """A button you must write a sentence to reach cannot be mis-clicked, so it is not asked about.

    The same holds for "Approve returned activity as-is", which is covered where it lives, in
    tests/test_pm_checklist_v2.py. Only Approve PM acts on a single press: its reason is optional.
    """
    page = _panel(chromium, status="Pending approval", role="O&M Head", can_review=True)
    try:
        page.fill("[data-pmx-action-form] textarea", "Photographs do not match the checkpoint")
        page.get_by_role("button", name="Return for correction").click()
        assert page.evaluate("window.confirms") == []
        assert page.evaluate("window.posts")[0][1]["action"] == "return"
    finally:
        page.close()


def test_an_approved_pm_offers_an_explained_withdrawal(chromium):
    page = _panel(chromium, status="Approved", role="O&M Head", can_unapprove=True)
    try:
        button = page.get_by_role("button", name="Un-approve PM")
        button.wait_for()
        page.get_by_text("Approved by mistake?").wait_for()
        # The reason is required by the form itself, so an empty withdrawal never reaches the API.
        assert page.eval_on_selector("[data-pmx-action-form] textarea", "el => el.required") is True
        page.fill("[data-pmx-action-form] textarea", "Approved the wrong inverter")
        button.click()
        asked = page.evaluate("window.confirms")
        assert len(asked) == 1 and "Withdraw the approval" in asked[0]
        assert "Nothing recorded is deleted" in asked[0]
        url, body = page.evaluate("window.posts")[0]
        assert url.endswith("/a1/action")
        assert body == {"action": "unapprove", "reason": "Approved the wrong inverter"}
    finally:
        page.close()


def test_nobody_without_the_right_sees_the_withdrawal(chromium):
    page = _panel(chromium, status="Approved", role="Site Engineer", can_unapprove=False)
    try:
        page.get_by_text("Approved by").first.wait_for()
        assert page.get_by_role("button", name="Un-approve PM").count() == 0
        assert page.locator("[data-pmx-action-form]").count() == 0
    finally:
        page.close()
