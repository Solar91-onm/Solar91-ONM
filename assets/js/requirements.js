/**
 * The plant-wise equipment catalogue and the requirement tickets raised against it. One module,
 * one copy of the catalogue, mounted on two pages under Inventory Management:
 *
 *   show(host)          Requirements: raising a requirement and the ticket lists, nothing else.
 *   showCatalogue(host) Spare Parts > All Plants: the matrix, its summary panels, the sub-part
 *                       drawer, and the changes to a number of items that wait for approval.
 *
 * Hierarchy: category > equipment > sub part / specification, each specification with its make
 * and the number installed at a plant. The catalogue is the same for every plant and is read once.
 *
 * Those who manage requirements get the all-plants matrix: one row per plant, one column per
 * equipment, grouped under its category, the PM matrix's layout. A cell holds that plant's own
 * number of that equipment; opening it lists every sub-part with its make and number. Anyone
 * else gets their own plant as cards, with the same summary panels for their own plant.
 *
 * There is one way to raise a requirement: the Raise Requirement button on the Requirements
 * page. Its form walks plant > category > equipment > sub-part > make.
 *
 * Who sees what is the server's answer, not this file's: every list is scoped by the API, and a
 * plant outside the reader's scope is a 404. The page only chooses a layout.
 *
 * A requirement raised here is an ordinary material request: it is approved, rejected or
 * cancelled through /api/inventory/requests, the same maker-checker flow as before.
 *
 * A plant's number of items comes from its BOM, its PM units, or a figure entered on the All
 * Plants view. Managers change a figure directly. A Site Engineer proposes a change instead; it
 * applies only once an O&M Head or Assignee approves it (/api/requirements/changes).
 */
