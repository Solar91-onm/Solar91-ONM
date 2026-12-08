"""The CEO's five reporting categories, as a filter and as the register's outer order.

The grouping lives in work_categories.issue_group, so these drive the real register with a
stubbed /api/categories to prove nothing about the five categories is compiled into the page.
"""
from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium  # noqa: F401  (pytest fixture)

root = Path(__file__).resolve().parents[1]

# sort_order, not the alphabet, decides the order of the groups: alphabetically
# "Communication Issue" would lead, and it must not.
CATEGORIES = """[
  {name:'Modules cleaning', sort_order:1,  issue_group:'Generation Loss',             sub_problems:['Dust']},
  {name:'MMS',              sort_order:17, issue_group:'Future Generation Loss',      sub_problems:['Tilt']},
  {name:'CCTV',             sort_order:26, issue_group:'Communication Issue',         sub_problems:['No video']},
  {name:'Irrigation',       sort_order:32, issue_group:'Irrigation Issue',            sub_problems:['Leak']},
  {name:'Fencing',          sort_order:34, issue_group:'Non Generation Related Issue',sub_problems:['Broken']},
  {name:'Inverter',         sort_order:60, issue_group:'Generation Loss',             sub_problems:['Trip']},
  {name:'Other',            sort_order:70, issue_group:null,                          sub_problems:['Other']}
]"""

# equipment_rank is what the default "priority" order uses, so it is set here to disagree
# with the category order: the grouping has to be an outer key, not the same key renamed.
TICKETS = """[
  t('ISS-0001','Fencing',        'GEN01',1,'a'),
  t('ISS-0002','Modules cleaning','GEN01',3,'a'),
  t('ISS-0003','CCTV',           'GEN02',2,''),
  t('ISS-0004','Other',          'GEN01',2,''),
  t('ISS-0005','Inverter',       'GEN02',2,''),
  t('ISS-0006','MMS',            'GEN01',2,''),
  t('ISS-0007','Irrigation',     'GEN02',2,'')
]"""

STUB = """(role) => {
  window.Solar91PortalFormat={escape:v=>String(v==null?'':v).replaceAll('&','&amp;')
    .replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
  const user={id:'a',name:'Owner A',role};
  const day=new Date().toISOString();
  const t=(no,vertical,plant,rank,owner)=>({id:no.toLowerCase(),ticket_no:no,
    plant_id:plant==='GEN01'?'p1':'p2',vertical,subcategory:'',description:vertical+' problem',
    status:'Unhealthy',created_at:day,occurred_at:day,equipment_rank:rank,
    assigned_to:owner||null,assignee_text:owner?'Owner A':''});
  const tickets=__TICKETS__;
  window.categoryReads=0;
  window.Solar91PortalAPI={currentUser:()=>user,session:()=>Promise.resolve({user}),
    isPortalRoute:()=>true,
    plants:()=>Promise.resolve([{dbId:'p1',siteCode:'GEN01',plantName:'Plant One'},
                                {dbId:'p2',siteCode:'GEN02',plantName:'Plant Two'}]),
    request:(url,opts)=>{
      if(url==='/api/categories'){window.categoryReads++;return Promise.resolve({categories:__CATEGORIES__});}
      if(url.startsWith('/api/issues/status-counts'))return Promise.resolve(
        {total:tickets.length,open:tickets.length,byStatus:{Unhealthy:tickets.length}});
      if(url==='/api/issues/assignees')return Promise.resolve([{id:'a',name:'Owner A'}]);
      if(url.startsWith('/api/issues?'))return Promise.resolve(url.includes('mine=true')
        ? tickets.filter(x=>x.assigned_to==='a') : tickets);
      if(url.startsWith('/api/photos'))return Promise.resolve([]);
      return Promise.reject(new Error(url));
    }};
}""".replace("__TICKETS__", TICKETS).replace("__CATEGORIES__", CATEGORIES)


def _page(chromium, role="O&M Head", ready="ISS-0003"):
    page = chromium.new_page(viewport={"width": 1600, "height": 900})
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_content('<main id="host"></main>')
    page.evaluate(STUB, role)
    for name in ("tokens.css", "site-issues.css"):
        page.add_style_tag(path=str(root / "assets/css" / name))
    for name in ("table-sort.js", "table-column-filter.js", "photo-evidence.js", "site-issues.js"):
        page.add_script_tag(path=str(root / "assets/js" / name))
    page.evaluate("Solar91PortalIssues.render(document.getElementById('host'), {})")
    page.locator('[data-issue-open="%s"]' % ready).wait_for()
    page.locator('[data-issue-filter="category"]').wait_for()
    page.errors = errors
    return page


