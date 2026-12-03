/**
 * photo-gallery.js — the central Module Cleaning photo gallery.
 *
 * A role-gated view of every photograph attached to a Site Issue, a Module Cleaning report
 * or a PM activity.
 * O&M Head, Assignee and Administration may open it; Site Engineers and Supervisors may not.
 * The API (`/api/photos/gallery`) enforces that, and also decides per photo
 * whether this user may delete it (`canDelete`) — the frontend only reflects that decision.
 *
 * Performance notes (deliberate):
 *  - Thumbnails are never fetched eagerly. Each tile renders an <img data-photo-src>, and
 *    Solar91PhotoEvidence.watch() loads it through an IntersectionObserver, revoking the object
 *    URL as soon as the image has decoded. That keeps a long gallery cheap in memory.
 *  - The shell (filters) is rendered once per host. A load only rewrites the grid, so typing in
 *    the search box never loses focus and already-decoded tiles are not thrown away.
 *  - "Load more" appends tiles instead of redrawing the grid, so loaded images stay loaded.
 *  - Text search is debounced, and every load carries a token, so a slow earlier response can
 *    never overwrite a newer one.
 *  - The plant list comes from Solar91PortalAPI.plants(), already cached for the page.
 */
(function (global) {
  "use strict";

  var api = global.Solar91PortalAPI;
  var fmt = global.Solar91PortalFormat;
  var PAGE_SIZE = 48;
  var SEARCH_DEBOUNCE_MS = 250;

  var host = null;
  var wiredHost = null;
  var searchTimer = null;
  var loadToken = 0;

  var state = {
    items: [],
    total: 0,
    offset: 0,
    hasMore: false,
    uploaders: [],
    plants: [],
    retentionDays: 30,
    retentionNote: "",
    loading: false,
    loadingMore: false,
    error: "",
    notice: "",
    deletingId: "",
    activityOpen: false,
    activityLoading: false,
    activityError: "",
    activity: [],
    filters: {
      plantId: "all",
      source: "all",
      q: "",
      uploader: "all",
      phase: "all",
      reviewStatus: "all",
      fromDate: "",
      toDate: "",
      sort: "newest"
    }
  };

  function escape(value) {
    return fmt && fmt.escape ? fmt.escape(value) : String(value == null ? "" : value);
  }

  function describeError(error) {
    if (!error) return "Something went wrong.";
    if (error.status === 403) return "Photo Gallery is not available for this account.";
    return error.message || "Something went wrong.";
  }

  /** Short local day label; the API sends ISO strings. */
  function dayLabel(iso) {
    if (!iso) return "—";
    var match = String(iso).match(/^(\d{4})-(\d{2})-(\d{2})$/);
    var parsed = match
      ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
      : new Date(iso);
    if (isNaN(parsed.getTime())) return String(iso).slice(0, 10);
    return parsed.toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" });
  }

  function timeLabel(iso) {
    if (!iso) return "";
    var parsed = new Date(iso);
    if (isNaN(parsed.getTime())) return "";
    return parsed.toLocaleString(undefined, {
      day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit"
    });
  }

  /** How long remains before this photo's source-specific expiry. */
  function retentionLabel(item) {
    if (!item.deleteAfterAt) return "";
    var due = new Date(item.deleteAfterAt).getTime();
    if (isNaN(due)) return "";
    var hours = Math.round((due - Date.now()) / 3600000);
    if (hours <= 0) return "Due for deletion";
    if (hours < 24) return hours + "h left";
    return Math.floor(hours / 24) + "d " + (hours % 24) + "h left";
  }

  function phaseLabel(phase) {
    if (phase === "before") return "Before";
    if (phase === "after") return "After";
    return "General";
  }

  /* One colour vocabulary across the three sources: a washing report is Confirmed/Pending/
     Rejected, an issue Open/In Progress/Resolved/Closed, a PM activity Scheduled/Submitted/
     Approved/Returned. Settled reads green, in-flight amber, sent-back red. */
  var STATUS_TONE = {
    Confirmed: "is-confirmed", Approved: "is-confirmed", Resolved: "is-confirmed",
    Closed: "is-confirmed", Done: "is-confirmed",
    Pending: "is-pending", Scheduled: "is-pending", Submitted: "is-pending",
    Open: "is-pending", "In Progress": "is-pending",
    Rejected: "is-rejected", Returned: "is-rejected"
  };

  function statusClass(status) {
    return STATUS_TONE[status] || "is-unknown";
  }

  function query() {
    var f = state.filters;
    var parts = [
      "plant_id=" + encodeURIComponent(f.plantId),
      "source=" + encodeURIComponent(f.source),
      "uploader=" + encodeURIComponent(f.uploader),
      "phase=" + encodeURIComponent(f.phase),
      "review_status=" + encodeURIComponent(f.reviewStatus),
      "sort=" + encodeURIComponent(f.sort),
      "limit=" + PAGE_SIZE,
      "offset=" + state.offset
    ];
    if (f.q.trim()) parts.push("q=" + encodeURIComponent(f.q.trim()));
    if (f.fromDate) parts.push("from_date=" + encodeURIComponent(f.fromDate));
    if (f.toDate) parts.push("to_date=" + encodeURIComponent(f.toDate));
    return "/api/photos/gallery?" + parts.join("&");
  }

  function filtersActive() {
    var f = state.filters;
    return !!(f.q.trim() || f.fromDate || f.toDate || f.plantId !== "all" || f.source !== "all" ||
      f.uploader !== "all" || f.phase !== "all" || f.reviewStatus !== "all" || f.sort !== "newest");
  }

  // ----------------------------- rendering -----------------------------

  function shellHTML() {
    return '' +
      '<section class="ep-gallery">' +
        '<header class="ep-gallery__hero">' +
          '<div>' +
            '<h2 class="ep-gallery__title">Photo Gallery</h2>' +
            '<p class="ep-gallery__subtitle" data-gallery-subtitle>Loading evidence...</p>' +
          '</div>' +
          '<div class="ep-gallery__hero-actions">' +
            '<button type="button" class="ep-gallery__ghost-button" data-gallery-activity-toggle ' +
              'aria-expanded="false">Upload history</button>' +
            '<button type="button" class="ep-gallery__ghost-button" data-gallery-refresh>Refresh</button>' +
          '</div>' +
        '</header>' +
        '<div class="ep-gallery__retention" data-gallery-retention hidden></div>' +
        '<form class="ep-gallery__filters" data-gallery-filters>' +
          '<label class="ep-gallery__field ep-gallery__field--search">' +
            '<span>Search</span>' +
            '<input type="search" data-gallery-search placeholder="Plant, file, uploader, remarks, cycle" ' +
              'autocomplete="off" />' +
          '</label>' +
          '<label class="ep-gallery__field">' +
            '<span>Source</span>' +
            '<select data-gallery-filter="source">' +
              '<option value="all">All photos</option>' +
              '<option value="issue">Site Issues</option>' +
              '<option value="washing">Module Cleaning</option>' +
              '<option value="pm">Preventive Maintenance</option>' +
            '</select>' +
          '</label>' +
          '<label class="ep-gallery__field">' +
            '<span>Plant</span>' +
            '<select data-gallery-filter="plantId"><option value="all">All plants</option></select>' +
          '</label>' +
          '<label class="ep-gallery__field">' +
            '<span>Uploader</span>' +
            '<select data-gallery-filter="uploader"><option value="all">Anyone</option></select>' +
          '</label>' +
          '<label class="ep-gallery__field">' +
            '<span>Stage</span>' +
            '<select data-gallery-filter="phase">' +
              '<option value="all">Before &amp; after</option>' +
              '<option value="before">Before</option>' +
              '<option value="after">After</option>' +
              '<option value="general">Unstaged</option>' +
            '</select>' +
          '</label>' +
          '<label class="ep-gallery__field">' +
            '<span>Report status</span>' +
            '<select data-gallery-filter="reviewStatus">' +
              '<option value="all">Any status</option>' +
              '<option value="Confirmed">Confirmed</option>' +
              '<option value="Pending">Pending</option>' +
              '<option value="Rejected">Rejected</option>' +
            '</select>' +
          '</label>' +
          '<label class="ep-gallery__field">' +
            '<span>From</span><input type="date" data-gallery-filter="fromDate" />' +
          '</label>' +
          '<label class="ep-gallery__field">' +
            '<span>To</span><input type="date" data-gallery-filter="toDate" />' +
          '</label>' +
          '<label class="ep-gallery__field">' +
            '<span>Order</span>' +
            '<select data-gallery-filter="sort">' +
              '<option value="newest">Newest first</option>' +
              '<option value="oldest">Oldest first</option>' +
            '</select>' +
          '</label>' +
          '<button type="button" class="ep-gallery__clear" data-gallery-clear hidden>Clear view</button>' +
        '</form>' +
        '<p class="ep-gallery__message" data-gallery-message role="status" hidden></p>' +
        '<section class="ep-gallery__activity" data-gallery-activity hidden aria-label="Upload history"></section>' +
        '<div class="ep-gallery__grid" data-gallery-grid></div>' +
        '<footer class="ep-gallery__footer">' +
          '<button type="button" class="ep-gallery__more" data-gallery-more hidden>Load more</button>' +
        '</footer>' +
      '</section>';
  }

  function tileHTML(item) {
    var retention = retentionLabel(item);
    var recordLine = item.linkType === "pm"
      ? [
        (item.pmDateLabel || "PM date") + ": " + (item.pmDate ? dayLabel(item.pmDate) : "Unavailable"),
        "Equipment: " + [item.pmEquipment, item.pmEquipmentId || item.recordRef].filter(Boolean).join(" · "),
        "Checkpoint: " + (item.checkpoint || "Not linked")
      ].join(" · ")
      : item.linkType === "washing"
        ? [
          "Cleaning date: " + (item.reportDate ? dayLabel(item.reportDate) : "Unavailable"),
          item.recordRef || ""
        ].filter(Boolean).join(" · ")
        : [item.reportDate ? dayLabel(item.reportDate) : "", item.recordRef || ""]
        .filter(Boolean).join(" · ") || "Record unavailable";
    var reportClass = "ep-gallery__report" +
      (item.linkType === "pm" ? " ep-gallery__report--pm" :
        item.linkType === "washing" ? " ep-gallery__report--washing" : "");
    return '' +
      '<figure class="ep-gallery__tile" data-gallery-tile="' + escape(item.id) + '">' +
        '<button type="button" class="ep-gallery__thumb" data-gallery-open="' + escape(item.id) + '" ' +
          'aria-label="Open photo from ' + escape(item.plantCode || item.plant) + '">' +
          '<img data-photo-src="' + escape(item.thumbnailUrl) + '" alt="" loading="lazy" ' +
            'width="' + Math.max(1, Number(item.width) || 480) + '" ' +
            'height="' + Math.max(1, Number(item.height) || 360) + '" />' +
          '<span class="ep-gallery__phase">' + escape(phaseLabel(item.phase)) + '</span>' +
        '</button>' +
        '<figcaption class="ep-gallery__meta">' +
          '<span class="ep-gallery__plant">' + escape(item.plantCode || "—") + '</span>' +
          '<span class="ep-gallery__plant-name">' + escape(item.plant || "") + '</span>' +
          '<span class="ep-gallery__source">' + escape(item.sourceLabel || "Evidence") + '</span>' +
          '<span class="' + reportClass + '">' + escape(recordLine) + '</span>' +
          '<span class="ep-gallery__status ' + statusClass(item.recordStatus) + '">' +
            escape(item.recordStatus || "—") + '</span>' +
          '<span class="ep-gallery__uploader">' + escape(item.uploader || "Unknown") + '</span>' +
          '<span class="ep-gallery__uploaded">' + escape(timeLabel(item.uploadedAt)) + '</span>' +
          (retention ? '<span class="ep-gallery__retention-chip">' + escape(retention) + '</span>' : "") +
        '</figcaption>' +
        (item.canDelete
          ? '<button type="button" class="ep-gallery__delete" data-gallery-delete="' + escape(item.id) + '"' +
            (state.deletingId === item.id ? " disabled" : "") +
            ' aria-label="Delete this photo permanently">' +
            (state.deletingId === item.id ? "Deleting..." : "Delete") + '</button>'
          : "") +
      '</figure>';
  }

  function emptyHTML() {
    return '<p class="ep-gallery__empty">' +
      (filtersActive()
        ? "No Module Cleaning photos match this view."
        : "No Module Cleaning photos have been uploaded yet.") +
      '</p>';
  }

  /** Repaint only the grid. Used after a fresh load; "load more" appends instead. */
  function renderGrid() {
    var grid = host && host.querySelector("[data-gallery-grid]");
    if (!grid) return;
    if (state.loading) {
      grid.innerHTML = '<p class="ep-gallery__loading">Loading photographs...</p>';
      return;
    }
    if (!state.items.length) {
      grid.innerHTML = emptyHTML();
      return;
    }
    grid.innerHTML = state.items.map(tileHTML).join("");
    watchThumbnails(grid);
  }

  function appendTiles(newItems) {
    var grid = host && host.querySelector("[data-gallery-grid]");
    if (!grid || !newItems.length) return;
    grid.insertAdjacentHTML("beforeend", newItems.map(tileHTML).join(""));
    watchThumbnails(grid);
  }

  function watchThumbnails(root) {
    if (global.Solar91PhotoEvidence && global.Solar91PhotoEvidence.watch) {
      global.Solar91PhotoEvidence.watch(root);
    }
  }

  function renderMeta() {
    if (!host) return;
    var subtitle = host.querySelector("[data-gallery-subtitle]");
    if (subtitle) {
      subtitle.textContent = state.loading
        ? "Loading evidence..."
        : state.total === 0
          ? "No photographs in this view"
          : "Showing " + state.items.length + " of " + state.total +
            (state.total === 1 ? " photograph" : " photographs");
    }
    var message = host.querySelector("[data-gallery-message]");
    if (message) {
      var text = state.error || state.notice;
      message.textContent = text;
      message.hidden = !text;
      message.classList.toggle("is-error", !!state.error);
    }
    var retention = host.querySelector("[data-gallery-retention]");
    if (retention) {
      retention.textContent = state.retentionNote || "";
      retention.hidden = !state.retentionNote;
    }
    var more = host.querySelector("[data-gallery-more]");
    if (more) {
      more.hidden = !state.hasMore;
      more.disabled = state.loadingMore;
      more.textContent = state.loadingMore ? "Loading..." : "Load more";
    }
    var clear = host.querySelector("[data-gallery-clear]");
    if (clear) clear.hidden = !filtersActive();
  }

  /** Keep the controls showing the current filters without rebuilding them. */
  function syncControls() {
    if (!host) return;
    var search = host.querySelector("[data-gallery-search]");
    if (search && search.value !== state.filters.q) search.value = state.filters.q;
    Array.prototype.forEach.call(host.querySelectorAll("[data-gallery-filter]"), function (control) {
      var key = control.getAttribute("data-gallery-filter");
      var value = state.filters[key];
      if (value != null && control.value !== String(value)) control.value = String(value);
    });
  }

  function fillOptions(select, optionHTML) {
    if (!select) return;
    var current = select.value;
    var head = select.options.length ? select.options[0].outerHTML : "";
    select.innerHTML = head + optionHTML.join("");
    select.value = current;
    if (!select.value && select.options.length) select.value = select.options[0].value;
  }

  function renderPlantOptions() {
    if (!host) return;
    fillOptions(host.querySelector('[data-gallery-filter="plantId"]'), state.plants.map(function (plant) {
      return '<option value="' + escape(plant.id) + '">' +
        escape(plant.siteCode) + " · " + escape(plant.plantName) + '</option>';
    }));
  }

  function renderUploaderOptions() {
    if (!host) return;
    fillOptions(host.querySelector('[data-gallery-filter="uploader"]'), state.uploaders.map(function (name) {
      return '<option value="' + escape(name) + '">' + escape(name) + '</option>';
    }));
  }

  function renderActivity() {
    if (!host) return;
    var panel = host.querySelector("[data-gallery-activity]");
    var toggle = host.querySelector("[data-gallery-activity-toggle]");
    if (toggle) toggle.setAttribute("aria-expanded", String(state.activityOpen));
    if (!panel) return;
    panel.hidden = !state.activityOpen;
    if (!state.activityOpen) {
      panel.innerHTML = "";
      return;
    }
    if (state.activityLoading) {
      panel.innerHTML = '<p class="ep-gallery__loading">Loading upload history...</p>';
      return;
    }
    if (state.activityError) {
      panel.innerHTML = '<p class="ep-gallery__empty">' + escape(state.activityError) + '</p>';
      return;
    }
    if (!state.activity.length) {
      panel.innerHTML = '<p class="ep-gallery__empty">No upload or deletion history yet.</p>';
      return;
    }
    panel.innerHTML = '<ol class="ep-gallery__activity-list">' + state.activity.map(function (row) {
      var meta = row.metadata || {};
      var where = meta.plant_code ? escape(meta.plant_code) : "—";
      var when = meta.report_date ? " · report " + escape(dayLabel(meta.report_date)) : "";
      var count = Array.isArray(meta.photos) && meta.photos.length
        ? " · " + meta.photos.length + (meta.photos.length === 1 ? " photo" : " photos")
        : "";
      return '<li class="ep-gallery__activity-row">' +
        '<span class="ep-gallery__activity-action">' + escape(row.action) + '</span>' +
        '<span class="ep-gallery__activity-where">' + where + when + count + '</span>' +
        '<span class="ep-gallery__activity-actor">' + escape(row.actor || "System") + '</span>' +
        '<span class="ep-gallery__activity-at">' + escape(timeLabel(row.at)) + '</span>' +
        '</li>';
    }).join("") + '</ol>';
  }

  // ----------------------------- data -----------------------------

  function load(options) {
    var append = !!(options && options.append);
    if (!api || !api.request) {
      state.error = "Solar91 sign-in is not ready. Reload the page.";
      renderMeta();
      return;
    }
    var token = ++loadToken;
    if (append) {
      state.loadingMore = true;
    } else {
      state.loading = true;
      state.offset = 0;
      state.error = "";
    }
    renderMeta();
    if (!append) renderGrid();
    api.request(query()).then(function (body) {
      if (token !== loadToken) return;   // a newer load started; drop this response
      var items = Array.isArray(body.items) ? body.items : [];
      state.items = append ? state.items.concat(items) : items;
      state.total = Number(body.total) || 0;
      state.hasMore = !!body.has_more;
      state.offset = body.next_offset != null ? Number(body.next_offset) : state.items.length;
      state.uploaders = Array.isArray(body.uploaders) ? body.uploaders : [];
      state.retentionDays = Number(body.retention_days) || state.retentionDays;
      state.retentionNote = body.retention_note || "";
      state.loading = false;
      state.loadingMore = false;
      state.error = "";
      renderUploaderOptions();
      syncControls();
      if (append) appendTiles(items); else renderGrid();
      renderMeta();
    }).catch(function (error) {
      if (token !== loadToken) return;
      state.loading = false;
      state.loadingMore = false;
      state.error = describeError(error);
      if (!append) {
        state.items = [];
        state.total = 0;
        state.hasMore = false;
        renderGrid();
      }
      renderMeta();
    });
  }

  function loadPlants() {
    if (!api || !api.plants) return;
    api.plants().then(function (plants) {
      state.plants = (plants || []).slice().sort(function (a, b) {
        return String(a.siteCode).localeCompare(String(b.siteCode));
      });
      renderPlantOptions();
      syncControls();
    }).catch(function () { /* the plant filter simply stays on "All plants" */ });
  }

  function loadActivity() {
    state.activityLoading = true;
    state.activityError = "";
    renderActivity();
    api.request("/api/photos/gallery/activity").then(function (rows) {
      state.activity = Array.isArray(rows) ? rows : [];
      state.activityLoading = false;
      renderActivity();
    }).catch(function (error) {
      state.activityLoading = false;
      state.activityError = describeError(error);
      renderActivity();
    });
  }

  function removePhoto(photoId) {
    var item = state.items.filter(function (row) { return row.id === photoId; })[0];
    if (!item || state.deletingId) return;
    var where = item.plantCode || item.plant || "this plant";
    var confirmed = global.confirm(
      "Delete this " + where + " photograph permanently?\n\n" +
      "It is removed from private Storage and the photo register. The Module Cleaning report " +
      "and its review history are not changed. This cannot be undone."
    );
    if (!confirmed) return;
    state.deletingId = photoId;
    state.notice = "";
    state.error = "";
    renderGrid();
    renderMeta();
    api.request("/api/photos/gallery/" + encodeURIComponent(photoId), {
      method: "DELETE"
    }).then(function () {
      state.deletingId = "";
      state.items = state.items.filter(function (row) { return row.id !== photoId; });
      state.total = Math.max(0, state.total - 1);
      state.notice = "Photograph deleted.";
      var tile = host && host.querySelector('[data-gallery-tile="' + photoId + '"]');
      if (tile) tile.remove();          // keep the other tiles and their decoded images
      if (!state.items.length) renderGrid();
      renderMeta();
      if (state.activityOpen) loadActivity();
    }).catch(function (error) {
      state.deletingId = "";
      state.error = describeError(error);
      renderGrid();
      renderMeta();
    });
  }

  function openPhoto(photoId) {
    var item = state.items.filter(function (row) { return row.id === photoId; })[0];
    if (!item) return;
    if (global.Solar91PhotoEvidence && global.Solar91PhotoEvidence.open) {
      global.Solar91PhotoEvidence.open(item);
    }
  }

  function resetFilters() {
    state.filters = {
      plantId: "all", source: "all", q: "", uploader: "all", phase: "all",
      reviewStatus: "all", fromDate: "", toDate: "", sort: "newest"
    };
    state.notice = "";
    syncControls();
    load();
  }

  // ----------------------------- wiring -----------------------------

  /** One set of delegated listeners per host element, however often show() is called. */
  function wire(hostElement) {
    if (wiredHost === hostElement) return;
    wiredHost = hostElement;

    hostElement.addEventListener("click", function (event) {
      var open = event.target.closest("[data-gallery-open]");
      if (open) { openPhoto(open.getAttribute("data-gallery-open")); return; }
      var del = event.target.closest("[data-gallery-delete]");
      if (del) { removePhoto(del.getAttribute("data-gallery-delete")); return; }
      if (event.target.closest("[data-gallery-more]")) { load({ append: true }); return; }
      if (event.target.closest("[data-gallery-refresh]")) { load(); return; }
      if (event.target.closest("[data-gallery-clear]")) { resetFilters(); return; }
      if (event.target.closest("[data-gallery-activity-toggle]")) {
        state.activityOpen = !state.activityOpen;
        renderActivity();
        if (state.activityOpen) loadActivity();
      }
    });

    hostElement.addEventListener("change", function (event) {
      var control = event.target.closest("[data-gallery-filter]");
      if (!control) return;
      state.filters[control.getAttribute("data-gallery-filter")] = control.value;
      state.notice = "";
      renderMeta();
      load();
    });

    hostElement.addEventListener("input", function (event) {
      if (!event.target.closest("[data-gallery-search]")) return;
      state.filters.q = event.target.value;
      renderMeta();
      if (searchTimer) global.clearTimeout(searchTimer);
      searchTimer = global.setTimeout(function () { searchTimer = null; load(); }, SEARCH_DEBOUNCE_MS);
    });

    // Enter searches at once instead of waiting out the debounce.
    hostElement.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || !event.target.closest("[data-gallery-search]")) return;
      event.preventDefault();
      if (searchTimer) { global.clearTimeout(searchTimer); searchTimer = null; }
      load();
    });

    hostElement.addEventListener("submit", function (event) { event.preventDefault(); });
  }

  function show(nextHost) {
    if (!nextHost) return;
    host = nextHost;
    if (!host.querySelector("[data-gallery-grid]")) {
      host.innerHTML = shellHTML();
      renderPlantOptions();
      renderUploaderOptions();
    }
    wire(host);
    syncControls();
    renderActivity();
    if (!state.plants.length) loadPlants();
    load();
  }

  global.Solar91PhotoGallery = { show: show };
}(window));
