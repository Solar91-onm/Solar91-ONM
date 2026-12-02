"""Mobile/PWA notification alerts stay compact and do not cover the work view."""
from pathlib import Path
from tests.test_site_issue_responsibility_dialog import chromium

ROOT = Path(__file__).resolve().parents[1]


def test_mobile_notification_bubble_is_compact_and_scroll_limited(chromium):
    page = chromium.new_page(viewport={"width": 390, "height": 844})
    try:
        page.set_content('''<div class="ep-notification-alerts" role="region">
          <div class="ep-toast ep-notification-alert">
            <div class="ep-alert-bell"><svg viewBox="0 0 48 48" width="48" height="48"></svg></div>
            <div class="ep-toast__body"><span class="ep-alert-label">Preventive maintenance</span>
              <strong class="ep-toast__title">PM activity assigned</strong>
              <span class="ep-toast__text">A new activity has been assigned to your plant. Please review the checklist and complete the required work.</span>
            </div>
            <div class="ep-toast__actions"><button class="ep-toast__view">View</button><button class="ep-toast__close">×</button></div>
          </div>
        </div>''')
        page.add_style_tag(path=str(ROOT / "assets/css" / "tokens.css"))
        page.add_style_tag(path=str(ROOT / "assets/css" / "notifications.css"))
        metrics = page.locator('.ep-notification-alert').evaluate('''el => {
          const rect=el.getBoundingClientRect();
          const bell=el.querySelector('.ep-alert-bell').getBoundingClientRect();
          const host=el.parentElement;
          return {width:rect.width,height:rect.height,bellWidth:bell.width,bellHeight:bell.height,
            hostMaxHeight:getComputedStyle(host).maxHeight,hostOverflow:getComputedStyle(host).overflowY,
            titleSize:getComputedStyle(el.querySelector('.ep-toast__title')).fontSize};
        }''')
        assert metrics['width'] <= 374
        assert metrics['height'] < 150
        assert 32 <= metrics['bellWidth'] <= 34 and 32 <= metrics['bellHeight'] <= 34
        assert metrics['hostOverflow'] == 'auto'
        assert 12 <= float(metrics['titleSize'].replace('px', '')) <= 14.5
    finally:
        page.close()
