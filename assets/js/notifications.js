/**
 * notifications.js — the portal's notification centre: the top-bar bell, its panel, and the
 * bottom-right toasts.
 *
 * One shared poller for the whole portal. No page starts its own interval: every module that
 * wants the badge refreshed calls `Solar91PortalNotifications.refresh()`, and the poller itself
 * only runs while the tab is visible, backs off on failure, and never has two requests in
 * flight. The unread badge comes from one cheap `/api/notifications/summary` call; the list
 * itself is fetched when the panel is opened and paginated with a keyset cursor.
 *
 * Toasts are a controlled queue: at most three on screen, identical messages collapse instead of
 * stacking, a success disappears on its own and a failure stays until it is dismissed. A toast
 * only ever reports what the server has already confirmed — the modules call it after a
 * successful response, never before.
 */
(function (global) {
  "use strict";

  const api = () => global.Solar91PortalAPI;
  const nav = () => global.Solar91PortalNav;
  const esc = value => global.Solar91PortalFormat
    ? global.Solar91PortalFormat.escape(value == null ? "" : value)
    : String(value == null ? "" : value).replace(/[&<>"']/g, c =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // ── Toasts ────────────────────────────────────────────────────────────────

  const TOAST_MAX = 3;
  const TOAST_MS = { notification: 18000, success: 4500, info: 5000, alert: 10000, error: 0, critical: 0 };
  let toastHost = null;
  let alertHost = null;
  const live = new Map();          // key -> { node, timer }
  const waiting = [];              // queued while three are already on screen

  function host(notification) {
    if (notification) {
      if (alertHost && alertHost.isConnected) return alertHost;
      alertHost = document.createElement("div");
      alertHost.className = "ep-notification-alerts";
      alertHost.setAttribute("role", "region");
      alertHost.setAttribute("aria-label", "New task notifications");
      document.body.appendChild(alertHost);
      return alertHost;
    }
    if (toastHost && toastHost.isConnected) return toastHost;
    toastHost = document.createElement("div");
    toastHost.className = "ep-toasts";
    toastHost.setAttribute("role", "region");
    toastHost.setAttribute("aria-label", "Notifications");
    document.body.appendChild(toastHost);
    return toastHost;
  }

  function dismissToast(key) {
    const entry = live.get(key);
    if (!entry) return;
    if (entry.timer) clearTimeout(entry.timer);
    live.delete(key);
    entry.node.classList.add("is-leaving");
    setTimeout(() => { entry.node.remove(); pump(); }, 160);
  }

  function pump() {
    while (live.size < TOAST_MAX && waiting.length) paint(waiting.shift());
  }

  // Small, local vector illustrations: no image requests or icon library required.
  function taskIllustration(category, critical) {
    const common = '<svg viewBox="0 0 48 48" width="48" height="48" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">';
    if (critical) return { kind: "critical", svg: common + '<path d="M21 8a3.5 3.5 0 0 1 6 0l15 26a3.5 3.5 0 0 1-3 5H9a3.5 3.5 0 0 1-3-5Z" fill="#fff"/><path d="M24 17v10m0 6h.01" stroke-width="3.5"/></svg>' };
    const art = {
      issue: '<path d="M30 9a11 11 0 0 0-12 15L8 34a4 4 0 0 0 6 6l10-10A11 11 0 0 0 39 18l-7 6-6-6 6-7Z" fill="#fff"/><path d="M11 12v6m-3-3h6m23 18v6m-3-3h6" stroke-width="1.7"/>',
      pm: '<rect x="11" y="10" width="26" height="32" rx="5" fill="#fff"/><rect x="18" y="6" width="12" height="8" rx="3" fill="#dbeafe"/><path d="m17 23 4 4 9-9m-13 15h14" stroke-width="2.5"/><path d="M40 6v7m-3.5-3.5h7" stroke-width="1.5"/>',
      washing: '<circle cx="30" cy="16" r="7" fill="#fff2a5"/><path d="M30 3v4m0 18v4M17 16h4m18 0h4M21 7l3 3m12 12 3 3m0-18-3 3" stroke-width="1.6"/><path d="M8 18C8 18 1 27 1 32a8 8 0 0 0 16 0c0-5-9-14-9-14Z" transform="translate(5 -1)" fill="#fff"/><path d="M11 32a3 3 0 0 0 3 3" stroke="#0284c7"/><path d="M25 32h15l-3 8H22Z" fill="#fff"/><path d="M29 32l-3 8m8-8-3 8" stroke-width="1.5"/>',
      general: '<path d="M35 20a11 11 0 0 0-22 0c0 9-5 12-5 12h32s-5-3-5-12Z" fill="#fff"/><path d="M20 37q4 5 8 0M8 10l-3 5m35-5 3 5"/><circle cx="20" cy="23" r="1.5" fill="currentColor" stroke="none"/><circle cx="28" cy="23" r="1.5" fill="currentColor" stroke="none"/><path d="M21 27q3 3 6 0"/>'
    };
    const kind = Object.prototype.hasOwnProperty.call(art, category) ? category : "general";
    return { kind: kind, svg: common + art[kind] + "</svg>" };
  }

  function paint(toast) {
    const key = toast.key;
    const existing = live.get(key);
    if (existing) {                                   // same message again: don't stack it
      if (existing.timer) clearTimeout(existing.timer);
      const ms = toast.notification ? (toast.tone === "critical" ? 25000 : 18000) : (TOAST_MS[toast.tone] != null ? TOAST_MS[toast.tone] : TOAST_MS.info);
      existing.timer = ms ? setTimeout(() => dismissToast(key), ms) : null;
      existing.node.classList.remove("is-repeat");
      void existing.node.offsetWidth;
      existing.node.classList.add("is-repeat");
      return;
    }
    const node = document.createElement("div");
    node.className = "ep-toast ep-toast--" + (toast.tone || "info") + (toast.notification ? " ep-notification-alert" : "");
    node.setAttribute("role", toast.tone === "error" || toast.tone === "critical" ? "alert" : "status");
    const art = toast.notification ? taskIllustration(toast.category, toast.tone === "critical") : null;
    if (art) node.dataset.alertKind = art.kind;
    node.innerHTML =
      (art ? '<div class="ep-alert-bell" aria-hidden="true">' + art.svg + '</div>' : "") +
      '<div class="ep-toast__body">' +
        (toast.notification ? '<span class="ep-alert-label">' + esc(toast.label || "New notification") + '</span>' : "") +
        '<strong class="ep-toast__title">' + esc(toast.title) + "</strong>" +
        (toast.message ? '<span class="ep-toast__text">' + esc(toast.message) + "</span>" : "") +
      "</div>" +
      '<div class="ep-toast__actions">' +
        (toast.action ? '<button type="button" class="ep-toast__view" data-toast-action>' +
          esc(toast.action.label || "View") + "</button>" : "") +
        '<button type="button" class="ep-toast__close" data-toast-close aria-label="Dismiss">&times;</button>' +
      "</div>";
    host(toast.notification).appendChild(node);
    const ms = toast.notification ? (toast.tone === "critical" ? 25000 : 18000) : (TOAST_MS[toast.tone] != null ? TOAST_MS[toast.tone] : TOAST_MS.info);
    const entry = { node: node, timer: ms ? setTimeout(() => dismissToast(key), ms) : null };
    live.set(key, entry);
    node.addEventListener("click", ev => {
      if (ev.target.closest("[data-toast-close]")) { dismissToast(key); return; }
      if (ev.target.closest("[data-toast-action]") && toast.action && typeof toast.action.run === "function") {
        dismissToast(key);
        toast.action.run();
      }
    });
  }

  /** Show one toast. `tone`: success | info | alert | error | critical. */
  function toast(options) {
    const opts = typeof options === "string" ? { title: options } : (options || {});
    if (!opts.title) return;
    const item = {
      key: opts.key || ((opts.tone || "info") + "|" + opts.title + "|" + (opts.message || "")),
      title: opts.title,
      message: opts.message || "",
      tone: opts.tone || "info",
      action: opts.action || null, notification: !!opts.notification, label: opts.label || "", category: opts.category || "general"
    };
    if (live.has(item.key) || live.size < TOAST_MAX) paint(item);
    else {
      const queued = waiting.findIndex(t => t.key === item.key);
      if (queued !== -1) waiting[queued] = item;        // deduplicated in the queue too
      else {
        waiting.push(item);
        while (waiting.length > 12) waiting.shift();
      }
    }
  }

  global.Solar91PortalToast = {
    show: toast,
    success: (title, message) => toast({ title: title, message: message, tone: "success" }),
    info: (title, message) => toast({ title: title, message: message, tone: "info" }),
    alert: (title, message, action) => toast({ title: title, message: message, tone: "alert", action: action }),
    error: (title, message) => toast({ title: title, message: message, tone: "error" }),
    dismissAll: () => { Array.from(live.keys()).forEach(dismissToast); waiting.length = 0; }
  };

  // ── The bell and its panel ────────────────────────────────────────────────

  const state = {
    ready: false,
    open: false,
    filter: "all",            // all | unread | actions
    unread: 0,
    actions: [],
    items: [],
    nextBefore: null,
    nextBeforeId: null,
    hasMore: false,
    loading: false,
    error: "",
    inflight: null,
    listToken: 0,
    backoff: 60000,
    announced: new Set(),     // notification ids already toasted in this tab
    timer: null
  };

  let audio = null;
  let soundEnabled = false;
  let ringTimer = null;

  /** The chime is a per-user choice, remembered like the issue-details preference. */
  function soundKey() {
    const api = global.Solar91PortalAPI;
    const user = api && api.currentUser ? api.currentUser() : null;
    return "solar91NotificationSound:" + String((user && (user.id || user.email)) || "anonymous");
  }
  function soundWanted() {
    try { return localStorage.getItem(soundKey()) === "true"; } catch (_) { return false; }
  }
  function rememberSound(on) {
    try { localStorage.setItem(soundKey(), on ? "true" : "false"); } catch (_) { /* preference only */ }
  }

  /**
   * A browser only lets an AudioContext start from a real user gesture, so a remembered choice
   * cannot simply be restored on load. Arm it instead: the first tap or key anywhere in the
   * portal turns the chime back on, with no prompt and nothing for the user to find again.
   */
  function restoreSound() {
    if (soundEnabled || !soundWanted()) return;
    const arm = function () {
      document.removeEventListener("pointerdown", arm, true);
      document.removeEventListener("keydown", arm, true);
      if (soundEnabled || !soundWanted()) return;
      try {
        const Audio = global.AudioContext || global.webkitAudioContext;
        if (!Audio) return;
        audio = audio || new Audio();
        audio.resume().then(() => { soundEnabled = true; render(); }).catch(() => {});
      } catch (_) { /* visual alerts are independent of audio */ }
    };
    document.addEventListener("pointerdown", arm, true);
    document.addEventListener("keydown", arm, true);
  }

  function toggleSound() {
    if (soundEnabled) { soundEnabled = false; rememberSound(false); render(); return; }
    try {
      const Audio = global.AudioContext || global.webkitAudioContext;
      if (!Audio) throw new Error("Sound unavailable");
      audio = audio || new Audio();
      audio.resume().then(() => { soundEnabled = true; rememberSound(true); render(); chime(); }).catch(() => {});
    } catch (_) { global.Solar91PortalToast.info("Sound unavailable", "Visual alerts will still appear."); }
  }
  function chime() {
    if (!soundEnabled || !audio || audio.state !== "running" || document.visibilityState !== "visible") return;
    try {
      [660, 880].forEach((freq, i) => {
        const t = audio.currentTime + i * 0.13;
        const osc = audio.createOscillator(), gain = audio.createGain();
        osc.type = "sine"; osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.001, t); gain.gain.exponentialRampToValueAtTime(0.09, t + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.001, t + 0.19);
        osc.connect(gain); gain.connect(audio.destination); osc.start(t); osc.stop(t + 0.2);
      });
    } catch (_) { /* visual alerts are independent of audio */ }
  }
  function ringBell() {
    const bell = el("[data-notification-toggle]");
    if (!bell) return;
    bell.classList.remove("is-ringing"); void bell.offsetWidth; bell.classList.add("is-ringing");
    if (ringTimer) clearTimeout(ringTimer);
    ringTimer = setTimeout(() => bell.classList.remove("is-ringing"), 2200);
    chime();
  }

  const BASE_INTERVAL = 60000;
  const MAX_INTERVAL = 600000;

  function el(selector) { return document.querySelector(selector); }

  function restoreAnnounced() {
    try {
      const saved = JSON.parse(sessionStorage.getItem("solar91Portal.toastedNotifications") || "[]");
      if (Array.isArray(saved)) saved.slice(-200).forEach(id => state.announced.add(id));
    } catch (_) { /* a private window simply re-announces once */ }
  }

  function rememberAnnounced() {
    try {
      sessionStorage.setItem("solar91Portal.toastedNotifications",
        JSON.stringify(Array.from(state.announced).slice(-200)));
    } catch (_) { /* nothing to do: the badge is still correct */ }
  }

  function when(value) {
    if (!value) return "";
    const then = new Date(value);
    if (isNaN(then.getTime())) return "";
    const seconds = Math.round((Date.now() - then.getTime()) / 1000);
    if (seconds < 60) return "just now";
    if (seconds < 3600) return Math.floor(seconds / 60) + " min ago";
    if (seconds < 86400) return Math.floor(seconds / 3600) + " h ago";
    if (seconds < 604800) return Math.floor(seconds / 86400) + " d ago";
    return new Intl.DateTimeFormat("en-IN", {
      day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata"
    }).format(then);
  }

  const CATEGORY_LABEL = {
    issue: "Site issue", pm: "Preventive Maintenance", washing: "Module Cleaning",
    task: "Work order", access: "Access", general: "Portal"
  };

  function badge() {
    const button = el("[data-notification-toggle]");
    const count = el("[data-notification-count]");
    if (!button || !count) return;
    const unread = state.unread;
    count.textContent = unread > 99 ? "99+" : String(unread);
    count.hidden = !unread;
    const actions = state.actions.reduce((sum, a) => sum + (a.count || 0), 0);
    button.setAttribute("aria-label", unread
      ? unread + " unread notification" + (unread === 1 ? "" : "s")
      : "Notifications");
    button.classList.toggle("has-unread", !!unread);
    button.classList.toggle("has-actions", !!actions);
  }

  function itemHTML(item) {
    const link = item.link || {};
    const where = [link.plant_name, link.site_code].filter(Boolean).join(" · ");
    return '<li class="ep-note ep-note--' + esc(item.tone || "blue") +
      (item.read ? "" : " is-unread") + '" data-note-id="' + esc(item.id) + '">' +
      '<button type="button" class="ep-note__main" data-note-open="' + esc(item.id) + '">' +
        '<span class="ep-note__head">' +
          '<span class="ep-note__cat">' + esc(CATEGORY_LABEL[item.category] || "Portal") + "</span>" +
          (item.priority && item.priority !== "normal"
            ? '<span class="ep-note__priority">' + esc(item.priority) + "</span>" : "") +
          '<span class="ep-note__time">' + esc(when(item.created_at)) + "</span>" +
        "</span>" +
        '<strong class="ep-note__title">' + esc(item.title) + "</strong>" +
        (item.message ? '<span class="ep-note__text">' + esc(item.message) + "</span>" : "") +
        (where ? '<span class="ep-note__where">' + esc(where) + "</span>" : "") +
      "</button>" +
      (item.read ? "" : '<button type="button" class="ep-note__read" data-note-read="' +
        esc(item.id) + '" title="Mark as read" aria-label="Mark as read">Mark read</button>') +
      "</li>";
  }

  function actionsHTML() {
    if (!state.actions.length) {
      return '<div class="ep-note-empty"><strong>Nothing is waiting for you</strong>' +
        "<p>Approvals, permission requests and overdue work appear here until they are resolved.</p></div>";
    }
    return '<ul class="ep-note-list">' + state.actions.map(action =>
      '<li class="ep-note ep-note--' + esc(action.tone || "amber") + ' is-action">' +
        '<button type="button" class="ep-note__main" data-action-open="' + esc(action.page || "") +
          '" data-action-plant="' + esc(action.site_code || "") + '">' +
          '<span class="ep-note__head"><span class="ep-note__cat">Action required</span></span>' +
          '<strong class="ep-note__title">' + esc(action.label) + "</strong>" +
          '<span class="ep-note__text">' + esc(action.count) + " item" + (action.count === 1 ? "" : "s") +
          " · stays until resolved</span>" +
        "</button></li>").join("") + "</ul>";
  }

  function listHTML() {
    if (state.filter === "actions") return actionsHTML();
    if (state.loading && !state.items.length) {
      return '<div class="ep-note-empty" role="status">Loading notifications…</div>';
    }
    if (state.error && !state.items.length) {
      return '<div class="ep-note-empty" role="alert"><strong>Notifications unavailable</strong><p>' +
        esc(state.error) + '</p><button type="button" class="ep-note-retry" data-note-retry>Try again</button></div>';
    }
    if (!state.items.length) {
      return '<div class="ep-note-empty"><strong>' +
        (state.filter === "unread" ? "Nothing unread" : "No notifications yet") +
        "</strong><p>Assignments, approvals and alerts for your plants appear here.</p></div>";
    }
    return '<ul class="ep-note-list">' + state.items.map(itemHTML).join("") + "</ul>" +
      (state.hasMore ? '<button type="button" class="ep-note-more" data-note-more>' +
        (state.loading ? "Loading…" : "Show older") + "</button>" : "");
  }

  function render() {
    badge();
    const panel = el("[data-notification-panel]");
    if (!panel) return;
    panel.hidden = !state.open;
    const toggle = el("[data-notification-toggle]");
    if (toggle) toggle.setAttribute("aria-expanded", String(state.open));
    if (!state.open) { panel.innerHTML = ""; return; }
    const actionCount = state.actions.reduce((sum, a) => sum + (a.count || 0), 0);
    panel.innerHTML =
      '<div class="ep-note-head">' +
        "<strong>Notifications</strong>" +
        '<button type="button" class="ep-note-allread ep-note-sound" data-note-sound aria-pressed="' + String(soundEnabled) + '">' + (soundEnabled ? "Sound on" : "Enable sound") + "</button>" +
        '<button type="button" class="ep-note-allread" data-note-read-all' +
          (state.unread ? "" : " disabled") + ">Mark all as read</button>" +
      "</div>" +
      '<div class="ep-note-tabs" role="tablist">' +
        ['<button type="button" role="tab" data-note-filter="all" aria-selected="' +
          (state.filter === "all") + '">All</button>',
         '<button type="button" role="tab" data-note-filter="unread" aria-selected="' +
          (state.filter === "unread") + '">Unread' + (state.unread ? " (" + state.unread + ")" : "") + "</button>",
         '<button type="button" role="tab" data-note-filter="actions" aria-selected="' +
          (state.filter === "actions") + '">Action required' + (actionCount ? " (" + actionCount + ")" : "") +
          "</button>"].join("") +
      "</div>" +
      '<div class="ep-note-body">' + listHTML() + "</div>" +
      '<p class="ep-note-foot">Marking a notification as read does not resolve the work it refers to.</p>';
  }

  // ── Requests ──────────────────────────────────────────────────────────────

  function summary() {
    if (state.inflight) return state.inflight;                 // one request at a time
    if (document.visibilityState !== "visible" || global.navigator.onLine === false) return Promise.resolve(null);
    state.inflight = api().request("/api/notifications/summary?preview=true").then(body => {
      state.inflight = null;
      state.error = "";
      state.backoff = BASE_INTERVAL;
      state.unread = Number(body.unread_count) || 0;
      state.actions = Array.isArray(body.actions) ? body.actions : [];
      badge();
      if (state.open) render();
      // Kept so the reminder below can show the very same alerts again until they are read.
      state.lastUnread = body.recent_unread || [];
      state.lastPersonal = !!body.personal_alerts;
      startReminder();
      restoreSound();
      if (document.visibilityState === "visible") announce(state.lastUnread, state.lastPersonal);
      return body;
    }).catch(error => {
      state.inflight = null;
      state.error = (error && error.message) || "Notifications could not be loaded.";
      state.backoff = Math.min(MAX_INTERVAL, (state.backoff || BASE_INTERVAL) * 2);
      if (state.open && state.filter !== "actions" && !state.items.length) render();
      throw error;
    });
    return state.inflight;
  }

  /**
   * An alert a field engineer missed has to come back. While anything is still unread the bell
   * rings and the same alerts are shown again every REMINDER_MS; it stops by itself the moment
   * the unread count reaches zero, so there is no separate "dismiss" to get wrong. It never runs
   * on a hidden tab, so a phone left in a pocket does not collect a queue of chimes.
   */
  const REMINDER_MS = 300000;
  let reminderTimer = null;
  function startReminder() {
    if (reminderTimer) return;
    reminderTimer = setInterval(remindUnread, REMINDER_MS);
  }
  function remindUnread() {
    if (!state.unread || document.visibilityState !== "visible") return;
    const items = state.lastUnread || [];
    if (!items.length) { ringBell(); return; }
    // Forgetting them is what lets announce() show them a second time; its own filtering
    // (priority, personal rows, one popup per critical ticket) is reused exactly as it is.
    items.forEach(item => state.announced.delete(item.id));
    rememberAnnounced();
    announce(items, state.lastPersonal);
  }

  /** Bounded preview in the existing summary, even if the unread count is unchanged. */
  function announce(items, personal) {
    const fresh = items.filter(item => !state.announced.has(item.id));
    const eligible = fresh.filter(item => personal || item.priority === "high" || item.priority === "critical");
    const actionable = new Set(["issue_created", "ticket_assigned", "ticket_reassigned", "issue_message", "issue_reopened", "pm_permission_requested", "pm_returned", "pm_overdue", "washing_daily_report", "washing_overdue", "task_assigned", "task_reassigned"]);
    // An automatically assigned critical ticket has both creation and assignment history.
    // Show one critical popup instead of ringing twice for the same ticket in a batch.
    const criticalTickets = new Set(eligible.filter(item => item.event_type === "critical_issue").map(item => item.target_id));
    const alerts = eligible.filter(item => !(item.event_type === "ticket_assigned" && criticalTickets.has(item.target_id)));
    if (alerts.length) ringBell();
    alerts.reverse().forEach(item => {
      toast({ key: "note:" + item.id, notification: true, category: item.category,
        label: (CATEGORY_LABEL[item.category] || "Portal") + " · " +
          (item.priority === "critical" ? "Critical" : item.priority === "high" || actionable.has(item.event_type) ? "Action required" : "New update"),
        title: item.title, message: item.message || "",
        tone: item.priority === "critical" ? "critical" : item.priority === "high" ? "alert" : "notification",
        action: { label: "View details", run: () => openItem(item, true) }
      });
    });
    fresh.forEach(item => state.announced.add(item.id));
    if (state.announced.size > 200) state.announced = new Set(Array.from(state.announced).slice(-200));
    if (fresh.length) rememberAnnounced();
    if (fresh.length && state.open && state.filter !== "actions") loadList(true);
  }

  function loadList(reset) {
    if (state.filter === "actions") { render(); return Promise.resolve(); }
    const token = ++state.listToken;
    state.loading = true;
    if (reset) { state.items = []; state.nextBefore = null; state.nextBeforeId = null; state.hasMore = false; }
    render();
    // The cursor is the last row's timestamp AND its id: notifications written together
    // share a timestamp, and the id is what keeps the next page from repeating one.
    const query = "/api/notifications?limit=20" + (state.filter === "unread" ? "&unread=true" : "") +
      (!reset && state.nextBefore ? "&before=" + encodeURIComponent(state.nextBefore) +
        (state.nextBeforeId ? "&before_id=" + encodeURIComponent(state.nextBeforeId) : "") : "");
    return api().request(query).then(body => {
      if (token !== state.listToken) return;
      state.loading = false;
      state.error = "";
      state.items = reset ? (body.notifications || []) : state.items.concat(body.notifications || []);
      state.unread = Number(body.unread_count) || 0;
      state.hasMore = !!body.has_more;
      state.nextBefore = body.next_before || null;
      state.nextBeforeId = body.next_before_id || null;

      render();
    }).catch(error => {
      if (token !== state.listToken) return;
      state.loading = false;
      state.error = (error && error.message) || "Notifications could not be loaded.";
      render();
    });
  }

  function markRead(id, previewItem) {
    const item = state.items.find(row => row.id === id) || previewItem;
    if (!item || item.read) return;
    item.read = true;                                   // optimistic; rolled back on failure
    state.unread = Math.max(0, state.unread - 1);
    render();
    api().request("/api/notifications/" + encodeURIComponent(id) + "/read", { method: "POST", body: {} })
      .then(body => {
        if (body && typeof body.unread_count === "number") state.unread = body.unread_count;
        if (state.filter === "unread") loadList(true);
        else render();
      })
      .catch(error => {
        item.read = false;
        state.unread += 1;
        render();
        global.Solar91PortalToast.error("Could not mark that as read",
          (error && error.message) || "Check your connection and try again.");
      });
  }

  function markAllRead() {
    if (!state.unread) return;
    const previous = state.items.map(item => item.read);
    state.items.forEach(item => { item.read = true; });
    const had = state.unread;
    state.unread = 0;
    render();
    api().request("/api/notifications/read-all", { method: "POST", body: {} })
      .then(() => { loadList(true); summary().catch(() => {}); })
      .catch(error => {
        state.items.forEach((item, index) => { item.read = previous[index]; });
        state.unread = had;
        render();
        global.Solar91PortalToast.error("Could not mark all as read",
          (error && error.message) || "Check your connection and try again.");
      });
  }

  // ── Opening what a notification is about ──────────────────────────────────

  function plantRecord(siteCode) {
    if (!siteCode) return Promise.resolve(null);
    return api().plants().then(plants =>
      plants.find(plant => plant.siteCode === siteCode) || null).catch(() => null);
  }

  function openItem(item, fromToast) {
    const link = item.link || {};
    const close = () => { if (!fromToast) setOpen(false); };
    if (!item.read) markRead(item.id, item);
    const page = item.target_type === "issue" ? "health" : (link.page ||
      (item.category === "pm" || item.category === "task" ? "pm" : item.category === "washing" ? "washing" : null));
    if (item.target_type === "issue" && item.target_id && nav()) {
      close();
      const ready = global.Solar91Modules ? global.Solar91Modules.load(["plants-table", "site-issues"]) : Promise.resolve();
      ready.then(() => {
        if (!global.Solar91PortalIssues) throw new Error("Issue register unavailable");
        nav().selectView("health");
        global.Solar91PortalIssues.openTicket(item.target_id, link.site_code || "", "details");
      }).catch(error => global.Solar91PortalToast.error("Could not open issue", error.message || "Try again from Health."));
      return;
    }
    if (!page || page === "settings") { close(); return; }
    if (!link.site_code) {
      close();
      if (nav()) nav().selectView(page === "pm" ? "pm" : page === "washing" ? "washing" : "health");
      return;
    }
    plantRecord(link.site_code).then(plant => {
      close();
      if (!plant) {
        global.Solar91PortalToast.info("That plant is not in your access",
          "Ask the O&M Head if you need access to " + (link.site_code || "it") + ".");
        return;
      }
      if (page === "pm") {
        nav().selectPlantPage(plant.siteCode, "pm", null, plant, {
          pmParent: "overview", pmCalendar: true,
          pmCalendarMonth: link.month || null, pmCalendarEventId: link.activity_id || null
        });
      } else {
        nav().selectPlantPage(plant.siteCode, page === "washing" ? "washing" : "health", null, plant);
      }
    });
  }

  function openAction(page, siteCode) {
    setOpen(false);
    if (!nav()) return;
    if (siteCode) {
      plantRecord(siteCode).then(plant => {
        if (plant) nav().selectPlantPage(plant.siteCode, page, null, plant);
        else nav().selectView(page);
      });
      return;
    }
    nav().selectView(page === "pm" ? "pm" : page === "washing" ? "washing" : "health");
  }

  // ── Wiring ───────────────────────────────────────────────────────────────

  function setOpen(open) {
    state.open = open;
    render();
    if (open) {
      if (state.filter === "actions") summary().catch(() => {});
      else { loadList(true); summary().catch(() => {}); }
    }
  }

  function schedule() {
    if (state.timer) clearTimeout(state.timer);
    state.timer = null;
    if (!state.ready || document.visibilityState !== "visible") return;
    const slow = global.navigator && global.navigator.connection &&
      (global.navigator.connection.saveData ||
        /(^|-)[23]g$/.test(String(global.navigator.connection.effectiveType || "")));
    const wait = Math.max(state.backoff || BASE_INTERVAL, slow ? 180000 : BASE_INTERVAL);
    state.timer = setTimeout(() => {
      if (global.navigator && global.navigator.onLine === false) { schedule(); return; }
      summary().catch(() => {}).then(schedule);
    }, wait + Math.random() * 5000);
  }

  function wire() {
    const root = el("[data-notification-centre]");
    if (!root) return false;
    root.addEventListener("click", ev => {
      const toggle = ev.target.closest("[data-notification-toggle]");
      if (toggle) { ev.stopPropagation(); setOpen(!state.open); return; }
      const filter = ev.target.closest("[data-note-filter]");
      if (filter) {
        state.filter = filter.getAttribute("data-note-filter");
        if (state.filter === "actions") { render(); summary().catch(() => {}); }
        else loadList(true);
        return;
      }
      if (ev.target.closest("[data-note-sound]")) { toggleSound(); return; }
      if (ev.target.closest("[data-note-read-all]")) { markAllRead(); return; }
      if (ev.target.closest("[data-note-retry]")) { loadList(true); summary().catch(() => {}); return; }
      if (ev.target.closest("[data-note-more]")) { loadList(false); return; }
      const read = ev.target.closest("[data-note-read]");
      if (read) { markRead(read.getAttribute("data-note-read")); return; }
      const open = ev.target.closest("[data-note-open]");
      if (open) {
        const item = state.items.find(row => row.id === open.getAttribute("data-note-open"));
        if (item) openItem(item, false);
        return;
      }
      const action = ev.target.closest("[data-action-open]");
      if (action) {
        openAction(action.getAttribute("data-action-open") || "pm",
          action.getAttribute("data-action-plant") || "");
      }
    });
    document.addEventListener("click", ev => {
      if (state.open && !root.contains(ev.target)) setOpen(false);
    });
    document.addEventListener("keydown", ev => {
      if (ev.key === "Escape" && state.open) {
        setOpen(false);
        const toggle = el("[data-notification-toggle]");
        if (toggle) toggle.focus();
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") { summary().catch(() => {}); schedule(); }
      else if (state.timer) { clearTimeout(state.timer); state.timer = null; }
    });
    global.addEventListener("online", () => { summary().catch(() => {}); schedule(); });
    global.addEventListener("offline", () => {
      global.Solar91PortalToast.show({
        key: "offline", tone: "error", title: "No internet connection",
        message: "Nothing is lost: notifications and saved work reappear once you are back online."
      });
    });
    // A confirmed write anywhere in the portal can have produced a notification.
    document.addEventListener("portal:data-invalidated", () => { summary().catch(() => {}); });
    return true;
  }

  function init() {
    if (state.ready) { summary().catch(() => {}); return; }
    if (!wire()) return;
    state.ready = true;
    restoreAnnounced();
    summary().catch(() => {}).then(schedule);
  }

  global.Solar91PortalNotifications = {
    init: init,
    refresh: () => { if (state.ready) summary().catch(() => {}); },
    unreadCount: () => state.unread,
    actionsRequired: () => state.actions.slice(),
    open: () => setOpen(true)
  };
}(window));
