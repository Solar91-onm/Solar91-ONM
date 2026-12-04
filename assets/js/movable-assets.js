
(function (global) {
  "use strict";

  var data = global.Solar91PortalData;
  var fmt = global.Solar91PortalFormat;

  var state = { rows: [], parts: [], units: {}, pendingChanges: [] };   // units[siteCode][part] = number
  var mode = { kind: "all", siteCode: null };
  var ui = { search: "", spv: "__all", district: "__all", part: "__all", sort: "name" };
  var searchTimer = null;
  var busy = false;

  function api() { return global.Solar91PortalAPI; }
  function canEdit() { return !!(api() && api().can("plants.manage")); }
  function currentRole() {
    var user = api() && api().currentUser ? api().currentUser() : null;
    return user && user.role;
  }
  function canEditPlant() {
    return canEdit() || (mode.kind === "single" && currentRole() === "Site Engineer");
  }

  // --- Data -----------------------------------------------------------
  function load() {
    var url = "/api/movable-assets" +
      (mode.kind === "single" ? "?site_code=" + encodeURIComponent(mode.siteCode) : "");
    return Promise.all([data.fetchPortfolio(), api().request(url)]).then(function (res) {
      state.rows = res[0].rows || [];
      state.parts = (res[1] && res[1].parts) || [];
      state.pendingChanges = (res[1] && res[1].pendingChanges) || [];
      state.units = {};
      ((res[1] && res[1].records) || []).forEach(function (r) {
        (state.units[r.siteCode] = state.units[r.siteCode] || {})[r.part] = r.units;
      });
    });
  }

  function unitsOf(siteCode, part) {
    var byPlant = state.units[siteCode];
    return byPlant && typeof byPlant[part] === "number" ? byPlant[part] : null;
  }

  function total(siteCode, parts) {
    return parts.reduce(function (sum, part) { return sum + (unitsOf(siteCode, part) || 0); }, 0);
  }

  function shownParts() {
    return ui.part !== "__all" && state.parts.indexOf(ui.part) !== -1 ? [ui.part] : state.parts;
  }

  function visibleRows() {
    if (mode.kind === "single") {
      return state.rows.filter(function (r) { return r.plant.siteCode === mode.siteCode; });
    }
    var term = ui.search.trim().toLowerCase();
    var parts = shownParts();
    var rows = state.rows.filter(function (r) {
      var p = r.plant;
      if (term && [p.siteCode, p.displayCode, p.plantName, p.displayName || "", p.projectCompany || "",
                   p.district || ""].join(" ").toLowerCase().indexOf(term) === -1) return false;
      if (ui.spv !== "__all" && (p.projectCompany || "") !== ui.spv) return false;
      if (ui.district !== "__all" && (p.district || "") !== ui.district) return false;
      return true;
    });
    rows.sort(function (a, b) {
      if (ui.sort === "code") return a.plant.siteCode.localeCompare(b.plant.siteCode);
      if (ui.sort === "total") return total(b.plant.siteCode, parts) - total(a.plant.siteCode, parts);
      return (a.plant.displayName || a.plant.plantName).localeCompare(b.plant.displayName || b.plant.plantName);
    });
    return rows;
  }

  // --- Rendering ------------------------------------------------------
  function opts(list, selected, label) {
    return list.map(function (v) {
      return '<option value="' + fmt.escape(v) + '"' + (selected === v ? " selected" : "") + ">" +
        fmt.escape(label ? label(v) : v) + "</option>";
    }).join("");
  }

  function toolbarHTML() {
    var spvs = [], seenSpv = {}, districts = [], seenDist = {};
    state.rows.forEach(function (r) {
      var s = r.plant.projectCompany || "", d = r.plant.district || "";
      if (s && !seenSpv[s]) { seenSpv[s] = 1; spvs.push(s); }
      if (d && !seenDist[d]) { seenDist[d] = 1; districts.push(d); }
    });
    spvs.sort(function (a, b) {
      return parseInt((a.match(/\d+/) || ["0"])[0], 10) - parseInt((b.match(/\d+/) || ["0"])[0], 10);
    });
    districts.sort();
    return '<div class="ep-pt__toolbar">' +
      '<div class="ep-pt__search">' +
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>' +
        '<input type="text" placeholder="Search plant code, name, project, district..." data-ma-search value="' +
          fmt.escape(ui.search) + '" autocomplete="off" /></div>' +
      '<select class="ep-pt__select" data-ma-filter="spv" aria-label="Filter by SPV or project">' +
        '<option value="__all">All SPV</option>' +
        opts(spvs, ui.spv, function (v) {
          var row = state.rows.find(function (r) { return r.plant.projectCompany === v; });
          return (row && row.plant.projectCompanyShort) || v;
        }) + "</select>" +
      '<select class="ep-pt__select" data-ma-filter="district" aria-label="Filter by district">' +
        '<option value="__all">All districts</option>' + opts(districts, ui.district) + "</select>" +
      '<select class="ep-pt__select" data-ma-filter="part" aria-label="Show one part">' +
        '<option value="__all">All parts</option>' + opts(state.parts, ui.part) + "</select>" +
      '<select class="ep-pt__select" data-ma-filter="sort" aria-label="Sort rows">' +
        '<option value="name"' + (ui.sort === "name" ? " selected" : "") + ">Sort: name</option>" +
        '<option value="code"' + (ui.sort === "code" ? " selected" : "") + ">Sort: plant code</option>" +
        '<option value="total"' + (ui.sort === "total" ? " selected" : "") + ">Sort: total units</option>" +
      "</select></div>";
  }

  // Read-only: the number, or a dash when the plant has no record for this part.
  // Units are changed from the Edit column's dialog, never inline.
  function cellHTML(siteCode, part) {
    var value = unitsOf(siteCode, part);
    return '<td class="num mono">' + (value === null ? '<span class="ep-pt__dash">\u2014</span>' : fmt.formatNumber(value)) + "</td>";
  }

  function pendingEditHTML(siteCode) {
    var edit = state.pendingChanges.find(function (item) { return item.siteCode === siteCode; });
    if (!edit) return "";
    var changes = (edit.changes || []).map(function (item) {
      var previous = item.from === null || item.from === undefined ? "\u2014" : fmt.formatNumber(item.from);
      return '<li><strong>' + fmt.escape(item.part) + "</strong>: " + previous +
        " \u2192 " + fmt.formatNumber(item.to) + "</li>";
    }).join("");
    return '<section class="ep-ma__approval" aria-label="Movable Assets edit approval">' +
      '<div><strong>Movable Assets changes \u00b7 Pending approval</strong>' +
        '<p>Submitted by ' + fmt.escape(edit.submittedBy || "Site Engineer") +
          (edit.canReview ? ". Review and approve or reject these quantities." :
            ". Current saved counts remain unchanged until approval.") + "</p></div>" +
      '<ul>' + changes + "</ul>" +
      (edit.canReview
        ? '<label>Review note (required to reject)<textarea data-ma-review-reason maxlength="4000" rows="2"></textarea></label>' +
          '<div class="ep-ma__approval-actions"><button type="button" data-ma-review="' + fmt.escape(edit.id) +
            '" data-decision="approve">Approve changes</button><button type="button" data-ma-review="' +
            fmt.escape(edit.id) + '" data-decision="reject">Reject</button></div>'
        : "") +
    "</section>";
  }

  function render(container, keepScroll) {
    var oldScroll = keepScroll ? container.querySelector(".ep-ma__scroll") : null;
    var keepLeft = oldScroll ? oldScroll.scrollLeft : 0, keepTop = oldScroll ? oldScroll.scrollTop : 0;
    var rows = visibleRows();
    var single = mode.kind === "single";
    var parts = shownParts();
    var plant = single && rows[0] ? rows[0].plant : null;
    var editor = canEdit();
    var plantEditor = canEditPlant();
    var showTotal = !single;          // the per-plant view has no Total column
    var colCount = rows.length + 1 + (showTotal ? 1 : 0);   // part name + one column per plant (+ total)

    var editIcon = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"></path><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"></path></svg>';

    // Plants run across the top (one column each); parts run down the side (one row each).
    var head = '<th>Part</th>' + rows.map(function (entry) {
      var p = entry.plant;
      return '<th class="num ep-ma__th" title="' + fmt.escape(p.displayName || p.plantName) + '">' +
        '<span class="ep-pt__code">' + fmt.escape(p.siteCode) + "</span>" +
        '<span class="ep-ma__plantname">' + fmt.escape(p.displayName || p.plantName) + "</span>" +
        (plantEditor ? '<button class="ep-pt__edit" type="button" data-ma-edit="' + fmt.escape(p.siteCode) +
          '" aria-label="Edit movable assets of ' + fmt.escape(p.siteCode) + '">' + editIcon + "Edit</button>" : "") +
        "</th>";
    }).join("") + (showTotal ? '<th class="num">Total</th>' : "");

    var colgroup = '<colgroup><col class="ep-ma__col-code">' +
      (rows.length ? '<col class="ep-ma__col-part" span="' + rows.length + '">' : "") +
      (showTotal ? '<col class="ep-ma__col-total">' : "") + "</colgroup>";

    var body = parts.map(function (part) {
      var sum = 0;
      var cells = rows.map(function (entry) {
        sum += unitsOf(entry.plant.siteCode, part) || 0;
        return cellHTML(entry.plant.siteCode, part);
      }).join("");
      return "<tr>" +
        '<td class="ep-pt__codecell"><span class="ep-ma__part" title="' + fmt.escape(part) + '">' + fmt.escape(part) + "</span>" +
          (editor ? '<button type="button" class="ep-ma__remove" data-ma-remove="' + state.parts.indexOf(part) +
            '" aria-label="Remove part ' + fmt.escape(part) + '" title="Remove this part">&times;</button>' : "") + "</td>" +
        cells + (showTotal ? '<td class="num mono">' + fmt.formatNumber(sum) + "</td>" : "") + "</tr>";
    }).join("");

    var grand = 0;
    var foot = rows.length && parts.length ? "<tfoot><tr><th>Total</th>" + rows.map(function (entry) {
      var t = total(entry.plant.siteCode, parts); grand += t;
      return '<td class="num mono">' + fmt.formatNumber(t) + "</td>";
    }).join("") + (showTotal ? '<td class="num mono">' + fmt.formatNumber(grand) + "</td>" : "") + "</tr></tfoot>" : "";

    var empty = !parts.length
      ? (editor ? 'No parts yet. Use "Add part" to create the first row.' : "No movable assets have been added yet.")
      : (single ? "This plant was not found, or it is outside your assigned scope." : "No plants match these filters.");

    container.innerHTML = '<div class="ep-pt">' +
      '<div class="ep-pt__head">' +
        (single && plant ? '<h1 class="ep-pt__title">' + fmt.escape(plant.displayName || plant.plantName) + "</h1>" : "") +
        '<p class="ep-pt__sub">' + (single ? (plant ? fmt.escape(plant.siteCode) + " · " + fmt.escape(plant.district || "") : "")
          : state.rows.length + " plants · " + state.parts.length + " parts") + "</p></div>" +
      pendingEditHTML(single && plant ? plant.siteCode : "") +
      '<div class="ep-pt__card">' + (single ? "" : toolbarHTML()) +
        '<div class="ep-pt__meta"><span class="ep-pt__count">' +
          (single ? "This plant" : (rows.length === state.rows.length ? "All " + state.rows.length + " plants"
            : rows.length + " of " + state.rows.length + " plants")) + "</span>" +
          '<span class="ep-pt__spacer"></span>' +
          '<span class="ep-ma__status" data-ma-status role="status" aria-live="polite"></span>' +
          (editor ? '<button class="ep-pt__export" type="button" data-ma-add>+ Add part</button>' : "") +
          (single ? "" : '<button class="ep-pt__export" type="button" data-ma-export="csv">CSV</button>' +
            '<button class="ep-pt__export" type="button" data-ma-export="excel">Excel</button>') +
        "</div>" +
        '<div class="ep-pt__table-wrap"><div class="ep-pt__scroll ep-ma__scroll" tabindex="0" role="region" aria-label="Movable assets table">' +
          '<table class="ep-pt__table ep-ma__table' + (single ? " ep-ma__table--single" : "") +
            '" style="--ma-n:' + rows.length + '">' + colgroup + "<thead><tr>" + head + "</tr></thead><tbody>" +
          (rows.length && parts.length ? body
            : '<tr><td colspan="' + colCount + '" class="ep-pt__empty">' + empty + "</td></tr>") +
          "</tbody>" + foot + "</table></div></div></div></div>";
    wire(container);
    if (keepScroll) {
      var scroller = container.querySelector(".ep-ma__scroll");
      if (scroller) { scroller.scrollLeft = keepLeft; scroller.scrollTop = keepTop; }
    }
  }

  // --- Actions --------------------------------------------------------
  function setStatus(container, text, isError) {
    var el = container.querySelector("[data-ma-status]");
    if (!el) return;
    el.textContent = text || "";
    el.classList.toggle("is-error", !!isError);
  }

  function reload(container) {
    return load().then(function () { if (container.isConnected) render(container); });
  }

  // Edit dialog: every part for one plant, saved together in one request.
  function openEditor(container, siteCode, trigger) {
    var entry = state.rows.filter(function (r) { return r.plant.siteCode === siteCode; })[0];
    if (!entry || !state.parts.length) return;
    var plant = entry.plant;
    var overlay = document.createElement("div");
    overlay.className = "ep-pd__overlay";
    overlay.innerHTML =
      '<form class="ep-pd__modal ep-ma__modal" role="dialog" aria-modal="true" aria-labelledby="ma-edit-title" novalidate>' +
        '<header class="ep-pd__modal-head"><div>' +
          '<h2 id="ma-edit-title">Edit ' + fmt.escape(plant.displayName || plant.plantName) + " \u00b7 Movable Assets</h2>" +
          '<p class="ep-pd__mono">' + fmt.escape(plant.siteCode) + "</p></div>" +
          '<button class="ep-pd__x" type="button" data-ma-close aria-label="Close">\u00d7</button></header>' +
        '<div class="ep-ma__modal-tools"><input type="search" class="ep-ma__modal-filter" data-ma-modal-filter ' +
          'placeholder="Filter parts..." autocomplete="off" aria-label="Filter parts" /></div>' +
        '<div class="ep-ma__modal-body">' + state.parts.map(function (part, i) {
          var v = unitsOf(siteCode, part);
          return '<label class="ep-pd__field" data-ma-name="' + fmt.escape(part.toLowerCase()) + '"><span>' + fmt.escape(part) + "</span>" +
            '<input type="number" min="0" max="1000000" step="1" inputmode="numeric" data-ma-input="' + i + '" value="' +
            (v === null ? "" : v) + '" placeholder="\u2014" /></label>';
        }).join("") + "</div>" +
        '<p class="ep-pd__form-error" role="alert"></p>' +
        '<footer class="ep-pd__modal-foot">' +
          '<button class="ep-pd__btn" type="button" data-ma-close>Cancel</button>' +
          '<button class="ep-pd__btn ep-pd__btn--primary" type="submit">Save changes</button></footer>' +
      "</form>";
    document.body.appendChild(overlay);

    var form = overlay.querySelector("form");
    var errorEl = overlay.querySelector(".ep-pd__form-error");
    var saving = false;

    function close() {
      if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
      document.removeEventListener("keydown", onKey);
      if (trigger && trigger.isConnected) trigger.focus();
    }
    function onKey(ev) { if (ev.key === "Escape" && !saving) close(); }
    document.addEventListener("keydown", onKey);
    overlay.addEventListener("click", function (ev) {
      if (saving) return;
      if (ev.target === overlay || ev.target.closest("[data-ma-close]")) close();
    });

    var filter = overlay.querySelector("[data-ma-modal-filter]");
    filter.addEventListener("input", function () {
      var term = filter.value.trim().toLowerCase();
      overlay.querySelectorAll("[data-ma-name]").forEach(function (label) {
        label.hidden = !!term && label.getAttribute("data-ma-name").indexOf(term) === -1;
      });
    });

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (saving) return;               // no double submissions
      errorEl.textContent = "";
      var items = [];
      var inputs = form.querySelectorAll("[data-ma-input]");
      for (var k = 0; k < inputs.length; k++) {
        var part = state.parts[Number(inputs[k].getAttribute("data-ma-input"))];
        var raw = inputs[k].value.trim();
        var previous = unitsOf(siteCode, part);
        if (raw === "") {
          if (previous === null) continue;           // never set, still not set
          errorEl.textContent = part + ": enter a whole number from 0 to 1,000,000.";
          inputs[k].focus();
          return;
        }
        if (!/^\d+$/.test(raw) || Number(raw) > 1000000) {
          errorEl.textContent = part + ": enter a whole number from 0 to 1,000,000.";
          inputs[k].focus();
          return;
        }
        if (Number(raw) !== previous) items.push({ part: part, units: Number(raw) });   // only what changed
      }
      if (!items.length) { close(); return; }

      saving = true;
      var submit = form.querySelector('[type="submit"]');
      submit.disabled = true;
      submit.textContent = "Saving\u2026";
      api().request("/api/movable-assets/plant", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ site_code: siteCode, items: items })
      }).then(function (result) {
        if (result && result.status === "Pending") {
          saving = false;
          close();
          return reload(container).then(function () {
            setStatus(container, "Changes submitted for Assignee or O&M Head approval. Saved counts have not changed.");
          });
        }
        var byPlant = (state.units[siteCode] = state.units[siteCode] || {});
        items.forEach(function (it) { byPlant[it.part] = it.units; });
        saving = false;
        close();
        if (container.isConnected) {
          render(container, true);
          setStatus(container, items.length === 1 ? "Saved 1 change." : "Saved " + items.length + " changes.");
        }
      }).catch(function (err) {
        saving = false;
        submit.disabled = false;
        submit.textContent = "Save changes";
        errorEl.textContent = "Not saved. " + (err && err.message ? err.message : "Please retry.");
      });
    });

    var first = form.querySelector("[data-ma-input]");
    if (first) first.focus();
  }

  function reviewEdit(container, id, decision) {
    if (busy) return;
    var reason = "";
    if (decision === "approve" && !global.confirm("Approve and apply these Movable Assets quantity changes?")) return;
    if (decision === "reject") {
      var field = container.querySelector("[data-ma-review-reason]");
      reason = field ? field.value.trim() : "";
      if (!reason) {
        setStatus(container, "Enter a reason before rejecting this edit.", true);
        if (field) field.focus();
        return;
      }
    }
    busy = true;
    setStatus(container, decision === "approve" ? "Approving changes…" : "Rejecting changes…");
    api().request("/api/movable-assets/plant-edits/" + encodeURIComponent(id) + "/review", {
      method: "POST",
      body: { decision: decision, reason: reason || null }
    }).then(function (result) {
      busy = false;
      return reload(container).then(function () {
        setStatus(container, "Movable Assets edit " + result.status.toLowerCase() + ".");
      });
    }).catch(function (err) {
      busy = false;
      setStatus(container, "Could not review edit: " + (err && err.message ? err.message : "try again"), true);
    });
  }

  function addPart(container) {
    if (busy) return;
    var name = global.prompt("Part name (for example: Ladder, Multimeter, Laptop):");
    if (name === null) return;
    name = name.replace(/\s+/g, " ").trim();
    if (!name) return;
    busy = true;
    setStatus(container, "Adding…");
    api().request("/api/movable-assets/parts", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ part: name })
    }).then(function () { return reload(container); })
      .then(function () { setStatus(container, "Part added. Enter the units for each plant."); })
      .catch(function (err) { setStatus(container, "Could not add: " + (err && err.message ? err.message : "try again"), true); })
      .then(function () { busy = false; });
  }

  function removePart(container, index) {
    var part = state.parts[index];
    if (busy || !part) return;
    if (!global.confirm('Remove the part "' + part + '" and its unit counts for every plant you can access?')) return;
    busy = true;
    api().request("/api/movable-assets/parts?part=" + encodeURIComponent(part), { method: "DELETE" })
      .then(function () { if (ui.part === part) ui.part = "__all"; return reload(container); })
      .catch(function (err) { setStatus(container, "Could not remove: " + (err && err.message ? err.message : "try again"), true); })
      .then(function () { busy = false; });
  }

  // --- Export ---------------------------------------------------------
  function exportRows() {
    var parts = shownParts();
    var rows = visibleRows().map(function (entry) {
      var p = entry.plant;
      return [p.siteCode, p.displayName || p.plantName].concat(parts.map(function (part) {
        var v = unitsOf(p.siteCode, part); return v === null ? "" : v;
      }), [total(p.siteCode, parts)]);
    });
    return [["Plant Code", "Plant Name"].concat(parts, ["Total"])].concat(rows);
  }

  function download(filename, mime, text) {
    var blob = new Blob(["﻿" + text], { type: mime });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url; a.download = filename;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 0);
  }

  function exportFile(kind) {
    var table = exportRows();
    if (kind === "csv") {
      download("solar91-movable-assets.csv", "text/csv;charset=utf-8;", table.map(function (row) {
        return row.map(function (cell) {
          var s = fmt.csvText(cell);
          return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
        }).join(",");
      }).join("\r\n"));
      return;
    }
    download("solar91-movable-assets.xls", "application/vnd.ms-excel;charset=utf-8;",
      '<html><head><meta charset="utf-8"></head><body><table border="1">' + table.map(function (row, i) {
        var tag = i === 0 ? "th" : "td";
        return "<tr>" + row.map(function (c) { return "<" + tag + ">" + fmt.escape(fmt.csvText(c)) + "</" + tag + ">"; }).join("") + "</tr>";
      }).join("") + "</table></body></html>");
  }

  // --- Wiring ---------------------------------------------------------
  function wire(container) {
    var search = container.querySelector("[data-ma-search]");
    if (search) search.addEventListener("input", function () {
      ui.search = search.value;
      var pos = search.selectionStart;
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(function () {
        searchTimer = null;
        if (!container.isConnected) return;
        render(container);
        var again = container.querySelector("[data-ma-search]");
        if (again) { again.focus(); try { again.setSelectionRange(pos, pos); } catch (_) {} }
      }, 120);
    });
    container.querySelectorAll("[data-ma-filter]").forEach(function (sel) {
      sel.addEventListener("change", function () { ui[sel.getAttribute("data-ma-filter")] = sel.value; render(container); });
    });
    container.querySelectorAll("[data-ma-export]").forEach(function (btn) {
      btn.addEventListener("click", function () { exportFile(btn.getAttribute("data-ma-export")); });
    });
    container.querySelectorAll("[data-ma-edit]").forEach(function (btn) {
      btn.addEventListener("click", function () { openEditor(container, btn.getAttribute("data-ma-edit"), btn); });
    });
    var add = container.querySelector("[data-ma-add]");
    if (add) add.addEventListener("click", function () { addPart(container); });
    container.querySelectorAll("[data-ma-remove]").forEach(function (btn) {
      btn.addEventListener("click", function () { removePart(container, Number(btn.getAttribute("data-ma-remove"))); });
    });
    container.querySelectorAll("[data-ma-review]").forEach(function (btn) {
      btn.disabled = busy;
      btn.addEventListener("click", function () {
        reviewEdit(container, btn.getAttribute("data-ma-review"), btn.getAttribute("data-decision"));
      });
    });
  }

  // --- Public entry point ---------------------------------------------
  function show(container, opts) {
    if (!container) return;
    mode = { kind: (opts && opts.siteCode) ? "single" : "all", siteCode: opts ? opts.siteCode : null };
    container.innerHTML = '<div class="ep-pt__loading">Loading movable assets…</div>';
    load().then(function () {
      if (container.isConnected) render(container);
    }).catch(function (err) {
      container.innerHTML = '<div class="ep-pt__error">Could not load movable assets. ' +
        fmt.escape(err && err.message ? err.message : "") + "</div>";
    });
  }

  global.Solar91PortalMovableAssets = { show: show };
}(window));