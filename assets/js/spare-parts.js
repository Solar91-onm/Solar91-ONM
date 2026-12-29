/**
 * Spare Parts: two tabs. Stock is the live stock register for the Central Warehouse and each
 * plant. All Plants is the equipment catalogue plant by plant -- how many of each item a plant
 * holds, what it is, and the changes to those numbers that wait for approval. That half is
 * rendered by the requirements module (Solar91PortalRequirements.showCatalogue), which owns the
 * catalogue for both pages; this file only gives it a place to mount.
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
    tab: "",                 // stock | catalogue; chosen on first open from the reader's scope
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
    loaded: false,
    catalogue: [],
    pending: [],
    operationOpen: false,
    operation: "Stock Receipt",
    submitting: false,
    notice: ""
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

  function operations() {
    var canSubmit = api() && api().can && api().can("inventory.submit");
    var canApprove = api() && api().can && api().can("inventory.approve");
    var locationOptions = state.locations.map(function (loc) {
      return option(loc.id, locationLabel(loc), state.locationId);
    }).join("");
    var actionBar = canSubmit
      ? '<button type="button" class="ep-btn ep-btn--primary" data-sp-action="open-operation">New Stock Operation</button>'
      : "";
    var pending = canApprove && state.pending.length
      ? '<div class="ep-sp-approvals"><h2>Pending Inventory Approvals</h2><div class="ep-table-wrap"><table class="ep-table"><thead><tr><th>Transaction</th><th>Plant / Location</th><th>Operation</th><th>Item</th><th>Quantity</th><th>Requested By</th><th>Status</th><th>Actions</th></tr></thead><tbody>' +
        state.pending.map(function (txn) {
          return "<tr><td>" + esc(txn.txn_no) + "</td><td>" + esc(txn.location_name) +
            "</td><td>" + esc(txn.operation) + "</td><td>" + esc(txn.item_name) +
            "</td><td>" + esc(txn.quantity) + " " + esc(txn.unit || "") +
            "</td><td>" + esc(txn.submitted_by) + "</td><td>" + esc(txn.status) +
            '</td><td><button type="button" class="ep-btn" data-sp-review="' + esc(txn.id) + '" data-sp-action="approve">Approve</button> ' +
            '<button type="button" class="ep-btn" data-sp-review="' + esc(txn.id) + '" data-sp-action="reject">Reject</button></td></tr>';
        }).join("") + "</tbody></table></div></div>"
      : "";
    var modal = "";
    if (state.operationOpen) {
      modal = '<div class="ep-issues__overlay"><button type="button" class="ep-issues__backdrop" data-sp-action="close-operation" aria-label="Close"></button>' +
        '<aside class="ep-issues__drawer" role="dialog" aria-modal="true" aria-labelledby="sp-operation-title">' +
        '<header class="ep-issues__drawer-head"><div><p>Inventory operation</p><h2 id="sp-operation-title">Stock Operation</h2></div>' +
        '<button type="button" class="ep-issues__drawer-x" data-sp-action="close-operation" aria-label="Close">×</button></header>' +
        '<div class="ep-issues__drawer-content"><form class="ep-sp-form" data-sp-operation-form>' +
        '<label>Operation<select name="operation">' +
        ["Stock Receipt","Material Consumption","Stock Out","Material Return","Stock Adjustment","Stock Transfer"].map(function (op) {
          return '<option' + (state.operation === op ? " selected" : "") + ">" + esc(op) + "</option>";
        }).join("") + "</select></label>" +
        '<label>Location<select name="location_id" required><option value="">Select location</option>' + locationOptions + '</select></label>' +
        '<label>Item<select name="catalogue_id" required><option value="">Select item</option>' +
        state.catalogue.map(function (item) {
          return '<option value="' + esc(item.id) + '">' + esc(item.item_name) + " · " + esc(item.part_number || "No part number") + "</option>";
        }).join("") + "</select></label>" +
        '<label>Quantity<input name="quantity" type="number" min="0.001" step="0.001" required></label>' +
        '<label>Reason<textarea name="reason" maxlength="4000" rows="3" required></textarea></label>' +
        '<label>Remarks<input name="remarks" maxlength="4000"></label>' +
        '<div class="ep-issues__wizard-actions"><button type="button" class="ep-issues__button" data-sp-action="close-operation">Cancel</button>' +
        '<button type="submit" class="ep-issues__button ep-issues__button--primary"' +
        (state.submitting ? " disabled" : "") + ">" + (state.submitting ? "Submitting…" : "Submit for Approval") + "</button></div>" +
        "</form></div></aside></div>";
    }
    return '<div class="ep-sp-actions">' + actionBar + '</div>' + pending + modal;
  }

  /** Whose plants the All Plants tab is about: everyone's, or only the reader's own. */
  function portfolio() {
    return !!(api() && api().can && api().can("requirements.manage"));
  }

  function tabs() {
    var items = [["stock", "Stock"], ["catalogue", portfolio() ? "All Plants" : "My Plant"]];
    return '<div class="ep-rq-tabs ep-sp-tabs" role="tablist" aria-label="Spare Parts view">' +
      items.map(function (t) {
        return '<button type="button" role="tab" aria-selected="' + (state.tab === t[0]) +
          '" data-sp-tab="' + t[0] + '"' + (state.tab === t[0] ? ' class="is-active"' : "") + ">" +
          esc(t[1]) + "</button>";
      }).join("") + "</div>";
  }

  function render() {
    if (!host) return;
    var stock = state.tab === "stock";
    host.innerHTML =
      '<section class="ep-sp">' +
        '<div class="ep-sp-head"><h1>Spare Parts</h1>' +
          "<p>" + (stock
            ? "Live stock for the Central Warehouse and each plant. Quantities are never combined across locations."
            : "The equipment catalogue, with the number of items each plant holds.") + "</p>" +
          tabs() + "</div>" +
        (stock
          ? (state.error ? '<p role="alert" class="ep-sp-error">' + esc(state.error) + "</p>" : "") +
            (state.notice ? '<p class="ep-sp-notice" role="status">' + esc(state.notice) + "</p>" : "") +
            kpis() + filters() + operations() + table()
          : '<div data-sp-catalogue-host></div>') +
      "</section>";
    if (!stock) mountCatalogue();
  }

  /** Hand the All Plants tab to the module that owns the catalogue. */
  function mountCatalogue() {
    var panel = host && host.querySelector("[data-sp-catalogue-host]");
    if (!panel) return;
    if (!global.Solar91PortalRequirements || !global.Solar91PortalRequirements.showCatalogue) {
      panel.innerHTML = '<p class="ep-sp-empty" role="alert">This part of the page could not be loaded. ' +
        "Reload the portal and try again.</p>";
      return;
    }
    global.Solar91PortalRequirements.showCatalogue(panel);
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
    var canApprove = api() && api().can && api().can("inventory.approve");
    return Promise.all([
      api().request("/api/inventory/locations").catch(function () { return []; }),
      api().request("/api/inventory/catalogue/categories").catch(function () { return []; }),
      api().request("/api/inventory/catalogue?limit=200").catch(function () { return { items: [] }; }),
      canApprove
        ? api().request("/api/inventory/transactions?pending_only=true&limit=100").catch(function () { return { items: [] }; })
        : Promise.resolve({ items: [] })
    ]).then(function (results) {
      state.locations = results[0] || [];
      state.categories = results[1] || [];
      state.catalogue = results[2].items || [];
      state.pending = results[3].items || [];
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
      var tab = event.target.closest("[data-sp-tab]");
      if (tab) {
        var next = tab.getAttribute("data-sp-tab");
        if (next === state.tab) return;
        state.tab = next;
        render();
        if (next === "stock" && !state.loaded) loadScope().then(loadStock);
        return;
      }
      var actionButton = event.target.closest("[data-sp-action]");
      if (actionButton) {
        var action = actionButton.getAttribute("data-sp-action");
        if (action === "open-operation") {
          state.operationOpen = true;
          render();
          return;
        }
        if (action === "close-operation") {
          state.operationOpen = false;
          render();
          return;
        }
        if (action === "approve" || action === "reject") {
          var txnId = actionButton.getAttribute("data-sp-review");
          var note = action === "reject" ? window.prompt("Reason for rejection") : null;
          if (action === "reject" && !note) return;
          api().request("/api/inventory/transactions/" + encodeURIComponent(txnId) + "/review", {
            method: "PATCH", body: { action: action, note: note }
          }).then(function () {
            state.notice = action === "approve" ? "Stock operation approved." : "Stock operation rejected.";
            loadScope().then(function () { loadStock(); render(); });
          }).catch(function (err) {
            state.notice = err && err.message ? err.message : "The operation could not be reviewed.";
            render();
          });
          return;
        }
      }
      var action = event.target && event.target.getAttribute("data-sp");
      if (action !== "clear") return;
      state.q = "";
      state.category = "";
      state.status = "";
      if (state.locations.length !== 1) state.locationId = "";
      loadStock();
    });
    element.addEventListener("change", function (event) {
      if (event.target && event.target.name === "operation") {
        state.operation = event.target.value;
      }
    });
    element.addEventListener("submit", function (event) {
      if (!event.target.matches("[data-sp-operation-form]")) return;
      event.preventDefault();
      var data = new FormData(event.target);
      var quantity = Number(data.get("quantity"));
      if (!(quantity > 0)) {
        state.notice = "Enter a positive quantity.";
        render();
        return;
      }
      state.submitting = true;
      render();
      api().request("/api/inventory/transactions", {
        method: "POST",
        body: {
          operation: data.get("operation"),
          location_id: data.get("location_id"),
          catalogue_id: data.get("catalogue_id"),
          quantity: String(quantity),
          reason: data.get("reason"),
          remarks: data.get("remarks") || null
        }
      }).then(function () {
        state.submitting = false;
        state.operationOpen = false;
        state.notice = "Stock operation submitted for approval.";
        loadScope().then(function () { loadStock(); });
      }).catch(function (err) {
        state.submitting = false;
        state.notice = err && err.message ? err.message : "The stock operation could not be submitted.";
        render();
      });
    });
  }

  function show(nextHost) {
    if (!nextHost) throw new Error("Spare Parts host element is missing.");
    host = nextHost;
    wire(host);
    // A reader with one plant comes here for that plant's items; a portfolio role for the stock.
    if (!state.tab) state.tab = portfolio() ? "stock" : "catalogue";
    render();
    if (state.tab === "stock") loadScope().then(loadStock);
  }

  global.Solar91PortalSpareParts = { show: show };
}(window));
