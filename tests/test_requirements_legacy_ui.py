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