def _shown(page):
    return page.eval_on_selector_all(
        "[data-issue-open]", "nodes => nodes.map(n => n.dataset.issueOpen)")


def test_the_category_dropdown_is_built_from_the_api_in_sort_order(chromium):
    page = _page(chromium)
    try:
        assert page.eval_on_selector_all(
            '[data-issue-filter="category"] option',
            "nodes => nodes.map(n => n.value)") == [
            "", "Generation Loss", "Future Generation Loss", "Communication Issue",
            "Irrigation Issue", "Non Generation Related Issue"]
        # One equipment type is ungrouped; it contributes no option and is not listed twice.
        assert page.eval_on_selector_all(
            '[data-issue-filter="category"] option', "nodes => nodes.length") == 6
        # The dropdown carries the screen-reader label and the markup the other selects use,
        # with a modifier that places it at the end of the row rather than among the chips.
        assert page.eval_on_selector(
            '[data-issue-filter="category"]',
            "n => n.closest('label').className"
        ) == "ep-issues__select ep-issues__select--category"
        assert page.eval_on_selector(
            '[data-issue-filter="category"]',
            "n => n.closest('label').querySelector('.ep-issues__sr-only').textContent"
        ) == "Filter by issue category"
        # It sits immediately before the clear-all button, inside the applied filters, and
        # beside it on screen: both at the end of the row, with the chips to their left.
        assert page.eval_on_selector(
            '[data-issue-filter="category"]',
            "n => n.closest('label').nextElementSibling.dataset.issueAction") == "clear"
        assert page.evaluate("""() => {
          const label = document.querySelector('[data-issue-filter="category"]').closest('label');
          const clear = label.nextElementSibling;
          const row = label.closest('.ep-issues__active-filters');
          const l = label.getBoundingClientRect(), c = clear.getBoundingClientRect();
          const r = row.getBoundingClientRect();
          const chip = row.querySelector('.ep-issues__applied-chip');
          return {gap: Math.round(c.left - l.right),
                  fromRight: Math.round(r.right - c.right),
                  afterChips: !chip || l.left > chip.getBoundingClientRect().right};
        }""") == {"gap": 6, "fromRight": 0, "afterChips": True}
        assert page.evaluate("window.categoryReads") == 1
        assert page.errors == []
    finally:
        page.close()


def test_choosing_a_category_narrows_the_register_and_shows_a_chip(chromium):
    page = _page(chromium)
    try:
        page.locator('[data-issue-filter="category"]').select_option("Communication Issue")
        page.locator('[data-issue-open="ISS-0001"]').wait_for(state="detached")
        assert _shown(page) == ["ISS-0003"]
        chip = page.locator('[data-issue-remove-filter="category"]')
        assert chip.count() == 1 and "Category: Communication Issue" in chip.inner_text()
        # A group with two equipment types collects both of them.
        page.locator('[data-issue-filter="category"]').select_option("Generation Loss")
        page.locator('[data-issue-open="ISS-0003"]').wait_for(state="detached")
        assert sorted(_shown(page)) == ["ISS-0002", "ISS-0005"]
        # The chip puts it back to every category.
        page.locator('[data-issue-remove-filter="category"]').click()
        page.locator('[data-issue-open="ISS-0003"]').wait_for()
        assert len(_shown(page)) == 7
        assert page.locator('[data-issue-filter="category"]').input_value() == ""
        assert page.errors == []
    finally:
        page.close()


def test_the_category_combines_with_the_plant_filter_rather_than_replacing_it(chromium):
    page = _page(chromium)
    try:
        page.locator('[data-issue-filter="category"]').select_option("Generation Loss")
        page.locator('[data-issue-filter="plant"]').select_option("GEN02")
        page.locator('[data-issue-open="ISS-0002"]').wait_for(state="detached")
        assert _shown(page) == ["ISS-0005"], "plant GEN02 and Generation Loss, not either alone"
        assert page.locator('[data-issue-remove-filter="category"]').count() == 1
        assert page.locator('[data-issue-remove-filter="plant"]').count() == 1
        assert page.errors == []
    finally:
        page.close()


def test_clear_all_filters_drops_the_category_with_the_rest(chromium):
    page = _page(chromium)
    try:
        page.locator('[data-issue-filter="category"]').select_option("Irrigation Issue")
        page.locator('[data-issue-filter="plant"]').select_option("GEN02")
        page.locator('[data-issue-open="ISS-0001"]').wait_for(state="detached")
        page.locator('[data-issue-action="clear"]').click()
        page.locator('[data-issue-open="ISS-0001"]').wait_for()
        assert len(_shown(page)) == 7
        assert page.locator('[data-issue-remove-filter="category"]').count() == 0
        assert page.locator('[data-issue-filter="category"]').input_value() == ""
        assert page.errors == []
    finally:
        page.close()


