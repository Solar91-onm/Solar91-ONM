/**
 * Spare Parts: the live stock register for the Central Warehouse and each plant.
 *
 * Scope is the server's job, not this file's. /api/inventory/locations returns only the
 * locations the signed-in user may read -- a Site Engineer gets their own plant's store and
 * never the Central Warehouse -- so the selector below is built from that answer rather than
 * from a role check here. If this file were wrong, the API would still refuse: every /stock
 * request names a location the server re-validates.
 *
 * Warehouse and plant stock are always shown with their own location and never summed into a
 * single figure.
 */
(function (global) {
  "use strict";

  var host = null;
  var wiredHost = null;
  var state = {
    locations: [],
    locationId: "",          // "" means every location in scope
    rows: [],
    summary: null,
    q: "",
    category: "",
    status: "",
    categories: [],
    loading: false,
    error: "",
    loaded: false
  };

  function api() { return global.Solar91PortalAPI; }
  function esc(value) {
    var f = global.Solar91PortalFormat;
    if (f && f.escape) return f.escape(value);
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function option(value, label, selected) {
    return '<option value="' + esc(value) + '"' +
      (String(selected) === String(value) ? " selected" : "") + ">" + esc(label) + "</option>";
  }

  function toneFor(status) {
    if (status === "Out of Stock") return "red";
    if (status === "Low Stock") return "amber";
    return "green";
  }

  function locationLabel(loc) {
    if (loc.kind === "Warehouse") return loc.name;
    return loc.site_code ? loc.name + " · " + loc.site_code : loc.name;
  }

  function selector() {
    // A single-location user gets a plain label, not a one-option dropdown they cannot change.
    if (state.locations.length === 1) {
      return '<p class="ep-sp-scope"><b>' + esc(locationLabel(state.locations[0])) + "</b></p>";
    }
    var options = ['<option value="">All locations</option>'];
    state.locations.forEach(function (loc) {
      options.push(option(loc.id, locationLabel(loc), state.locationId));
    });
    return '<label class="ep-sp-field">Location<select data-sp="location">' +
      options.join("") + "</select></label>";
  }

  function kpis() {
    var s = state.summary || { total_items: 0, total_available: "0", low_stock: 0, out_of_stock: 0 };
    var cards = [
      ["Total Items", s.total_items, ""],
      ["Total Available Stock", s.total_available, ""],
      ["Low Stock Items", s.low_stock, s.low_stock ? "amber" : ""],
      ["Out of Stock Items", s.out_of_stock, s.out_of_stock ? "red" : ""]
    ];
    return '<div class="ep-sp-kpis">' + cards.map(function (card) {
      return '<div class="ep-sp-kpi' + (card[2] ? " ep-sp-kpi--" + card[2] : "") + '">' +
        "<b>" + esc(card[1]) + "</b><small>" + esc(card[0]) + "</small></div>";
    }).join("") + "</div>";
  }

  function filters() {
    return '<div class="ep-sp-filters">' +
      selector() +
      '<label class="ep-sp-field">Search<input type="search" data-sp="q" value="' + esc(state.q) +
        '" placeholder="Item name or part number"></label>' +
      '<label class="ep-sp-field">Category<select data-sp="category">' +
        '<option value="">All categories</option>' +
        state.categories.map(function (c) { return option(c, c, state.category); }).join("") +
      "</select></label>" +
      '<label class="ep-sp-field">Stock status<select data-sp="status">' +
        '<option value="">All statuses</option>' +
        ["In Stock", "Low Stock", "Out of Stock"].map(function (s) {
          return option(s, s, state.status);
        }).join("") +
      "</select></label>" +
      '<button type="button" class="ep-btn" data-sp="clear">Clear filters</button>' +
      "</div>";
  }

  function table() {
    if (!state.rows.length) {
      return '<p class="ep-sp-empty">' +
        (state.loaded ? "No spare parts match these filters." : "Loading stock…") + "</p>";
    }
    var head = ["Item Name", "Part Number", "Category", "Equipment", "Specification", "Unit",
                "Available", "Reserved", "Minimum", "Status", "Storage", "Location"];
    return '<div class="ep-table-wrap"><table class="ep-table ep-sp-table"><thead><tr>' +
      head.map(function (h) { return "<th>" + esc(h) + "</th>"; }).join("") +
      "</tr></thead><tbody>" +
      state.rows.map(function (r) {
        return "<tr>" +
          '<td data-label="Item Name">' + esc(r.item_name) + "</td>" +
          '<td data-label="Part Number">' + esc(r.part_number || "—") + "</td>" +
          '<td data-label="Category">' + esc(r.category) + "</td>" +
          '<td data-label="Equipment">' + esc(r.equipment_compatibility || "—") + "</td>" +
          '<td data-label="Specification">' + esc(r.specification || "—") + "</td>" +
          '<td data-label="Unit">' + esc(r.unit) + "</td>" +
          '<td data-label="Available" class="ep-num">' + esc(r.available_quantity) + "</td>" +
          '<td data-label="Reserved" class="ep-num">' + esc(r.reserved_quantity) + "</td>" +
          '<td data-label="Minimum" class="ep-num">' + esc(r.minimum_quantity || "—") + "</td>" +
          '<td data-label="Status"><span class="ep-sp-pill ep-sp-pill--' +
            toneFor(r.stock_status) + '">' + esc(r.stock_status) + "</span></td>" +
          '<td data-label="Storage">' + esc(r.storage_location || "—") + "</td>" +
          '<td data-label="Location">' + esc(r.location_name) + "</td>" +
          "</tr>";
      }).join("") +
      "</tbody></table></div>";
  }

  function render() {
    if (!host) return;
    host.innerHTML =
      '<section class="ep-sp">' +
        '<div class="ep-sp-head"><h1>Spare Parts</h1>' +
          "<p>Live stock for the Central Warehouse and each plant. Quantities are never combined " +
          "across locations.</p></div>" +
        (state.error ? '<p role="alert" class="ep-sp-error">' + esc(state.error) + "</p>" : "") +
        kpis() + filters() + table() +
      "</section>";
  }

  function query() {
    var parts = [];
    if (state.locationId) parts.push("location_id=" + encodeURIComponent(state.locationId));
    if (state.q) parts.push("q=" + encodeURIComponent(state.q));
    if (state.category) parts.push("category=" + encodeURIComponent(state.category));
    if (state.status) parts.push("status=" + encodeURIComponent(state.status));
    return parts.length ? "?" + parts.join("&") : "";
  }

  function loadStock() {
    if (state.loading) return Promise.resolve();
    state.loading = true;
    state.error = "";
    return api().request("/api/inventory/stock" + query()).then(function (body) {
      state.rows = (body && body.items) || [];
      state.summary = body && body.summary;
      state.loaded = true;
    }).catch(function (err) {
      state.error = (err && err.message) || "Stock could not be loaded.";
      state.rows = [];
      state.summary = null;
    }).then(function () {
      state.loading = false;
      render();
    });
  }

  function loadScope() {
    return Promise.all([
      api().request("/api/inventory/locations").catch(function () { return []; }),
      api().request("/api/inventory/catalogue/categories").catch(function () { return []; })
    ]).then(function (results) {
      state.locations = results[0] || [];
      state.categories = results[1] || [];
      // One location means no choice to make: pin it so the request is explicit.
      if (state.locations.length === 1) state.locationId = state.locations[0].id;
    });
  }

  function wire(element) {
    if (wiredHost === element) return;
    wiredHost = element;
    element.addEventListener("change", function (event) {
      var field = event.target && event.target.getAttribute("data-sp");
      if (!field || field === "q") return;
      state[field === "location" ? "locationId" : field] = event.target.value;
      loadStock();
    });
    var timer = null;
    element.addEventListener("input", function (event) {
      if (!event.target || event.target.getAttribute("data-sp") !== "q") return;
      state.q = event.target.value;
      if (timer) clearTimeout(timer);
      // Typing should not fire a request per keystroke across a 44-plant register.
      timer = setTimeout(loadStock, 250);
    });
    element.addEventListener("click", function (event) {
      var action = event.target && event.target.getAttribute("data-sp");
      if (action !== "clear") return;
      state.q = "";
      state.category = "";
      state.status = "";
      if (state.locations.length !== 1) state.locationId = "";
      loadStock();
    });
  }

  function show(nextHost) {
    if (!nextHost) throw new Error("Spare Parts host element is missing.");
    host = nextHost;
    wire(host);
    render();
    loadScope().then(loadStock);
  }

  global.Solar91PortalSpareParts = { show: show };
}(window));
