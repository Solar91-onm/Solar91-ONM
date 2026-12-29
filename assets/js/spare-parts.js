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
 *
 * A stock operation names its item the way the rest of the portal does -- category, then item,
 * then sub part, then make -- read from the equipment catalogue at the chosen location
 * (/api/inventory/catalogue/for-location). Operations that take stock off a location offer only
 * the sub parts that location actually holds; the rest offer the whole catalogue with the plant's
 * own items first. The server creates and links the stock item behind a sub part on first use, so
 * a sub part is one item whether it was requested or moved.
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
    pending: [],
    operationOpen: false,
    submitting: false,
    notice: "",
    // The Stock Operation form. Every field lives here rather than in the DOM, because choosing a
    // category or an item re-renders the page and would otherwise wipe what was already typed.
    form: blankForm(),
    opItems: [],        // the equipment catalogue as it stands at the chosen location
    opItemsFor: "",     // which location opItems describes
    opLoading: false,
    opError: ""
  };

  var OPERATIONS = ["Stock Receipt", "Material Consumption", "Stock Out",
                    "Material Return", "Stock Adjustment", "Stock Transfer"];
  // Operations that take stock off a location. Only what is actually there can be taken out of it.
  var TAKES_OUT = ["Material Consumption", "Stock Out", "Stock Transfer"];

  function blankForm() {
    return {
      operation: "Stock Receipt",
      location_id: "",
      category: "",
      equipment: "",
      item_id: "",
      make: "",
      quantity: "",
      counted_quantity: "",
      condition: "",
      destination_location_id: "",
      reason: "",
      remarks: ""
    };
  }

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

  function takesOut(operation) {
    return TAKES_OUT.indexOf(operation) !== -1;
  }

  /** The catalogue rows this operation may name at the chosen location. */
  function pickable() {
    if (!takesOut(state.form.operation)) return state.opItems;
    return state.opItems.filter(function (row) { return Number(row.available) > 0; });
  }

  /** Distinct values of one field, in catalogue order, with the plant's own items first. */
  function distinct(rows, field) {
    var seen = Object.create(null);
    var mine = [];
    var rest = [];
    rows.forEach(function (row) {
      var value = row[field];
      if (!value || seen[value]) return;
      seen[value] = true;
      (row.atPlant === null || row.atPlant === undefined ? rest : mine).push(value);
    });
    return mine.concat(rest);
  }

  function chosenItem() {
    var found = null;
    if (!state.form.item_id) return null;
    state.opItems.forEach(function (row) { if (row.id === state.form.item_id) found = row; });
    return found;
  }

  /** Category > item > sub part > make, read from the catalogue at the chosen location. */
  function itemPickers() {
    var form = state.form;
    var note = function (text, role) {
      return '<p class="ep-sp-pick-note"' + (role ? ' role="' + role + '"' : "") + ">" + esc(text) + "</p>";
    };
    if (!form.location_id) return note("Choose a location to see which items can be picked.");
    if (state.opLoading) return note("Loading the item list…", "status");
    if (state.opError) return note(state.opError, "alert");
    var rows = pickable();
    if (!rows.length) {
      return note(takesOut(form.operation)
        ? "Nothing is in stock at this location, so nothing can be taken out of it."
        : "No equipment items are available to pick.", "status");
    }
    var inCategory = rows.filter(function (r) { return r.category === form.category; });
    var inEquipment = inCategory.filter(function (r) { return r.equipment === form.equipment; });
    // The plant's own sub parts first, so the usual pick is at the top of a long list.
    var parts = inEquipment.slice().sort(function (a, b) {
      var am = a.atPlant === null || a.atPlant === undefined ? 1 : 0;
      var bm = b.atPlant === null || b.atPlant === undefined ? 1 : 0;
      return am - bm;
    });
    var picked = chosenItem();
    var makes = picked ? (picked.makes || []) : [];

    var html =
      '<label>Category<select name="category" required><option value="">Select category</option>' +
      distinct(rows, "category").map(function (c) { return option(c, c, form.category); }).join("") +
      "</select></label>" +
      '<label>Item<select name="equipment" required' + (form.category ? "" : " disabled") +
      '><option value="">' + (form.category ? "Select item" : "Choose a category first") + "</option>" +
      distinct(inCategory, "equipment").map(function (e) { return option(e, e, form.equipment); }).join("") +
      "</select></label>" +
      '<label>Sub part<select name="item_id" required' + (form.equipment ? "" : " disabled") +
      '><option value="">' + (form.equipment ? "Select sub part" : "Choose an item first") + "</option>" +
      parts.map(function (row) {
        var label = row.specification +
          (row.atPlant === null || row.atPlant === undefined ? "" : " · at this plant: " + row.atPlant);
        return option(row.id, label, form.item_id);
      }).join("") + "</select></label>";

    if (picked) {
      // A sub part the catalogue lists no makes for gets no Make field: there is nothing to pick.
      if (makes.length) {
        html += '<label>Make<select name="make"><option value="">Not recorded</option>' +
          makes.map(function (m) { return option(m, m, form.make); }).join("") + "</select></label>";
      }
      html += '<p class="ep-sp-pick-detail">' +
        "Unit: <b>" + esc(picked.unit || "Nos") + "</b> · At this location: <b>" +
        esc(picked.available) + "</b>" +
        (picked.atPlant === null || picked.atPlant === undefined
          ? ""
          : " · Recorded at this plant: <b>" + esc(picked.atPlant) + "</b>" +
            (picked.plantMake ? " (" + esc(picked.plantMake) + ")" : "")) +
        "</p>";
    }
    return html;
  }

  /** The fields one operation needs and the others must not carry. */
  function operationFields() {
    var form = state.form;
    if (form.operation === "Stock Transfer") {
      return '<label>Send to<select name="destination_location_id" required>' +
        '<option value="">Select destination</option>' +
        state.locations.filter(function (loc) { return loc.id !== form.location_id; })
          .map(function (loc) { return option(loc.id, locationLabel(loc), form.destination_location_id); })
          .join("") + "</select></label>";
    }
    if (form.operation === "Stock Adjustment") {
      return '<label>Counted quantity<input name="counted_quantity" type="number" min="0" step="0.001" ' +
        'required value="' + esc(form.counted_quantity) + '"></label>';
    }
    if (form.operation === "Material Return") {
      return '<label>Condition<select name="condition" required><option value="">Select condition</option>' +
        ["Usable", "Damaged", "Unusable"].map(function (c) { return option(c, c, form.condition); }).join("") +
        "</select></label>";
    }
    return "";
  }

  function operations() {
    var canSubmit = api() && api().can && api().can("inventory.submit");
    var canApprove = api() && api().can && api().can("inventory.approve");
    var form = state.form;
    var locationOptions = state.locations.map(function (loc) {
      return option(loc.id, locationLabel(loc), form.location_id);
    }).join("");
    var actionBar = canSubmit
      ? '<button type="button" class="ep-btn ep-btn--primary" data-sp-action="open-operation">New Stock Operation</button>'
      : "";
    var pending = canApprove && state.pending.length
      ? '<div class="ep-sp-approvals"><h2>Pending Inventory Approvals</h2><div class="ep-table-wrap"><table class="ep-table"><thead><tr><th>Transaction</th><th>Plant / Location</th><th>Operation</th><th>Item</th><th>Quantity</th><th>Requested By</th><th>Status</th><th>Actions</th></tr></thead><tbody>' +
        state.pending.map(function (txn) {
          return "<tr><td>" + esc(txn.txn_no) + "</td><td>" + esc(txn.location_name) +
            "</td><td>" + esc(txn.operation) + "</td><td>" + esc(txn.item_name) +
            (txn.make ? " · " + esc(txn.make) : "") +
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
        OPERATIONS.map(function (op) { return option(op, op, form.operation); }).join("") +
        "</select></label>" +
        '<label>Location<select name="location_id" required><option value="">Select location</option>' + locationOptions + '</select></label>' +
        itemPickers() +
        operationFields() +
        '<label>Quantity<input name="quantity" type="number" min="0.001" step="0.001" required value="' +
        esc(form.quantity) + '"></label>' +
        '<label>Reason<textarea name="reason" maxlength="4000" rows="3" required>' + esc(form.reason) + "</textarea></label>" +
        '<label>Remarks<input name="remarks" maxlength="4000" value="' + esc(form.remarks) + '"></label>' +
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
      canApprove
        ? api().request("/api/inventory/transactions?pending_only=true&limit=100").catch(function () { return { items: [] }; })
        : Promise.resolve({ items: [] })
    ]).then(function (results) {
      state.locations = results[0] || [];
      state.categories = results[1] || [];
      state.pending = results[2].items || [];
      // One location means no choice to make: pin it so the request is explicit.
      if (state.locations.length === 1) {
        state.locationId = state.locations[0].id;
        state.form.location_id = state.locations[0].id;
      }
    });
  }

  /**
   * What one location can pick, and what it already holds. Read per location rather than once,
   * because the available figures are the location's own and decide what may be taken out of it.
   */
  function loadOperationItems() {
    var locationId = state.form.location_id;
    if (!locationId) {
      state.opItems = [];
      state.opItemsFor = "";
      state.opError = "";
      return Promise.resolve();
    }
    if (state.opItemsFor === locationId || state.opLoading) return Promise.resolve();
    state.opLoading = true;
    state.opError = "";
    render();
    return api().request("/api/inventory/catalogue/for-location?location_id=" +
      encodeURIComponent(locationId)).then(function (body) {
        state.opItems = (body && body.items) || [];
        state.opItemsFor = locationId;
      }).catch(function (err) {
        state.opItems = [];
        state.opItemsFor = "";
        state.opError = (err && err.message) || "The item list could not be loaded.";
      }).then(function () {
        state.opLoading = false;
        render();
      });
  }

  /** Keep the picked sub part honest after the operation or a parent choice changes. */
  function pruneChoice() {
    var form = state.form;
    var still = pickable().some(function (row) {
      return row.id === form.item_id && row.category === form.category && row.equipment === form.equipment;
    });
    if (!still) {
      form.item_id = "";
      form.make = "";
    }
  }

  /** Read one operation-form field into state. Returns true when the form must be redrawn. */
  function setFormField(name, value) {
    var form = state.form;
    if (!(name in form)) return false;
    form[name] = value;
    if (name === "location_id") {
      form.category = "";
      form.equipment = "";
      form.item_id = "";
      form.make = "";
      form.destination_location_id = "";
      state.opItemsFor = "";
      loadOperationItems();
      return true;
    }
    if (name === "operation") {
      pruneChoice();
      return true;
    }
    if (name === "category") {
      form.equipment = "";
      pruneChoice();
      return true;
    }
    if (name === "equipment") {
      pruneChoice();
      return true;
    }
    if (name === "item_id") {
      // Offer the make this plant is recorded as holding, when the sub part lists it.
      var picked = chosenItem();
      var recorded = picked && picked.plantMake;
      form.make = recorded && (picked.makes || []).indexOf(recorded) !== -1 ? recorded : "";
      return true;
    }
    return false;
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
          loadOperationItems();
          return;
        }
        if (action === "close-operation") {
          state.operationOpen = false;
          state.form = blankForm();
          if (state.locations.length === 1) state.form.location_id = state.locations[0].id;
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
    // The operation form keeps its values in state, so a re-render after each choice does not
    // throw away what has already been filled in.
    element.addEventListener("change", function (event) {
      var field = event.target;
      if (!field || !field.name || !field.closest("[data-sp-operation-form]")) return;
      if (setFormField(field.name, field.value)) render();
    });
    element.addEventListener("input", function (event) {
      var field = event.target;
      if (!field || !field.name || !field.closest("[data-sp-operation-form]")) return;
      if (field.tagName === "SELECT") return;
      // Typed fields are stored without a redraw, so the caret stays where it is.
      if (field.name in state.form) state.form[field.name] = field.value;
    });
    element.addEventListener("submit", function (event) {
      if (!event.target.matches("[data-sp-operation-form]")) return;
      event.preventDefault();
      var form = state.form;
      var item = chosenItem();
      var quantity = Number(form.quantity);
      if (!item) {
        state.notice = "Choose the category, item and sub part being moved.";
        render();
        return;
      }
      if (!(quantity > 0)) {
        state.notice = "Enter a positive quantity.";
        render();
        return;
      }
      var body = {
        operation: form.operation,
        location_id: form.location_id,
        requirement_item_id: item.id,
        make: form.make || null,
        quantity: String(quantity),
        reason: form.reason,
        remarks: form.remarks || null
      };
      if (form.operation === "Stock Transfer") {
        if (!form.destination_location_id) {
          state.notice = "Choose where the stock is going.";
          render();
          return;
        }
        body.destination_location_id = form.destination_location_id;
      }
      if (form.operation === "Stock Adjustment") {
        if (form.counted_quantity === "" || !(Number(form.counted_quantity) >= 0)) {
          state.notice = "Enter the quantity that was physically counted.";
          render();
          return;
        }
        body.counted_quantity = String(Number(form.counted_quantity));
      }
      if (form.operation === "Material Return") {
        if (!form.condition) {
          state.notice = "Record the condition of the returned material.";
          render();
          return;
        }
        body.condition = form.condition;
      }
      state.submitting = true;
      render();
      api().request("/api/inventory/transactions", { method: "POST", body: body }).then(function () {
        state.submitting = false;
        state.operationOpen = false;
        state.form = blankForm();
        if (state.locations.length === 1) state.form.location_id = state.locations[0].id;
        // The balances this form reads are now one operation out of date.
        state.opItemsFor = "";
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