def test_an_ungrouped_equipment_is_never_hidden_from_all_categories(chromium):
    """An equipment type Settings has not grouped yet must still be worked on."""
    page = _page(chromium)
    try:
        assert "ISS-0004" in _shown(page), "ungrouped equipment shows under All categories"
        # It is last, not dropped, and no category claims it.
        assert _shown(page)[-1] == "ISS-0004"
        for group in ("Generation Loss", "Future Generation Loss", "Communication Issue",
                      "Irrigation Issue", "Non Generation Related Issue"):
            page.locator('[data-issue-filter="category"]').select_option(group)
            page.wait_for_function("document.querySelectorAll('[data-issue-open]').length < 7")
            assert "ISS-0004" not in _shown(page)
        page.locator('[data-issue-filter="category"]').select_option("")
        page.locator('[data-issue-open="ISS-0004"]').wait_for()
        assert "ISS-0004" in _shown(page)
        assert page.errors == []
    finally:
        page.close()


def test_the_register_reads_category_by_category_on_all_issues(chromium):
    page = _page(chromium)
    try:
        # Groups in sort_order, ungrouped last. Inside Generation Loss the existing
        # priority order still holds: ISS-0005 ranks ahead of ISS-0002.
        assert _shown(page) == ["ISS-0005", "ISS-0002", "ISS-0006", "ISS-0003",
                                "ISS-0007", "ISS-0001", "ISS-0004"]
        # Without the grouping, equipment_rank alone decides, and that is a different list.
        assert _shown(page) != ["ISS-0001", "ISS-0003", "ISS-0004", "ISS-0005",
                               "ISS-0006", "ISS-0007", "ISS-0002"]
        assert page.errors == []
    finally:
        page.close()


def test_an_assignees_my_issues_order_is_left_alone(chromium):
    # An assignee lands on My Issues, where only their own two tickets are listed.
    page = _page(chromium, role="Assignee", ready="ISS-0001")
    try:
        assert page.locator("[data-issue-owner-view]").input_value() == "mine"
        # My Issues keeps the order it has today, which leads with Fencing even though
        # its category is the last of the five.
        assert _shown(page) == ["ISS-0001", "ISS-0002"]
        page.locator("[data-issue-owner-view]").select_option("all")
        page.locator('[data-issue-open="ISS-0003"]').wait_for()
        # On All Issues the same two tickets swap, because the category now orders them.
        # An assignee's register sorts by "recent", and that still decides within a group.
        shown = _shown(page)
        assert shown.index("ISS-0002") < shown.index("ISS-0001")
        assert shown == ["ISS-0002", "ISS-0005", "ISS-0006", "ISS-0003",
                         "ISS-0007", "ISS-0001", "ISS-0004"]
        page.locator("[data-issue-owner-view]").select_option("mine")
        page.locator('[data-issue-open="ISS-0003"]').wait_for(state="detached")
        assert _shown(page) == ["ISS-0001", "ISS-0002"]
        assert page.errors == []
    finally:
        page.close()


def _heading(page):
    return page.eval_on_selector(
        ".ep-issues__section-head h2 span", "node => Number(node.textContent.trim())")


def test_the_open_issues_count_follows_the_chosen_category(chromium):
    """The database counts the whole scope and knows nothing of the grouping, which is
    applied in the page. Leaving the server's total up beside a narrowed table reads as if
    the filter had not been applied."""
    page = _page(chromium)
    try:
        # Unfiltered, the heading is the server's own count for the scope.
        assert _heading(page) == 7
        page.locator('[data-issue-filter="category"]').select_option("Communication Issue")
        page.locator('[data-issue-open="ISS-0001"]').wait_for(state="detached")
        assert _heading(page) == 1, "the heading still shows the whole scope"
        # And it agrees with the table beside it.
        assert len(_shown(page)) == 1
        assert "1 visible" in page.eval_on_selector(
            ".ep-issues__section-head", "node => node.innerText")
        page.locator('[data-issue-filter="category"]').select_option("Generation Loss")
        page.locator('[data-issue-open="ISS-0003"]').wait_for(state="detached")
        assert _heading(page) == 2
        # Clearing it hands the count back to the server.
        page.locator('[data-issue-remove-filter="category"]').click()
        page.locator('[data-issue-open="ISS-0003"]').wait_for()
        assert _heading(page) == 7
        assert page.errors == []
    finally:
        page.close()
