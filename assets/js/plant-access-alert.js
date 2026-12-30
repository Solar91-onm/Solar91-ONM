/**
 * plant-access-alert.js — the pop-up an O&M Head or Assignee gets the moment a Site Engineer
 * asks for a plant.
 *
 * The problem it solves: a request raised from the dashboard's Request button sat silently in
 * `plant_relocation_requests` until somebody happened to open Site Engineer and Security and
 * look. Reviewers were checking that page over and over, nearly always to find it empty, and a
 * person could be standing at a plant they could not open while their request waited unseen.
 *
 * What this does: for the two roles that may decide them -- O&M Head and Assignee, exactly the
 * roles `relocation_requests.manage` is granted to -- it polls the pending queue and raises a
 * modal when a request appears that this browser has not shown yet. The decision itself can be
 * taken in the dialog, with the same two endpoints the Security page calls, so an answer no
 * longer costs a page visit at all.
 *
 * What it deliberately does NOT do:
 *   - It never pops twice for the same request. Each id it has shown is remembered in
 *     localStorage, per user; closing the dialog is an answer of "not now", not a mistake to
 *     correct by nagging. The request stays in the bell (event `plant_access_requested`) and on
 *     the Security page either way, and a NEW request re-opens the dialog with everything still
 *     pending listed, so nothing is lost.
 *   - It never polls for a role that cannot act: a Site Engineer runs none of this.
 *   - It adds no second timer cadence: 60s, visibility-gated, the same triggers as the bell
 *     (sidebar-notifications.js), and the request is one small list of pending rows.
 */
