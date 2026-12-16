/**
 * sidebar-notifications.js — The sidebar's small status dots and numbers.
 *
 * One endpoint (GET /api/notifications/sidebar), already scoped per role and plant on the
 * server, drives every dot: Module Cleaning's "plants whose work today an Assignee or O&M Head
 * has not approved yet" and PM's "plants awaiting approval", Site Issues,
 * Health's three separate counters (Site Issues, Inverter breakdowns, String breakdowns),
 * Requirements, the Plants group's "plants needing attention" total, and each expanded plant's
 * own per-page dots (via Solar91PortalNav.setPlantNotifications, mirroring the existing
 * per-plant inverter-alert dot in navigation.js).
 *
 * Polling reuses the same cadence and triggers as the notification bell (notifications.js) --
 * visibility, connectivity and the portal's own data-invalidated event -- rather than adding a
 * second independent interval loop.
 */
(function (global) {
  "use strict";

  var POLL_MS = 60000;
  var latest = null;
  var timer = null;

  function api() { return global.Solar91PortalAPI; }
  function nav() { return global.Solar91PortalNav; }
  function fmt() { return global.Solar91PortalFormat; }

  function plural(count, singular, pluralForm) {
    return count === 1 ? singular : (pluralForm || singular + "s");
  }

  function setBadge(selector, count, label) {
    var el = document.querySelector(selector);
    if (!el) return;
    var n = Number(count) || 0;
    if (!n) { el.hidden = true; return; }
    el.hidden = false;
    var num = el.querySelector(".ep-nav-notify__count");
    if (num) num.textContent = String(n);
    var text = fmt() ? fmt().escape(label) : label;
    el.setAttribute("title", text);
    el.setAttribute("aria-label", text);
  }

  function render(body) {
    if (!body) return;
    var o = body.overview || {};
    var plants = body.plants || {};

    setBadge('[data-nav-notify="washing_pending"]', o.washing_pending_plants,
      o.washing_pending_plants + " " + plural(o.washing_pending_plants, "plant") +
      " awaiting today's Module Cleaning approval");
    setBadge('[data-nav-notify="pm_pending"]', o.pm_pending_plants,
      o.pm_pending_plants + " " + plural(o.pm_pending_plants, "plant") + " awaiting PM approval");
    setBadge('[data-nav-notify="requirements_open"]', o.requirements_open,
      o.requirements_open + " " + plural(o.requirements_open, "requirement") + " awaiting action");
    setBadge('[data-nav-notify="spare_parts_low"]', o.spare_parts_low,
      o.spare_parts_low + " " + plural(o.spare_parts_low, "spare part") + " at or below minimum stock");
    setBadge('[data-nav-notify="spare_parts_out"]', o.spare_parts_out,
      o.spare_parts_out + " " + plural(o.spare_parts_out, "spare part") + " out of stock");
    setBadge('[data-nav-notify="health_issues"]', o.open_site_issues,
      o.open_site_issues + " currently open " + plural(o.open_site_issues, "site issue"));
    setBadge('[data-nav-notify="health_inverter"]', o.inverter_breakdowns,
      o.inverter_breakdowns + " active " + plural(o.inverter_breakdowns, "inverter breakdown"));
    setBadge('[data-nav-notify="health_string"]', o.string_breakdowns,
      o.string_breakdowns + " active " + plural(o.string_breakdowns, "string breakdown"));
    setBadge('[data-nav-notify="plants_attention"]', plants.attention_count,
      plants.attention_count + " " + plural(plants.attention_count, "plant") + " need attention");

    if (nav() && typeof nav().setPlantNotifications === "function") {
      nav().setPlantNotifications(plants.by_site_code || {});
    }
  }

  function refresh() {
    var client = api();
    if (!client || typeof client.request !== "function") return Promise.resolve(null);
    if (document.visibilityState !== "visible") return Promise.resolve(null);
    return client.request("/api/notifications/sidebar").then(function (body) {
      latest = body;
      render(body);
      return body;
    }).catch(function () { return null; });
  }

  /**
   * Only a click on the dot/number itself (not the rest of the row) pre-filters the page it
   * opens to -- the row's own normal click behaviour (opening the page unfiltered) is untouched.
   * The prefill globals reused here are the exact ones overview.js already sets before the same
   * navigation calls: pm-tracking.js already read `prefill.status` through navigation.js's own
   * `opts.prefill`, so it needed nothing more; washing-board.js read `global.Solar91WashingBoardPrefill`
   * directly but never looked at its `status` field at all, so this "awaiting" request was silently
   * dropped until `show()` was fixed to apply it (and to default the date to today, since an entry
   * status with no date to compare against matches nothing).
   */
  function applyPrefillForClick(target, pageId) {
    if (!target || !target.closest || !target.closest("[data-nav-notify]")) return;
    if (pageId === "washing") {
      global.Solar91WashingBoardPrefill = { plant: "__all", cycle: "all", status: "awaiting" };
    } else if (pageId === "pm") {
      global.Solar91PMPrefill = { status: "Awaiting review", plant: "__all" };
    }
  }

  function schedule() {
    if (timer) global.clearTimeout(timer);
    timer = global.setTimeout(function () {
      refresh().then(schedule);
    }, POLL_MS);
  }

  function init() {
    refresh().then(schedule);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") refresh();
    });
    global.addEventListener("online", refresh);
    document.addEventListener("portal:data-invalidated", refresh);
  }

  global.Solar91SidebarNotify = {
    init: init,
    refresh: refresh,
    getLatest: function () { return latest; },
    applyPrefillForClick: applyPrefillForClick,
  };
}(window));
