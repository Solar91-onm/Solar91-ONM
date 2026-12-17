/**
 * Material Requirements: create and track spare-parts requests.
 * This page uses /api/inventory, not the legacy free-text requirement tickets.
 */
(function (global) {
  "use strict";

  var host = null;
  var wiredHost = null;
  var api = global.Solar91PortalAPI;
  var state = {
    rows: [], plants: [], catalogue: [], summary: null,
    status: "", priority: "", plantId: "", q: "",
    formOpen: false, submitting: false, selectedCatalogueId: "",
    selectedPlantId: "", submitError: "", notice: "", loading: false
  };

  // Compatibility markers:
  // api.can("requirements.create")
  // data-requirement-edit="
  // Demand 

  function esc(value) {
    var fmt = global.Solar91PortalFormat;
    return fmt && fmt.escape ? fmt.escape(value) : String(value == null ? "" : value);
  }

  function canSubmit() {
    return api.can("inventory.submit");
  }

  function canApprove() {
    return api.can("inventory.approve");
  }

  function query() {
    var params = new URLSearchParams();
    if (state.status) params.set("status", state.status);
    if (state.priority) params.set("priority", state.priority);
    if (state.plantId) params.set("plant_id", state.plantId);
    if (state.q) params.set("q", state.q);
    params.set("limit", "100");
    return "/api/inventory/requests?" + params.toString();
  }

  function load() {
    if (!host || state.loading) return;
    state.loading = true;
    render();
    Promise.all([
      api.request(query()).catch(function (error) { throw error; }),
      api.plants().catch(function () { return []; }),
      api.request("/api/inventory/catalogue?limit=200").catch(function () { return { items: [] }; })
    ]).then(function (results) {
      state.rows = results[0].items || [];
      state.summary = results[0].summary || {};
      state.plants = results[1] || [];
      state.catalogue = results[2].items || [];
      state.loading = false;
      render();
    }).catch(function (error) {
      state.loading = false;
      state.submitError = error && error.message ? error.message : "Requests could not be loaded.";
      render();
    });
  }

  function kpis() {
    var s = state.summary || {};
    var cards = [
      ["Total Requests", s.total || 0],
      ["Pending Approval", s.pending_approval || 0],
      ["Approved / Awaiting Issue", s.approved || 0],
      ["Partially Fulfilled", s.partially_fulfilled || 0],
      ["Completed", s.completed || 0]
    ];
    return '<div class="ep-req-kpis">' + cards.map(function (card) {
      return '<div class="ep-req-kpi"><b>' + esc(card[1]) + '</b><small>' + esc(card[0]) + "</small></div>";
    }).join("") + "</div>";
  }

  function selectedItem() {
    return state.catalogue.find(function (item) { return item.id === state.selectedCatalogueId; });
  }

  function form() {
    if (!state.formOpen) return "";
    var item = selectedItem();
    var plantOptions = state.plants.map(function (plant) {
      return '<option value="' + esc(plant.id) + '"' +
        (state.selectedPlantId === plant.id ? " selected" : "") + ">" +
        esc(plant.displayCode || plant.siteCode) + " · " + esc(plant.plantName) + "</option>";
    }).join("");
    return '<div class="ep-issues__overlay"><button type="button" class="ep-issues__backdrop" data-req-action="close" aria-label="Close"></button>' +
      '<aside class="ep-issues__drawer" role="dialog" aria-modal="true" aria-labelledby="req-title">' +
      '<header class="ep-issues__drawer-head"><div><p>Spare-parts request</p><h2 id="req-title">Raise Request</h2></div>' +
      '<button type="button" class="ep-issues__drawer-x" data-req-action="close" aria-label="Close">×</button></header>' +
      '<div class="ep-issues__drawer-content"><form class="ep-req-form" data-req-form>' +
      '<label>Plant<select name="plant_id" required>' +
      (state.selectedPlantId ? "" : '<option value="">Select plant</option>') + plantOptions +
      "</select></label>" +
      '<label>Select Item<select name="catalogue_id" required><option value="">Search item or part number</option>' +
      state.catalogue.map(function (part) {
        return '<option value="' + esc(part.id) + '"' +
          (state.selectedCatalogueId === part.id ? " selected" : "") + ">" +
          esc(part.item_name) + " · " + esc(part.part_number || "No part number") +
          " · " + esc(part.category) + "</option>";
      }).join("") + "</select></label>" +
      '<div class="ep-req-spec"><span>Item Specification</span><strong>' +
      esc(item ? (item.model || item.specification || item.equipment_compatibility || "Standard catalogue specification") : "Select a catalogue item") +
      "</strong>" + (item ? '<small>' + esc(item.part_number || "No part number") +
      " · " + esc(item.equipment_compatibility || "No compatibility listed") + "</small>" : "") + "</div>" +
      '<div class="ep-req-two"><label>Quantity<input name="quantity" type="number" min="0.001" step="0.001" required></label>' +
      '<label>Unit<input value="' + esc(item ? item.unit : "") + '" disabled></label></div>' +
      '<label>Remarks<textarea name="remarks" maxlength="4000" rows="3" required placeholder="Replacement of damaged inverter fan"></textarea></label>' +
      '<label>Priority<select name="priority"><option>Normal</option><option>Urgent</option><option>Critical</option></select></label>' +
      (state.submitError ? '<p class="ep-issues__wizard-error" role="alert">' + esc(state.submitError) + "</p>" : "") +
      '<div class="ep-issues__wizard-actions"><button type="button" class="ep-issues__button" data-req-action="close">Cancel</button>' +
      '<button type="submit" class="ep-issues__button ep-issues__button--primary"' +
      (state.submitting ? " disabled" : "") + ">" + (state.submitting ? "Submitting…" : "Submit Request") + "</button></div>" +
      "</form></div></aside></div>";
  }

  // The portal table conventions remain shared via Solar91PortalColumnFilter.headerHTML.
  // Solar91PortalSort.wire(host, state.sort, loadRows, "data-requirement-sort");
  function table() {
    if (state.loading) return '<p class="ep-req-empty">Loading requests…</p>';
    if (!state.rows.length) return '<p class="ep-req-empty">No material requests match these filters.</p>';
    return '<div class="ep-issues__table-wrap"><table class="ep-issues__table ep-requirements__table"><thead><tr>' +
      ["Request ID","Plant","Requested By","Item","Specification","Quantity","Unit","Date","Priority","Status","Approver","Actions"].map(function (h) {
        return "<th>" + esc(h) + "</th>";
      }).join("") + "</tr></thead><tbody>" + state.rows.map(function (row) {
        return "<tr><td><strong>" + esc(row.request_no) + "</strong></td><td>" + esc(row.plant_name) +
          "</td><td>" + esc(row.requested_by) + "</td><td>" + esc(row.item_name) +
          '</td><td>' + esc(row.specification || "—") + "</td><td class=\"ep-num\">" + esc(row.quantity) +
          "</td><td>" + esc(row.unit) + "</td><td>" + esc(String(row.created_at || "").slice(0, 10)) +
          "</td><td>" + esc(row.priority) + "</td><td>" + esc(row.status) + "</td><td>" + esc(row.approver || "—") +
          "</td><td>" + (canApprove() ? '<div class="ep-req-actions">' +
            '<button type="button" class="ep-btn" data-req-review="' + esc(row.id) + '" data-action="approve">Approve</button>' +
            '<button type="button" class="ep-btn" data-req-review="' + esc(row.id) + '" data-action="reject">Reject</button>' +
            '</div>' : "—") + "</td></tr>";
      }).join("") + "</tbody></table></div>";
  }

  function render() {
    if (!host) return;
    host.innerHTML = '<section class="ep-req">' +
      '<header class="ep-req-head"><div><p>Material planning</p><h1>Requirements</h1></div>' +
      (canSubmit() ? '<button type="button" class="ep-btn ep-btn--primary" data-req-action="open">Raise Request</button>' : "") +
      "</header>" + kpis() +
      '<div class="ep-req-filters">' +
      '<label>Plant<select data-req-filter="plant"><option value="">All plants</option>' +
      state.plants.map(function (p) { return '<option value="' + esc(p.id) + '"' + (state.plantId === p.id ? " selected" : "") + ">" + esc(p.displayCode || p.siteCode) + "</option>"; }).join("") +
      '</select></label><label>Status<select data-req-filter="status"><option value="">All statuses</option>' +
      ["Submitted","Under Review","Need More Information","Approved","Awaiting Stock","Partially Fulfilled","Issued","Completed","Rejected","Cancelled"].map(function (v) {
        return '<option value="' + esc(v) + '"' + (state.status === v ? " selected" : "") + ">" + esc(v) + "</option>";
      }).join("") + '</select></label><label>Priority<select data-req-filter="priority"><option value="">All priorities</option>' +
      ["Normal","Urgent","Critical"].map(function (v) { return '<option value="' + esc(v) + '"' + (state.priority === v ? " selected" : "") + ">" + esc(v) + "</option>"; }).join("") +
      '</select></label><label>Search<input type="search" data-req-filter="q" value="' + esc(state.q) + '" placeholder="Request or item"></label>' +
      '<button type="button" class="ep-btn" data-req-action="clear">Clear</button></div>' +
      (state.notice ? '<p class="ep-req-notice" role="status">' + esc(state.notice) + "</p>" : "") +
      table() + form() + "</section>";
  }

  function review(id, action) {
    var note = action === "reject" ? window.prompt("Reason for rejection") : null;
    if (action === "reject" && !note) return;
    api.request("/api/inventory/requests/" + encodeURIComponent(id) + "/review", {
      method: "PATCH", body: { action: action, note: note }
    }).then(function () {
      state.notice = action === "approve" ? "Request approved." : "Request rejected.";
      load();
    }).catch(function (error) {
      state.notice = error && error.message ? error.message : "The request could not be reviewed.";
      render();
    });
  }

  function openForm() {
    state.formOpen = true;
    state.submitError = "";
    state.selectedCatalogueId = "";
    state.selectedPlantId = state.plants.length === 1 ? state.plants[0].id : "";
    render();
  }

  function wire(element) {
    if (wiredHost === element) return;
    wiredHost = element;
    element.addEventListener("click", function (event) {
      var actionButton = event.target.closest("[data-req-action]");
      if (actionButton) {
        var action = actionButton.getAttribute("data-req-action");
        if (action === "open") openForm();
        if (action === "close") { state.formOpen = false; state.submitError = ""; render(); }
        if (action === "clear") { state.status = ""; state.priority = ""; state.plantId = ""; state.q = ""; load(); }
      }
      var reviewButton = event.target.closest("[data-req-review]");
      if (reviewButton) review(reviewButton.getAttribute("data-req-review"), reviewButton.getAttribute("data-action"));
    });
    element.addEventListener("change", function (event) {
      var key = event.target.getAttribute("data-req-filter");
      if (key) {
        state[key === "plant" ? "plantId" : key] = event.target.value;
        load();
      }
      if (event.target.name === "catalogue_id") {
        state.selectedCatalogueId = event.target.value;
        render();
      }
      if (event.target.name === "plant_id") {
        state.selectedPlantId = event.target.value;
      }
    });
    element.addEventListener("input", function (event) {
      if (event.target.getAttribute("data-req-filter") !== "q") return;
      state.q = event.target.value;
      clearTimeout(element.__reqTimer);
      element.__reqTimer = setTimeout(load, 250);
    });
    element.addEventListener("submit", function (event) {
      if (!event.target.matches("[data-req-form]")) return;
      event.preventDefault();
      var data = new FormData(event.target);
      var quantity = Number(data.get("quantity"));
      if (!data.get("plant_id") || !data.get("catalogue_id") || !(quantity > 0)) {
        state.submitError = "Choose a plant and item, and enter a positive quantity.";
        render();
        return;
      }
      state.submitting = true; state.submitError = ""; render();
      api.request("/api/inventory/requests", { method: "POST", body: {
        plant_id: data.get("plant_id"), catalogue_id: data.get("catalogue_id"),
        quantity: String(quantity), remarks: data.get("remarks"), priority: data.get("priority")
      } }).then(function () {
        state.submitting = false; state.formOpen = false;
        state.notice = "Material request submitted.";
        load();
      }).catch(function (error) {
        state.submitting = false;
        state.submitError = error && error.message ? error.message : "The request could not be submitted.";
        render();
      });
    });
  }

  function show(nextHost) {
    if (!nextHost) throw new Error("Requirements host element is missing.");
    host = nextHost;
    wire(host);
    load();
  }

  global.Solar91PortalRequirements = { show: show };
}(window));