(function (global) {
  "use strict";

  // The two mount points. Each page mounts the half it owns; both read the same state, so a
  // number saved on one is already right when the other is opened.
  var hosts = { tickets: null, catalogue: null };
  var api = global.Solar91PortalAPI;

  // One soft tone per workbook category, used for its header, icon and badges everywhere on the
  // page. A category added later gets the next spare tone rather than none.
  var TONES = {
    "PV & Monitoring": "green", "Structure & Civil": "blue", "Cables": "yellow",
    "Conduit & Fittings": "teal", "Lugs, Glands & Joints": "indigo",
    "Panels & Transformers": "amber", "Earthing & Protection": "purple",
    "Miscellaneous": "slate", "Water Pipeline & Plumbing": "cyan",
    "11 kV Four Pole & Line": "rose", "MMS 14x2 Parts": "orange"
  };
  var SPARE_TONES = ["lime", "sky", "peach", "lilac"];
  var GROUPS = [
    ["pending", "Pending approval"], ["approved", "Approved"], ["in_progress", "In progress"],
    ["completed", "Completed"], ["rejected", "Rejected"]
  ];
  var SOURCE_LABEL = { bom: "From BOM", pm: "From PM units", manual: "Entered" };
  var ALL_SPECS = "__all";
  var PLANT_PAGE = 20;
  var REQUEST_PAGE = 20;

  var ICON = {
    green: '<path d="M3 9h18l-2 9H5L3 9Z"/><path d="M9 9 8 18M15 9l1 9M4 13.5h16"/><path d="M12 2v3M5.6 4.6l1.4 1.4M18.4 4.6 17 6"/>',
    blue: '<path d="M4 21V9l8-5 8 5v12"/><path d="M9 21v-6h6v6"/><path d="M4 21h16"/>',
    orange: '<path d="M4 7c4 0 4 10 8 10s4-10 8-10"/><circle cx="4" cy="7" r="1.6"/><circle cx="20" cy="7" r="1.6"/>',
    teal: '<path d="M3 8h8a3 3 0 0 1 3 3v8"/><path d="M3 12h7v7"/><path d="M14 16h7M17 13v6"/>',
    indigo: '<path d="M9 3v5M15 3v5"/><rect x="6" y="8" width="12" height="6" rx="2"/><path d="M12 14v7"/>',
    amber: '<path d="M13 2 5 13h6l-1 9 8-11h-6l1-9Z"/>',
    purple: '<path d="M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11Z"/><path d="M12 7v6M9 13h6"/>',
    slate: '<path d="M3 7.5 12 3l9 4.5v9L12 21l-9-4.5v-9Z"/><path d="m3 7.5 9 4.5 9-4.5M12 12v9"/>',
    cyan: '<path d="M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11Z"/>',
    rose: '<path d="M12 2v20M7 22h10M5 7h14M7 12h10"/><path d="m7 7 5 5 5-5"/>',
    yellow: '<path d="M4 20 12 4l8 16"/><path d="M7 14h10M9 9.5h6"/>'
  };
  var ICON_SPARE = '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 12h8M12 8v8"/>';
  var ICON_PLUS = '<path d="M12 5v14M5 12h14"/>';

  var state = {
    catalogue: null, tree: [], itemById: {}, toneOf: {}, catalogueError: "",
    overview: null, overviewError: "",
    plantsList: [],                 // every plant in scope, from the cached portal plant list
    plants: [], plantTotal: 0, plantOffset: 0, plantsLoading: false, plantsError: "", plantToken: 0,
    detail: {},                     // plant id -> {loading, error, data: {items, requests, unusedBomLines}}
    open: {},                       // "c:<plant>|<cat>", "e:<plant>|<cat>|<eq>" -> true (plant cards)
    filters: { plantQ: "", equipmentQ: "", specQ: "", makeQ: "", plantId: "",
               category: "", equipment: "", make: "", status: "", coverage: "" },
    matrixCategory: null,           // the category whose columns the matrix shows; "" = every one
    matrixOpen: null,               // under "All categories", the one category shown expanded
    singlePlantId: "",
    req: { group: "", rows: [], total: 0, loading: false, loaded: false, error: "", token: 0, plantId: "" },
    changes: { status: "Pending", rows: [], total: 0, loading: false, loaded: false, error: "", token: 0 },
    // Every entry made to a number of items and what became of it. Managers only; see loadHistory.
    history: { rows: [], total: 0, approvers: [], plantId: "", decidedBy: "", status: "",
               loading: false, loaded: false, error: "", token: 0 },
    view: null,                     // the open equipment: {plantId, category, equipment}
    raise: null, edit: null, notice: "", noticeTone: "ok",
    legacyRows: [], legacyTotal: 0, legacyOffset: 0, legacyLimit: 50,
    legacyStatus: "", legacyLoading: false, legacyError: "", legacyToken: 0,
    // What each page has fetched once already, so re-opening a page shows it at once.
    started: { tickets: false, catalogue: false }
  };

  // ── Helpers ──────────────────────────────────────────────────────────────────────────────

  function esc(value) {
    var fmt = global.Solar91PortalFormat;
    if (fmt && fmt.escape) return fmt.escape(value);
    return String(value == null ? "" : value).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function can(permission) { return !!(api && api.can && api.can(permission)); }
  function canManage() { return can("requirements.manage"); }
  function canRaise() { return can("inventory.submit"); }
  function canReview() { return can("inventory.approve"); }
  /** O&M Head and Assignee: approve a Site Engineer's change to a number of items. */
  function canApprove() { return can("requirements.approve"); }
  /** O&M Head only: take an existing requirement ticket off the portal for good. */
  function canPurge() { return can("requirements.purge"); }
  /** Those who cannot change a figure directly may propose one. */
  function canPropose() { return can("requirements.create") && !canManage(); }
  /**
   * The ticket lists live on the Requirements page, so a count on the All Plants view opens that
   * page rather than showing the list twice. Without the sidebar (a test harness, say) the counts
   * stay as plain figures.
   */
  function openTickets(options) {
    var nav = global.Solar91PortalNav;
    var o = options || {};
    state.req.group = o.group || "";
    state.req.plantId = o.plantId || "";
    // That page reads the list itself as it opens, so it is not read twice here.
    if (nav && nav.openRequirements && nav.openRequirements()) return;
    loadRequests(false);
  }
  /** Portfolio matrix for those who manage requirements; their own plant for everyone else. */
  function singleMode() { return !canManage(); }
  function number(value) {
    return Number(value).toLocaleString("en-IN", { maximumFractionDigits: 3 });
  }
  function lower(value) { return String(value || "").toLowerCase(); }
  function icon(paths, cls) {
    return '<svg class="' + (cls || "ep-rq-ico") + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + paths + "</svg>";
  }
  function toneOf(category) { return state.toneOf[category] || "slate"; }
  function categoryIcon(category) { return icon(ICON[toneOf(category)] || ICON_SPARE); }
  function uuid() {
    if (global.crypto && typeof global.crypto.randomUUID === "function") return global.crypto.randomUUID();
    var bytes = new Uint8Array(16);
    (global.crypto || { getRandomValues: function (a) {
      for (var i = 0; i < a.length; i++) a[i] = Math.floor(Math.random() * 256); return a; } }).getRandomValues(bytes);
    bytes[6] = (bytes[6] & 15) | 64; bytes[8] = (bytes[8] & 63) | 128;
    var hex = Array.prototype.map.call(bytes, function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
    return hex.slice(0, 8) + "-" + hex.slice(8, 12) + "-" + hex.slice(12, 16) + "-" + hex.slice(16, 20) + "-" + hex.slice(20);
  }
  function message(error, fallback) { return error && error.message ? error.message : fallback; }
  function refreshSidebar() {
    if (global.Solar91SidebarNotify && global.Solar91SidebarNotify.refresh) global.Solar91SidebarNotify.refresh();
  }
  function plantRecord(id) {
    return state.plantsList.filter(function (p) { return p.id === id; })[0] ||
      state.plants.filter(function (p) { return p.id === id; })[0] || null;
  }
  function plantCode(p) { return p ? (p.displayCode || p.siteCode || "") : ""; }
  function plantName(p) { return p ? (p.plantName || p.name || "") : ""; }
  function plantData(plantId) { var d = state.detail[plantId]; return d && d.data; }
  function openCount(counts) {
    return counts ? (counts.pending || 0) + (counts.approved || 0) + (counts.in_progress || 0) : 0;
  }
  function findCategory(name) { return state.tree.filter(function (c) { return c.name === name; })[0] || null; }
  function findEquipment(category, name) { var c = findCategory(category); return c ? c.byName[name] || null : null; }

  // ── Catalogue ────────────────────────────────────────────────────────────────────────────

  function buildTree(items) {
    var tree = [], byCat = {}, spare = 0;
    state.itemById = {};
    items.forEach(function (item) {
      state.itemById[item.id] = item;
      var cat = byCat[item.category];
      if (!cat) {
        state.toneOf[item.category] = TONES[item.category] || state.toneOf[item.category] ||
          SPARE_TONES[spare++ % SPARE_TONES.length];
        cat = byCat[item.category] = { name: item.category, equipment: [], byName: {}, count: 0 };
        tree.push(cat);
      }
      var eq = cat.byName[item.equipment];
      if (!eq) {
        eq = cat.byName[item.equipment] = { name: item.equipment, category: item.category, items: [] };
        cat.equipment.push(eq);
      }
      eq.items.push(item);
      cat.count += 1;
    });
    state.tree = tree;
    if (state.matrixCategory === null) state.matrixCategory = tree.length ? tree[0].name : "";
  }

  function allMakes() {
    var seen = {};
    (state.catalogue || []).forEach(function (item) { (item.makes || []).forEach(function (m) { seen[m] = 1; }); });
    return Object.keys(seen).sort(function (a, b) { return a.localeCompare(b); });
  }

  function equipmentNames(category) {
    var names = [];
    state.tree.forEach(function (cat) {
      if (category && cat.name !== category) return;
      cat.equipment.forEach(function (eq) { names.push(eq.name); });
    });
    return names;
  }

  /** A search that narrows which equipment and sub-parts are shown. */
  function searchActive() {
    var f = state.filters;
    return !!(f.equipmentQ || f.specQ || f.makeQ || f.equipment || f.make);
  }

  /** Does this sub-part pass the searches? A plant's installed make counts as one of its makes. */
  function specMatches(item, data) {
    var f = state.filters;
    if (f.equipment && item.equipment !== f.equipment) return false;
    if (f.equipmentQ && lower(item.equipment).indexOf(lower(f.equipmentQ)) === -1) return false;
    if (f.specQ && lower(item.specification).indexOf(lower(f.specQ)) === -1) return false;
    var known = data && data.items[item.id];
    var makes = (item.makes || []).concat(known && known.make ? [known.make] : []);
    if (f.make && !makes.some(function (m) { return lower(m) === lower(f.make); })) return false;
    if (f.makeQ && !makes.some(function (m) { return lower(m).indexOf(lower(f.makeQ)) !== -1; })) return false;
    return true;
  }

  // ── Loading ──────────────────────────────────────────────────────────────────────────────

  function loadCatalogue() {
    if (state.catalogue) return Promise.resolve();
    return api.request("/api/requirements/catalogue").then(function (body) {
      state.catalogue = body.items || [];
      state.catalogueError = "";
      buildTree(state.catalogue);
    }).catch(function (error) {
      state.catalogueError = message(error, "The equipment catalogue could not be loaded.");
    });
  }

  function loadOverview() {
    return api.request("/api/requirements/overview").then(function (body) {
      state.overview = body;
      state.overviewError = "";
    }).catch(function (error) {
      state.overviewError = message(error, "The summary could not be loaded.");
    }).then(render);
  }

  function plantsQuery() {
    var f = state.filters, params = new URLSearchParams();
    params.set("detail", "1");
    params.set("offset", String(state.plantOffset));
    params.set("limit", String(PLANT_PAGE));
    if (f.plantQ) params.set("q", f.plantQ);
    if (f.plantId) params.set("plant_id", f.plantId);
    if (f.status) params.set("status_group", f.status);
    if (f.coverage) params.set("coverage", f.coverage);
    return "/api/requirements/plants?" + params.toString();
  }

  /** One page of plants with every quantity they carry: the whole matrix in one request. */
  function loadPlants() {
    var token = ++state.plantToken;
    state.plantsLoading = true;
    state.plantsError = "";
    render();
    return api.request(plantsQuery()).then(function (body) {
      if (token !== state.plantToken) return;
      state.plants = body.plants || [];
      state.plantTotal = Number(body.total) || 0;
      state.plantsLoading = false;
      state.plants.forEach(function (p) {
        state.detail[p.id] = { loading: false, error: "", data: {
          items: p.items || {}, requests: p.requests || {}, unusedBomLines: p.unusedBomLines || 0,
          changes: p.changes || {} } };
      });
      render();
    }).catch(function (error) {
      if (token !== state.plantToken) return;
      state.plantsLoading = false;
      state.plantsError = message(error, "Plants could not be loaded.");
      render();
    });
  }

  function loadDetail(plantId, force) {
    if (!plantId) return Promise.resolve();
    var current = state.detail[plantId];
    if (current && (current.loading || (current.data && !force))) return Promise.resolve();
    state.detail[plantId] = { loading: true, error: "", data: current && current.data };
    render();
    return api.request("/api/requirements/plants/" + encodeURIComponent(plantId) + "/items").then(function (body) {
      state.detail[plantId] = { loading: false, error: "", data: body };
      render();
    }).catch(function (error) {
      state.detail[plantId] = { loading: false, error: message(error, "This plant's items could not be loaded."), data: null };
      render();
    });
  }

  function requestsQuery(offset) {
    var params = new URLSearchParams();
    params.set("offset", String(offset));
    params.set("limit", String(REQUEST_PAGE));
    if (state.req.group) params.set("status_group", state.req.group);
    var plant = state.req.plantId || (singleMode() ? state.singlePlantId : "");
    if (plant) params.set("plant_id", plant);
    return "/api/requirements/requests?" + params.toString();
  }

  function loadRequests(append) {
    var token = ++state.req.token;
    var offset = append ? state.req.rows.length : 0;
    state.req.loading = true;
    state.req.error = "";
    render();
    return api.request(requestsQuery(offset)).then(function (body) {
      if (token !== state.req.token) return;
      state.req.rows = (append ? state.req.rows : []).concat(body.requests || []);
      state.req.total = Number(body.total) || 0;
      state.req.loading = false;
      state.req.loaded = true;
      render();
    }).catch(function (error) {
      if (token !== state.req.token) return;
      state.req.loading = false;
      state.req.error = message(error, "Requests could not be loaded.");
      render();
    });
  }

  var CHANGE_STATUSES = [["Pending", "Awaiting approval"], ["Approved", "Approved"], ["Rejected", "Rejected"],
    ["Withdrawn", "Withdrawn"], ["all", "All"]];

  /** Changes to a plant's number of items, by default those waiting for approval. */
  function loadChanges(append) {
    var c = state.changes;
    var token = ++c.token;
    var params = new URLSearchParams();
    params.set("status", c.status);
    params.set("offset", String(append ? c.rows.length : 0));
    params.set("limit", String(REQUEST_PAGE));
    // The changes list sits beside the numbers, so it follows the plant whose numbers are shown.
    if (singleMode() && state.singlePlantId) params.set("plant_id", state.singlePlantId);
    c.loading = true;
    c.error = "";
    render();
    return api.request("/api/requirements/changes?" + params.toString()).then(function (body) {
      if (token !== c.token) return;
      c.rows = (append ? c.rows : []).concat(body.changes || []);
      c.total = Number(body.total) || 0;
      c.loading = false;
      c.loaded = true;
      render();
    }).catch(function (error) {
      if (token !== c.token) return;
      c.loading = false;
      c.error = message(error, "Changes could not be loaded.");
      render();
    });
  }

  /**
   * The history of every entry made to a number of items. Only the roles that manage requirements
   * can read it (O&M Head, Administration, Assignee), and the route refuses anyone else, so the
   * section is not even asked for otherwise.
   */
  function loadHistory(append) {
    var h = state.history;
    if (!canManage()) return Promise.resolve();
    var token = ++h.token;
    var params = new URLSearchParams();
    params.set("offset", String(append ? h.rows.length : 0));
    params.set("limit", String(REQUEST_PAGE));
    if (h.plantId) params.set("plant_id", h.plantId);
    if (h.decidedBy) params.set("decided_by", h.decidedBy);
    if (h.status) params.set("status", h.status);
    h.loading = true;
    h.error = "";
    render();
    return api.request("/api/requirements/quantity-history?" + params.toString()).then(function (body) {
      if (token !== h.token) return;
      h.rows = (append ? h.rows : []).concat(body.entries || []);
      h.total = Number(body.total) || 0;
      h.approvers = body.approvers || [];
      h.loading = false;
      h.loaded = true;
      render();
    }).catch(function (error) {
      if (token !== h.token) return;
      h.loading = false;
      h.error = message(error, "The history could not be loaded.");
      render();
    });
  }

  function legacyQuery() {
    var params = new URLSearchParams();
    params.set("offset", String(state.legacyOffset));
    params.set("limit", String(state.legacyLimit));
    if (state.legacyStatus) params.set("status", state.legacyStatus);
    return "/api/requirements?" + params.toString();
  }

  function loadLegacy() {
    var token = ++state.legacyToken;
    state.legacyLoading = true;
    state.legacyError = "";
    render();
    return api.request(legacyQuery()).then(function (result) {
      if (token !== state.legacyToken) return;
      state.legacyRows = result.items || [];
      state.legacyTotal = Number(result.total) || 0;
      state.legacyLoading = false;
      render();
    }).catch(function (error) {
      if (token !== state.legacyToken) return;
      state.legacyLoading = false;
      state.legacyError = message(error, "Existing requirements could not be loaded.");
      render();
    });
  }

  /** The catalogue and the reader's plants: both pages need them, and both are read once. */
  var common = null;
  function startCommon() {
    if (common) return common;
    var plantsPromise = (api.plants ? api.plants() : Promise.resolve([])).catch(function () { return []; });
    common = Promise.all([loadCatalogue(), plantsPromise]).then(function (results) {
      state.plantsList = results[1] || [];
      if (singleMode() && !state.singlePlantId && state.plantsList.length) {
        state.singlePlantId = state.plantsList[0].id;
      }
      render();
    });
    return common;
  }

  /**
   * Requirements: the tickets raised, and what it takes to raise one. The list waits for the
   * reader's own plants, so a single-plant reader's first page is already scoped to their plant.
   */
  function startTickets() {
    loadLegacy();
    loadOverview();
    return startCommon().then(function () { loadRequests(false); });
  }

  /** All Plants: the numbers themselves, and the changes waiting on them. */
  function startCatalogue() {
    loadOverview();
    // The changes list follows the plant on screen, so it too waits for the reader's plants.
    return startCommon().then(function () {
      loadChanges(false);
      // The history needs the plant list for its filter, so it waits for the same answer.
      loadHistory(false);
      if (singleMode()) {
        if (state.singlePlantId) loadDetail(state.singlePlantId, true);
      } else {
        loadPlants();
      }
      render();
    });
  }

  /** After a save: the counts, the plant's numbers and the lists on screen all read again. */
  function refreshAfterChange(plantId) {
    loadOverview();
    if (hosts.catalogue) {
      if (!singleMode()) loadPlants();
      else if (plantId) loadDetail(plantId, true);
    } else if (plantId && state.detail[plantId]) {
      loadDetail(plantId, true);
    }
    if (state.req.loaded) loadRequests(false);
    if (state.changes.loaded) loadChanges(false);
    if (state.history.loaded) loadHistory(false);
    refreshSidebar();
  }

  // ── Rendering: shared pieces ─────────────────────────────────────────────────────────────

  function skeleton(rows) {
    var out = '<div class="ep-rq-skeleton" role="status" aria-label="Loading">';
    for (var i = 0; i < (rows || 3); i++) out += '<span class="ep-skeleton__bar"></span>';
    return out + "</div>";
  }

  function problem(text, retry) {
    return '<div class="ep-rq-problem" role="alert"><span>' + esc(text) + "</span>" +
      (retry ? '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="retry" data-rq-retry="' +
        esc(retry) + '">Try again</button>' : "") + "</div>";
  }

  function statusPill(row) {
    var tone = row.statusGroup || "neutral";
    return '<span class="ep-rq-status ep-rq-status--' + esc(tone) + '"><i aria-hidden="true"></i>' +
      esc(row.status) + "</span>";
  }

  function quantityCell(item, known) {
    if (!known || known.quantity == null) {
      return '<span class="ep-rq-qty ep-rq-qty--none">Not recorded</span>';
    }
    return '<span class="ep-rq-qty">' + esc(number(known.quantity)) +
      (item.unit ? " <small>" + esc(item.unit) + "</small>" : "") + "</span>" +
      '<small class="ep-rq-source">' + esc(SOURCE_LABEL[known.source] || "") + "</small>";
  }

  function makeText(item, known) {
    if (known && known.make) return known.make;
    return (item.makes || []).length ? item.makes.join(" / ") : "";
  }

  function openBadge(counts) {
    var open = openCount(counts);
    return open ? '<span class="ep-rq-badge ep-rq-badge--amber" title="Open requests">' + esc(open) + " open</span>"
      : '<span class="ep-rq-muted">None open</span>';
  }

  function option(value, label, selected) {
    return '<option value="' + esc(value) + '"' + (String(selected) === String(value) ? " selected" : "") + ">" + esc(label) + "</option>";
  }

  // ── Rendering: one sub-part (plant cards and the equipment drawer) ───────────────────────

  var ICON_PENCIL = '<path d="M4 20h4L19 9l-4-4L4 16v4Z"/><path d="m14 6 4 4"/>';

  /** A change to this figure that waits for approval, with what the reader may do about it. */
  function changeNote(change, item, plantId) {
    if (!change) return "";
    var actions = "";
    if (canApprove() && !change.isMine) {
      actions = '<button type="button" class="ep-rq-btn ep-rq-btn--primary" data-rq-act="change-review" data-rq-review="approve" data-rq-id="' +
        esc(change.id) + '" data-rq-plant="' + esc(plantId) + '">Approve</button>' +
        '<button type="button" class="ep-rq-btn ep-rq-btn--danger" data-rq-act="change-review" data-rq-review="reject" data-rq-id="' +
        esc(change.id) + '" data-rq-plant="' + esc(plantId) + '">Reject</button>';
    } else if (change.isMine) {
      actions = '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="change-withdraw" data-rq-id="' +
        esc(change.id) + '" data-rq-plant="' + esc(plantId) + '">Withdraw</button>';
    }
    return '<div class="ep-rq-change" role="note"><span>Change awaiting approval: <b>' + esc(number(change.quantity)) +
      (item.unit ? " " + esc(item.unit) : "") + "</b>" + (change.make ? " · " + esc(change.make) : "") +
      (change.requestedBy ? " <small>by " + esc(change.requestedBy) + "</small>" : "") + "</span>" +
      (change.note ? "<span>" + esc(change.note) + "</span>" : "") +
      (actions ? '<div class="ep-rq-change__actions">' + actions + "</div>" : "") + "</div>";
  }

  function specRow(plantId, item, data) {
    var known = data.items[item.id];
    var change = data.changes && data.changes[item.id];
    var editing = state.edit && state.edit.plantId === plantId && state.edit.itemId === item.id;
    var make = makeText(item, known);
    // Number and make are saved together, so both pencils open the same form; each focuses its own field.
    var act = canManage() ? "edit-qty" : canPropose() && !change ? "propose-qty" : "";
    function pen(focus, label, title) {
      return '<button type="button" class="ep-rq-icon-btn" data-rq-act="' + act + '" data-rq-focus="' + focus +
        '" data-rq-plant="' + esc(plantId) + '" data-rq-item="' + esc(item.id) + '" aria-label="' + esc(label) +
        '" title="' + esc(title) + '">' + icon(ICON_PENCIL) + "</button>";
    }
    // Only a change to an entered number waits for approval; the first entry is saved as it is.
    var asks = act === "propose-qty" && waitsForApproval(known);
    var pencil = act ? pen("quantity", (asks ? "Propose a change to the number of items for " : "Edit number of items for ") +
      item.specification, asks ? "Propose a change (needs approval)" : "Edit number and make") : "";
    var makePencil = act && !editing ? pen("make", (asks ? "Propose a change to the make for " : "Edit make for ") +
      item.specification, asks ? "Propose a different make (needs approval)" : "Edit make") : "";
    var qty = editing ? editForm(item, known) : quantityCell(item, known) + pencil + changeNote(change, item, plantId);
    return '<div class="ep-rq-spec" role="row">' +
      '<div class="ep-rq-spec__name" role="cell"><span class="ep-rq-spec__label">Sub Part / Specification</span>' +
        "<strong>" + esc(item.specification) + "</strong></div>" +
      '<div class="ep-rq-spec__make" role="cell"><span class="ep-rq-spec__label">Make</span>' +
        '<span class="ep-rq-spec__makerow">' + (make ? esc(make) : '<span class="ep-rq-muted">Not listed</span>') +
        makePencil + "</span></div>" +
      '<div class="ep-rq-spec__qty" role="cell"><span class="ep-rq-spec__label">No. of Items</span>' + qty + "</div>" +
      '<div class="ep-rq-spec__act" role="cell"><span class="ep-rq-spec__label">Requests</span>' +
        openBadge(data.requests[item.id]) + "</div></div>";
  }

  function specTable(plantId, items, data, label) {
    return '<div class="ep-rq-specs" role="table" aria-label="' + esc(label) + '">' +
      '<div class="ep-rq-spec ep-rq-spec--head" role="row"><span role="columnheader">Sub Part / Specification</span>' +
      '<span role="columnheader">Make</span><span role="columnheader">No. of Items</span>' +
      '<span role="columnheader">Requests</span></div>' +
      items.map(function (item) { return specRow(plantId, item, data); }).join("") + "</div>";
  }

  /**
   * Whether this entry will wait for approval. Only a change to a number somebody has already
   * entered does; the first entry for an item is saved at once (migration 077). The server decides
   * the same way, from the same fact -- whether a number has been entered -- so this only labels
   * the button; it never grants anything.
   */
  function waitsForApproval(known) {
    return !!(known && known.source === "manual");
  }

  function editForm(item, known) {
    var step = item.wholeOnly ? "1" : "0.001";
    var asking = state.edit.mode === "propose";
    var propose = asking && waitsForApproval(known);
    var first = asking && !propose;
    return '<form class="ep-rq-edit" data-rq-form="qty">' +
      (propose ? '<p class="ep-rq-note">Your change is sent to an O&amp;M Head or Assignee. The number changes only when they approve it.</p>' : "") +
      (first ? '<p class="ep-rq-note">Nothing has been entered for this item yet, so your entry is saved as it is. ' +
        "Changing it later needs an O&amp;M Head or Assignee to approve it.</p>" : "") +
      (!asking && known && known.source !== "manual" ? '<p class="ep-rq-note">This number is read from ' +
        (known.source === "pm" ? "the plant's PM unit counts" : "the plant's BOM") + ". Once you save here, the number " +
        "stays as entered and later BOM changes no longer update it, until you choose Use BOM figure.</p>" : "") +
      '<label><span>Number</span><input name="quantity" type="number" min="0" step="' + step + '" inputmode="decimal" value="' +
        esc(known ? known.quantity : "") + '" placeholder="' +
        esc(known ? known.quantity : "") + '" required></label>' +
      '<label><span>Make installed</span><input name="make" maxlength="160" value="' +
        esc(known && known.make ? known.make : "") + '"></label>' +
      (propose ? '<label class="ep-rq-edit__wide"><span>Reason (optional)</span><input name="note" maxlength="1000" placeholder="e.g. counted on site, 4 replaced"></label>' : "") +
      (state.edit.error ? '<p class="ep-rq-form-error" role="alert">' + esc(state.edit.error) + "</p>" : "") +
      '<div class="ep-rq-edit__actions">' +
        '<button type="submit" class="ep-rq-btn ep-rq-btn--primary"' + (state.edit.saving ? " disabled" : "") + ">" +
          (state.edit.saving ? (propose ? "Sending…" : "Saving…") : (propose ? "Send for approval" : "Save")) + "</button>" +
        '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="cancel-edit">Cancel</button>' +
        (!asking && known && known.source === "manual" ? '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="clear-qty">Use BOM figure</button>' : "") +
      "</div></form>";
  }

  function unmatchedNote(data) {
    if (!data.unusedBomLines) return "";
    return '<p class="ep-rq-note">' + esc(data.unusedBomLines) + " BOM " + (data.unusedBomLines === 1 ? "line" : "lines") +
      " at this plant could not be matched to one catalogue item, so " + (data.unusedBomLines === 1 ? "it gives" : "they give") +
      " no quantity here." + (canManage() || canPropose()
        ? " Use the pencil beside an item to enter its number." : "") + "</p>";
  }

  // ── Rendering: header ────────────────────────────────────────────────────────────────────

  function hero() {
    // The one place a requirement is raised from.
    var raise = canRaise() ? '<button type="button" class="ep-rq-btn ep-rq-btn--primary ep-rq-raise" data-rq-act="raise">' +
      icon(ICON_PLUS) + "Raise Requirement</button>" : "";
    return '<header class="ep-rq-hero">' +
      '<span class="ep-rq-hero__icon">' + icon('<path d="M9 4h6M9 4a1 1 0 0 0-1 1v1h8V5a1 1 0 0 0-1-1M8 6H6v14h12V6h-2"/><path d="m9 13 2 2 4-4"/>') + "</span>" +
      '<div class="ep-rq-hero__text"><p class="ep-rq-kicker">Inventory Management</p><h1>Requirements</h1>' +
        "<p>Requirements raised against the equipment catalogue.</p></div>" +
      '<div class="ep-rq-hero__actions">' + raise + "</div></header>";
  }

  function pendingNote(o) {
    var parts = [];
    if (o.olderTickets) parts.push(o.olderTickets + " older " + (o.olderTickets === 1 ? "ticket" : "tickets"));
    if (o.pendingChanges) parts.push(o.pendingChanges + " number " + (o.pendingChanges === 1 ? "change" : "changes"));
    return parts.length ? "<em>incl. " + esc(parts.join(", ")) + "</em>" : "";
  }

  function kpis() {
    var o = state.overview;
    function value(v) { return o ? esc(number(v)) : '<span class="ep-rq-kpi__wait">…</span>'; }
    var cards = [
      ["green", "Total Plants", o && o.plants, '<path d="M3 21h18M5 21V10l7-5 7 5v11"/><path d="M9 21v-5h6v5"/>', ""],
      ["blue", "Total Equipment", o && o.equipment, '<rect x="3" y="7" width="18" height="12" rx="2"/><path d="M8 7V5h8v2M3 12h18"/>', ""],
      ["yellow", "Total Sub-parts / Specifications", o && o.subParts, '<path d="M4 6h16M4 12h16M4 18h10"/>', ""],
      ["pink", "Pending Requirements", o && o.pending, '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>', "pending"]
    ];
    return '<div class="ep-rq-kpis">' + cards.map(function (c) {
      var tag = c[4] ? "button" : "div";
      return "<" + tag + (c[4] ? ' type="button" data-rq-act="show-requests" data-rq-group="pending"' : "") +
        ' class="ep-rq-kpi ep-rq-kpi--' + c[0] + '">' +
        '<span class="ep-rq-kpi__icon">' + icon(c[3]) + "</span>" +
        '<span class="ep-rq-kpi__text"><small>' + esc(c[1]) + "</small><b>" + value(c[2] || 0) + "</b>" +
        (c[4] && o ? pendingNote(o) : "") +
        "</span></" + tag + ">";
    }).join("") + "</div>";
  }

  // ── Rendering: all-plants matrix ─────────────────────────────────────────────────────────

  function toolbar() {
    var f = state.filters;
    var anyFilter = Object.keys(f).some(function (k) { return f[k]; });
    function search(field, label, placeholder) {
      return '<label class="ep-rq-field"><span>' + label + '</span><input type="search" data-rq-field="' + field +
        '" value="' + esc(f[field]) + '" placeholder="' + esc(placeholder) + '" autocomplete="off"></label>';
    }
    function select(field, label, all, options) {
      return '<label class="ep-rq-field"><span>' + label + '</span><select data-rq-field="' + field + '">' +
        option("", all, f[field]) + options.map(function (o) {
          return Array.isArray(o) ? option(o[0], o[1], f[field]) : option(o, o, f[field]);
        }).join("") + "</select></label>";
    }
    return '<div class="ep-rq-toolbar" role="search">' +
      '<div class="ep-rq-toolbar__row">' +
        search("plantQ", "Search Plant", "Name or code") +
        search("equipmentQ", "Search Equipment", "e.g. Cable Tray") +
        search("specQ", "Search Sub-part / Specification", "e.g. 545 Wp") +
        search("makeQ", "Search Make", "e.g. Polycab") +
      "</div><div class=\"ep-rq-toolbar__row\">" +
        select("plantId", "Plant", "All Plants", state.plantsList.map(function (p) {
          return [p.id, plantCode(p) + " · " + plantName(p)];
        })) +
        select("equipment", "Equipment", "All equipment", equipmentNames(state.matrixCategory)) +
        select("make", "Make", "All makes", allMakes()) +
        select("status", "Request Status", "Any status", GROUPS) +
        (anyFilter ? '<button type="button" class="ep-rq-btn ep-rq-btn--ghost ep-rq-clear" data-rq-act="clear-filters">Clear filters</button>' : "") +
      "</div>" +
      (f.coverage ? '<p class="ep-rq-chip">Showing plants ' + (f.coverage === "missing" ? "with no quantities recorded" : "with quantities recorded") +
        ' <button type="button" data-rq-act="coverage" data-rq-coverage="" aria-label="Remove this filter">×</button></p>' : "") +
      "</div>";
  }

  function categoryChips(includeAll) {
    var current = state.matrixCategory;
    return '<div class="ep-rq-catchips" role="group" aria-label="Category">' +
      (includeAll ? '<button type="button" data-rq-act="category" data-rq-cat="" aria-pressed="' + (current === "") + '">All categories</button>' : "") +
      state.tree.map(function (cat) {
        return '<button type="button" class="ep-rq-tone--' + esc(toneOf(cat.name)) + '" data-rq-act="category" data-rq-cat="' +
          esc(cat.name) + '" aria-pressed="' + (current === cat.name) + '"><i class="ep-rq-dot"></i>' + esc(cat.name) + "</button>";
      }).join("") + "</div>";
  }

  /** The equipment columns: the chosen category's, narrowed by any search. */
  function matrixColumns() {
    var groups = [];
    state.tree.forEach(function (cat) {
      if (state.matrixCategory && cat.name !== state.matrixCategory) return;
      var equipment = cat.equipment.filter(function (eq) {
        return !searchActive() || eq.items.some(function (item) { return specMatches(item, null) ||
          state.plants.some(function (p) { return specMatches(item, plantData(p.id)); }); });
      });
      if (equipment.length) groups.push({ category: cat, equipment: equipment });
    });
    return groups;
  }

  /**
   * One plant's figure for one equipment: its sub-parts' numbers added up, and only when they are
   * counted in the same unit. 100 m of cable and 4 gates are never one figure.
   */
  function cellFigure(eq, data) {
    var items = searchActive() ? eq.items.filter(function (item) { return specMatches(item, data); }) : eq.items;
    var recorded = items.filter(function (item) { return data && data.items[item.id]; });
    var units = {}, total = 0, open = 0;
    recorded.forEach(function (item) {
      units[item.unit || ""] = 1;
      total += Number(data.items[item.id].quantity) || 0;
    });
    items.forEach(function (item) { open += openCount(data && data.requests[item.id]); });
    var unitList = Object.keys(units);
    return { items: items, recorded: recorded.length, open: open,
             total: unitList.length === 1 ? total : null, unit: unitList.length === 1 ? unitList[0] : "" };
  }

  /**
   * Soft hyphens at syllable-like points of long words, so a narrow column breaks "Monitoring" as
   * "Mo-ni-to-ring" rather than cutting it anywhere: before a lone consonant between vowels, and
   * before the last consonant of a cluster (keeping th, ch, sh, ph, wh, gh and ck together).
   */
  function softHyphens(text) {
    return String(text).replace(/[A-Za-z]{7,}/g, function (word) {
      var vowel = function (i) { return /[aeiou]/i.test(word[i]) || (i > 0 && /y/i.test(word[i])); };
      var cuts = [], i = 0;
      while (i < word.length && !vowel(i)) i += 1;
      while (i < word.length) {
        while (i < word.length && vowel(i)) i += 1;
        var start = i;
        while (i < word.length && !vowel(i)) i += 1;
        if (i >= word.length) break;
        var at = i - 1;
        if (i - start >= 2 && /^(th|ch|sh|ph|wh|gh|ck)$/i.test(word.slice(i - 2, i))) at = i - 2;
        if (at >= 2 && word.length - at >= 3) cuts.push(at);
      }
      var out = "", last = 0;
      cuts.forEach(function (c) { out += word.slice(last, c) + "\u00AD"; last = c; });
      return out + word.slice(last);
    });
  }

  /** Under "All categories", a category is one column until it is opened. */
  function categoryOpen(groups, g) {
    if (state.matrixCategory) return true;
    return groups.length === 1 || state.matrixOpen === g.category.name;
  }

  function categoryCell(plant, g) {
    var data = plantData(plant.id);
    var recorded = 0, open = 0;
    g.equipment.forEach(function (eq) {
      var fig = cellFigure(eq, data);
      if (fig.recorded) recorded += 1;
      open += fig.open;
    });
    var all = g.equipment.length;
    var body, label;
    if (!recorded) {
      body = '<span class="ep-rq-mx__none">—</span>';
      label = "nothing recorded";
    } else {
      body = "<b>" + esc(recorded) + "/" + esc(all) + "</b>" +
        '<span class="ep-rq-mx__bar" aria-hidden="true"><i style="width:' + Math.round(recorded / all * 100) + '%"></i></span>';
      label = recorded + " of " + all + " equipment recorded";
    }
    if (open) {
      body += '<span class="ep-rq-mx__open" title="' + esc(open + " open " + (open === 1 ? "request" : "requests")) + '">' + esc(open) + "</span>";
      label += ", " + open + " open " + (open === 1 ? "request" : "requests");
    }
    return '<td title="' + esc(g.category.name + ": " + label) + '" class="ep-rq-mx__cell ep-rq-mx__cell--cat ep-rq-tone--' + esc(toneOf(g.category.name)) + '"><button type="button" data-rq-act="expand-cat" data-rq-cat="' +
      esc(g.category.name) + '" aria-label="' + esc(plant.name + ", " + g.category.name + ": " + label + ". Show its equipment") +
      '">' + body + "</button></td>";
  }

  function matrixCell(plant, eq) {
    var data = plantData(plant.id);
    var fig = cellFigure(eq, data);
    var body, label;
    if (!fig.recorded) {
      body = '<span class="ep-rq-mx__none">—</span><small>Not recorded</small>';
      label = "not recorded";
    } else if (fig.total === null) {
      body = '<b>' + esc(fig.recorded) + " of " + esc(fig.items.length) + '</b><small>sub-parts recorded</small>';
      label = fig.recorded + " of " + fig.items.length + " sub-parts recorded";
    } else {
      body = '<b>' + esc(number(fig.total)) + "</b> <span class=\"ep-rq-mx__unit\">" + esc(fig.unit || "Items") + "</span>" +
        (fig.recorded < fig.items.length ? "<small>" + esc(fig.recorded) + " of " + esc(fig.items.length) + " sub-parts</small>" : "");
      label = number(fig.total) + " " + (fig.unit || "items");
    }
    if (fig.open) body += '<span class="ep-rq-mx__open" title="Open requests">' + esc(fig.open) + " open</span>";
    return '<td class="ep-rq-mx__cell"><button type="button" data-rq-act="cell" data-rq-plant="' + esc(plant.id) +
      '" data-rq-cat="' + esc(eq.category) + '" data-rq-eq="' + esc(eq.name) + '" aria-label="' +
      esc(plant.name + ", " + eq.name + ": " + label + ". Show sub-parts") + '">' + body + "</button></td>";
  }

  function matrix() {
    if (state.catalogueError) return problem(state.catalogueError, "catalogue");
    if (state.plantsError) return problem(state.plantsError, "plants");
    if ((state.plantsLoading && !state.plants.length) || !state.catalogue) return skeleton(6);
    if (!state.plants.length) return '<p class="ep-rq-empty">No plants match these filters.</p>';
    var groups = matrixColumns();
    if (!groups.length) return '<p class="ep-rq-empty">No equipment matches these searches.</p>';
    // "All categories" shows one column per category; the opened one shows its equipment.
    var collapsible = !state.matrixCategory && groups.length > 1;
    var opened = groups.filter(function (g) { return categoryOpen(groups, g); });
    var span = opened.length ? 2 : 1;
    var head1 = '<th rowspan="' + span + '" scope="col" class="ep-rq-mx__plant">Plant</th>' + groups.map(function (g) {
      var tone = esc(toneOf(g.category.name));
      var title = categoryIcon(g.category.name) + esc(g.category.name);
      if (!categoryOpen(groups, g)) {
        return '<th rowspan="' + span + '" scope="col" class="ep-rq-mx__cat ep-rq-mx__cat--shut ep-rq-tone--' + tone + '">' +
          '<button type="button" data-rq-act="expand-cat" data-rq-cat="' + esc(g.category.name) + '" aria-expanded="false" ' +
          'title="' + esc(g.category.name + ": " + g.equipment.length + " equipment. Show them") + '"><span>' + softHyphens(esc(g.category.name)) +
          '</span><small aria-label="' + esc(g.equipment.length + " equipment") + '">' + esc(g.equipment.length) + "</small></button></th>";
      }
      return '<th colspan="' + g.equipment.length + '" scope="colgroup" class="ep-rq-mx__cat ep-rq-tone--' + tone + '">' +
        (collapsible ? '<button type="button" data-rq-act="expand-cat" data-rq-cat="' + esc(g.category.name) +
          '" aria-expanded="true" title="Fold back into one column"><span>' + title + '</span><small>◂ Fold</small></button>'
          : "<span>" + title + "</span>") + "</th>";
    }).join("") + '<th rowspan="' + span + '" scope="col" class="ep-rq-mx__pending">Pending</th>';
    var head2 = opened.map(function (g) {
      return g.equipment.map(function (eq) {
        return '<th scope="col" class="ep-rq-mx__eq ep-rq-tone--' + esc(toneOf(g.category.name)) + '">' + esc(eq.name) +
          "<small>" + esc(eq.items.length) + " " + (eq.items.length === 1 ? "sub-part" : "sub-parts") + "</small></th>";
      }).join("");
    }).join("");
    // Folded, the rows carry only the site code; the name stays in the tooltip and for screen readers.
    var flat = collapsible && !opened.length;
    var rows = state.plants.map(function (p) {
      var name = collapsible
        ? '<th scope="row" class="ep-rq-mx__plant" title="' + esc(p.name + " · " + p.siteCode) + '"><strong>' + esc(p.siteCode) +
          '</strong><span class="ep-rq-sr">' + esc(p.name) + "</span></th>"
        : '<th scope="row" class="ep-rq-mx__plant"><strong>' + esc(p.name) + "</strong><small>" + esc(p.siteCode) + "</small></th>";
      return "<tr>" + name +
        groups.map(function (g) {
          return categoryOpen(groups, g) ? g.equipment.map(function (eq) { return matrixCell(p, eq); }).join("") : categoryCell(p, g);
        }).join("") +
        '<td class="ep-rq-mx__pending">' + (p.pending
          ? '<button type="button" class="ep-rq-badge ep-rq-badge--amber" data-rq-act="plant-requests" data-rq-plant="' + esc(p.id) +
            '" aria-label="' + esc(p.pending + " pending requests at " + p.name) + '">' + esc(p.pending) + "</button>"
          : '<span class="ep-rq-badge ep-rq-badge--none">0</span>') + "</td></tr>";
    }).join("");
    var first = state.plantOffset + 1, last = state.plantOffset + state.plants.length;
    return '<div class="ep-rq-mxwrap" tabindex="0" aria-label="Plants by equipment"><table lang="en" class="ep-rq-mx' +
      (collapsible ? " ep-rq-mx--fold" : "") + (flat ? ' ep-rq-mx--flat" style="min-width:' + (150 + groups.length * 44) + 'px' : "") + '">' +
      "<thead><tr>" + head1 + "</tr>" + (head2 ? "<tr>" + head2 + "</tr>" : "") + "</thead><tbody>" + rows + "</tbody></table></div>" +
      '<footer class="ep-rq-pager"><span>' + esc(first) + "–" + esc(last) + " of " + esc(state.plantTotal) + " plants</span>" +
        '<div><button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="plant-page" data-rq-dir="-1"' +
          (state.plantOffset === 0 || state.plantsLoading ? " disabled" : "") + ">Previous</button>" +
        '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="plant-page" data-rq-dir="1"' +
          (last >= state.plantTotal || state.plantsLoading ? " disabled" : "") + ">Next</button></div></footer>";
  }

  function donut(rows, total) {
    var at = 0;
    var stops = rows.map(function (r) {
      var from = at; at += total ? (r.value / total) * 100 : 0;
      return "var(--rq-" + r.tone + "-edge) " + from.toFixed(2) + "% " + at.toFixed(2) + "%";
    });
    return '<div class="ep-rq-donut" style="background:conic-gradient(' + stops.join(",") + ')" aria-hidden="true">' +
      "<span><b>" + esc(total) + "</b><small>sub-parts</small></span></div>";
  }

  function insights() {
    var o = state.overview;
    if (state.overviewError) return '<aside class="ep-rq-side">' + problem(state.overviewError, "overview") + "</aside>";
    if (!o || !state.tree.length) return '<aside class="ep-rq-side">' + skeleton(4) + "</aside>";
    var rows = state.tree.map(function (cat) { return { name: cat.name, value: cat.count, tone: toneOf(cat.name) }; });
    var categories = '<section class="ep-rq-panel ep-rq-panel--wide"><h2>Category Distribution</h2>' +
      '<div class="ep-rq-dist">' + donut(rows, state.catalogue.length) + "<ul>" + rows.map(function (r) {
        return '<li><button type="button" data-rq-act="category" data-rq-cat="' + esc(r.name) + '"' +
          (state.matrixCategory === r.name ? ' aria-pressed="true"' : "") + ">" +
          '<i class="ep-rq-dot ep-rq-tone--' + esc(r.tone) + '"></i><span>' + esc(r.name) + "</span><b>" + esc(r.value) + "</b></button></li>";
      }).join("") + "</ul></div></section>";
    var c = o.coverage || {};
    var pct = c.possible ? Math.round((c.recorded / c.possible) * 1000) / 10 : 0;
    var coverage = '<section class="ep-rq-panel"><h2>Equipment Catalogue Coverage</h2>' +
      '<p class="ep-rq-panel__big">' + esc(pct) + "%<small>of plant items have a recorded number</small></p>" +
      '<div class="ep-rq-bar"><i style="width:' + Math.min(100, pct) + '%"></i></div>' +
      '<p class="ep-rq-panel__sub">' + esc(number(c.recorded || 0)) + " of " + esc(number(c.possible || 0)) + " plant items</p></section>";
    var r = o.requests || {};
    var pending = '<section class="ep-rq-panel"><h2>Pending Requirements</h2><ul class="ep-rq-stats">' +
      GROUPS.map(function (g) {
        return '<li><button type="button" data-rq-act="show-requests" data-rq-group="' + g[0] + '">' +
          '<i class="ep-rq-status-dot ep-rq-status--' + g[0] + '"></i><span>' + esc(g[1]) + "</span><b>" + esc(r[g[0]] || 0) + "</b></button></li>";
      }).join("") +
      '<li><button type="button" data-rq-act="show-changes"><i class="ep-rq-status-dot ep-rq-status--pending"></i>' +
        "<span>Number changes awaiting approval</span><b>" + esc(o.pendingChanges || 0) + "</b></button></li>" +
      (o.olderTickets ? '<li class="ep-rq-stats__note"><span>Older requirement tickets, open</span><b>' + esc(o.olderTickets) + "</b></li>" : "") +
      "</ul></section>";
    var plants = '<section class="ep-rq-panel"><h2>Plant Coverage</h2><ul class="ep-rq-stats">' +
      '<li><span class="ep-rq-stats__static"><span>Authorized plants</span><b>' + esc(o.plants) + "</b></span></li>" +
      '<li><button type="button" data-rq-act="coverage" data-rq-coverage="recorded"><i class="ep-rq-status-dot ep-rq-status--completed"></i><span>With recorded quantities</span><b>' +
        esc(c.plantsWithQuantities || 0) + "</b></button></li>" +
      '<li><button type="button" data-rq-act="coverage" data-rq-coverage="missing"><i class="ep-rq-status-dot ep-rq-status--rejected"></i><span>No quantities recorded</span><b>' +
        esc(c.plantsWithout || 0) + "</b></button></li></ul></section>";
    return '<aside class="ep-rq-side" aria-label="Overview">' + categories + pending + coverage + plants + "</aside>";
  }

  function matrixView() {
    var searching = searchActive() && state.matrixCategory === "";
    return toolbar() + '<div class="ep-rq-split">' +
      '<section class="ep-rq-card ep-rq-matrix"><header class="ep-rq-card__head"><div><h2>All Plants</h2>' +
        "<p>" + (searching ? "Equipment matching your search, across every category." :
          "Number of items each plant holds. Open a cell to see every sub-part, make and number.") + "</p></div>" +
        (state.plantsLoading && state.plants.length ? '<span class="ep-rq-muted" role="status">Updating…</span>' : "") +
      "</header>" + categoryChips(true) + matrix() +
      '<p class="ep-rq-sourcenote">Numbers are read from each plant\'s BOM and PM units, ' +
        "unless one was entered here. A change to a BOM shows here on the next refresh.</p>" +
      "</section>" + insights() + "</div>";
  }

  /** A single-plant reader gets the same summary panels beside their own plant's items. */
  function singleCatalogueView() {
    return '<div class="ep-rq-split">' + singleView() + insights() + "</div>";
  }

  // ── Rendering: one equipment at one plant ────────────────────────────────────────────────

  function equipmentDrawer() {
    var v = state.view;
    if (!v) return "";
    var eq = findEquipment(v.category, v.equipment);
    var plant = plantRecord(v.plantId);
    var detail = state.detail[v.plantId];
    var body;
    if (!eq) body = '<p class="ep-rq-empty">This equipment is no longer in the catalogue.</p>';
    else if (!detail || (detail.loading && !detail.data)) body = skeleton(4);
    else if (detail.error) body = problem(detail.error, "detail:" + v.plantId);
    else body = unmatchedNote(detail.data) + specTable(v.plantId, eq.items, detail.data, eq.name);
    return '<div class="ep-issues__overlay ep-rq-overlay"><button type="button" class="ep-issues__backdrop" data-rq-act="close-view" aria-label="Close"></button>' +
      '<aside class="ep-issues__drawer ep-rq-drawer ep-rq-drawer--wide ep-rq-tone--' + esc(toneOf(v.category)) + '" role="dialog" aria-modal="true" aria-labelledby="rq-view-title">' +
      '<header class="ep-issues__drawer-head ep-rq-drawer__head"><div><p>' + esc(v.category) + '</p><h2 id="rq-view-title">' + esc(v.equipment) + "</h2>" +
        '<span class="ep-rq-drawer__plant">' + esc(plantName(plant)) + " · " + esc(plantCode(plant)) + "</span></div>" +
      '<button type="button" class="ep-issues__drawer-x" data-rq-act="close-view" aria-label="Close">×</button></header>' +
      '<div class="ep-issues__drawer-content ep-rq-tree">' + body + "</div></aside></div>";
  }

  // ── Rendering: requests ──────────────────────────────────────────────────────────────────

  function requestList(title) {
    var o = state.overview, counts = (o && o.requests) || {};
    var chips = '<div class="ep-rq-chips" role="group" aria-label="Request status">' +
      [["", "All"]].concat(GROUPS).map(function (g) {
        return '<button type="button" data-rq-act="req-group" data-rq-group="' + g[0] + '"' +
          (state.req.group === g[0] ? ' aria-pressed="true"' : ' aria-pressed="false"') + ">" +
          (g[0] ? '<i class="ep-rq-status-dot ep-rq-status--' + g[0] + '"></i>' : "") + esc(g[1]) +
          (g[0] && !singleMode() ? " <b>" + esc(counts[g[0]] || 0) + "</b>" : "") + "</button>";
      }).join("") + "</div>";
    var plantFilter = state.req.plantId && !singleMode()
      ? '<p class="ep-rq-chip">Plant: ' + esc(plantCode(plantRecord(state.req.plantId)) || "selected plant") +
        ' <button type="button" data-rq-act="req-plant-clear" aria-label="Show every plant">×</button></p>' : "";
    var body;
    if (state.req.error) body = problem(state.req.error, "requests");
    else if (state.req.loading && !state.req.rows.length) body = skeleton(4);
    else if (!state.req.rows.length) body = '<p class="ep-rq-empty">No requests match.</p>';
    else body = '<div class="ep-rq-requests">' + state.req.rows.map(requestCard).join("") + "</div>" +
      (state.req.rows.length < state.req.total
        ? '<footer class="ep-rq-pager"><span>' + esc(state.req.rows.length) + " of " + esc(state.req.total) + '</span><div>' +
          '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="req-more"' + (state.req.loading ? " disabled" : "") + ">" +
          (state.req.loading ? "Loading…" : "Load more") + "</button></div></footer>"
        : '<footer class="ep-rq-pager"><span>' + esc(state.req.total) + " " + (state.req.total === 1 ? "request" : "requests") + "</span></footer>");
    return '<section class="ep-rq-card ep-rq-reqsec" aria-labelledby="rq-requests-title"><header class="ep-rq-card__head"><h2 id="rq-requests-title">' +
      esc(title) + "</h2>" + chips + "</header>" + plantFilter + body + "</section>";
  }

  function changeSection() {
    var c = state.changes;
    var chips = '<div class="ep-rq-chips" role="group" aria-label="Change status">' + CHANGE_STATUSES.map(function (st) {
      return '<button type="button" data-rq-act="change-status" data-rq-status="' + st[0] + '" aria-pressed="' + (c.status === st[0]) + '">' +
        esc(st[1]) + "</button>";
    }).join("") + "</div>";
    var body;
    if (c.error) body = problem(c.error, "changes");
    else if (c.loading && !c.rows.length) body = skeleton(2);
    else if (!c.rows.length) body = '<p class="ep-rq-empty">' + (c.status === "Pending" ? "No changes are waiting for approval." : "No changes match.") + "</p>";
    else body = '<div class="ep-rq-changes">' + c.rows.map(changeCard).join("") + "</div>" +
      (c.rows.length < c.total ? '<footer class="ep-rq-pager"><span>' + esc(c.rows.length) + " of " + esc(c.total) + "</span><div>" +
        '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="change-more"' + (c.loading ? " disabled" : "") + ">" +
        (c.loading ? "Loading…" : "Load more") + "</button></div></footer>" : "");
    return '<section class="ep-rq-card ep-rq-reqsec" aria-labelledby="rq-changes-title"><header class="ep-rq-card__head"><div>' +
      '<h2 id="rq-changes-title">Changes to number of items</h2><p>' +
      (canApprove() ? "Site Engineers' changes wait here for an O&amp;M Head or Assignee." :
        "Your changes apply once an O&amp;M Head or Assignee approves them.") + "</p></div>" + chips + "</header>" + body + "</section>";
  }

  var HISTORY_STATUSES = [["", "All"], ["Saved", "Saved"], ["Pending", "Awaiting approval"],
                          ["Approved", "Approved"], ["Rejected", "Rejected"], ["Withdrawn", "Withdrawn"]];

  /**
   * Every entry made to a plant's number of items, and what became of it: who entered it, who
   * decided it and when. For the O&M Head, Administration and Assignees -- the roles that manage
   * these numbers -- so that whoever approves a change can also see what has been approved.
   */
  function historySection() {
    if (!canManage()) return "";
    var h = state.history;
    var plants = '<label class="ep-rq-field"><span>Plant</span><select data-rq-hist="plantId">' +
      '<option value="">Every plant</option>' +
      state.plants.map(function (p) {
        return '<option value="' + esc(p.id) + '"' + (h.plantId === p.id ? " selected" : "") + ">" +
          esc(p.name || p.siteCode) + "</option>";
      }).join("") + "</select></label>";
    var people = '<label class="ep-rq-field"><span>Approved by</span><select data-rq-hist="decidedBy">' +
      '<option value="">Anyone</option>' +
      h.approvers.map(function (person) {
        return '<option value="' + esc(person.id) + '"' + (h.decidedBy === person.id ? " selected" : "") + ">" +
          esc(person.name) + "</option>";
      }).join("") + "</select></label>";
    var statuses = '<label class="ep-rq-field"><span>Status</span><select data-rq-hist="status">' +
      HISTORY_STATUSES.map(function (st) {
        return '<option value="' + esc(st[0]) + '"' + (h.status === st[0] ? " selected" : "") + ">" +
          esc(st[1]) + "</option>";
      }).join("") + "</select></label>";
    var clear = h.plantId || h.decidedBy || h.status
      ? '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="history-clear">Clear</button>' : "";

    var body;
    if (h.error) body = problem(h.error, "history");
    else if (h.loading && !h.rows.length) body = skeleton(2);
    else if (!h.rows.length) {
      body = '<p class="ep-rq-empty">' + (h.plantId || h.decidedBy || h.status
        ? "No entries match these filters." : "No numbers have been entered yet.") + "</p>";
    } else {
      body = '<div class="ep-rq-hist">' + h.rows.map(historyRow).join("") + "</div>" +
        (h.rows.length < h.total ? '<footer class="ep-rq-pager"><span>' + esc(h.rows.length) + " of " +
          esc(h.total) + "</span><div>" +
          '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="history-more"' +
          (h.loading ? " disabled" : "") + ">" + (h.loading ? "Loading…" : "Load more") +
          "</button></div></footer>" : "");
    }
    return '<section class="ep-rq-card ep-rq-reqsec" aria-labelledby="rq-hist-title">' +
      '<header class="ep-rq-card__head"><div><h2 id="rq-hist-title">History</h2>' +
      "<p>Every number entered, and whether it was saved as it was or waited for approval.</p></div></header>" +
      '<div class="ep-rq-filters ep-rq-hist__filters">' + plants + people + statuses + clear + "</div>" +
      body + "</section>";
  }

  function historyRow(row) {
    var unit = row.unit ? " " + row.unit : "";
    var figure = row.quantity == null ? "Cleared" : number(row.quantity) + unit;
    var before = row.previous && row.previous.quantity != null
      ? number(row.previous.quantity) + unit : "Not recorded";
    var tone = { Saved: "completed", Pending: "pending", Approved: "completed",
                 Rejected: "rejected", Withdrawn: "neutral" }[row.status] || "neutral";
    var label = row.status === "Pending" ? "Awaiting approval"
      : row.status === "Saved" ? "Saved as entered" : row.status;
    var decided = row.decidedBy
      ? (row.status === "Rejected" ? "Rejected by " : "Approved by ") + row.decidedBy +
        (row.decidedAt ? " on " + String(row.decidedAt).slice(0, 10) : "")
      : row.status === "Pending" ? "Not yet decided" : "No approval needed";
    return '<article class="ep-rq-hist__row">' +
      '<div><p class="ep-rq-req__no">' + esc(row.siteCode) + " · " + esc(row.category) + "</p>" +
        "<h3>" + esc(row.equipment) + " — " + esc(row.specification) + "</h3>" +
        '<p class="ep-rq-chg__fig"><s>' + esc(before) + "</s> → <b>" + esc(figure) + "</b>" +
          (row.make ? " · " + esc(row.make) : "") + "</p>" +
        (row.note ? '<p class="ep-rq-req__remark">' + esc(row.note) + "</p>" : "") +
        (row.decisionNote ? '<p class="ep-rq-req__remark">Review note: ' + esc(row.decisionNote) + "</p>" : "") +
      "</div>" +
      '<div class="ep-rq-chg__side"><span class="ep-rq-status ep-rq-status--' + tone +
        '"><i aria-hidden="true"></i>' + esc(label) + "</span>" +
        "<small>Entered by " + esc(row.enteredBy || "—") + " on " +
        esc(String(row.enteredAt || "").slice(0, 10)) + "</small>" +
        "<small>" + esc(decided) + "</small></div></article>";
  }

  function changeCard(row) {
    var unit = row.unit ? " " + row.unit : "";
    var before = row.previous && row.previous.quantity != null ? number(row.previous.quantity) + unit : "Not recorded";
    var now = row.current && row.current.quantity != null ? number(row.current.quantity) + unit : "Not recorded";
    var moved = row.status === "Pending" && now !== before;
    var actions = "";
    if (row.status === "Pending" && canApprove() && !row.isMine) {
      actions = '<button type="button" class="ep-rq-btn ep-rq-btn--primary" data-rq-act="change-review" data-rq-review="approve" data-rq-id="' +
        esc(row.id) + '" data-rq-plant="' + esc(row.plantId) + '">Approve</button>' +
        '<button type="button" class="ep-rq-btn ep-rq-btn--danger" data-rq-act="change-review" data-rq-review="reject" data-rq-id="' +
        esc(row.id) + '" data-rq-plant="' + esc(row.plantId) + '">Reject</button>';
    } else if (row.status === "Pending" && row.isMine) {
      actions = '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="change-withdraw" data-rq-id="' +
        esc(row.id) + '" data-rq-plant="' + esc(row.plantId) + '">Withdraw</button>';
    }
    var tone = { Pending: "pending", Approved: "completed", Rejected: "rejected", Withdrawn: "neutral" }[row.status] || "neutral";
    return '<article class="ep-rq-chg ep-rq-tone--' + esc(toneOf(row.category)) + '">' +
      '<div><p class="ep-rq-req__no">' + esc(row.siteCode) + " · " + esc(row.category) + "</p>" +
        "<h3>" + esc(row.equipment) + " — " + esc(row.specification) + "</h3>" +
        '<p class="ep-rq-chg__fig"><s title="Number when the change was proposed">' + esc(before) + "</s> → <b>" +
          esc(number(row.quantity) + unit) + "</b>" + (row.make ? " · " + esc(row.make) : "") + "</p>" +
        (moved ? '<p class="ep-rq-muted">The plant now shows ' + esc(now) + ".</p>" : "") +
        (row.note ? '<p class="ep-rq-req__remark">' + esc(row.note) + "</p>" : "") +
        (row.reviewNote ? '<p class="ep-rq-req__remark">Review note: ' + esc(row.reviewNote) + "</p>" : "") +
      "</div>" +
      '<div class="ep-rq-chg__side"><span class="ep-rq-status ep-rq-status--' + tone + '"><i aria-hidden="true"></i>' +
        esc(row.status === "Pending" ? "Awaiting approval" : row.status) + "</span>" +
        "<small>Proposed by " + esc(row.requestedBy || "—") + " on " + esc(String(row.createdAt || "").slice(0, 10)) + "</small>" +
        (row.reviewedBy && row.status !== "Pending" ? "<small>" + esc(row.status === "Withdrawn" ? "Withdrawn" : "Reviewed by " + row.reviewedBy) + "</small>" : "") +
        (actions ? '<div class="ep-rq-req__actions">' + actions + "</div>" : "") +
      "</div></article>";
  }

  function requestCard(row) {
    var tone = toneOf(row.category);
    var date = String(row.createdAt || "").slice(0, 10);
    var actions = "";
    var pending = row.statusGroup === "pending";
    if (pending && canReview() && !row.isMine) {
      actions = '<button type="button" class="ep-rq-btn ep-rq-btn--primary" data-rq-act="review" data-rq-review="approve" data-rq-id="' + esc(row.id) + '">Approve</button>' +
        '<button type="button" class="ep-rq-btn ep-rq-btn--danger" data-rq-act="review" data-rq-review="reject" data-rq-id="' + esc(row.id) + '">Reject</button>';
    }
    if (pending && row.isMine) {
      actions += '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="cancel-request" data-rq-id="' + esc(row.id) + '">Cancel request</button>';
    }
    return '<article class="ep-rq-req ep-rq-tone--' + esc(tone) + '">' +
      '<div class="ep-rq-req__main">' +
        '<p class="ep-rq-req__no">' + esc(row.requestNo) + " · " + esc(row.siteCode) + "</p>" +
        "<h3>" + esc(row.equipment || "Item") + "</h3>" +
        "<p>" + esc(row.specification || "") + (row.make ? " · <b>" + esc(row.make) + "</b>" : "") + "</p>" +
        (row.remark ? '<p class="ep-rq-req__remark">' + esc(row.remark) + "</p>" : "") +
        (row.reviewNote ? '<p class="ep-rq-req__remark">Review note: ' + esc(row.reviewNote) + "</p>" : "") +
      "</div>" +
      '<div class="ep-rq-req__side">' +
        '<span class="ep-rq-qtybadge">' + esc(number(row.quantity)) + (row.unit ? " " + esc(row.unit) : "") + "</span>" +
        statusPill(row) +
        "<small>Raised by " + esc(row.requestedBy) + " on " + esc(date) + "</small>" +
        (row.reviewedBy ? "<small>Reviewed by " + esc(row.reviewedBy) + "</small>" : "") +
        (actions ? '<div class="ep-rq-req__actions">' + actions + "</div>" : "") +
      "</div></article>";
  }

  // ── Rendering: older tickets (migration 047), kept as they were ──────────────────────────

  function legacyTable() {
    if (!state.legacyLoading && !state.legacyError && !state.legacyTotal && !state.legacyStatus) return "";
    var first = state.legacyTotal ? state.legacyOffset + 1 : 0;
    var last = Math.min(state.legacyOffset + state.legacyRows.length, state.legacyTotal);
    var content = state.legacyLoading
      ? '<p class="ep-rq-empty" role="status">Loading existing requirements…</p>'
      : state.legacyError
        ? '<p class="ep-rq-empty" role="alert">' + esc(state.legacyError) + "</p>"
        : !state.legacyRows.length
          ? '<p class="ep-rq-empty">No existing plant requirements match this filter.</p>'
          : '<div class="ep-rq-tablewrap"><table class="ep-rq-table ep-req-legacy-table"><thead><tr>' +
            ["Ticket", "Plant", "Requirement", "Items", "Priority", "Status", "Raised by", "Raised on"]
              .concat(canPurge() ? ["Remove"] : []).map(function (h) {
                return "<th>" + esc(h) + "</th>";
              }).join("") + "</tr></thead><tbody>" + state.legacyRows.map(function (row) {
              return '<tr><td data-label="Ticket"><strong>' + esc(row.ticketNo) + '</strong></td><td data-label="Plant">' +
                esc(row.siteCode || "—") + '</td><td data-label="Requirement" class="ep-req-legacy-description">' +
                esc(row.description) + '</td><td data-label="Items" class="ep-rq-num">' + esc(row.demandCount) +
                '</td><td data-label="Priority">' + esc(row.priority) + '</td><td data-label="Status">' + esc(row.status) +
                '</td><td data-label="Raised by">' + esc(row.createdByName || "—") + '</td><td data-label="Raised on">' +
                esc(String(row.createdAt || "").slice(0, 10)) + "</td>" +
                (canPurge() ? '<td data-label="Remove"><button type="button" class="ep-rq-btn ep-rq-btn--danger" ' +
                  'data-rq-act="legacy-remove" data-rq-id="' + esc(row.id) + '" data-rq-ticket="' + esc(row.ticketNo) +
                  '" aria-label="Remove ' + esc(row.ticketNo) + ' from the portal">Remove</button></td>' : "") +
                "</tr>";
            }).join("") + "</tbody></table></div>";
    var pages = state.legacyTotal ? Math.ceil(state.legacyTotal / state.legacyLimit) : 0;
    var page = pages ? Math.floor(state.legacyOffset / state.legacyLimit) + 1 : 0;
    return '<section class="ep-rq-card ep-req-legacy" aria-labelledby="req-legacy-title">' +
      '<header class="ep-rq-card__head"><div><h2 id="req-legacy-title">Existing Plant Requirements</h2>' +
      "<p>Requirement tickets raised before the catalogue, shown as they were recorded." +
      (canPurge() ? " Removing one takes it off the portal for good." : "") + "</p></div>" +
      '<label class="ep-rq-field"><span>Status</span><select data-legacy-filter="status"><option value="">All statuses</option>' +
      ["Open", "Completed"].map(function (s) { return option(s, s, state.legacyStatus); }).join("") + "</select></label></header>" +
      content +
      '<footer class="ep-rq-pager"><span>' + (state.legacyLoading ? "Loading…" : first + "–" + last + " of " + state.legacyTotal) +
      '</span><div><button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-legacy-page="previous"' +
      (state.legacyOffset === 0 || state.legacyLoading ? " disabled" : "") + ">Previous</button>" +
      '<span class="ep-rq-muted">Page ' + page + " of " + pages + "</span>" +
      '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-legacy-page="next"' +
      (last >= state.legacyTotal || state.legacyLoading ? " disabled" : "") + ">Next</button></div></footer></section>";
  }

  // ── Rendering: a Site Engineer's own plant, as cards ─────────────────────────────────────

  function hierarchy(plantId) {
    var detail = state.detail[plantId];
    if (state.catalogueError) return problem(state.catalogueError, "catalogue");
    if (!detail || (detail.loading && !detail.data) || !state.catalogue) return skeleton(4);
    if (detail.error) return problem(detail.error, "detail:" + plantId);
    var data = detail.data;
    var expandAll = searchActive();
    var shown = 0;
    var cats = state.tree.map(function (cat) {
      if (state.filters.category && cat.name !== state.filters.category) return "";
      var catKey = "c:" + plantId + "|" + cat.name;
      var catOpen = expandAll || !!state.open[catKey];
      var recorded = 0, open = 0, matching = 0, eqCount = 0;
      var eqHtml = cat.equipment.map(function (eq) {
        var items = eq.items.filter(function (item) { return specMatches(item, data); });
        if (!items.length) return "";
        matching += items.length;
        eqCount += 1;
        items.forEach(function (item) {
          if (data.items[item.id]) recorded += 1;
          open += openCount(data.requests[item.id]);
        });
        if (!catOpen) return "";
        var eqKey = "e:" + plantId + "|" + cat.name + "|" + eq.name;
        var eqOpen = expandAll || !!state.open[eqKey];
        var eqRecorded = items.filter(function (item) { return data.items[item.id]; }).length;
        var eqId = ("rq-eq-" + plantId + "-" + cat.name + "-" + eq.name).replace(/[^a-zA-Z0-9-]/g, "-");
        return '<div class="ep-rq-eq' + (eqOpen ? " is-open" : "") + '">' +
          '<div class="ep-rq-eq__head">' +
            '<button type="button" class="ep-rq-eq__toggle" data-rq-act="toggle" data-rq-key="' + esc(eqKey) +
              '" aria-expanded="' + eqOpen + '" aria-controls="' + esc(eqId) + '">' +
              icon('<path d="m9 6 6 6-6 6"/>', "ep-rq-chev") +
              "<strong>" + esc(eq.name) + "</strong>" +
              '<span class="ep-rq-eq__meta">' + esc(items.length) + " " + (items.length === 1 ? "specification" : "specifications") +
                " · " + esc(eqRecorded) + " with quantity</span>" +
            "</button></div>" +
          (eqOpen ? '<div id="' + esc(eqId) + '">' + specTable(plantId, items, data, eq.name) + "</div>" : "") +
          "</div>";
      }).join("");
      if (!matching) return "";
      shown += matching;
      var catId = ("rq-cat-" + plantId + "-" + cat.name).replace(/[^a-zA-Z0-9-]/g, "-");
      return '<section class="ep-rq-cat ep-rq-tone--' + esc(toneOf(cat.name)) + (catOpen ? " is-open" : "") + '">' +
        '<button type="button" class="ep-rq-cat__head" data-rq-act="toggle" data-rq-key="' + esc(catKey) +
          '" aria-expanded="' + catOpen + '" aria-controls="' + esc(catId) + '">' +
          '<span class="ep-rq-cat__icon">' + categoryIcon(cat.name) + "</span>" +
          '<span class="ep-rq-cat__title"><strong>' + esc(cat.name) + "</strong>" +
            "<small>" + esc(eqCount) + " equipment · " + esc(matching) + " sub-parts · " +
            esc(recorded) + " with quantity</small></span>" +
          (open ? '<span class="ep-rq-badge ep-rq-badge--amber">' + esc(open) + " open</span>" : "") +
          icon('<path d="m6 9 6 6 6-6"/>', "ep-rq-chev ep-rq-chev--down") +
        "</button>" +
        (catOpen ? '<div class="ep-rq-cat__body" id="' + esc(catId) + '">' + eqHtml + "</div>" : "") +
        "</section>";
    }).join("");
    if (!shown) return '<p class="ep-rq-empty">No equipment at this plant matches these filters.</p>';
    return '<div class="ep-rq-tree ep-rq-tree--cards">' + unmatchedNote(data) + cats + "</div>";
  }

  function singleView() {
    var plant = plantRecord(state.singlePlantId);
    if (!state.plantsList.length && state.catalogue) {
      return '<p class="ep-rq-empty">No plant is assigned to you yet. Ask your O&amp;M Head to assign one.</p>';
    }
    var data = plantData(state.singlePlantId);
    var recorded = data ? Object.keys(data.items).length : 0;
    var picker = state.plantsList.length > 1
      ? '<label class="ep-rq-field"><span>Your plants</span><select data-rq-field="singlePlant">' +
        state.plantsList.map(function (p) { return option(p.id, plantCode(p) + " · " + plantName(p), state.singlePlantId); }).join("") +
        "</select></label>" : "";
    var f = state.filters;
    var chips = '<div class="ep-rq-catchips" role="group" aria-label="Category">' +
      '<button type="button" data-rq-act="single-category" data-rq-cat="" aria-pressed="' + (!f.category) + '">All</button>' +
      state.tree.map(function (cat) {
        return '<button type="button" class="ep-rq-tone--' + esc(toneOf(cat.name)) + '" data-rq-act="single-category" data-rq-cat="' + esc(cat.name) +
          '" aria-pressed="' + (f.category === cat.name) + '"><i class="ep-rq-dot"></i>' + esc(cat.name) + "</button>";
      }).join("") + "</div>";
    var open = state.overview ? state.overview.pending - (state.overview.pendingChanges || 0) : null;
    var changes = state.overview ? state.overview.pendingChanges || 0 : 0;
    return '<section class="ep-rq-mine">' +
      '<div class="ep-rq-plantcard"><span class="ep-rq-hero__icon">' +
        icon('<path d="M3 21h18M5 21V10l7-5 7 5v11"/><path d="M9 21v-5h6v5"/>') + "</span>" +
        '<div><p class="ep-rq-kicker">Your plant</p><h2>' + esc(plantName(plant) || "Loading…") + "</h2>" +
        '<p class="ep-rq-code">' + esc(plantCode(plant)) + "</p></div>" +
        '<dl><div><dt>Items with quantity</dt><dd>' + esc(data ? recorded : "…") + "</dd></div>" +
        "<div><dt>Open requests</dt><dd>" + esc(open == null ? "…" : open) + "</dd></div>" +
        (changes ? '<div><dt>Changes awaiting approval</dt><dd>' + esc(changes) + "</dd></div>" : "") + "</dl>" +
      "</div>" + picker +
      '<label class="ep-rq-field ep-rq-field--wide"><span>Find an item</span><input type="search" data-rq-field="specQ" value="' +
        esc(f.specQ) + '" placeholder="Specification, e.g. 545 Wp or 4 sqmm" autocomplete="off"></label>' +
      '<label class="ep-rq-field ep-rq-field--wide"><span>Equipment</span><input type="search" data-rq-field="equipmentQ" value="' +
        esc(f.equipmentQ) + '" placeholder="e.g. Earthing Strip" autocomplete="off"></label>' +
      chips +
      (state.singlePlantId ? hierarchy(state.singlePlantId) : skeleton(4)) +
      "</section>";
  }

  // ── Raise Requirement form ───────────────────────────────────────────────────────────────

  function makeOptions(item, plantId) {
    var data = plantData(plantId);
    var known = data && data.items[item.id];
    var makes = (item.makes || []).slice();
    if (known && known.make && !makes.some(function (m) { return lower(m) === lower(known.make); })) makes.unshift(known.make);
    return makes;
  }

  function haveText(item, plantId) {
    var data = plantData(plantId);
    if (!plantId) return "";
    if (!data) return "At this plant: loading…";
    var known = data.items[item.id];
    return "At this plant: " + (known ? number(known.quantity) + (item.unit ? " " + item.unit : "") : "not recorded");
  }

  function quantityInput(item, attrs, value, required) {
    return '<input type="number" inputmode="' + (item.wholeOnly ? "numeric" : "decimal") + '" min="' +
      (item.wholeOnly ? "1" : "0.001") + '" step="' + (item.wholeOnly ? "1" : "0.001") + '" ' + attrs +
      ' value="' + esc(value) + '"' + (required ? " required" : "") + ">";
  }

  function makeSelect(makes, attrs, value) {
    if (!makes.length) return '<input value="Not listed" disabled>';
    return "<select " + attrs + ">" + (makes.length > 1 ? option("", "Select make", value) : "") +
      makes.map(function (m) { return option(m, m, value); }).join("") + "</select>";
  }

  function raiseForm() {
    var r = state.raise;
    if (!r) return "";
    var plant = plantRecord(r.plantId);
    var cat = findCategory(r.category);
    var eq = cat && cat.byName[r.equipment];
    var item = r.spec && r.spec !== ALL_SPECS ? state.itemById[r.spec] : null;
    var plantField = r.plantLocked
      ? '<div class="ep-rq-field"><span>Plant</span><p class="ep-rq-readonly" data-rq-locked-plant>' + esc(plantName(plant)) +
        " <small>" + esc(plantCode(plant)) + "</small></p></div>"
      : '<label class="ep-rq-field"><span>Plant</span><select data-rq-field="raisePlant" required>' + option("", "Select plant", r.plantId) +
        state.plantsList.map(function (p) { return option(p.id, plantCode(p) + " · " + plantName(p), r.plantId); }).join("") + "</select></label>";
    var specOptions = eq ? (eq.items.length > 1 ? [[ALL_SPECS, "Complete equipment — all sub-parts"]] : [])
      .concat(eq.items.map(function (i) { return [i.id, i.specification]; })) : [];
    var detailFields = "";
    if (item) {
      var makes = makeOptions(item, r.plantId);
      detailFields = '<p class="ep-rq-line__have">' + esc(haveText(item, r.plantId)) + "</p>" +
        '<label class="ep-rq-field"><span>Make' + (makes.length ? "" : " (none listed)") + "</span>" +
          makeSelect(makes, 'data-rq-field="raiseMake"', r.make) + "</label>" +
        '<label class="ep-rq-field"><span>Number of Items Required' + (item.unit ? " (" + esc(item.unit) + ")" : "") + "</span>" +
          quantityInput(item, 'data-rq-field="raiseQty"', r.quantity, true) + "</label>";
    } else if (r.spec === ALL_SPECS && eq) {
      detailFields = '<p class="ep-rq-note">Enter the number needed for each sub-part of the ' + esc(eq.name) +
        ". Leave the ones you do not need empty.</p>" + eq.items.map(function (spec, index) {
          var line = r.lines[index] || {};
          return '<fieldset class="ep-rq-line"><legend>' + esc(spec.specification) + "</legend>" +
            '<p class="ep-rq-line__have">' + esc(haveText(spec, r.plantId)) + "</p>" +
            '<div class="ep-rq-line__inputs">' +
              '<label class="ep-rq-field"><span>Make</span>' +
                makeSelect(makeOptions(spec, r.plantId), 'data-rq-line="' + index + '" data-rq-line-field="make"', line.make) + "</label>" +
              '<label class="ep-rq-field"><span>Number of Items Required' + (spec.unit ? " (" + esc(spec.unit) + ")" : "") + "</span>" +
                quantityInput(spec, 'data-rq-line="' + index + '" data-rq-line-field="quantity"', line.quantity, false) + "</label>" +
            "</div></fieldset>";
        }).join("");
    }
    return '<div class="ep-issues__overlay ep-rq-overlay"><button type="button" class="ep-issues__backdrop" data-rq-act="close-raise" aria-label="Close"></button>' +
      '<aside class="ep-issues__drawer ep-rq-drawer" role="dialog" aria-modal="true" aria-labelledby="rq-raise-title">' +
      '<header class="ep-issues__drawer-head ep-rq-drawer__head"><div><p>Inventory Management</p><h2 id="rq-raise-title">Raise Requirement</h2></div>' +
      '<button type="button" class="ep-issues__drawer-x" data-rq-act="close-raise" aria-label="Close">×</button></header>' +
      '<div class="ep-issues__drawer-content"><form class="ep-rq-form" data-rq-form="raise" novalidate>' +
        plantField +
        '<label class="ep-rq-field"><span>Category</span><select data-rq-field="raiseCategory" required>' + option("", "Select category", r.category) +
          state.tree.map(function (c) { return option(c.name, c.name, r.category); }).join("") + "</select></label>" +
        '<label class="ep-rq-field"><span>Equipment</span><select data-rq-field="raiseEquipment" required' + (cat ? "" : " disabled") + ">" +
          option("", cat ? "Select equipment" : "Select a category first", r.equipment) +
          (cat ? cat.equipment.map(function (e) { return option(e.name, e.name, r.equipment); }).join("") : "") + "</select></label>" +
        '<label class="ep-rq-field"><span>Sub-part / Specification</span><select data-rq-field="raiseSpec" required' + (eq ? "" : " disabled") + ">" +
          (eq && eq.items.length === 1 ? "" : option("", eq ? "Select sub-part" : "Select equipment first", r.spec)) +
          specOptions.map(function (o) { return option(o[0], o[1], r.spec); }).join("") + "</select></label>" +
        detailFields +
        '<label class="ep-rq-field"><span>Remark (optional)</span><textarea rows="3" maxlength="4000" data-rq-field="raiseRemark" placeholder="Why it is needed, location, urgency">' +
          esc(r.remark) + "</textarea></label>" +
        (r.error ? '<p class="ep-rq-form-error" role="alert">' + esc(r.error) + "</p>" : "") +
        '<div class="ep-issues__wizard-actions">' +
          '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="close-raise">Cancel</button>' +
          '<button type="submit" class="ep-rq-btn ep-rq-btn--primary"' + (r.submitting ? " disabled" : "") + ">" +
            (r.submitting ? "Submitting…" : "Submit Requirement") + "</button>" +
        "</div></form></div></aside></div>";
  }

  /** The make to start with: the only one offered, else none until the reader chooses. */
  function defaultMake(item, plantId) {
    var makes = makeOptions(item, plantId);
    return makes.length === 1 ? makes[0] : "";
  }

  function setRaiseSpec(spec) {
    var r = state.raise;
    var eq = findEquipment(r.category, r.equipment);
    r.spec = spec;
    r.make = "";
    r.lines = [];
    if (spec === ALL_SPECS && eq) {
      r.lines = eq.items.map(function (item) { return { itemId: item.id, quantity: "", make: defaultMake(item, r.plantId) }; });
    } else if (spec && state.itemById[spec]) {
      r.make = defaultMake(state.itemById[spec], r.plantId);
    }
  }

  function setRaiseEquipment(name) {
    var r = state.raise;
    r.equipment = name;
    var eq = findEquipment(r.category, name);
    setRaiseSpec(eq && eq.items.length === 1 ? eq.items[0].id : "");
  }

  function setRaisePlant(plantId) {
    var r = state.raise;
    r.plantId = plantId;
    // A make offered only because the last plant had it installed is not this plant's.
    if (r.spec) {
      var keepMake = r.make, keepLines = r.lines;
      setRaiseSpec(r.spec);
      if (r.spec !== ALL_SPECS && state.itemById[r.spec] &&
          makeOptions(state.itemById[r.spec], plantId).indexOf(keepMake) !== -1) r.make = keepMake;
      if (r.spec === ALL_SPECS) r.lines.forEach(function (line, i) {
        if (keepLines[i]) line.quantity = keepLines[i].quantity;
      });
    }
    loadDetail(plantId, false);
  }

  function openRaise() {
    // The plant is fixed only when there is genuinely nothing to choose: the person holds ONE
    // plant. A Site Engineer who covers two or three sites must say which one the requirement is
    // for -- locking it to whichever plant the page happened to be showing filed their request
    // against the wrong site, with no way in the form to correct it.
    var ownPlantsOnly = singleMode();
    var onlyPlantId = state.plantsList.length === 1 ? state.plantsList[0].id : "";
    var plantId = ownPlantsOnly
      ? (state.singlePlantId || onlyPlantId)      // the plant they are looking at, as the default
      : (state.filters.plantId || onlyPlantId);
    state.view = null;
    state.raise = {
      plantId: plantId, plantLocked: ownPlantsOnly && !!onlyPlantId,
      category: "", equipment: "", spec: "",
      make: "", quantity: "", lines: [], remark: "", error: "", submitting: false, submissionId: uuid()
    };
    // Start from the category the reader is already looking at.
    var start = singleMode() ? state.filters.category : state.matrixCategory;
    if (start && findCategory(start)) state.raise.category = start;
    if (plantId) loadDetail(plantId, false);
    render();
    var first = hosts.tickets && hosts.tickets.querySelector('.ep-rq-drawer select:not([disabled])');
    if (first) first.focus();
  }

  function submitRaise() {
    var r = state.raise;
    if (!r || r.submitting) return;
    var lines = [], problemText = "";
    if (!r.plantId) problemText = "Select the plant.";
    else if (!r.category) problemText = "Select the category.";
    else if (!r.equipment) problemText = "Select the equipment.";
    else if (!r.spec) problemText = "Select the sub-part or specification.";
    var check = function (item, text, make) {
      var qty = Number(text);
      var makes = makeOptions(item, r.plantId);
      if (!(qty > 0)) return item.specification + ": enter a number greater than zero.";
      if (item.wholeOnly && qty % 1) return item.specification + ": enter a whole number of items.";
      if (makes.length && !make) return item.specification + ": select a make.";
      return "";
    };
    if (!problemText && r.spec === ALL_SPECS) {
      r.lines.forEach(function (line) {
        var text = String(line.quantity || "").trim();
        if (!text) return;
        problemText = problemText || check(state.itemById[line.itemId], text, line.make);
        lines.push({ item_id: line.itemId, quantity: text, make: line.make || null });
      });
      if (!lines.length && !problemText) problemText = "Enter the number of items required for at least one sub-part.";
    } else if (!problemText) {
      var item = state.itemById[r.spec];
      var text = String(r.quantity || "").trim();
      problemText = text ? check(item, text, r.make) : "Enter the number of items required.";
      lines.push({ item_id: item.id, quantity: text, make: r.make || null });
    }
    if (problemText) { r.error = problemText; render(); return; }
    r.submitting = true;
    r.error = "";
    render();
    api.request("/api/requirements/requests", { method: "POST", body: {
      submission_id: r.submissionId, plant_id: r.plantId, remark: r.remark || null, items: lines
    } }).then(function (body) {
      var raised = (body && body.requests) || [];
      state.raise = null;
      state.notice = (body && body.duplicate ? "Already submitted: " : "Requirement submitted for approval: ") +
        raised.map(function (row) { return row.requestNo; }).join(", ");
      state.noticeTone = "ok";
      refreshAfterChange(r.plantId);
      render();
    }).catch(function (error) {
      r.submitting = false;
      r.error = message(error, "The requirement could not be submitted.");
      render();
    });
  }

  // ── Page ─────────────────────────────────────────────────────────────────────────────────

  function notice() {
    return state.notice ? '<p class="ep-rq-notice ep-rq-notice--' + state.noticeTone + '" role="status">' + esc(state.notice) +
      ' <button type="button" data-rq-act="dismiss" aria-label="Dismiss">×</button></p>' : "";
  }

  /** The Requirements page: raising a requirement, and the tickets already raised. */
  function ticketsBody() {
    return '<section class="ep-rq' + (singleMode() ? " ep-rq--single" : "") + '">' + hero() + notice() +
      requestList(singleMode() ? "My plant's requests" : "Requests and history") +
      legacyTable() + raiseForm() + "</section>";
  }

  /** Spare Parts > All Plants: the numbers, their summary panels, and changes awaiting approval. */
  function catalogueBody() {
    return '<section class="ep-rq' + (singleMode() ? " ep-rq--single" : "") + '">' + notice() + kpis() +
      (singleMode() ? singleCatalogueView() : matrixView()) + changeSection() + historySection() +
      equipmentDrawer() + "</section>";
  }

  /** Each mounted page redraws itself, keeping the caret and the matrix's scroll where they were. */
  function renderHost(host, body) {
    if (!host || !host.isConnected) return;
    var active = document.activeElement;
    var focusField = active && host.contains(active) && (active.getAttribute("data-rq-field") || active.getAttribute("data-rq-line") &&
      "line:" + active.getAttribute("data-rq-line") + ":" + active.getAttribute("data-rq-line-field"));
    var caret = focusField && typeof active.selectionStart === "number" ? active.selectionStart : null;
    var scroller = host.querySelector(".ep-rq-mxwrap");
    var scroll = scroller ? [scroller.scrollLeft, scroller.scrollTop] : null;
    host.innerHTML = body();
    var nextScroller = host.querySelector(".ep-rq-mxwrap");
    if (scroll && nextScroller) { nextScroller.scrollLeft = scroll[0]; nextScroller.scrollTop = scroll[1]; }
    if (focusField) {
      var target = focusField.indexOf("line:") === 0
        ? host.querySelector('[data-rq-line="' + focusField.split(":")[1] + '"][data-rq-line-field="' + focusField.split(":")[2] + '"]')
        : host.querySelector('[data-rq-field="' + focusField + '"]');
      if (target) {
        target.focus();
        if (caret !== null && typeof target.setSelectionRange === "function" && target.type !== "number") {
          try { target.setSelectionRange(caret, caret); } catch (e) { /* not a text field */ }
        }
      }
    }
  }

  function render() {
    renderHost(hosts.tickets, ticketsBody);
    renderHost(hosts.catalogue, catalogueBody);
  }

  // ── Actions ──────────────────────────────────────────────────────────────────────────────

  function proposeQuantity(form) {
    var e = state.edit;
    var item = state.itemById[e.itemId];
    var text = String(form.elements.quantity.value || "").trim();
    var qty = Number(text);
    if (text === "" || !(qty >= 0)) { e.error = "Enter a number of zero or more."; render(); return; }
    if (item.wholeOnly && qty % 1) { e.error = "Enter a whole number of items."; render(); return; }
    e.saving = true;
    e.error = "";
    render();
    api.request("/api/requirements/plants/" + encodeURIComponent(e.plantId) + "/items/" + encodeURIComponent(e.itemId) + "/changes", {
      // A first entry has no Reason field: there is no change to give a reason for.
      method: "POST", body: { quantity: text, make: String(form.elements.make.value || "").trim() || null,
                              note: form.elements.note ? String(form.elements.note.value || "").trim() || null : null }
    }).then(function (result) {
      state.edit = null;
      // A first entry needs nobody's approval, so the server saves it and answers with the plant's
      // own numbers instead of a waiting change. Which it was is the server's call, not this file's.
      if (result && result.saved) {
        state.detail[e.plantId] = { loading: false, error: "", data: result };
        state.notice = "Saved the number of items for " + item.specification + ".";
      } else {
        state.notice = "Change sent for approval: " + item.specification + ". The number changes once an O&M Head or Assignee approves it.";
      }
      state.noticeTone = "ok";
      refreshAfterChange(e.plantId);
      render();
    }).catch(function (error) {
      e.saving = false;
      e.error = message(error, "The change could not be sent.");
      if (error && error.status === 409) loadDetail(e.plantId, true);
      render();
    });
  }

  function reviewChange(id, decision, plantId) {
    var note = null;
    if (decision === "reject") {
      note = global.prompt("Reason for rejecting this change");
      if (!note || !note.trim()) return;
    }
    api.request("/api/requirements/changes/" + encodeURIComponent(id) + "/review", {
      method: "PATCH", body: { decision: decision, note: note }
    }).then(function () {
      state.notice = decision === "approve" ? "Change approved. The new number is now recorded." : "Change rejected.";
      state.noticeTone = "ok";
      refreshAfterChange(plantId);
      if (plantId && state.view && state.view.plantId === plantId) loadDetail(plantId, true);
    }).catch(function (error) {
      state.notice = message(error, "The change could not be reviewed.");
      state.noticeTone = "error";
      if (error && error.status === 409) refreshAfterChange(plantId);
      render();
    });
  }

  /**
   * Take an existing requirement ticket off the portal (migration 078). The O&M Head alone has the
   * permission, and the route checks it again; this asks first because it cannot be undone here.
   */
  function removeLegacyTicket(id, ticketNo) {
    if (!id) return;
    if (!global.confirm("Remove " + (ticketNo || "this ticket") +
      " from the portal?\n\nIt leaves every list and count and cannot be brought back from here.")) return;
    api.request("/api/requirements/" + encodeURIComponent(id), { method: "DELETE" }).then(function () {
      state.notice = "Removed " + (ticketNo || "the ticket") + " from the portal.";
      state.noticeTone = "ok";
      // The page it was on may now be past the end of a shorter list.
      if (state.legacyOffset && state.legacyRows.length === 1) {
        state.legacyOffset = Math.max(0, state.legacyOffset - state.legacyLimit);
      }
      loadLegacy();
      loadOverview();
      refreshSidebar();
    }).catch(function (error) {
      state.notice = message(error, "The ticket could not be removed.");
      state.noticeTone = "error";
      // Gone already, or never visible to this reader: either way the list on screen is stale.
      if (error && error.status === 404) loadLegacy();
      render();
    });
  }

  function withdrawChange(id, plantId) {
    if (!global.confirm("Withdraw this change? It will not be reviewed.")) return;
    api.request("/api/requirements/changes/" + encodeURIComponent(id) + "/withdraw", { method: "PATCH", body: {} }).then(function () {
      state.notice = "Change withdrawn.";
      state.noticeTone = "ok";
      refreshAfterChange(plantId);
    }).catch(function (error) {
      state.notice = message(error, "The change could not be withdrawn.");
      state.noticeTone = "error";
      render();
    });
  }

  function saveQuantity(form, clear) {
    var e = state.edit;
    if (!e || e.saving) return;
    if (e.mode === "propose") { if (!clear) proposeQuantity(form); return; }
    var data = plantData(e.plantId);
    var known = data && data.items[e.itemId];
    var item = state.itemById[e.itemId];
    var body = { version: known && known.source === "manual" ? known.version : 0, quantity: null, make: null };
    if (!clear) {
      var text = String(form.elements.quantity.value || "").trim();
      var qty = Number(text);
      if (text === "" || !(qty >= 0)) { e.error = "Enter a number of zero or more."; render(); return; }
      if (item.wholeOnly && qty % 1) { e.error = "Enter a whole number of items."; render(); return; }
      body.quantity = text;
      body.make = String(form.elements.make.value || "").trim() || null;
    }
    e.saving = true;
    e.error = "";
    render();
    api.request("/api/requirements/plants/" + encodeURIComponent(e.plantId) + "/items/" + encodeURIComponent(e.itemId), {
      method: "PUT", body: body
    }).then(function (result) {
      state.detail[e.plantId] = { loading: false, error: "", data: result };
      state.edit = null;
      state.notice = clear ? "The BOM figure is used again for " + item.specification + "." : "Saved the number of items for " + item.specification + ".";
      state.noticeTone = "ok";
      loadOverview();
      if (!singleMode()) loadPlants();
      render();
    }).catch(function (error) {
      e.saving = false;
      e.error = message(error, "The number could not be saved.");
      if (error && error.status === 409) loadDetail(e.plantId, true);
      render();
    });
  }

  function review(id, action) {
    var note = null;
    if (action === "reject") {
      note = global.prompt("Reason for rejecting this request");
      if (!note || !note.trim()) return;
    }
    api.request("/api/inventory/requests/" + encodeURIComponent(id) + "/review", {
      method: "PATCH", body: { action: action, note: note }
    }).then(function () {
      state.notice = action === "approve" ? "Request approved." : "Request rejected.";
      state.noticeTone = "ok";
      var row = state.req.rows.filter(function (r) { return r.id === id; })[0];
      refreshAfterChange(row ? row.plantId : null);
    }).catch(function (error) {
      state.notice = message(error, "The request could not be reviewed.");
      state.noticeTone = "error";
      render();
    });
  }

  function cancelRequest(id) {
    if (!global.confirm("Cancel this request? It will not be reviewed.")) return;
    api.request("/api/inventory/requests/" + encodeURIComponent(id) + "/cancel", {
      method: "PATCH", body: { note: null }
    }).then(function () {
      state.notice = "Request cancelled.";
      state.noticeTone = "ok";
      var row = state.req.rows.filter(function (r) { return r.id === id; })[0];
      refreshAfterChange(row ? row.plantId : null);
    }).catch(function (error) {
      state.notice = message(error, "The request could not be cancelled.");
      state.noticeTone = "error";
      render();
    });
  }

  function setFilter(field, value) {
    var f = state.filters;
    f[field] = value;
    // A search shows its matches from every category, not only the one on screen.
    if (value && (field === "equipmentQ" || field === "specQ" || field === "makeQ" || field === "make")) {
      if (!singleMode()) state.matrixCategory = "";
    }
    // Plant, status and coverage narrow the plant list itself, which the server pages.
    if (!singleMode() && (field === "plantQ" || field === "plantId" || field === "status" || field === "coverage")) {
      state.plantOffset = 0;
      loadPlants();
      return;
    }
    render();
  }

  function setRaiseField(field, value, rerender) {
    var r = state.raise;
    if (!r) return;
    r.error = "";
    if (field === "raisePlant") setRaisePlant(value);
    else if (field === "raiseCategory") {
      r.category = value;
      setRaiseEquipment("");
    } else if (field === "raiseEquipment") setRaiseEquipment(value);
    else if (field === "raiseSpec") setRaiseSpec(value);
    else if (field === "raiseMake") r.make = value;
    else if (field === "raiseQty") r.quantity = value;
    else if (field === "raiseRemark") r.remark = value;
    if (rerender) render();
  }

  var timers = {};
  function debounce(key, fn, ms) {
    clearTimeout(timers[key]);
    timers[key] = setTimeout(fn, ms);
  }

  function closeOverlays() {
    if (state.raise && state.raise.submitting) return false;
    if (!state.raise && !state.view) return false;
    state.raise = null;
    state.view = null;
    state.edit = null;
    render();
    return true;
  }

  function wire(element) {
    if (element.dataset.rqWired === "1") return;
    element.dataset.rqWired = "1";
    element.addEventListener("click", function (event) {
      var legacyPage = event.target.closest("[data-legacy-page]");
      if (legacyPage && !legacyPage.disabled) {
        state.legacyOffset = Math.max(0, state.legacyOffset +
          (legacyPage.getAttribute("data-legacy-page") === "next" ? state.legacyLimit : -state.legacyLimit));
        loadLegacy();
        return;
      }
      var button = event.target.closest("[data-rq-act]");
      if (!button || button.disabled) return;
      var act = button.getAttribute("data-rq-act");
      var plantId = button.getAttribute("data-rq-plant");
      if (act === "raise") {
        openRaise();
      } else if (act === "cell") {
        state.view = { plantId: plantId, category: button.getAttribute("data-rq-cat"), equipment: button.getAttribute("data-rq-eq") };
        state.edit = null;
        loadDetail(plantId, false);
        render();
        var close = element.querySelector(".ep-rq-drawer .ep-issues__drawer-x");
        if (close) close.focus();
      } else if (act === "close-view") {
        state.view = null;
        state.edit = null;
        render();
      } else if (act === "toggle") {
        var key = button.getAttribute("data-rq-key");
        if (searchActive()) return;
        if (state.open[key]) delete state.open[key]; else state.open[key] = true;
        render();
      } else if (act === "close-raise") {
        if (state.raise && state.raise.submitting) return;
        state.raise = null;
        render();
      } else if (act === "edit-qty" || act === "propose-qty") {
        state.edit = { plantId: plantId, itemId: button.getAttribute("data-rq-item"), error: "", saving: false,
                       mode: act === "propose-qty" ? "propose" : "set" };
        var field = button.getAttribute("data-rq-focus") === "make" ? "make" : "quantity";
        render();
        var input = element.querySelector('.ep-rq-edit input[name="' + field + '"]');
        if (input) { input.focus(); if (field === "make") input.select(); }
      } else if (act === "cancel-edit") {
        state.edit = null;
        render();
      } else if (act === "clear-qty") {
        saveQuantity(null, true);
      } else if (act === "clear-filters") {
        Object.keys(state.filters).forEach(function (k) { state.filters[k] = ""; });
        state.plantOffset = 0;
        loadPlants();
      } else if (act === "plant-page") {
        state.plantOffset = Math.max(0, state.plantOffset + Number(button.getAttribute("data-rq-dir")) * PLANT_PAGE);
        loadPlants();
      } else if (act === "plant-requests") {
        openTickets({ plantId: plantId });
      } else if (act === "show-requests") {
        openTickets({ group: button.getAttribute("data-rq-group") || "" });
      } else if (act === "show-changes") {
        state.changes.status = "Pending";
        loadChanges(false);
        var section = element.querySelector(".ep-rq-changes, .ep-rq-reqsec");
        if (section && section.scrollIntoView) section.scrollIntoView({ block: "start" });
      } else if (act === "change-status") {
        state.changes.status = button.getAttribute("data-rq-status") || "Pending";
        loadChanges(false);
      } else if (act === "change-more") {
        loadChanges(true);
      } else if (act === "legacy-remove") {
        removeLegacyTicket(button.getAttribute("data-rq-id"), button.getAttribute("data-rq-ticket"));
      } else if (act === "history-more") {
        loadHistory(true);
      } else if (act === "history-clear") {
        state.history.plantId = "";
        state.history.decidedBy = "";
        state.history.status = "";
        loadHistory(false);
      } else if (act === "change-review") {
        reviewChange(button.getAttribute("data-rq-id"), button.getAttribute("data-rq-review"), plantId);
      } else if (act === "change-withdraw") {
        withdrawChange(button.getAttribute("data-rq-id"), plantId);
      } else if (act === "req-group") {
        state.req.group = button.getAttribute("data-rq-group") || "";
        loadRequests(false);
      } else if (act === "req-plant-clear") {
        state.req.plantId = "";
        loadRequests(false);
      } else if (act === "req-more") {
        loadRequests(true);
      } else if (act === "review") {
        review(button.getAttribute("data-rq-id"), button.getAttribute("data-rq-review"));
      } else if (act === "cancel-request") {
        cancelRequest(button.getAttribute("data-rq-id"));
      } else if (act === "category") {
        var name = button.getAttribute("data-rq-cat") || "";
        state.matrixCategory = name;
        state.matrixOpen = null;
        if (state.filters.equipment && equipmentNames(name).indexOf(state.filters.equipment) === -1) state.filters.equipment = "";
        render();
      } else if (act === "expand-cat") {
        var cat = button.getAttribute("data-rq-cat") || "";
        state.matrixOpen = state.matrixOpen === cat ? null : cat;
        render();
        var head = Array.prototype.filter.call(element.querySelectorAll('.ep-rq-mx thead [data-rq-act="expand-cat"]'),
          function (el) { return el.getAttribute("data-rq-cat") === cat; })[0];
        if (head) {
          // Bring the category to just right of the pinned Plant column.
          var wrap = element.querySelector(".ep-rq-mxwrap"), th = head.closest("th");
          var pinned = wrap && wrap.querySelector("thead .ep-rq-mx__plant");
          if (wrap && th) {
            var edge = pinned ? pinned.getBoundingClientRect().right : wrap.getBoundingClientRect().left;
            wrap.scrollLeft = Math.max(0, wrap.scrollLeft + th.getBoundingClientRect().left - edge);
          }
          head.focus({ preventScroll: true });
        }
      } else if (act === "single-category") {
        setFilter("category", button.getAttribute("data-rq-cat") || "");
      } else if (act === "coverage") {
        setFilter("coverage", button.getAttribute("data-rq-coverage") || "");
      } else if (act === "dismiss") {
        state.notice = "";
        render();
      } else if (act === "retry") {
        var what = button.getAttribute("data-rq-retry");
        if (what === "catalogue") { state.catalogueError = ""; loadCatalogue().then(render); }
        else if (what === "overview") loadOverview();
        else if (what === "plants") loadPlants();
        else if (what === "requests") loadRequests(false);
        else if (what === "changes") loadChanges(false);
        else if (what === "history") loadHistory(false);
        else if (what.indexOf("detail:") === 0) loadDetail(what.slice(7), true);
      }
    });
    element.addEventListener("input", function (event) {
      var target = event.target;
      var line = target.getAttribute("data-rq-line");
      if (line !== null && state.raise) {
        state.raise.lines[Number(line)][target.getAttribute("data-rq-line-field")] = target.value;
        return;
      }
      var field = target.getAttribute("data-rq-field");
      if (!field || target.tagName === "SELECT") return;
      if (field.indexOf("raise") === 0) { setRaiseField(field, target.value, false); return; }
      var value = target.value;
      debounce(field, function () { setFilter(field, value.trim()); }, field === "plantQ" ? 300 : 180);
    });
    element.addEventListener("change", function (event) {
      var target = event.target;
      if (target.getAttribute("data-legacy-filter") === "status") {
        state.legacyStatus = target.value;
        state.legacyOffset = 0;
        loadLegacy();
        return;
      }
      var hist = target.getAttribute("data-rq-hist");
      if (hist) {
        state.history[hist] = target.value;
        loadHistory(false);
        return;
      }
      var line = target.getAttribute("data-rq-line");
      if (line !== null && state.raise) {
        state.raise.lines[Number(line)][target.getAttribute("data-rq-line-field")] = target.value;
        return;
      }
      var field = target.getAttribute("data-rq-field");
      if (!field || target.tagName !== "SELECT") return;
      if (field.indexOf("raise") === 0) { setRaiseField(field, target.value, true); return; }
      if (field === "singlePlant") {
        state.singlePlantId = target.value;
        state.edit = null;
        loadDetail(target.value, false);
        if (state.req.loaded) loadRequests(false);
        if (state.changes.loaded) loadChanges(false);
        render();
        return;
      }
      setFilter(field, target.value);
    });
    element.addEventListener("submit", function (event) {
      var form = event.target.getAttribute("data-rq-form");
      if (!form) return;
      event.preventDefault();
      if (form === "raise") submitRaise();
      if (form === "qty") saveQuantity(event.target, false);
    });
    element.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && closeOverlays()) event.preventDefault();
    });
  }

  /** The Requirements page: the tickets, and the form that raises one. */
  function show(nextHost) {
    if (!nextHost) throw new Error("Requirements host element is missing.");
    hosts.tickets = nextHost;
    wire(nextHost);
    render();
    if (!state.started.tickets) {
      state.started.tickets = true;
      startTickets();
      return;
    }
    // Coming back to the page: show what is already here at once, and bring the counts up to date.
    loadOverview();
    loadRequests(false);
    loadLegacy();
  }

  /** Spare Parts > All Plants: the same catalogue, as numbers per plant. */
  function showCatalogue(nextHost) {
    if (!nextHost) throw new Error("Plant items host element is missing.");
    hosts.catalogue = nextHost;
    wire(nextHost);
    render();
    if (!state.started.catalogue) {
      state.started.catalogue = true;
      startCatalogue();
      return;
    }
    loadOverview();
    loadChanges(false);
    if (singleMode()) {
      if (state.singlePlantId) loadDetail(state.singlePlantId, true);
    } else {
      loadPlants();
    }
  }

  global.Solar91PortalRequirements = { show: show, showCatalogue: showCatalogue };
}(window));