(function (global) {
  "use strict";

  /** Matches the notification bell's cadence; see the file comment. */
  var POLL_MS = 60000;
  var SEEN_KEY = "solar91:plant-access-seen";
  /** Ids kept per user, newest last. Plenty for any real queue, and bounded. */
  var SEEN_MAX = 200;

  var pending = [];
  var overlay = null;
  var timer = null;
  var busy = Object.create(null);
  var rejectingId = "";
  var rejectNote = "";
  var notice = "";
  var noticeIsError = false;

  function api() { return global.Solar91PortalAPI; }

  function esc(value) {
    var fmt = global.Solar91PortalFormat;
    if (fmt && typeof fmt.escape === "function") return fmt.escape(value);
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  /** UI gate only; every endpoint below re-checks the role on the server. */
  function canReview() {
    var client = api();
    return !!(client && typeof client.can === "function" && client.can("relocation_requests.manage"));
  }

  function seenKey() {
    var client = api();
    var user = client && typeof client.currentUser === "function" ? client.currentUser() : null;
    return SEEN_KEY + ":" + ((user && user.id) || "anon");
  }

  function readSeen() {
    try {
      var raw = global.localStorage.getItem(seenKey());
      var list = raw ? JSON.parse(raw) : [];
      return Object.prototype.toString.call(list) === "[object Array]" ? list : [];
    } catch (err) {
      // Private browsing, a full quota or a corrupt value: show the dialog rather than hide it.
      return [];
    }
  }

  function markSeen(ids) {
    try {
      var kept = readSeen();
      ids.forEach(function (id) { if (kept.indexOf(id) === -1) kept.push(id); });
      global.localStorage.setItem(seenKey(), JSON.stringify(kept.slice(-SEEN_MAX)));
    } catch (err) { /* remembering is a courtesy; the dialog still works without it */ }
  }

  // ── The dialog ──────────────────────────────────────────────────────────

  function requestLine(req) {
    var who = esc(req.userName || "A site engineer");
    var from = esc(req.fromSiteCode);
    var to = esc(req.toSiteCode);
    // The two kinds are decided differently -- one gives up a plant, the other does not -- so
    // they must never read alike here, exactly as on the Security page.
    if (req.requestKind === "transfer") {
      return '<span class="ep-pac__kind is-transfer">Transfer</span>' +
        "<strong>" + who + "</strong> has moved: <span class=\"ep-pac__route\">" + from +
        ' <span aria-hidden="true">\u2192</span> ' + to + "</span>" +
        '<span class="ep-pac__consequence">Confirming grants access at ' + to +
          " and withdraws access at every plant they hold today, starting with " + from +
          ". Their register entry, mobile number and reporting manager move with them.</span>";
    }
    return '<span class="ep-pac__kind is-add">Added access</span>' +
      "<strong>" + who + "</strong> (currently on <strong>" + from +
      "</strong>) wants access to <strong>" + to + "</strong> as well" +
      '<span class="ep-pac__consequence">Confirming adds ' + to + ". Access at " + from +
        " is kept.</span>";
  }

  function itemHTML(req) {
    var working = !!busy[req.id];
    var rejecting = rejectingId === req.id;
    return '<li class="ep-pac__item">' +
      '<div class="ep-pac__info">' + requestLine(req) +
        (req.note ? '<div class="ep-pac__note">\u201c' + esc(req.note) + "\u201d</div>" : "") +
        (rejecting
          ? '<div class="ep-pac__reject-form">' +
              '<label for="ep-pac-note-' + esc(req.id) + '">Why is this being turned down? ' +
                "The requester sees this.</label>" +
              '<textarea id="ep-pac-note-' + esc(req.id) + '" rows="2" maxlength="1000" ' +
                'data-pac-reject-note placeholder="Optional, but far more use than a bare ' +
                'rejection">' + esc(rejectNote) + "</textarea>" +
            "</div>"
          : "") +
      "</div>" +
      '<div class="ep-pac__actions">' +
        (rejecting
          ? '<button type="button" class="ep-pd__btn ep-pd__btn--danger" data-pac-reject-send="' +
              esc(req.id) + '"' + (working ? " disabled" : "") + ">" +
              (working ? "Working\u2026" : "Send rejection") + "</button>" +
            '<button type="button" class="ep-pd__btn" data-pac-reject-cancel' +
              (working ? " disabled" : "") + ">Cancel</button>"
          : '<button type="button" class="ep-pd__btn ep-pd__btn--primary" data-pac-confirm="' +
              esc(req.id) + '"' + (working ? " disabled" : "") + ">" +
              (working ? "Working\u2026" : "Confirm") + "</button>" +
            '<button type="button" class="ep-pd__btn" data-pac-reject="' + esc(req.id) + '"' +
              (working ? " disabled" : "") + ">Reject</button>") +
      "</div>" +
    "</li>";
  }

  function render() {
    if (!overlay) return;
    var held = overlay.contains(global.document.activeElement);
    var count = pending.length;
    overlay.innerHTML =
      '<section class="ep-pd__modal ep-pac__modal" role="dialog" aria-modal="true" ' +
        'aria-labelledby="ep-pac-title">' +
        '<header class="ep-pd__modal-head">' +
          '<div><h2 id="ep-pac-title">' +
            (!count ? "Plant access requests"
                    : count === 1 ? "A plant access request is waiting"
                                  : count + " plant access requests are waiting") + "</h2>" +
            '<p>Raised from the dashboard\u2019s Request button. Decide here, or leave it for ' +
              "the Site Engineer and Security page.</p></div>" +
          '<button class="ep-pd__x" type="button" data-pac-close aria-label="Close">\u00d7</button>' +
        "</header>" +
        (count
          ? '<ul class="ep-pac__list">' + pending.map(itemHTML).join("") + "</ul>"
          : '<p class="ep-pac__done">Nothing else is waiting.</p>') +
        (notice
          ? '<p class="ep-pac__notice' + (noticeIsError ? " is-error" : "") + '" role="status">' +
              esc(notice) + "</p>"
          : "") +
        '<footer class="ep-pd__modal-foot">' +
          '<button type="button" class="ep-pd__btn" data-pac-open-page>Open Site Engineer and ' +
            "Security</button>" +
          '<button type="button" class="ep-pd__btn ep-pd__btn--primary" data-pac-close>Close' +
          "</button>" +
        "</footer>" +
      "</section>";
    // Focus is placed when the dialog first takes it, never stolen back afterwards: a re-render
    // behind someone who is typing a rejection reason must not move their caret.
    if (!held) {
      var focusTarget = overlay.querySelector("[data-pac-reject-note]") ||
        overlay.querySelector("[data-pac-confirm]") || overlay.querySelector("[data-pac-close]");
      if (focusTarget) focusTarget.focus();
    }
  }

  function close() {
    if (!overlay) return;
    overlay.remove();
    overlay = null;
    rejectingId = "";
    rejectNote = "";
    notice = "";
    noticeIsError = false;
  }

  function open() {
    if (overlay) { render(); return; }
    overlay = global.document.createElement("div");
    overlay.className = "ep-pd__overlay ep-pac__overlay";
    overlay.addEventListener("click", onClick);
    overlay.addEventListener("input", function (ev) {
      if (ev.target && ev.target.hasAttribute("data-pac-reject-note")) rejectNote = ev.target.value;
    });
    global.document.body.appendChild(overlay);
    render();
  }

  function showNotice(text, isError) {
    notice = text;
    noticeIsError = !!isError;
  }

  function onClick(ev) {
    var target = ev.target;
    if (!target || !target.closest) return;
    // A click on the backdrop itself closes; a click inside the dialog never does.
    if (target === overlay || target.closest("[data-pac-close]")) { close(); return; }
    var openPage = target.closest("[data-pac-open-page]");
    if (openPage) {
      close();
      var navBtn = global.document.querySelector('[data-nav="security"]');
      if (navBtn) navBtn.click();
      return;
    }
    var confirmBtn = target.closest("[data-pac-confirm]");
    if (confirmBtn) { decide(confirmBtn.getAttribute("data-pac-confirm"), "confirm"); return; }
    var rejectBtn = target.closest("[data-pac-reject]");
    if (rejectBtn) {
      rejectingId = rejectBtn.getAttribute("data-pac-reject");
      rejectNote = "";
      render();
      return;
    }
    if (target.closest("[data-pac-reject-cancel]")) {
      rejectingId = "";
      rejectNote = "";
      render();
      return;
    }
    var send = target.closest("[data-pac-reject-send]");
    if (send) decide(send.getAttribute("data-pac-reject-send"), "reject");
  }

  /**
   * Confirm or reject, from the dialog, through the same endpoints the Security page uses.
   *
   * A confirmation changes who may open which plant, so the cached plant list every other view
   * reads is refreshed afterwards -- the Security page does the same, for the same reason.
   */
  function decide(id, action) {
    var client = api();
    if (!id || busy[id] || !client) return;
    var note = rejectNote.trim();
    busy[id] = true;
    render();
    client.request("/api/relocation-requests/" + id + "/" + action, {
      method: "POST",
      body: action === "reject" ? { note: note || null } : {}
    }).then(function (result) {
      delete busy[id];
      pending = pending.filter(function (req) { return req.id !== id; });
      rejectingId = "";
      rejectNote = "";
      if (action === "confirm") {
        showNotice((result && result.decisionNote) || "Confirmed. The register has been updated.",
          false);
      } else {
        showNotice(note ? "Request rejected, with your reason." : "Request rejected.", false);
      }
      render();
      // Other views must not keep a stale idea of who may open which plant.
      if (action === "confirm" && typeof client.plants === "function") client.plants(true);
      if (global.Solar91SidebarNotify && global.Solar91SidebarNotify.refresh) {
        global.Solar91SidebarNotify.refresh();
      }
    }).catch(function (error) {
      delete busy[id];
      showNotice("Could not " + action + " this request: " +
        ((error && error.message) || "please try again."), true);
      render();
    });
  }

  // ── The poll ────────────────────────────────────────────────────────────

  function refresh() {
    var client = api();
    if (!client || typeof client.request !== "function" || !canReview()) {
      return Promise.resolve(null);
    }
    if (global.document.visibilityState !== "visible") return Promise.resolve(null);
    // A decision already on its way owns the list until it answers; a poll landing in the middle
    // would redraw the row it is deciding.
    for (var id in busy) { if (busy[id]) return Promise.resolve(null); }
    return client.request("/api/relocation-requests").then(function (rows) {
      var before = pending.map(function (req) { return req.id; }).join(",");
      pending = rows || [];
      var after = pending.map(function (req) { return req.id; }).join(",");
      if (!pending.length) {
        // Someone else answered the last one while the dialog stood open. A dialog still
        // showing the outcome of this reviewer's own decision stays until they close it.
        if (overlay && !notice) close();
        else if (overlay && before !== after) render();
        return pending;
      }
      var ids = pending.map(function (req) { return req.id; });
      var seen = readSeen();
      var unseen = ids.filter(function (id) { return seen.indexOf(id) === -1; });
      if (unseen.length) {
        markSeen(ids);
        open();
      } else if (overlay && before !== after) {
        // Only when the queue itself moved: an unchanged poll must leave the dialog alone.
        render();
      }
      return pending;
    }).catch(function () { return null; });
  }

  function schedule() {
    if (timer) global.clearTimeout(timer);
    timer = global.setTimeout(function () { refresh().then(schedule); }, POLL_MS);
  }

  function init() {
    if (!canReview()) return;
    refresh().then(schedule);
    global.document.addEventListener("visibilitychange", function () {
      if (global.document.visibilityState === "visible") refresh();
    });
    global.addEventListener("online", refresh);
    global.document.addEventListener("portal:data-invalidated", refresh);
    global.document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && overlay) close();
    });
  }

  global.Solar91PlantAccessAlert = {
    init: init,
    refresh: refresh,
    close: close,
    isOpen: function () { return !!overlay; },
    getPending: function () { return pending.slice(); }
  };
}(window));
