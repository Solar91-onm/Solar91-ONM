from pathlib import Path

from tests.test_site_issue_responsibility_dialog import chromium


ROOT = Path(__file__).resolve().parents[1]


def test_requirements_page_shows_legacy_tickets_with_pagination_and_status_filter(chromium):
    page = chromium.new_page(viewport={"width": 1200, "height": 900})
    page.set_default_timeout(5000)
    try:
        page.set_content('<main id="host"></main>')
        page.evaluate("""() => {
          const tickets = Array.from({length: 51}, (_, index) => ({
            id: 'ticket-' + index,
            ticketNo: 'REQ-' + String(index).padStart(3, '0'),
            plantId: 'plant-1',
            siteCode: 'PLANT01',
            description: 'Existing maintenance request ' + index,
            demandCount: 2,
            priority: 'Medium',
            status: index === 50 ? 'Completed' : 'Open',
            createdByName: 'Site Engineer',
            createdAt: '2026-12-01T10:00:00Z'
          }));
          window.Solar91PortalAPI = {
            can: () => false,
            plants: () => Promise.resolve([]),
            request: async url => {
              if (url === '/api/requirements/catalogue')
                return {items: []};
              if (url === '/api/requirements/overview')
                return {plants: 0, equipment: 0, subParts: 0, pending: 0, olderTickets: 50,
                        requests: {}, coverage: {}};
              if (url.startsWith('/api/requirements/requests?'))
                return {requests: [], total: 0};
              if (url.startsWith('/api/requirements?')) {
                const params = new URLSearchParams(url.split('?')[1]);
                const filtered = params.get('status')
                  ? tickets.filter(row => row.status === params.get('status'))
                  : tickets;
                const offset = Number(params.get('offset')) || 0;
                const limit = Number(params.get('limit')) || 50;
                return {items: filtered.slice(offset, offset + limit), total: filtered.length};
              }
              throw new Error('Unexpected request: ' + url);
            }
          };
        }""")
        page.add_script_tag(path=str(ROOT / "assets" / "js" / "requirements.js"))
        page.evaluate("Solar91PortalRequirements.show(document.getElementById('host'))")

        page.get_by_role("heading", name="Existing Plant Requirements").wait_for()
        page.get_by_text("REQ-000").wait_for()
        assert page.locator(".ep-req-legacy-table tbody tr").count() == 50
        assert page.get_by_text("Existing maintenance request 0").count() == 1

        page.locator('[data-legacy-page="next"]').click()
        page.get_by_text("REQ-050").wait_for()
        assert page.locator(".ep-req-legacy-table tbody tr").count() == 1

        page.locator('[data-legacy-filter="status"]').select_option("Open")
        page.get_by_text("REQ-000").wait_for()
        assert page.locator(".ep-req-legacy-table tbody tr").count() == 50
        assert page.get_by_text("REQ-050").count() == 0
    finally:
        page.close()


# ── Taking a ticket off the portal (migration 078) ──────────────────────────────────────────

def _open_register(page, purge, confirm=True):
    """The Requirements page with a small legacy register. `purge` holds requirements.purge."""
    page.set_content('<main id="host"></main>')
    page.evaluate("""([purge, confirm]) => {
      window.deletes = [];
      window.confirms = [];
      window.confirm = message => { window.confirms.push(message); return confirm; };
      let tickets = [
        {id: 't1', ticketNo: 'REQ-001', plantId: 'plant-1', siteCode: 'PLANT01',
         description: 'Raised twice by mistake', demandCount: 1, priority: 'Medium',
         status: 'Open', createdByName: 'Site Engineer', createdAt: '2026-12-01T10:00:00Z'},
        {id: 't2', ticketNo: 'REQ-002', plantId: 'plant-1', siteCode: 'PLANT01',
         description: 'Still needed', demandCount: 1, priority: 'Low',
         status: 'Open', createdByName: 'Site Engineer', createdAt: '2026-12-02T10:00:00Z'}
      ];
      window.Solar91PortalAPI = {
        can: permission => purge
          ? true
          : ['requirements.view', 'requirements.create', 'requirements.manage'].includes(permission),
        plants: () => Promise.resolve([]),
        request: async (url, options) => {
          if (url === '/api/requirements/catalogue') return {items: []};
          if (url === '/api/requirements/overview')
            return {plants: 0, equipment: 0, subParts: 0, pending: 0, olderTickets: tickets.length,
                    requests: {}, coverage: {}};
          if (url.startsWith('/api/requirements/requests?')) return {requests: [], total: 0};
          if (url.startsWith('/api/requirements?')) return {items: tickets, total: tickets.length};
          const remove = url.match(/^\\/api\\/requirements\\/(t\\d)$/);
          if (remove && options && options.method === 'DELETE') {
            window.deletes.push(remove[1]);
            tickets = tickets.filter(row => row.id !== remove[1]);
            return null;
          }
          throw new Error('Unexpected request: ' + url);
        }
      };
    }""", [purge, confirm])
    page.add_script_tag(path=str(ROOT / "assets" / "js" / "requirements.js"))
    page.evaluate("Solar91PortalRequirements.show(document.getElementById('host'))")
    page.get_by_role("heading", name="Existing Plant Requirements").wait_for()
    page.get_by_text("REQ-001").wait_for()


def test_an_om_head_removes_an_existing_ticket_after_confirming(chromium):
    page = chromium.new_page(viewport={"width": 1200, "height": 900})
    page.set_default_timeout(5000)
    try:
        _open_register(page, purge=True)
        rows = page.locator(".ep-req-legacy-table tbody tr")
        assert rows.count() == 2
        assert "Removing one takes it off the portal for good." in page.locator(".ep-req-legacy").inner_text()

        page.get_by_role("button", name="Remove REQ-001 from the portal").click()
        # Asked before anything is sent, and the message says it cannot be undone from here.
        confirms = page.evaluate("window.confirms")
        assert len(confirms) == 1 and "REQ-001" in confirms[0]
        assert "cannot be brought back" in confirms[0]

        page.locator(".ep-rq-notice", has_text="Removed REQ-001").wait_for()
        assert page.evaluate("window.deletes") == ["t1"]
        page.wait_for_function("document.querySelectorAll('.ep-req-legacy-table tbody tr').length === 1")
        table = page.locator(".ep-req-legacy-table").inner_text()
        assert "REQ-001" not in table
        assert "REQ-002" in table
    finally:
        page.close()


def test_saying_no_to_the_confirmation_sends_nothing(chromium):
    page = chromium.new_page(viewport={"width": 1200, "height": 900})
    page.set_default_timeout(5000)
    try:
        _open_register(page, purge=True, confirm=False)
        page.get_by_role("button", name="Remove REQ-001 from the portal").click()
        assert page.evaluate("window.confirms").__len__() == 1
        assert page.evaluate("window.deletes") == []
        assert page.locator(".ep-req-legacy-table tbody tr").count() == 2
    finally:
        page.close()


def test_without_the_permission_there_is_no_remove_button_at_all(chromium):
    """Including for an Assignee or Administration, who manage requirements but do not hold it."""
    page = chromium.new_page(viewport={"width": 1200, "height": 900})
    page.set_default_timeout(5000)
    try:
        _open_register(page, purge=False)
        assert page.locator('[data-rq-act="legacy-remove"]').count() == 0
        assert page.locator(".ep-req-legacy-table thead th").count() == 8
        assert "takes it off the portal" not in page.locator(".ep-req-legacy").inner_text()
    finally:
        page.close()
