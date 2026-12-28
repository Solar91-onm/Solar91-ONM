/**
 * Requirements: the plant-wise equipment catalogue, and raising a requirement from it.
 *
 * Hierarchy: category > equipment > sub part / specification, each specification with its own
 * make, number of items and Raise Requirement action. The catalogue is the same for every plant and
 * is read once; a plant's quantities are read only when that plant is opened.
 *
 * Who sees what is the server's answer, not this file's: every list is scoped by the API, and a
 * plant outside the reader's scope is a 404. The page only chooses a layout. A reader who manages
 * requirements gets the portfolio dashboard; anyone else gets their own plant as cards.
 *
 * A requirement raised here is an ordinary material request: it is approved, rejected or
 * cancelled through /api/inventory/requests, the same maker-checker flow as before.
 */
(function (global) {
  "use strict";

  var host = null;
  var wiredHost = null;
  var api = global.Solar91PortalAPI;

  // One soft tone per workbook category, used for its header, icon and badges everywhere on the
  // page. A category added later gets the next spare tone rather than none.
  var TONES = {
    "PV & Monitoring": "green", "Structure & Civil": "blue", "Cables": "orange",
    "Conduit & Fittings": "teal", "Lugs, Glands & Joints": "indigo",
    "Panels & Transformers": "amber", "Earthing & Protection": "purple",
    "Miscellaneous": "slate", "Water Pipeline & Plumbing": "cyan",
    "11 kV Four Pole & Line": "rose", "MMS 14x2 Parts": "yellow"
  };
  var SPARE_TONES = ["lime", "sky", "peach", "lilac"];
  var GROUPS = [
    ["pending", "Pending approval"], ["approved", "Approved"], ["in_progress", "In progress"],
    ["completed", "Completed"], ["rejected", "Rejected"]
  ];
  var GROUP_LABEL = {};
  GROUPS.forEach(function (g) { GROUP_LABEL[g[0]] = g[1]; });
  var SOURCE_LABEL = { bom: "From BOM", pm: "From PM units", manual: "Entered" };
  var PLANT_PAGE = 10;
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

  var state = {
    catalogue: null, tree: [], itemById: {}, toneOf: {}, catalogueError: "",
    overview: null, overviewError: "",
    plantsList: [],                 // every plant in scope, from the cached portal plant list
    plants: [], plantTotal: 0, plantOffset: 0, plantsLoading: false, plantsError: "", plantToken: 0,
    detail: {},                     // plant id -> {loading, error, data}
    open: {},                       // "p:<id>", "c:<id>|<cat>", "e:<id>|<cat>|<eq>" -> true
    filters: { plantQ: "", equipmentQ: "", specQ: "", makeQ: "", plantId: "",
               category: "", equipment: "", make: "", status: "", coverage: "" },
    mode: "catalogue",              // catalogue | requests
    singlePlantId: "",
    req: { group: "", rows: [], total: 0, loading: false, error: "", token: 0, plantId: "" },
    raise: null, edit: null, notice: "", noticeTone: "ok",
    legacyRows: [], legacyTotal: 0, legacyOffset: 0, legacyLimit: 50,
    legacyStatus: "", legacyLoading: false, legacyError: "", legacyToken: 0,
    started: false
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

  // ── Catalogue ────────────────────────────────────────────────────────────────────────────

  function buildTree(items) {
    var tree = [], byCat = {}, spare = 0;
    state.itemById = {};
    items.forEach(function (item) {
      state.itemById[item.id] = item;
      var cat = byCat[item.category];
      if (!cat) {
        if (!TONES[item.category] && !state.toneOf[item.category]) {
          state.toneOf[item.category] = SPARE_TONES[spare++ % SPARE_TONES.length];
        } else if (TONES[item.category]) state.toneOf[item.category] = TONES[item.category];
        cat = byCat[item.category] = { name: item.category, equipment: [], byName: {}, count: 0 };
        tree.push(cat);
      }
      var eq = cat.byName[item.equipment];
      if (!eq) { eq = cat.byName[item.equipment] = { name: item.equipment, items: [] }; cat.equipment.push(eq); }
      eq.items.push(item);
      cat.count += 1;
    });
    state.tree = tree;
  }

  function allMakes() {
    var seen = {};
    (state.catalogue || []).forEach(function (item) { (item.makes || []).forEach(function (m) { seen[m] = 1; }); });
    return Object.keys(seen).sort(function (a, b) { return a.localeCompare(b); });
  }

  function equipmentNames() {
    var names = [];
    state.tree.forEach(function (cat) {
      if (state.filters.category && cat.name !== state.filters.category) return;
      cat.equipment.forEach(function (eq) { names.push(eq.name); });
    });
    return names;
  }

  /** Item-level filters, which narrow what an opened plant shows. */
  function itemFiltersActive() {
    var f = state.filters;
    return !!(f.equipmentQ || f.specQ || f.makeQ || f.equipment || f.make || f.status);
  }

  function itemMatches(item, data) {
    var f = state.filters;
    if (f.category && item.category !== f.category) return false;
    if (f.equipment && item.equipment !== f.equipment) return false;
    if (f.equipmentQ && lower(item.equipment).indexOf(lower(f.equipmentQ)) === -1) return false;
    if (f.specQ && lower(item.specification).indexOf(lower(f.specQ)) === -1) return false;
    var known = data && data.items[item.id];
    var makes = (item.makes || []).concat(known && known.make ? [known.make] : []);
    if (f.make && !makes.some(function (m) { return lower(m).indexOf(lower(f.make)) !== -1; })) return false;
    if (f.makeQ && !makes.some(function (m) { return lower(m).indexOf(lower(f.makeQ)) !== -1; })) return false;
    if (f.status) {
      var counts = data && data.requests[item.id];
      if (!counts || !counts[f.status]) return false;
    }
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
    params.set("offset", String(state.plantOffset));
    params.set("limit", String(PLANT_PAGE));
    if (f.plantQ) params.set("q", f.plantQ);
    if (f.plantId) params.set("plant_id", f.plantId);
    if (f.status) params.set("status_group", f.status);
    if (f.coverage) params.set("coverage", f.coverage);
    return "/api/requirements/plants?" + params.toString();
  }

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
      // A filtered list with one plant opens it: there is nothing else to choose.
      if (state.plants.length === 1 && (itemFiltersActive() || state.filters.plantId || state.filters.plantQ)) {
        openPlant(state.plants[0].id, true);
      }
      render();
    }).catch(function (error) {
      if (token !== state.plantToken) return;
      state.plantsLoading = false;
      state.plantsError = message(error, "Plants could not be loaded.");
      render();
    });
  }

  function loadDetail(plantId, force) {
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
      render();
    }).catch(function (error) {
      if (token !== state.req.token) return;
      state.req.loading = false;
      state.req.error = message(error, "Requests could not be loaded.");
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

  /** Portfolio view for those who manage requirements; their own plant for everyone else. */
  function singleMode() { return !canManage(); }

  function start() {
    var plantsPromise = (api.plants ? api.plants() : Promise.resolve([])).catch(function () { return []; });
    loadLegacy();
    loadOverview();
    return Promise.all([loadCatalogue(), plantsPromise]).then(function (results) {
      state.plantsList = results[1] || [];
      if (singleMode()) {
        if (!state.singlePlantId && state.plantsList.length) state.singlePlantId = state.plantsList[0].id;
        if (state.singlePlantId) loadDetail(state.singlePlantId, true);
        loadRequests(false);
      } else {
        loadPlants();
      }
      render();
    });
  }

  function refreshAfterChange(plantId) {
    if (plantId) loadDetail(plantId, true);
    loadOverview();
    if (!singleMode()) loadPlants();
    if (state.mode === "requests" || singleMode()) loadRequests(false);
    refreshSidebar();
  }

  function openPlant(plantId, keepOthers) {
    if (!keepOthers) {
      Object.keys(state.open).forEach(function (key) { if (key.indexOf("p:") === 0) delete state.open[key]; });
    }
    state.open["p:" + plantId] = true;
    loadDetail(plantId, false);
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

  function openRequestsBadge(counts) {
    if (!counts) return "";
    var open = (counts.pending || 0) + (counts.approved || 0) + (counts.in_progress || 0);
    return open ? '<span class="ep-rq-badge ep-rq-badge--amber" title="Open requests">' + esc(open) + " open</span>" : "";
  }

  // ── Rendering: one plant's hierarchy ─────────────────────────────────────────────────────

  function specRow(plantId, item, data) {
    var known = data.items[item.id];
    var counts = data.requests[item.id];
    var editing = state.edit && state.edit.plantId === plantId && state.edit.itemId === item.id;
    var make = makeText(item, known);
    var qty = editing ? editForm(item, known) : quantityCell(item, known) +
      (canManage() ? '<button type="button" class="ep-rq-icon-btn" data-rq-act="edit-qty" data-rq-plant="' +
        esc(plantId) + '" data-rq-item="' + esc(item.id) + '" aria-label="Edit number of items for ' +
        esc(item.specification) + '" title="Edit number of items">' +
        icon('<path d="M4 20h4L19 9l-4-4L4 16v4Z"/><path d="m14 6 4 4"/>') + "</button>" : "");
    return '<div class="ep-rq-spec" role="row">' +
      '<div class="ep-rq-spec__name" role="cell"><span class="ep-rq-spec__label">Sub Part / Specification</span>' +
        "<strong>" + esc(item.specification) + "</strong>" + openRequestsBadge(counts) + "</div>" +
      '<div class="ep-rq-spec__make" role="cell"><span class="ep-rq-spec__label">Make</span>' +
        (make ? esc(make) : '<span class="ep-rq-muted">Not listed</span>') + "</div>" +
      '<div class="ep-rq-spec__qty" role="cell"><span class="ep-rq-spec__label">No. of Items</span>' + qty + "</div>" +
      '<div class="ep-rq-spec__act" role="cell">' +
        (canRaise() ? '<button type="button" class="ep-rq-btn ep-rq-btn--outline" data-rq-act="raise-item" data-rq-plant="' +
          esc(plantId) + '" data-rq-item="' + esc(item.id) + '">+ Raise Requirement</button>'
          : '<span class="ep-rq-muted">View only</span>') +
      "</div></div>";
  }

  function editForm(item, known) {
    var step = item.wholeOnly ? "1" : "0.001";
    return '<form class="ep-rq-edit" data-rq-form="qty">' +
      '<label><span>Number</span><input name="quantity" type="number" min="0" step="' + step + '" inputmode="decimal" value="' +
        esc(known && known.source === "manual" ? known.quantity : "") + '" placeholder="' +
        esc(known ? known.quantity : "") + '" required></label>' +
      '<label><span>Make installed</span><input name="make" maxlength="160" value="' +
        esc(known && known.make ? known.make : "") + '"></label>' +
      (state.edit.error ? '<p class="ep-rq-form-error" role="alert">' + esc(state.edit.error) + "</p>" : "") +
      '<div class="ep-rq-edit__actions">' +
        '<button type="submit" class="ep-rq-btn ep-rq-btn--primary"' + (state.edit.saving ? " disabled" : "") + ">" +
          (state.edit.saving ? "Saving…" : "Save") + "</button>" +
        '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="cancel-edit">Cancel</button>' +
        (known && known.source === "manual" ? '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="clear-qty">Use BOM figure</button>' : "") +
      "</div></form>";
  }

  function hierarchy(plantId, cards) {
    var detail = state.detail[plantId];
    if (!detail || (detail.loading && !detail.data)) return skeleton(4);
    if (detail.error) return problem(detail.error, "detail:" + plantId);
    if (state.catalogueError) return problem(state.catalogueError, "catalogue");
    var data = detail.data;
    var expandAll = itemFiltersActive();
    var shown = 0;
    var cats = state.tree.map(function (cat) {
      if (state.filters.category && cat.name !== state.filters.category) return "";
      var catKey = "c:" + plantId + "|" + cat.name;
      var catOpen = expandAll || !!state.open[catKey];
      var recorded = 0, open = 0, matching = 0, eqCount = 0;
      var eqHtml = cat.equipment.map(function (eq) {
        var items = eq.items.filter(function (item) { return itemMatches(item, data); });
        if (!items.length) return "";
        matching += items.length;
        eqCount += 1;
        items.forEach(function (item) {
          if (data.items[item.id]) recorded += 1;
          var c = data.requests[item.id];
          if (c) open += (c.pending || 0) + (c.approved || 0) + (c.in_progress || 0);
        });
        if (!catOpen) return "x";
        var eqKey = "e:" + plantId + "|" + cat.name + "|" + eq.name;
        var eqOpen = expandAll || !!state.open[eqKey];
        var eqRecorded = items.filter(function (item) { return data.items[item.id]; }).length;
        var eqId = "rq-eq-" + plantId + "-" + cat.name + "-" + eq.name;
        eqId = eqId.replace(/[^a-zA-Z0-9-]/g, "-");
        return '<div class="ep-rq-eq' + (eqOpen ? " is-open" : "") + '">' +
          '<div class="ep-rq-eq__head">' +
            '<button type="button" class="ep-rq-eq__toggle" data-rq-act="toggle" data-rq-key="' + esc(eqKey) +
              '" aria-expanded="' + eqOpen + '" aria-controls="' + esc(eqId) + '">' +
              icon('<path d="m9 6 6 6-6 6"/>', "ep-rq-chev") +
              "<strong>" + esc(eq.name) + "</strong>" +
              '<span class="ep-rq-eq__meta">' + esc(items.length) + " " + (items.length === 1 ? "specification" : "specifications") +
                " · " + esc(eqRecorded) + " with quantity</span>" +
            "</button>" +
            (canRaise() && eq.items.length > 1 ? '<button type="button" class="ep-rq-btn ep-rq-btn--soft" data-rq-act="raise-eq" data-rq-plant="' +
              esc(plantId) + '" data-rq-cat="' + esc(cat.name) + '" data-rq-eq="' + esc(eq.name) + '">+ Raise for equipment</button>' : "") +
          "</div>" +
          (eqOpen ? '<div class="ep-rq-specs" id="' + esc(eqId) + '" role="table" aria-label="' + esc(eq.name) + '">' +
            '<div class="ep-rq-spec ep-rq-spec--head" role="row"><span role="columnheader">Sub Part / Specification</span>' +
            '<span role="columnheader">Make</span><span role="columnheader">No. of Items</span><span role="columnheader">Action</span></div>' +
            items.map(function (item) { return specRow(plantId, item, data); }).join("") + "</div>" : "") +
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
    if (!shown) {
      return '<p class="ep-rq-empty">No equipment at this plant matches these filters.</p>';
    }
    var note = data.unusedBomLines
      ? '<p class="ep-rq-note">' + esc(data.unusedBomLines) + " BOM " + (data.unusedBomLines === 1 ? "line" : "lines") +
        " could not be matched to one catalogue item, so " + (data.unusedBomLines === 1 ? "it gives" : "they give") +
        " no quantity here." + (canManage() ? " Use the pencil beside an item to enter its number." : "") + "</p>"
      : "";
    return '<div class="ep-rq-tree' + (cards ? " ep-rq-tree--cards" : "") + '">' + note + cats + "</div>";
  }

  // ── Rendering: portfolio dashboard ───────────────────────────────────────────────────────

  function hero() {
    var tabs = '<div class="ep-rq-tabs" role="tablist" aria-label="Requirements view">' +
      [["catalogue", "Catalogue"], ["requests", "Requests"]].map(function (t) {
        return '<button type="button" role="tab" aria-selected="' + (state.mode === t[0]) + '" data-rq-act="mode" data-rq-mode="' +
          t[0] + '"' + (state.mode === t[0] ? ' class="is-active"' : "") + ">" + t[1] + "</button>";
      }).join("") + "</div>";
    return '<header class="ep-rq-hero">' +
      '<span class="ep-rq-hero__icon">' + icon('<path d="M9 4h6M9 4a1 1 0 0 0-1 1v1h8V5a1 1 0 0 0-1-1M8 6H6v14h12V6h-2"/><path d="m9 13 2 2 4-4"/>') + "</span>" +
      '<div class="ep-rq-hero__text"><p class="ep-rq-kicker">Inventory Management</p><h1>Requirements</h1>' +
        "<p>Plant-wise equipment and sub-part catalogue.</p></div>" +
      tabs + "</header>";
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
        (c[4] && o && o.olderTickets ? "<em>incl. " + esc(o.olderTickets) + " older " + (o.olderTickets === 1 ? "ticket" : "tickets") + "</em>" : "") +
        "</span></" + tag + ">";
    }).join("") + "</div>";
  }

  function option(value, label, selected) {
    return '<option value="' + esc(value) + '"' + (String(selected) === String(value) ? " selected" : "") + ">" + esc(label) + "</option>";
  }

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
        select("category", "Category", "All categories", state.tree.map(function (c) { return c.name; })) +
        select("equipment", "Equipment", "All equipment", equipmentNames()) +
        select("make", "Make", "All makes", allMakes()) +
        select("status", "Request Status", "Any status", GROUPS) +
        (anyFilter ? '<button type="button" class="ep-rq-btn ep-rq-btn--ghost ep-rq-clear" data-rq-act="clear-filters">Clear filters</button>' : "") +
      "</div>" +
      (f.coverage ? '<p class="ep-rq-chip">Showing plants ' + (f.coverage === "missing" ? "with no quantities recorded" : "with quantities recorded") +
        ' <button type="button" data-rq-act="coverage" data-rq-coverage="" aria-label="Remove this filter">×</button></p>' : "") +
      "</div>";
  }

  function plantTable() {
    if (state.plantsError) return problem(state.plantsError, "plants");
    if (state.plantsLoading && !state.plants.length) return skeleton(5);
    if (!state.plants.length) return '<p class="ep-rq-empty">No plants match these filters.</p>';
    var subParts = state.catalogue ? state.catalogue.length : 0;
    var rows = state.plants.map(function (p) {
      var isOpen = !!state.open["p:" + p.id];
      var detailId = "rq-plant-" + p.id;
      return '<tbody class="ep-rq-plant' + (isOpen ? " is-open" : "") + '">' +
        "<tr>" +
          '<td data-label="Plant"><button type="button" class="ep-rq-plant__toggle" data-rq-act="toggle-plant" data-rq-plant="' +
            esc(p.id) + '" aria-expanded="' + isOpen + '" aria-controls="' + esc(detailId) + '">' +
            icon('<path d="m9 6 6 6-6 6"/>', "ep-rq-chev") +
            '<span><strong>' + esc(p.name) + "</strong><small>" + esc(p.siteCode) + "</small></span></button></td>" +
          '<td data-label="Categories" class="ep-rq-num">' + esc(state.tree.length) + "</td>" +
          '<td data-label="Equipment" class="ep-rq-num">' + esc(state.overview ? state.overview.equipment : "—") + "</td>" +
          '<td data-label="Sub-parts" class="ep-rq-num">' + esc(subParts) +
            '<small class="ep-rq-cell-note">' + esc(p.recorded) + " with quantity</small></td>" +
          '<td data-label="Pending Requests" class="ep-rq-num">' +
            (p.pending ? '<span class="ep-rq-badge ep-rq-badge--amber">' + esc(p.pending) + "</span>" : '<span class="ep-rq-badge ep-rq-badge--none">0</span>') + "</td>" +
          '<td data-label="Actions" class="ep-rq-actions">' +
            '<button type="button" class="ep-rq-btn ep-rq-btn--soft" data-rq-act="toggle-plant" data-rq-plant="' + esc(p.id) + '">' +
              (isOpen ? "Hide items" : "View items") + "</button>" +
            '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="plant-requests" data-rq-plant="' + esc(p.id) + '">Requests</button>' +
          "</td>" +
        "</tr>" +
        (isOpen ? '<tr class="ep-rq-plant__detail"><td colspan="6" id="' + esc(detailId) + '">' + hierarchy(p.id, false) + "</td></tr>" : "") +
        "</tbody>";
    }).join("");
    var first = state.plantOffset + 1, last = state.plantOffset + state.plants.length;
    return '<div class="ep-rq-tablewrap"><table class="ep-rq-table">' +
      "<thead><tr><th>Plant / Plant Code</th><th>Categories</th><th>Equipment</th><th>Sub-parts</th><th>Pending Requests</th><th>Actions</th></tr></thead>" +
      rows + "</table></div>" +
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
    if (!o || !state.tree.length) return '<aside class="ep-rq-side">' + skeleton(6) + "</aside>";
    var rows = state.tree.map(function (cat) { return { name: cat.name, value: cat.count, tone: toneOf(cat.name) }; });
    var categories = '<section class="ep-rq-panel"><h2>Category Distribution</h2>' +
      '<div class="ep-rq-dist">' + donut(rows, state.catalogue.length) + "<ul>" + rows.map(function (r) {
        return '<li><button type="button" data-rq-act="category" data-rq-cat="' + esc(r.name) + '"' +
          (state.filters.category === r.name ? ' aria-pressed="true"' : "") + ">" +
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
            ["Ticket", "Plant", "Requirement", "Items", "Priority", "Status", "Raised by", "Raised on"].map(function (h) {
              return "<th>" + esc(h) + "</th>";
            }).join("") + "</tr></thead><tbody>" + state.legacyRows.map(function (row) {
              return '<tr><td data-label="Ticket"><strong>' + esc(row.ticketNo) + '</strong></td><td data-label="Plant">' +
                esc(row.siteCode || "—") + '</td><td data-label="Requirement" class="ep-req-legacy-description">' +
                esc(row.description) + '</td><td data-label="Items" class="ep-rq-num">' + esc(row.demandCount) +
                '</td><td data-label="Priority">' + esc(row.priority) + '</td><td data-label="Status">' + esc(row.status) +
                '</td><td data-label="Raised by">' + esc(row.createdByName || "—") + '</td><td data-label="Raised on">' +
                esc(String(row.createdAt || "").slice(0, 10)) + "</td></tr>";
            }).join("") + "</tbody></table></div>";
    var pages = state.legacyTotal ? Math.ceil(state.legacyTotal / state.legacyLimit) : 0;
    var page = pages ? Math.floor(state.legacyOffset / state.legacyLimit) + 1 : 0;
    return '<section class="ep-rq-card ep-req-legacy" aria-labelledby="req-legacy-title">' +
      '<header class="ep-rq-card__head"><div><h2 id="req-legacy-title">Existing Plant Requirements</h2>' +
      "<p>Requirement tickets raised before the catalogue, shown as they were recorded.</p></div>" +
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

  // ── Rendering: a Site Engineer's own plant ───────────────────────────────────────────────

  function singleView() {
    var plant = plantRecord(state.singlePlantId);
    if (!state.plantsList.length && state.started) {
      return '<p class="ep-rq-empty">No plant is assigned to you yet. Ask your O&amp;M Head to assign one.</p>';
    }
    var detail = state.detail[state.singlePlantId];
    var data = detail && detail.data;
    var recorded = data ? Object.keys(data.items).length : 0;
    var picker = state.plantsList.length > 1
      ? '<label class="ep-rq-field"><span>Your plants</span><select data-rq-field="singlePlant">' +
        state.plantsList.map(function (p) { return option(p.id, plantCode(p) + " · " + plantName(p), state.singlePlantId); }).join("") +
        "</select></label>" : "";
    var f = state.filters;
    var chips = '<div class="ep-rq-catchips" role="group" aria-label="Category">' +
      '<button type="button" data-rq-act="category" data-rq-cat=""' + (!f.category ? ' aria-pressed="true"' : ' aria-pressed="false"') + ">All</button>" +
      state.tree.map(function (cat) {
        return '<button type="button" class="ep-rq-tone--' + esc(toneOf(cat.name)) + '" data-rq-act="category" data-rq-cat="' + esc(cat.name) +
          '" aria-pressed="' + (f.category === cat.name) + '">' + esc(cat.name) + "</button>";
      }).join("") + "</div>";
    var open = state.overview ? state.overview.pending : null;
    return '<section class="ep-rq-mine">' +
      '<div class="ep-rq-plantcard"><span class="ep-rq-hero__icon">' +
        icon('<path d="M3 21h18M5 21V10l7-5 7 5v11"/><path d="M9 21v-5h6v5"/>') + "</span>" +
        '<div><p class="ep-rq-kicker">Your plant</p><h2>' + esc(plantName(plant) || "Loading…") + "</h2>" +
        '<p class="ep-rq-code">' + esc(plantCode(plant)) + "</p></div>" +
        '<dl><div><dt>Items with quantity</dt><dd>' + esc(data ? recorded : "…") + "</dd></div>" +
        "<div><dt>Open requests</dt><dd>" + esc(open == null ? "…" : open) + "</dd></div></dl>" +
      "</div>" + picker +
      '<label class="ep-rq-field ep-rq-field--wide"><span>Find an item</span><input type="search" data-rq-field="specQ" value="' +
        esc(f.specQ) + '" placeholder="Specification, e.g. 545 Wp or 4 sqmm" autocomplete="off"></label>' +
      '<label class="ep-rq-field ep-rq-field--wide"><span>Equipment</span><input type="search" data-rq-field="equipmentQ" value="' +
        esc(f.equipmentQ) + '" placeholder="e.g. Earthing Strip" autocomplete="off"></label>' +
      chips +
      (state.singlePlantId ? hierarchy(state.singlePlantId, true) : skeleton(4)) +
      "</section>";
  }

  // ── Rendering: raise form ────────────────────────────────────────────────────────────────

  function makeOptions(item, plantId) {
    var detail = state.detail[plantId];
    var known = detail && detail.data && detail.data.items[item.id];
    var makes = (item.makes || []).slice();
    if (known && known.make && !makes.some(function (m) { return lower(m) === lower(known.make); })) makes.unshift(known.make);
    return makes;
  }

  function raiseForm() {
    var r = state.raise;
    if (!r) return "";
    var plant = plantRecord(r.plantId);
    var multi = r.lines.length > 1;
    var lines = r.lines.map(function (line, index) {
      var item = state.itemById[line.itemId];
      var makes = makeOptions(item, r.plantId);
      var known = state.detail[r.plantId] && state.detail[r.plantId].data && state.detail[r.plantId].data.items[item.id];
      return '<fieldset class="ep-rq-line">' +
        "<legend>" + (multi ? esc(item.specification) : "Sub-part / Specification") + "</legend>" +
        (multi ? "" : '<p class="ep-rq-readonly">' + esc(item.specification) + "</p>") +
        '<p class="ep-rq-line__have">At this plant: ' + (known ? esc(number(known.quantity)) + (item.unit ? " " + esc(item.unit) : "") : "not recorded") + "</p>" +
        '<div class="ep-rq-line__inputs">' +
          '<label class="ep-rq-field"><span>Make' + (makes.length ? "" : " (none listed)") + '</span>' +
            (makes.length
              ? '<select data-rq-line="' + index + '" data-rq-line-field="make"' + (multi ? "" : " required") + ">" +
                (makes.length > 1 ? option("", "Select make", line.make) : "") +
                makes.map(function (m) { return option(m, m, line.make); }).join("") + "</select>"
              : '<input value="Not listed" disabled>') + "</label>" +
          '<label class="ep-rq-field"><span>Number of items required' + (item.unit ? " (" + esc(item.unit) + ")" : "") + "</span>" +
            '<input type="number" inputmode="' + (item.wholeOnly ? "numeric" : "decimal") + '" min="' + (item.wholeOnly ? "1" : "0.001") +
            '" step="' + (item.wholeOnly ? "1" : "0.001") + '" data-rq-line="' + index + '" data-rq-line-field="quantity" value="' +
            esc(line.quantity) + '"' + (multi ? "" : " required") + "></label>" +
        "</div></fieldset>";
    }).join("");
    return '<div class="ep-issues__overlay ep-rq-overlay"><button type="button" class="ep-issues__backdrop" data-rq-act="close-raise" aria-label="Close"></button>' +
      '<aside class="ep-issues__drawer ep-rq-drawer" role="dialog" aria-modal="true" aria-labelledby="rq-raise-title">' +
      '<header class="ep-issues__drawer-head ep-rq-drawer__head"><div><p>' + esc(r.category) + '</p><h2 id="rq-raise-title">Raise Requirement</h2></div>' +
      '<button type="button" class="ep-issues__drawer-x" data-rq-act="close-raise" aria-label="Close">×</button></header>' +
      '<div class="ep-issues__drawer-content"><form class="ep-rq-form" data-rq-form="raise" novalidate>' +
        '<dl class="ep-rq-fixed"><div><dt>Plant</dt><dd>' + esc(plantName(plant) || r.plantName) + " <small>" + esc(plantCode(plant) || r.siteCode) + "</small></dd></div>" +
        "<div><dt>Category</dt><dd>" + esc(r.category) + "</dd></div>" +
        "<div><dt>Equipment</dt><dd>" + esc(r.equipment) + "</dd></div></dl>" +
        (multi ? '<p class="ep-rq-note">Enter a number for each sub-part you need. Leave the others empty.</p>' : "") +
        lines +
        '<label class="ep-rq-field ep-rq-field--wide"><span>Remark (optional)</span><textarea rows="3" maxlength="4000" data-rq-field="raiseRemark" placeholder="Why it is needed, location, urgency">' +
          esc(r.remark) + "</textarea></label>" +
        (r.error ? '<p class="ep-rq-form-error" role="alert">' + esc(r.error) + "</p>" : "") +
        '<div class="ep-issues__wizard-actions">' +
          '<button type="button" class="ep-rq-btn ep-rq-btn--ghost" data-rq-act="close-raise">Cancel</button>' +
          '<button type="submit" class="ep-rq-btn ep-rq-btn--primary"' + (r.submitting ? " disabled" : "") + ">" +
            (r.submitting ? "Submitting…" : "Submit Requirement") + "</button>" +
        "</div></form></div></aside></div>";
  }

  // ── Page ─────────────────────────────────────────────────────────────────────────────────

  function render() {
    if (!host) return;
    var active = document.activeElement;
    var focusField = active && host.contains(active) && (active.getAttribute("data-rq-field") || active.getAttribute("data-rq-line") &&
      "line:" + active.getAttribute("data-rq-line") + ":" + active.getAttribute("data-rq-line-field"));
    var caret = focusField && typeof active.selectionStart === "number" ? active.selectionStart : null;
    var notice = state.notice ? '<p class="ep-rq-notice ep-rq-notice--' + state.noticeTone + '" role="status">' + esc(state.notice) +
      ' <button type="button" data-rq-act="dismiss" aria-label="Dismiss">×</button></p>' : "";
    var body;
    if (singleMode()) {
      body = singleView() + requestList("My plant's requests");
    } else if (state.mode === "requests") {
      body = requestList("Requests and history");
    } else {
      body = '<div class="ep-rq-layout"><div class="ep-rq-main">' + toolbar() +
        '<section class="ep-rq-card"><header class="ep-rq-card__head"><h2>All Plants</h2>' +
        (state.plantsLoading && state.plants.length ? '<span class="ep-rq-muted" role="status">Updating…</span>' : "") +
        "</header>" + plantTable() + "</section></div>" + insights() + "</div>";
    }
    host.innerHTML = '<section class="ep-rq' + (singleMode() ? " ep-rq--single" : "") + '">' + hero() + notice +
      (singleMode() ? "" : kpis()) + body + legacyTable() + raiseForm() + "</section>";
    if (singleMode()) {
      var tabs = host.querySelector(".ep-rq-tabs");
      if (tabs) tabs.remove();
    }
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

  // ── Actions ──────────────────────────────────────────────────────────────────────────────

  function openRaise(plantId, items) {
    var first = items[0];
    var plant = plantRecord(plantId) || {};
    state.raise = {
      plantId: plantId, plantName: plantName(plant), siteCode: plantCode(plant),
      category: first.category, equipment: first.equipment, remark: "", error: "",
      submitting: false, submissionId: uuid(),
      lines: items.map(function (item) {
        var makes = makeOptions(item, plantId);
        return { itemId: item.id, quantity: "", make: makes.length === 1 ? makes[0] : "" };
      })
    };
    render();
    var first_input = host.querySelector(".ep-rq-drawer select, .ep-rq-drawer input:not([disabled])");
    if (first_input) first_input.focus();
  }

  function submitRaise() {
    var r = state.raise;
    if (!r || r.submitting) return;
    var lines = [], problemText = "";
    r.lines.forEach(function (line) {
      var item = state.itemById[line.itemId];
      var text = String(line.quantity || "").trim();
      if (!text) return;
      var qty = Number(text);
      var makes = makeOptions(item, r.plantId);
      if (!(qty > 0)) problemText = problemText || item.specification + ": enter a number greater than zero.";
      else if (item.wholeOnly && qty % 1) problemText = problemText || item.specification + ": enter a whole number of items.";
      else if (makes.length && !line.make) problemText = problemText || item.specification + ": select a make.";
      lines.push({ item_id: item.id, quantity: text, make: line.make || null });
    });
    if (!lines.length && !problemText) problemText = "Enter the number of items required.";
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

  function saveQuantity(form, clear) {
    var e = state.edit;
    if (!e || e.saving) return;
    var data = state.detail[e.plantId] && state.detail[e.plantId].data;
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
      refreshAfterChange(row && state.detail[row.plantId] ? row.plantId : null);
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
    if (field === "category" && f.equipment && equipmentNames().indexOf(f.equipment) === -1) f.equipment = "";
    // Plant, status and coverage narrow the plant list itself, which the server pages.
    if (!singleMode() && (field === "plantQ" || field === "plantId" || field === "status" || field === "coverage")) {
      state.plantOffset = 0;
      loadPlants();
      return;
    }
    render();
  }

  var timers = {};
  function debounce(key, fn, ms) {
    clearTimeout(timers[key]);
    timers[key] = setTimeout(fn, ms);
  }

  function wire(element) {
    if (wiredHost === element) return;
    wiredHost = element;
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
      if (act === "mode") {
        state.mode = button.getAttribute("data-rq-mode");
        if (state.mode === "requests" && !state.req.rows.length) loadRequests(false);
        render();
      } else if (act === "toggle-plant") {
        if (state.open["p:" + plantId]) delete state.open["p:" + plantId];
        else openPlant(plantId, true);
        render();
      } else if (act === "toggle") {
        var key = button.getAttribute("data-rq-key");
        if (itemFiltersActive()) return;
        if (state.open[key]) delete state.open[key]; else state.open[key] = true;
        render();
      } else if (act === "raise-item") {
        openRaise(plantId, [state.itemById[button.getAttribute("data-rq-item")]]);
      } else if (act === "raise-eq") {
        var cat = button.getAttribute("data-rq-cat"), eqName = button.getAttribute("data-rq-eq");
        var group = state.tree.filter(function (c) { return c.name === cat; })[0];
        var eq = group && group.byName[eqName];
        if (eq) openRaise(plantId, eq.items);
      } else if (act === "close-raise") {
        if (state.raise && state.raise.submitting) return;
        state.raise = null;
        render();
      } else if (act === "edit-qty") {
        state.edit = { plantId: plantId, itemId: button.getAttribute("data-rq-item"), error: "", saving: false };
        render();
        var input = host.querySelector('.ep-rq-edit input[name="quantity"]');
        if (input) input.focus();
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
        state.mode = "requests";
        state.req.plantId = plantId;
        state.req.group = "";
        loadRequests(false);
      } else if (act === "show-requests") {
        state.mode = "requests";
        state.req.group = button.getAttribute("data-rq-group") || "";
        state.req.plantId = "";
        loadRequests(false);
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
        state.mode = "catalogue";
        setFilter("category", state.filters.category === name ? "" : name);
      } else if (act === "coverage") {
        state.mode = "catalogue";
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
      if (field === "raiseRemark" && state.raise) { state.raise.remark = target.value; return; }
      if (!field || target.tagName === "SELECT") return;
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
      var line = target.getAttribute("data-rq-line");
      if (line !== null && state.raise) {
        state.raise.lines[Number(line)][target.getAttribute("data-rq-line-field")] = target.value;
        return;
      }
      var field = target.getAttribute("data-rq-field");
      if (!field || target.tagName !== "SELECT") return;
      if (field === "singlePlant") {
        state.singlePlantId = target.value;
        state.edit = null;
        loadDetail(target.value, false);
        loadRequests(false);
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
      if (event.key === "Escape" && state.raise && !state.raise.submitting) {
        state.raise = null;
        render();
      }
    });
  }

  function show(nextHost) {
    if (!nextHost) throw new Error("Requirements host element is missing.");
    host = nextHost;
    wire(host);
    if (!state.started) {
      state.started = true;
      render();
      start();
      return;
    }
    // Coming back to the page: show what is already here at once, and bring the counts up to date.
    render();
    loadOverview();
    if (singleMode()) {
      if (state.singlePlantId) loadDetail(state.singlePlantId, true);
      loadRequests(false);
    } else {
      loadPlants();
      Object.keys(state.open).forEach(function (key) {
        if (key.indexOf("p:") === 0) loadDetail(key.slice(2), true);
      });
      if (state.mode === "requests") loadRequests(false);
    }
  }

  global.Solar91PortalRequirements = { show: show };
}(window));
