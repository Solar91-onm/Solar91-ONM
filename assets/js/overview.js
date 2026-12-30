(function (global) {
  "use strict";

  const data = global.Solar91PortalData;
  const fmt = global.Solar91PortalFormat;
  let activityCache = null;
  let rangeRequest = 0;
  let rangeKey = "";
  // Inverters: how many are installed (the saved per-plant unit configuration) and how many
  // have an open site issue against them. Both are read once; the filters narrow them here.
  // One cache per vertical, never shared: the equipment-summary answer is vertical-specific.
  // unitsLoaded / issuesLoaded record that a request was MADE, separately from whether it came
  // back with rows -- an empty answer is a real answer and must not be refetched every open.
  let inverters = { units: [], issues: [], loaded: false, unitsLoaded: false, issuesLoaded: false, unitsRestricted: false };
  let strings   = { units: [], issues: [], loaded: false, unitsLoaded: false, issuesLoaded: false, unitsRestricted: false };
  // Daily generation, read once from /api/portal/generation. The answer carries a per-plant
  // breakdown as well as the portfolio totals, so following filters.plant costs no request.
  let generation = {
    byPlant: {}, avgDaily: null, yesterday: null, coverage: null,
    change: {}, series: [], error: false, loading: false, loaded: false, requestKey: null
  };
  let generationRequest = 0;

  let state = null;      // { allRows, rows, totals, sort }
  const filters = { plant: "__all", health: "__all", company: "__all", district: "__all" };
  // The district dropdown merges values that differ only by case or spacing, so compare them the same way.
  function districtKey(value) { return String(value || "").trim().toLocaleLowerCase(); }
  function districtMatches(plant) {
    return filters.district === "__all" || districtKey(plant.district) === districtKey(filters.district);
  }

  function applyFilters(rows) {
    return rows.filter(({ plant, profile }) => {
      if (filters.plant !== "__all" && plant.siteCode !== filters.plant) return false;
      if (filters.health !== "__all" && profile.derivedCondition !== filters.health) return false;
      if (filters.company !== "__all" && (plant.projectCompany || "") !== filters.company) return false;
      if (!districtMatches(plant)) return false;
      return true;
    });
  }

  function dateValue(value) {
    const parts = String(value || "").split("-").map(Number);
    if (parts.length !== 3 || parts.some((part) => !Number.isInteger(part))) return null;
    return new Date(parts[0], parts[1] - 1, parts[2]);
  }

  function dateString(value) {
    return value.getFullYear() + "-" + String(value.getMonth() + 1).padStart(2, "0") +
      "-" + String(value.getDate()).padStart(2, "0");
  }

  function shiftDate(value, days) {
    const shifted = dateValue(value);
    if (!shifted) return "";
    shifted.setDate(shifted.getDate() + days);
    return dateString(shifted);
  }

  function rangeStatus(message, isError) {
    const status = document.querySelector("[data-overview-range-status]");
    if (!status) return;
    status.textContent = message;
    status.classList.toggle("is-error", !!isError);
  }

  /**
   * The one date control. Records the range on `state`, then refreshes the
   * tiles from it.
   */
  function applyRange(startDate, endDate) {
    if (!state) return;
    // One day is a range whose two ends are the same date, so it takes this same path. The
    // wording follows: "the end date" means nothing to someone who chose a single date.
    const oneDay = startDate && startDate === endDate;
    if (!startDate || !endDate || startDate > endDate) {
      rangeKey = "";
      rangeStatus("Choose a start date on or before the end date.", true);
      return;
    }
    if (endDate > state.businessDate) {
      rangeKey = "";
      rangeStatus(oneDay
        ? "Choose a date up to " + state.businessDate + ": there is nothing recorded after today."
        : "The end date cannot be in the future.", true);
      return;
    }
    state.rangeStart = startDate;
    state.rangeEnd = endDate;
    loadGeneration(false, startDate, endDate);
    loadRange(startDate, endDate);
  }

  function loadRange(startDate, endDate) {
    if (!state) return;
    const requestId = ++rangeRequest;
    const key = startDate + ":" + endDate;
    if (key === rangeKey) {
      return;
    }
    rangeKey = key;
    const forOneDay = startDate === endDate;
    rangeStatus(forOneDay
      ? "Loading operational results for " + startDate + "…"
      : "Loading operational results for " + startDate + " to " + endDate + "…", false);
    data.fetchPortfolioRange(startDate, endDate).then((portfolio) => {
      if (!state || requestId !== rangeRequest) return;
      state.periodRows = portfolio.rows;
      const filtered = applyFilters(state.periodRows);
      state.rows = filtered;
      state.serverTotals = portfolio.totals || {};
      state.totals = computeTotals(filtered);
      state.dataVersion = portfolio.dataVersion || state.dataVersion;
      lastLoadedAt = Date.now();
      // The date control itself already says which dates are on screen; repeating it back
      // added a line without adding a fact. Loading and error states still speak here.
      rangeStatus("", false);
      render();
    }).catch((error) => {
      if (requestId !== rangeRequest) return;
      rangeKey = "";
      rangeStatus("Could not load results for " + (forOneDay ? startDate : "this date range")
        + ": " + error.message, true);
    });
  }

  function loadQuickPeriod(period) {
    if (!state) return;
    const today = state.businessDate;
    const todayDate = dateValue(today);
    if (!todayDate) {
      rangeStatus("The business date is unavailable; reload the page and try again.", true);
      return;
    }
    let startDate = today;
    let endDate = today;
    if (period === "yesterday") {
      startDate = shiftDate(today, -1);
      endDate = startDate;
    } else if (period === "week") {
      startDate = shiftDate(today, -((todayDate.getDay() + 6) % 7));
    } else if (period === "month") {
      startDate = today.slice(0, 8) + "01";
    } else if (period === "last-month") {
      endDate = shiftDate(today.slice(0, 8) + "01", -1);
      startDate = endDate.slice(0, 8) + "01";
    } else if (period === "all") {
      startDate = shiftDate(today, -3650);
    }
    const fromDate = document.querySelector("[data-date-from]");
    const toDate = document.querySelector("[data-date-to]");
    if (fromDate && toDate) {
      fromDate.value = startDate;
      toDate.value = endDate;
    }
    applyRange(startDate, endDate);
  }

  /**
   * The server's totals (including today's counts) describe the whole portfolio, so they apply
   * only while no filter narrows it. A filtered view is added up from its own rows.
   */
  function computeTotals(rows) {
    const own = data.aggregatePortfolio(rows);
    const wholePortfolio = Object.keys(filters).every((key) => filters[key] === "__all");
    return wholePortfolio ? Object.assign(own, state.serverTotals || {}) : own;
  }

  function recomputeAndRender() {
    const filtered = applyFilters(state.periodRows || state.allRows);
    state.rows = filtered;
    state.totals = computeTotals(filtered);
    render();
  }

  const DEFAULT_PERIOD = "month";

  /**
   * Fill the filter dropdowns and wire the controls. Only the first load does this: a later
   * refresh used to append the same options again and add a second listener to every control.
   */
  function populateFilterOptions(allRows, wireControls) {
    if (!wireControls) return;
    // Searchable plant filter combobox
    const plantCombo = document.querySelector("[data-plant-filter-combo]");
    const plantInput = document.querySelector("[data-plant-filter-input]");
    const plantPanel = document.querySelector("[data-plant-filter-panel]");
    const companySel = document.querySelector("[data-filter=\"company\"]");
    const districtSel = document.querySelector("[data-filter=\"district\"]");

    // Picking a plant narrows SPV and district to that plant; "All plants" (or clearing the
    // plant box) puts both back to their defaults.
    function syncLocationFilters(plant) {
      let company = "__all";
      let district = "__all";
      if (plant) {
        if (companySel && plant.projectCompany &&
            Array.from(companySel.options).some((o) => o.value === plant.projectCompany)) {
          company = plant.projectCompany;
        }
        const option = districtSel && plant.district
          ? Array.from(districtSel.options).find((o) => o.value !== "__all" && districtKey(o.value) === districtKey(plant.district))
          : null;
        if (option) district = option.value;
      }
      filters.company = company;
      filters.district = district;
      if (companySel) companySel.value = company;
      if (districtSel) districtSel.value = district;
    }

    function selectPlantFilter(code) {
      const row = code === "__all" ? null : allRows.find(({ plant }) => plant.siteCode === code);
      filters.plant = row ? code : "__all";
      syncLocationFilters(row ? row.plant : null);
      recomputeAndRender();
    }

    if (plantInput && plantPanel) {
      /** The text the box shows for the current selection, or "" when none is chosen. */
      function selectedPlantLabel() {
        if (filters.plant === "__all") return "";
        const row = allRows.find(({ plant }) => plant.siteCode === filters.plant);
        return row ? (row.plant.displayName || row.plant.plantName) : filters.plant;
      }

      function renderPlantOptions(term) {
        const t = (term || "").trim().toLowerCase();
        const matched = allRows.filter(({ plant }) => {
          if (!t) return true;
          return (plant.displayName || plant.plantName).toLowerCase().indexOf(t) !== -1 ||
                 plant.displayCode.toLowerCase().indexOf(t) !== -1 ||
                 plant.siteCode.toLowerCase().indexOf(t) !== -1;
        });
        let html = `<div class="ep-filter-combo__opt ep-filter-combo__opt--all${filters.plant === "__all" ? " is-active" : ""}" data-plant-opt="__all">All plants</div>`;
        html += matched.map(({ plant }) =>
          `<div class="ep-filter-combo__opt${filters.plant === plant.siteCode ? " is-active" : ""}" data-plant-opt="${plant.siteCode}">` +
            `<span>${fmt.escape(plant.displayName || plant.plantName)}</span>` +
            `<span class="ep-filter-combo__opt-code">${plant.displayCode}</span>` +
          `</div>`
        ).join("");
        if (matched.length === 0) html += `<div class="ep-filter-combo__empty">No plants found</div>`;
        plantPanel.innerHTML = html;
      }
      renderPlantOptions("");

      plantCombo.addEventListener("click", (ev) => {
        if (!ev.target.closest(".ep-filter-combo__panel")) {
          plantCombo.classList.add("is-open");
          // The box shows the plant already chosen. That text is a label, not a search anyone
          // typed, so opening the list must not filter by it: doing so left the list holding
          // only the plant you already had, and switching to another meant going through
          // "All plants" first. Selecting the text keeps typing a search, not an edit.
          const typed = plantInput.value.trim();
          const showsSelection = typed !== "" && typed === selectedPlantLabel();
          renderPlantOptions(showsSelection ? "" : typed);
          plantInput.focus();
          if (showsSelection) plantInput.select();
        }
      });
      plantInput.addEventListener("input", () => {
        plantCombo.classList.add("is-open");
        renderPlantOptions(plantInput.value);
        // Backspacing the plant name away means "All plants" again.
        if (!plantInput.value.trim() && filters.plant !== "__all") selectPlantFilter("__all");
      });
      plantPanel.addEventListener("click", (ev) => {
        const opt = ev.target.closest("[data-plant-opt]");
        if (!opt) return;
        const code = opt.getAttribute("data-plant-opt");
        if (code === "__all") {
          plantInput.value = "";
          plantInput.placeholder = "All plants";
        } else {
          const row = allRows.find(({ plant }) => plant.siteCode === code);
          plantInput.value = row ? (row.plant.displayName || row.plant.plantName) : code;
          plantInput.placeholder = "All plants";
        }
        plantCombo.classList.remove("is-open");
        selectPlantFilter(code);
      });
      document.addEventListener("click", (ev) => {
        if (!plantCombo.contains(ev.target)) plantCombo.classList.remove("is-open");
      });
    }

    const companies = new Map();
    const districtsByKey = new Map();
    allRows.forEach(({ plant }) => {
      const company = plant.projectCompany || "";
      if (company && !companies.has(company)) {
        companies.set(company, plant.projectCompanyShort || company);
      }
      const district = (plant.district || "").trim();
      const districtKey = district.toLocaleLowerCase();
      if (district && !districtsByKey.has(districtKey)) districtsByKey.set(districtKey, district);
    });
    if (companySel) {
      Array.from(companies, ([value, label]) => ({ value, label }))
        .sort((a, b) => a.label.localeCompare(b.label, undefined, { numeric: true }))
        .forEach((company) => {
          const option = document.createElement("option");
          option.value = company.value;
          option.textContent = company.label;
          companySel.appendChild(option);
        });
    }
    if (districtSel) {
      Array.from(districtsByKey.values())
        .sort((a, b) => a.localeCompare(b))
        .forEach((district) => {
          const option = document.createElement("option");
          option.value = district;
          option.textContent = district;
          districtSel.appendChild(option);
        });
    }

    document.querySelectorAll("[data-filter]").forEach((sel) => {
      sel.addEventListener("change", (ev) => {
        const filterName = sel.getAttribute("data-filter");
        if (filterName === "date") {
          loadQuickPeriod(ev.target.value);
          return;
        }
        filters[filterName] = ev.target.value;
        recomputeAndRender();
      });
    });

    const fromDate = document.querySelector("[data-date-from]");
    const toDate = document.querySelector("[data-date-to]");
    const onDate = document.querySelector("[data-date-on]");
    const dateToggle = document.querySelector("[data-date-toggle] input");
    const quickView = document.querySelector("[data-date-quick-view]");
    const rangeView = document.querySelector("[data-date-range-view]");
    const rangeInputs = document.querySelector("[data-date-range-inputs]");
    const singleInputs = document.querySelector("[data-date-single-inputs]");
    const modeButtons = Array.from(document.querySelectorAll("[data-date-mode]"));
    const today = state.businessDate;
    const firstOfMonth = today.slice(0, 8) + "01";
    if (fromDate && toDate) {
      fromDate.max = today;
      toDate.max = today;
      fromDate.value = firstOfMonth;
      toDate.value = today;
      [fromDate, toDate].forEach((input) => {
        input.addEventListener("change", () => applyRange(fromDate.value, toDate.value));
      });
    }
    if (onDate) {
      onDate.max = today;
      onDate.value = today;
      // One date is a range of one day: the same `applyRange` the two-date form uses, so a
      // single day goes through the same validation and the same request as any other span.
      onDate.addEventListener("change", () => applyRange(onDate.value, onDate.value));
    }

    /**
     * Switch the custom-date form between a span and one day.
     *
     * `apply` is false while the form is only being revealed or reset, so moving the
     * selector does not fire a request for a period nobody has asked for yet.
     */
    function setDateMode(mode, apply) {
      const single = mode === "single";
      modeButtons.forEach((button) => {
        const active = button.getAttribute("data-date-mode") === mode;
        button.classList.toggle("is-active", active);
        button.setAttribute("aria-pressed", active ? "true" : "false");
      });
      if (rangeInputs) rangeInputs.style.display = single ? "none" : "";
      if (singleInputs) singleInputs.style.display = single ? "" : "none";
      if (!apply) return;
      if (single && onDate) applyRange(onDate.value, onDate.value);
      else if (fromDate && toDate) applyRange(fromDate.value, toDate.value);
    }

    modeButtons.forEach((button) => {
      button.addEventListener("click", () => {
        setDateMode(button.getAttribute("data-date-mode"), true);
      });
    });

    function activeDateMode() {
      const active = modeButtons.find((button) => button.classList.contains("is-active"));
      return active ? active.getAttribute("data-date-mode") : "range";
    }

    if (dateToggle) dateToggle.addEventListener("change", () => {
      const isRange = dateToggle.checked;
      if (quickView) quickView.style.display = isRange ? "none" : "";
      if (rangeView) rangeView.style.display = isRange ? "" : "none";
      if (!isRange) {
        loadQuickPeriod(document.querySelector('[data-filter="date"]').value);
      } else if (activeDateMode() === "single" && onDate) {
        applyRange(onDate.value, onDate.value);
      } else if (fromDate && toDate) {
        applyRange(fromDate.value, toDate.value);
      }
    });
    // The period on screen has just been loaded; reading it again here would be the same
    // request twice on every sign-in.

    // Every signed-in role can open and read this -- only a Site Engineer can actually fill it
    // in and send it (openRelocationForm below renders the rest read-only for anyone else).
    const relocateBtn = document.querySelector("[data-request-relocation]");
    if (relocateBtn) {
      const user = global.Solar91PortalAPI && global.Solar91PortalAPI.currentUser
        ? global.Solar91PortalAPI.currentUser() : null;
      relocateBtn.hidden = !user;
      relocateBtn.addEventListener("click", openRelocationForm);
      wireRelocationForm();
    }

    const reportBtn = document.querySelector("[data-overview-report-btn]");
    if (reportBtn) {
      reportBtn.hidden = !canDownloadDailyReport();
      reportBtn.addEventListener("click", () => downloadDailyReport(reportBtn));
    }
  }

  // ─── Site Engineer plant access request ─────────────────────────────
  // Two things a Site Engineer may need to report, and they are NOT the same request:
  //
  //   transfer -- "I've moved to a new plant."        one destination; confirming grants access
  //                                                   there and WITHDRAWS it at EVERY plant they
  //                                                   hold, carrying the register entry across.
  //   add      -- "I need access to another plant     up to MAX_PLANTS_PER_ACCESS_REQUEST
  //                too."                              destinations, each its own reviewable row;
  //                                                   existing access is kept.
  //
  // An O&M Head or Assignee reviews either from the Site Engineer and Security page. Until a
  // request kind existed, every request was additive, so an engineer who had actually MOVED had
  // no way to say so and ended up holding access to a plant they had left.
  // Destination slots on "I need access to another plant too". Must match
  // MAX_PLANTS_PER_ACCESS_REQUEST in app/relocation/router.py: a slot the server would refuse is
  // a field that can only produce a 422. A transfer always collapses to the first slot.
  const MAX_PLANTS_PER_ACCESS_REQUEST = 3;
  let relocation = {
    open: false, step: "form", kind: "transfer", fromCode: "", toCodes: [], note: "",
    submitting: false, error: null, readOnly: false
  };

  function relocationIsTransfer() { return relocation.kind === "transfer"; }

  function remainingPlantSlots() {
    const user = global.Solar91PortalAPI && global.Solar91PortalAPI.currentUser
      ? global.Solar91PortalAPI.currentUser() : null;
    if (!user || user.role !== "Site Engineer") return null;
    return MAX_PLANTS_PER_ACCESS_REQUEST;
  }
  // Both dropdowns are filled from the whole portfolio (GET .../plant-options), not from the
  // signed-in person's own plant list: a Site Engineer's own plants API only has the plant(s)
  // already assigned to them, which is exactly the wrong list for picking a NEW plant to request
  // access to. Loaded once per page load and cached: the portfolio's plant list does not change
  // while someone is filling this in.
  let relocationPlantOptions = null;
  let relocationPlantOptionsLoading = false;
  let relocationPlantOptionsError = null;
  // The plants this reader actually holds, for the "you will lose access to..." line. A moved
  // engineer gives up ALL of them, so naming only the one they picked in Current plant would
  // understate what they are agreeing to. Read from the portal's own cached plant list, which
  // the sidebar has already loaded, so opening the drawer costs no extra request.
  let relocationOwnPlants = null;

  function relocationHost() { return document.querySelector("[data-relocation-request-host]"); }

  function loadRelocationPlantOptions() {
    if (relocationPlantOptionsLoading || relocationPlantOptions) return;
    relocationPlantOptionsLoading = true;
    relocationPlantOptionsError = null;
    global.Solar91PortalAPI.request("/api/relocation-requests/plant-options").then((rows) => {
      relocationPlantOptionsLoading = false;
      relocationPlantOptions = (rows || []).slice().sort((a, b) =>
        a.site_code.localeCompare(b.site_code, undefined, { numeric: true, sensitivity: "base" }));
      renderRelocationForm();
    }).catch((error) => {
      relocationPlantOptionsLoading = false;
      relocationPlantOptionsError = (error && error.message) || "Could not load the plant list.";
      renderRelocationForm();
    });
    if (relocationOwnPlants === null && typeof global.Solar91PortalAPI.plants === "function") {
      global.Solar91PortalAPI.plants().then((rows) => {
        relocationOwnPlants = (rows || []).map((row) => String(row.siteCode || "").toUpperCase())
          .filter(Boolean).sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
        renderRelocationForm();
      }).catch(() => {
        // Not fatal: the consequence line falls back to the plant they picked.
        relocationOwnPlants = [];
        renderRelocationForm();
      });
    }
  }

  /**
   * Every plant this engineer currently holds, upper-cased, or just the one they chose in
   * Current plant when the list is unavailable. A transfer withdraws all of them.
   */
  function relocationHeldCodes() {
    const picked = String(relocation.fromCode || "").toUpperCase();
    const held = (relocationOwnPlants || []).slice();
    if (!held.length) return picked ? [picked] : [];
    if (picked && held.indexOf(picked) === -1) held.push(picked);
    return held;
  }

  function closeRelocationForm() {
    relocation = {
      open: false, step: "form", kind: "transfer", fromCode: "", toCodes: [], note: "",
      submitting: false, error: null, readOnly: false
    };
    renderRelocationForm();
  }

  function openRelocationForm() {
    // Everyone can open this and see what it asks for; only a Site Engineer can actually fill
    // it in and send it -- everyone else gets the same fields, disabled, with no submit step.
    const user = global.Solar91PortalAPI && global.Solar91PortalAPI.currentUser
      ? global.Solar91PortalAPI.currentUser() : null;
    relocation = {
      // Opens on "I've moved", the case that had no way to be reported at all before this.
      open: true, step: "form", kind: "transfer", fromCode: "", toCodes: [], note: "",
      submitting: false, error: null,
      readOnly: !user || user.role !== "Site Engineer"
    };
    loadRelocationPlantOptions();
    renderRelocationForm();
  }

  /** `excluded` is a site code or a list of them: the plants this dropdown must not offer. */
  function plantSelectOptions(selectedCode, excluded) {
    if (!relocationPlantOptions) {
      return '<option value="">' + (relocationPlantOptionsError ? "Could not load plants" : "Loading plants…") + '</option>';
    }
    const hidden = (Array.isArray(excluded) ? excluded : [excluded])
      .filter(Boolean).map((code) => String(code).toUpperCase());
    const opts = ['<option value="">Select a plant…</option>'];
    relocationPlantOptions.forEach((p) => {
      // The plant already chosen in THIS slot always stays listed, or changing another slot
      // would silently blank this one's selection.
      if (p.site_code !== selectedCode && hidden.includes(String(p.site_code).toUpperCase())) return;
      const label = p.plant_name ? p.plant_name + " (" + p.site_code + ")" : p.site_code;
      opts.push('<option value="' + fmt.escape(p.site_code) + '"' +
        (p.site_code === selectedCode ? " selected" : "") + '>' + fmt.escape(label) + '</option>');
    });
    return opts.join("");
  }

  /**
   * The two things this form can ask for. Worded as the engineer would say them, not as the
   * database stores them: "transfer" and "add" mean nothing to someone standing on a plant.
   */
  function renderRelocationKindChoice(readOnly) {
    const options = [
      { value: "transfer", label: "I\u2019ve moved to a new plant",
        hint: "Your access to every plant you are on now will be removed once this is approved." },
      { value: "add", label: "I need access to another plant too",
        hint: "You keep the plant you are on now and gain the plant(s) you choose." }
    ];
    return '<fieldset class="ep-relocation__kind"' + (readOnly ? " disabled" : "") + '>' +
      '<legend>What has changed?</legend>' +
      options.map((option) => {
        const checked = relocation.kind === option.value;
        return '<label class="ep-relocation__kind-option' + (checked ? " is-on" : "") + '">' +
          '<input type="radio" name="requestKind" value="' + option.value + '"' +
            (checked ? " checked" : "") + '>' +
          '<span class="ep-relocation__kind-label">' + fmt.escape(option.label) + '</span>' +
          '<span class="ep-relocation__kind-hint">' + fmt.escape(option.hint) + '</span>' +
        '</label>';
      }).join("") +
    '</fieldset>';
  }

  /**
   * The destination dropdowns: one on a transfer, MAX_PLANTS_PER_ACCESS_REQUEST on an add, with
   * only the first required. Each slot leaves out the plants the slots ABOVE it already hold and
   * the current plant, so the same plant cannot be asked for twice and the server's duplicate
   * and same-plant checks are never the first time the engineer hears about it.
   */
  function renderRelocationDestinations(transfer, fieldAttr, disabledAttr) {
    const slots = transfer ? 1 : MAX_PLANTS_PER_ACCESS_REQUEST;
    const fields = [];
    for (let index = 0; index < slots; index += 1) {
      const label = transfer ? "Plant you have moved to"
        : index === 0 ? "New plant 1" : "New plant " + (index + 1) + " (optional)";
      // Everything already chosen above this slot, plus the plant being left.
      const taken = relocation.toCodes.slice(0, index).filter(Boolean).concat(
        relocation.fromCode ? [relocation.fromCode] : []);
      fields.push('<label class="ep-issues__wizard-field">' + label +
        '<select name="toCode' + (index + 1) + '"' +
          (index === 0 ? fieldAttr : (disabledAttr ? " disabled" : "")) + '>' +
          plantSelectOptions(relocation.toCodes[index], taken) + '</select></label>');
    }
    return fields.join("");
  }

  function renderRelocationFormFields() {
    const readOnly = relocation.readOnly;
    const loading = !relocationPlantOptions && !relocationPlantOptionsError;
    const fieldAttr = (readOnly || loading ? " disabled" : "") + (readOnly ? "" : " required");
    const transfer = relocationIsTransfer();
    const remaining = remainingPlantSlots();
    // A transfer collapses to ONE destination -- a person cannot be in two places at once, and
    // the server refuses more than one anyway.
    const slotsHint = transfer
      ? '<p class="ep-relocation__hint">Choose the one plant you have moved to. Once an O&amp;M ' +
        'Head approves this, your access to <strong>every plant you are on now</strong> is ' +
        'removed \u2014 ' + fmt.escape(relocationHeldCodes().join(", ") || "all of them") +
        ' \u2014 and your register entry, mobile number and reporting manager included, moves ' +
        'with you.</p>'
      : remaining === null ? "" :
        '<p class="ep-relocation__hint">Select up to ' + remaining +
        ' new plants — only the first is required. Each one is reviewed separately, so some ' +
        'may be approved and others not, and the plant you are on now is kept either way.</p>';
    return '<form data-relocation-form>' +
      renderRelocationKindChoice(readOnly) +
      '<label class="ep-issues__wizard-field">Current plant' +
        '<select name="fromCode"' + fieldAttr + '>' + plantSelectOptions(relocation.fromCode) + '</select></label>' +
      renderRelocationDestinations(transfer, fieldAttr, readOnly || loading) +
      slotsHint +
      '<label class="ep-issues__wizard-field">Note (optional)' +
        '<textarea name="note" maxlength="1000" rows="3" placeholder="Anything the reviewer should know"' +
        (readOnly ? " disabled" : "") + '>' + fmt.escape(relocation.note) + '</textarea></label>' +
      (relocationPlantOptionsError ? '<p class="ep-issues__wizard-error" role="alert">' + fmt.escape(relocationPlantOptionsError) +
        ' <button type="button" data-relocation-action="retry-plants">Try again</button></p>' : '') +
      (readOnly ? '<p class="ep-relocation__hint">Only a Site Engineer can fill in and send this ' +
        'request -- everyone else can open it to see what it asks for.</p>' : '') +
      (relocation.error ? '<p class="ep-issues__wizard-error" role="alert">' + fmt.escape(relocation.error) + '</p>' : '') +
      '<div class="ep-issues__wizard-actions">' +
        '<button type="button" class="ep-issues__button" data-relocation-action="close">' +
          (readOnly ? "Close" : "Cancel") + '</button>' +
        (readOnly ? '' : '<button type="submit" class="ep-issues__button ep-issues__button--primary">Review request</button>') +
      '</div></form>';
  }

  function renderRelocationReview() {
    const destinations = relocation.toCodes.map((c) => c.toUpperCase()).join(", ");
    const from = relocation.fromCode.toUpperCase();
    // The review step states the CONSEQUENCE in full. A transfer takes access away, and nobody
    // should be able to send one without having read that in plain words first.
    const giving = relocationHeldCodes().filter((code) =>
      relocation.toCodes.map((c) => c.toUpperCase()).indexOf(code) === -1);
    const consequence = relocationIsTransfer()
      ? '<p class="ep-relocation__consequence">You will lose access to <strong>' +
          fmt.escape(giving.join(", ") || from) + '</strong> \u2014 every plant you are on now ' +
          '\u2014 and gain <strong>' + fmt.escape(destinations) +
          '</strong>. Your register entry, mobile number and reporting manager move with you.</p>'
      : '<p class="ep-relocation__consequence">You will keep access to <strong>' +
          fmt.escape(from) + '</strong> and gain <strong>' + fmt.escape(destinations) +
          '</strong>. Nothing is taken away.</p>';
    return '<div class="ep-relocation__review">' +
      '<p>' + (relocationIsTransfer()
        ? 'Report that you have moved from <strong>' + fmt.escape(from) + '</strong> to <strong>' +
          fmt.escape(destinations) + '</strong>?'
        : 'Request access to <strong>' + fmt.escape(destinations) + '</strong> in addition to <strong>' +
          fmt.escape(from) + '</strong>?') + '</p>' +
      consequence +
      (relocation.note ? '<p class="ep-relocation__note">\u201c' + fmt.escape(relocation.note) + '\u201d</p>' : '') +
      '<p class="ep-relocation__hint">An O&M Head or Assignee reviews this before anything ' +
        'changes. Nothing happens to your access until they confirm it.</p>' +
      (relocation.error ? '<p class="ep-issues__wizard-error" role="alert">' + fmt.escape(relocation.error) + '</p>' : '') +
      '<div class="ep-issues__wizard-actions">' +
        '<button type="button" class="ep-issues__button" data-relocation-action="back"' +
          (relocation.submitting ? " disabled" : "") + '>Back</button>' +
        '<button type="button" class="ep-issues__button ep-issues__button--primary" data-relocation-action="submit"' +
          (relocation.submitting ? " disabled" : "") + '>' + (relocation.submitting ? "Sending…" : "Confirm and send") +
        '</button>' +
      '</div></div>';
  }

  function renderRelocationForm(focusName) {
    const host = relocationHost();
    if (!host) return;
    if (!relocation.open) { host.innerHTML = ""; return; }
    const reviewing = relocation.step === "review";
    host.innerHTML =
      '<div class="ep-issues__overlay" data-relocation-overlay>' +
        '<button type="button" class="ep-issues__backdrop" data-relocation-action="close" aria-label="Close"></button>' +
        '<aside class="ep-issues__drawer" role="dialog" aria-modal="true" aria-labelledby="relocation-drawer-title">' +
          '<header class="ep-issues__drawer-head"><div><p>Plant access</p>' +
            '<h2 id="relocation-drawer-title">' + (reviewing
              ? (relocationIsTransfer() ? "Confirm your move" : "Confirm your request")
              : "Request plant access") +
            '</h2></div>' +
            '<button type="button" class="ep-issues__drawer-x" data-relocation-action="close" aria-label="Close">×</button>' +
          '</header>' +
          '<div class="ep-issues__drawer-content">' +
            (reviewing ? renderRelocationReview() : renderRelocationFormFields()) +
          '</div>' +
        '</aside>' +
      '</div>';
    const firstField = host.querySelector('[name="' + (focusName || "fromCode") + '"]');
    if (firstField) firstField.focus();
  }

  function wireRelocationForm() {
    const host = relocationHost();
    if (!host) return;
    host.addEventListener("change", (ev) => {
      const field = ev.target;
      if (!field || !field.form || !field.form.matches("[data-relocation-form]")) return;
      if (field.name === "requestKind") {
        relocation.kind = field.value === "add" ? "add" : "transfer";
        // A transfer has one destination, so a second choice made as an "add" is dropped rather
        // than quietly sent and refused by the server.
        if (relocationIsTransfer()) relocation.toCodes = relocation.toCodes.slice(0, 1);
        relocation.error = null;
        renderRelocationForm("requestKind");
        return;
      }
      if (field.name === "fromCode") {
        relocation.fromCode = field.value;
        // The plant being left cannot also be a destination.
        relocation.toCodes = relocation.toCodes.map((code) => code === field.value ? "" : code);
        renderRelocationForm("toCode1");
        return;
      }
      const slot = /^toCode(\d+)$/.exec(field.name);
      if (!slot) return;
      const index = Number(slot[1]) - 1;
      relocation.toCodes[index] = field.value;
      // The same plant cannot be asked for twice: a later slot holding what was just chosen here
      // gives it up, and the form redraws so that slot's dropdown no longer offers it either.
      let cleared = false;
      for (let later = index + 1; later < relocation.toCodes.length; later += 1) {
        if (field.value && relocation.toCodes[later] === field.value) {
          relocation.toCodes[later] = "";
          cleared = true;
        }
      }
      // Redrawing moves focus, so it only happens when a LATER dropdown's options actually
      // changed -- never while the engineer is still working down the last slot.
      if (cleared || index + 1 < (relocationIsTransfer() ? 1 : MAX_PLANTS_PER_ACCESS_REQUEST)) {
        renderRelocationForm("toCode" + (index + 2));
      }
    });
    host.addEventListener("input", (ev) => {
      if (ev.target && ev.target.name === "note") relocation.note = ev.target.value;
    });
    host.addEventListener("submit", (ev) => {
      const form = ev.target.closest("[data-relocation-form]");
      if (!form) return;
      ev.preventDefault();
      if (relocation.readOnly) return;
      const fromCode = form.fromCode.value.trim();
      const toCodes = [];
      for (let index = 1; index <= MAX_PLANTS_PER_ACCESS_REQUEST; index += 1) {
        const field = form["toCode" + index];
        if (field && field.value.trim()) toCodes.push(field.value.trim());
      }
      if (relocationIsTransfer() && toCodes.length > 1) {
        relocation.error = "A transfer moves you to one plant. Choose a single new plant.";
        renderRelocationForm();
        return;
      }
      if (!fromCode || !toCodes.length) {
        relocation.error = !fromCode ? null : "Choose at least one plant to request.";
        renderRelocationForm();
        return;
      }
      if (toCodes.some((code) => code.toUpperCase() === fromCode.toUpperCase())) {
        relocation.error = "Choose plants other than your current one.";
        renderRelocationForm();
        return;
      }
      if (new Set(toCodes.map((code) => code.toUpperCase())).size !== toCodes.length) {
        relocation.error = "Choose a different plant in each box.";
        renderRelocationForm();
        return;
      }
      relocation.fromCode = fromCode;
      relocation.toCodes = toCodes;
      relocation.note = form.note.value.trim();
      relocation.error = null;
      relocation.step = "review";
      renderRelocationForm();
    });
    host.addEventListener("click", (ev) => {
      const actionEl = ev.target.closest("[data-relocation-action]");
      const action = actionEl ? actionEl.getAttribute("data-relocation-action") : null;
      if (!action) return;
      if (action === "close") { closeRelocationForm(); return; }
      if (action === "retry-plants") { loadRelocationPlantOptions(); return; }
      if (action === "back") {
        relocation.step = "form";
        relocation.error = null;
        renderRelocationForm();
        return;
      }
      if (action === "submit") {
        if (relocation.readOnly) return;
        relocation.submitting = true;
        relocation.error = null;
        renderRelocationForm();
        global.Solar91PortalAPI.request("/api/relocation-requests", {
          method: "POST",
          body: {
            from_site_code: relocation.fromCode,
            to_site_codes: relocation.toCodes,
            request_kind: relocation.kind,
            note: relocation.note || null
          }
        }).then(() => {
          closeRelocationForm();
          overviewNotice(relocationIsTransfer()
            ? "Move reported. An O&M Head or Assignee will confirm it; your access changes only then."
            : "Request sent. An O&M Head or Assignee will confirm it.");
          setTimeout(() => overviewNotice(""), 6000);
        }).catch((error) => {
          relocation.submitting = false;
          relocation.error = (error && error.message) || "Could not send the request. Try again.";
          renderRelocationForm();
        });
      }
    });
  }

  // ─── Module Cleaning daily target editor ───────────────────────────────
  // A tiny dialog, not a page: only the number the Dashboard tile compares yesterday's cleaning
  // against. Only an O&M Head holds washing.manage, so only they ever get to open it; everyone
  // else just reads the target the tile already shows.
  //
  // The pencil glyph that used to sit in the tile was removed on request -- the tile is a
  // read-at-a-glance surface and the icon cluttered it. Everything below is intentionally kept:
  // the dialog, the permission check and the click/keyboard handlers all still work, so the
  // editor needs only a trigger to be reachable again. Do not delete it as dead code.
  let cleaningTarget = { open: false, value: "", saving: false, error: null };

  function canEditCleaningTarget() {
    const user = global.Solar91PortalAPI && global.Solar91PortalAPI.currentUser
      ? global.Solar91PortalAPI.currentUser() : null;
    return !!(user && user.role === "O&M Head");
  }

  // ─── Daily Portfolio Report download ───────────────────────────────
  // Same three roles as the server's `has_portfolio_scope` (app/core/security.py): a Site
  // Engineer or Supervisor holds plants.view too, but has no business pulling a portfolio-wide
  // workbook, so the button stays hidden for them rather than relying on the 403 alone.
  const DAILY_REPORT_ROLES = { "O&M Head": true, "Assignee": true, "Administration": true };

  function canDownloadDailyReport() {
    const user = global.Solar91PortalAPI && global.Solar91PortalAPI.currentUser
      ? global.Solar91PortalAPI.currentUser() : null;
    return !!(user && DAILY_REPORT_ROLES[user.role]);
  }

  /** Site codes the current dashboard filters leave visible, or null for "every plant in scope". */
  function reportSiteCodes() {
    if (!state || !Array.isArray(state.rows)) return null;
    const allFiltersClear = Object.keys(filters).every((key) => filters[key] === "__all");
    if (allFiltersClear) return null;
    return state.rows.map(({ plant }) => plant.siteCode).filter(Boolean);
  }

  function downloadDailyReport(button) {
    const api = global.Solar91PortalAPI;
    if (!api) return;
    const codes = reportSiteCodes();
    // The current filters match no plant at all: there is nothing to put in the workbook.
    // Leaving `codes` empty here would send no site_code and get back every plant in scope
    // instead of none, so this stops before that request goes out.
    if (codes && codes.length === 0) {
      global.alert("No plants match the current filters, so there is nothing to put in the report.");
      return;
    }
    let url = "/api/portal/daily-report";
    if (codes) {
      const query = codes.map((code) => "site_code=" + encodeURIComponent(code)).join("&");
      url += query ? "?" + query : "";
    }
    const today = (state && state.businessDate) || new Date().toISOString().slice(0, 10);
    button.disabled = true;
    api.downloadFile(url, "Solar91_Daily_Portfolio_Report_" + today + ".xlsx").catch((error) => {
      global.alert((error && error.message) || "The daily report could not be downloaded.");
    }).then(() => {
      button.disabled = false;
    });
  }

  function cleaningTargetHost() {
    let host = document.querySelector("[data-cleaning-target-host]");
    if (!host) {
      host = document.createElement("div");
      host.setAttribute("data-cleaning-target-host", "");
      document.body.appendChild(host);
      wireCleaningTargetEditor(host);
    }
    return host;
  }

  function closeCleaningTargetEditor() {
    cleaningTarget = { open: false, value: "", saving: false, error: null };
    renderCleaningTargetEditor();
  }

  function openCleaningTargetEditor() {
    if (!canEditCleaningTarget()) return;
    const current = state && state.serverTotals ? state.serverTotals.pvTablesCleanedPercentTarget : null;
    cleaningTarget = { open: true, value: current == null ? "" : String(current), saving: false, error: null };
    renderCleaningTargetEditor();
  }

  function renderCleaningTargetEditor() {
    const host = cleaningTargetHost();
    if (!cleaningTarget.open) { host.innerHTML = ""; return; }
    host.innerHTML =
      '<div class="ep-issues__overlay" data-cleaning-target-overlay>' +
        '<button type="button" class="ep-issues__backdrop" data-cleaning-target-action="close" aria-label="Close"></button>' +
        '<aside class="ep-issues__drawer" role="dialog" aria-modal="true" aria-labelledby="cleaning-target-title">' +
          '<header class="ep-issues__drawer-head"><div><p>Module Cleaning</p>' +
            '<h2 id="cleaning-target-title">Daily cleaning target</h2></div>' +
            '<button type="button" class="ep-issues__drawer-x" data-cleaning-target-action="close" aria-label="Close">×</button>' +
          '</header>' +
          '<div class="ep-issues__drawer-content">' +
            '<form data-cleaning-target-form>' +
              '<label class="ep-issues__wizard-field">Share of the whole portfolio’s tables that should get cleaned on a typical day (%)' +
                '<input type="number" name="percent" min="0.01" max="50" step="0.01" inputmode="decimal" ' +
                'value="' + fmt.escape(cleaningTarget.value) + '" required' + (cleaningTarget.saving ? " disabled" : "") + '></label>' +
              '<p class="ep-relocation__hint">A full cleaning cycle finishes roughly on schedule when this is set to ' +
                '100 divided by the cycle length in days -- 3.35% for a 30-day cycle.</p>' +
              (cleaningTarget.error ? '<p class="ep-issues__wizard-error" role="alert">' + fmt.escape(cleaningTarget.error) + '</p>' : '') +
              '<div class="ep-issues__wizard-actions">' +
                '<button type="button" class="ep-issues__button" data-cleaning-target-action="close">Cancel</button>' +
                '<button type="submit" class="ep-issues__button ep-issues__button--primary"' + (cleaningTarget.saving ? " disabled" : "") + '>' +
                  (cleaningTarget.saving ? "Saving…" : "Save") + '</button>' +
              '</div>' +
            '</form>' +
          '</div>' +
        '</aside>' +
      '</div>';
    const field = host.querySelector('[name="percent"]');
    if (field) { field.focus(); field.select(); }
  }

  function wireCleaningTargetEditor(host) {
    host.addEventListener("click", (ev) => {
      if (ev.target.closest('[data-cleaning-target-action="close"]')) closeCleaningTargetEditor();
    });
    host.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && cleaningTarget.open) closeCleaningTargetEditor();
    });
    host.addEventListener("submit", (ev) => {
      const form = ev.target.closest("[data-cleaning-target-form]");
      if (!form) return;
      ev.preventDefault();
      const percent = parseFloat(form.percent.value);
      if (!(percent > 0) || percent > 50) {
        cleaningTarget.error = "Enter a number greater than 0 and at most 50.";
        renderCleaningTargetEditor();
        return;
      }
      cleaningTarget.saving = true;
      cleaningTarget.error = null;
      renderCleaningTargetEditor();
      global.Solar91PortalAPI.request("/api/scheduled/washing/daily-target", {
        method: "PUT",
        body: { percent: percent }
      }).then(() => {
        closeCleaningTargetEditor();
        loadPortfolio(true);
      }).catch((error) => {
        cleaningTarget.saving = false;
        cleaningTarget.error = (error && error.message) || "Could not save the target. Try again.";
        renderCleaningTargetEditor();
      });
    });
  }

  // ─── Inverters ───────────────────────────────────────────────────────
  const INVERTER = "inverter";
  const STRING = "string";

  function isInverter(name) { return String(name || "").trim().toLowerCase() === INVERTER; }
  function isString(name)   { return String(name || "").trim().toLowerCase() === STRING; }

  function calculateInverterTotals(codes, unitRows, issueRows) {
    let total = 0;
    let plantsWithUnits = 0;
    (unitRows || []).forEach((row) => {
      if (!isInverter(row.equipment_type) || (row.site_code && !codes.has(row.site_code))) return;
      total += Number(row.total_units) || 0;
      plantsWithUnits += 1;
    });
    let down = 0;
    let tickets = 0;
    let affected = 0;
    (issueRows || []).forEach((row) => {
      if (row.site_code && !codes.has(row.site_code)) return;
      // Breakdown tickets only: a running inverter with a non-breakdown open ticket must not
      // read as unhealthy when every inverter is up.
      tickets += Number(row.breakdown_tickets != null ? row.breakdown_tickets : row.open) || 0;
      down += Number(row.units) || 0;
      affected += 1;
    });
    if (total) down = Math.min(down, total);
    const running = total ? total - down : null;
    return {
      total: total, down: down, running: running,
      runningPercent: total ? Math.round(running / total * 100) : null,
      tickets: tickets, plants: affected, configured: plantsWithUnits > 0
    };
  }

  function calculateStringTotals(codes, unitRows, issueRows) {
    let total = 0;
    let plantsWithUnits = 0;
    (unitRows || []).forEach((row) => {
      if (!isString(row.equipment_type) || (row.site_code && !codes.has(row.site_code))) return;
      total += Number(row.total_units) || 0;
      plantsWithUnits += 1;
    });
    let down = 0;
    let tickets = 0;
    let affected = 0;
    (issueRows || []).forEach((row) => {
      if (row.site_code && !codes.has(row.site_code)) return;
      tickets += Number(row.open) || 0;
      down += Number(row.units) || 0;
      affected += 1;
    });
    if (total) down = Math.min(down, total);
    const running = total ? total - down : null;
    return {
      total: total, down: down, running: running,
      runningPercent: total ? Math.round(running / total * 100) : null,
      tickets: tickets, plants: affected, configured: plantsWithUnits > 0
    };
  }

  function stringUnitRows(codes, unitRows, allowTableFallback) {
    const rows = (unitRows || []).slice();
    if (!allowTableFallback || !state) return rows;

    const configured = new Set(rows.filter((row) =>
      isString(row.equipment_type) && codes.has(row.site_code)
    ).map((row) => row.site_code));
    state.allRows.forEach(({ plant, profile }) => {
      if (!plant || !codes.has(plant.siteCode) || configured.has(plant.siteCode)) return;
      const tableCount = Number(profile && profile.washing && profile.washing.tableCount);
      if (!Number.isSafeInteger(tableCount) || tableCount < 1) return;
      rows.push({
        site_code: plant.siteCode,
        equipment_type: "String",
        total_units: tableCount,
        units_per_day: tableCount,
        maker: null,
        capacity_kw: null,
        inferred_from_table_count: true
      });
    });
    return rows;
  }

  /**
   * The inverter figures for whatever the filters currently select.
   *
   * `total` is the number of inverters configured for those plants (PM unit configuration —
   * the only stored count of units). `down` comes from the server's own per-plant count of open
   * inverter tickets and the units they name, so the tile reads counts rather than the ticket
   * list. A plant with no configured units contributes nothing to `total`, so the tile says
   * "not configured" rather than showing a total that is really a guess.
   */
  function inverterTotals() {
    const codes = new Set(state ? state.rows.map(({ plant }) => plant.siteCode) : []);
    const totals = calculateInverterTotals(codes, inverters.units, inverters.issues);
    totals.restricted = inverters.unitsRestricted;
    return totals;
  }

  // ─── Equipment Health drill-down panels (Inverters + Strings) ────────
  // Both panels are instances of one parameterised Solar91EquipmentHealth module, loaded lazily
  // from inverter-health.js on first open (about 45 KB). The tile figures stay here; the panels
  // read them through the ctx.state getter and ctx.equipmentCache reference.
  const INVERTER_HISTORY_KEY = "solar91InverterHealthOpen";
  const STRING_HISTORY_KEY   = "solar91StringHealthOpen";
  let inverterPanel = null;
  let stringPanel   = null;

  const INVERTER_PANEL_ICON = `<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"></rect><path d="M13 7l-4 6h3l-1 4 4-6h-3l1-4z"></path></svg>`;
  const STRING_PANEL_ICON   = `<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="4" height="4" rx=".5"></rect><rect x="10" y="5" width="4" height="4" rx=".5"></rect><rect x="18" y="5" width="4" height="4" rx=".5"></rect><rect x="2" y="15" width="4" height="4" rx=".5"></rect><rect x="10" y="15" width="4" height="4" rx=".5"></rect><rect x="18" y="15" width="4" height="4" rx=".5"></rect><path d="M4 9v6M12 9v6M20 9v6"></path></svg>`;

  function loadEquipmentHealthModule() {
    if (global.Solar91EquipmentHealth) return Promise.resolve();
    if (global.Solar91Modules) return global.Solar91Modules.load("inverter-health");
    return Promise.reject(new Error("The Equipment Health panel is unavailable."));
  }

  function inverterHealthPanel() {
    if (inverterPanel) return Promise.resolve(inverterPanel);
    return loadEquipmentHealthModule().then(() => {
      inverterPanel = global.Solar91EquipmentHealth.create(
        { vertical: "Inverter", label: "Inverter", unitLabel: "Inverter",
          icon: INVERTER_PANEL_ICON, historyKey: INVERTER_HISTORY_KEY,
          mountAttr: "data-inverter-health", destination: "inverters", type: "inverter" },
        { state: () => state, filters, equipmentCache: inverters, fmt,
          isEquipmentType: isInverter, calculateTotals: calculateInverterTotals,
          reloadTile: () => { return loadInverters(true); } }
      );
      return inverterPanel;
    });
  }

  function stringHealthPanel() {
    if (stringPanel) return Promise.resolve(stringPanel);
    return loadEquipmentHealthModule().then(() => {
      stringPanel = global.Solar91EquipmentHealth.create(
        { vertical: "String", label: "String", unitLabel: "String",
          icon: STRING_PANEL_ICON, historyKey: STRING_HISTORY_KEY,
          mountAttr: "data-string-health", destination: "strings", type: "string" },
        { state: () => state, filters, equipmentCache: strings, fmt,
          isEquipmentType: isString, calculateTotals: calculateStringTotals,
          getUnitRows: stringUnitRows,
          reloadTile: () => { return loadStrings(true); } }
      );
      return stringPanel;
    });
  }

  function openInverterHealth(fromHistory) {
    if (!state) return;
    inverterHealthPanel().then((ih) => ih.open(fromHistory)).catch((error) => {
      overviewNotice("Inverter Health could not be opened: " +
        fmt.escape((error && error.message) || "please retry.") +
        ' <button type="button" data-overview-retry>Retry</button>', "error");
    });
  }

  function openStringHealth(fromHistory) {
    if (!state) return;
    stringHealthPanel().then((sh) => sh.open(fromHistory)).catch((error) => {
      overviewNotice("String Health could not be opened: " +
        fmt.escape((error && error.message) || "please retry.") +
        ' <button type="button" data-overview-retry>Retry</button>', "error");
    });
  }

  function wireInverterHealth() {
    global.addEventListener("popstate", (event) => {
      if (!inverterPanel && event.state && event.state[INVERTER_HISTORY_KEY]) openInverterHealth(true);
    });
  }

  function wireStringHealth() {
    global.addEventListener("popstate", (event) => {
      if (!stringPanel && event.state && event.state[STRING_HISTORY_KEY]) openStringHealth(true);
    });
  }

  function stringTotals() {
    const codes = new Set(state ? state.rows.map(({ plant }) => plant.siteCode) : []);
    const unitRows = stringUnitRows(codes, strings.units, !strings.unitsRestricted);
    const totals = calculateStringTotals(codes, unitRows, strings.issues);
    totals.restricted = strings.unitsRestricted;
    return totals;
  }

  /** One request each, both optional: the tile degrades to what the role may read. */
  function loadInverters(force) {
    const api = global.Solar91PortalAPI;
    if (!api || (inverters.loaded && !force)) return Promise.resolve();
    if (force) {
      inverters.units = [];
      inverters.issues = [];
      inverters.unitsRestricted = false;
    }
    inverters.loaded = true;
    const unitsRequest = api.request("/api/pm-plan/unit-config").then((body) => {
      inverters.units = (body && body.configs) || [];
    }).catch(() => {
      inverters.unitsRestricted = true;
    });
    // Counts per plant, not the tickets themselves: the tile needs how many units are affected.
    const summaryRequest = api.request("/api/issues/equipment-summary?vertical=Inverter").then((body) => {
      inverters.issues = (body && body.plants) || [];
    }).catch(() => {});
    return Promise.all([unitsRequest, summaryRequest]).then(() => {
      render();
      publishPlantAlerts();
    });
  }

  /**
   * Light the sidebar for plants with an inverter problem. It reuses the per-plant counts the
   * tile already holds, so the sidebar adds no request of its own, and it is republished after
   * every refresh so a raised or resolved ticket lights or clears the plant straight away.
   */
  function publishPlantAlerts() {
    const nav = global.Solar91PortalNav;
    if (!nav || !nav.setPlantAlerts) return;
    const alerts = {};
    (inverters.issues || []).forEach((row) => {
      const down = Number(row.units) || 0;
      if (!row.site_code || down <= 0) return;
      alerts[row.site_code] = { down: down };
    });
    nav.setPlantAlerts(alerts);
  }

  /**
   * One optional request for daily generation. Missing data stays blank, while the tile explains
   * whether mappings or reports are missing instead of making every empty state look identical.
   */
  function loadGeneration(force, startDate, endDate) {
    const api = global.Solar91PortalAPI;
    if (!api || !data || !data.fetchGeneration) return Promise.resolve();
    const requestKey = startDate && endDate ? startDate + ":" + endDate : "default";
    if (generation.loaded && !force && generation.requestKey === requestKey) {
      return Promise.resolve();
    }
    const requestId = ++generationRequest;
    generation.loaded = true;
    generation.requestKey = requestKey;
    generation.loading = true;
    generation.error = false;
    generation.avgDaily = null;
    generation.yesterday = null;
    generation.coverage = null;
    generation.change = {};
    generation.series = [];
    render();
    return data.fetchGeneration(startDate, endDate).then((body) => {
      if (requestId !== generationRequest) return;
      generation.byPlant = body.byPlant || {};
      generation.avgDaily = body.avgDaily;
      generation.yesterday = body.yesterday;
      generation.window = body.window || null;
      generation.unit = body.unit || "kWh";
      generation.coverage = body.coverage || null;
      generation.change = body.change || {};
      generation.series = body.series || [];
      generation.error = false;
      generation.loading = false;
      render();
    }).catch(() => {
      if (requestId !== generationRequest) return;
      generation.byPlant = {};
      generation.avgDaily = null;
      generation.yesterday = null;
      generation.coverage = null;
      generation.change = {};
      generation.series = [];
      generation.error = true;
      generation.loading = false;
      generation.loaded = false;
      generation.window = null;
      render();
    });
  }

  function generationEndLabel() {
    if (!generation.window || generation.window.basis !== "selected-range") {
      return "Yesterday's Generation";
    }
    return generation.window.start === generation.window.end
      ? "Selected Day Generation"
      : "End Date Generation";
  }

  /**
   * The two figures for the current filters.plant. "__all" is the portfolio total the server
   * already computed; one plant selected reads that plant's row. A plant with no mapping or no
   * stored day has no row, so both figures stay null and the tile shows its em-dash.
   */
  function generationFigures() {
    if (filters.plant === "__all") {
      return {
        avgDaily: generation.avgDaily,
        yesterday: generation.yesterday,
        change: generation.change || {},
        series: generation.series || []
      };
    }

    const row = generation.byPlant[filters.plant];
    if (!row) return { avgDaily: null, yesterday: null, change: {}, series: [] };
    return {
      avgDaily: row.avgDaily == null ? null : row.avgDaily,
      yesterday: row.yesterday == null ? null : row.yesterday,
      change: row.change || {},
      series: row.series || []
    };
  }

  function generationStatus() {
    if (generation.error) return "Generation data could not be loaded. Check server logs.";
    if (generation.loading) return "Loading generation for the selected dates…";
    const coverage = generation.coverage;
    if (!coverage) return "";
    if (filters.plant !== "__all") {
      const row = generation.byPlant[filters.plant];
      if (!row) return "";
      if (!row.mapped) return "No SolarSmart site is mapped to this plant.";
      if (row.days === 0) return "No daily report synced for this plant yet.";
      return "";
    }
    if (coverage.plantsInScope === 0) return "No plants in your accessible scope.";
    if (coverage.mappedPlants === 0) return "No SolarSmart sites mapped; sync skipped.";
    if (coverage.plantsWithData === 0) {
      return "No daily reports synced yet. Check generation sync logs.";
    }
    return "";
  }

  /**
   * What the generation figures are of, as "41/43": plants with a SolarSmart mapping, out of
   * every plant in view. It sits in the tile's heading, where a sentence under the figures used
   * to say the same thing. Blank while one plant is selected, where a ratio means nothing.
   */
  function generationCoverageLabel() {
    const coverage = generation.coverage;
    if (!coverage || filters.plant !== "__all" || !coverage.plantsInScope) return "";
    return `${coverage.mappedPlants}/${coverage.plantsInScope}`;
  }

  /** One request each for strings, both optional. */
  function loadStrings(force) {
    const api = global.Solar91PortalAPI;
    if (!api || (strings.loaded && !force)) return Promise.resolve();
    if (force) {
      strings.units = [];
      strings.issues = [];
      strings.unitsRestricted = false;
    }
    strings.loaded = true;
    const unitsRequest = api.request("/api/pm-plan/unit-config").then((body) => {
      strings.units = (body && body.configs) || [];
    }).catch(() => {
      strings.unitsRestricted = true;
    });
    const summaryRequest = api.request("/api/issues/equipment-summary?vertical=String").then((body) => {
      strings.issues = (body && body.plants) || [];
    }).catch(() => {});
    return Promise.all([unitsRequest, summaryRequest]).then(() => { render(); });
  }

  // ─── Header strip + big metric cards + count strip ──────────────────
  function renderTiles(totals) {
    // Header strip — title + capacity chips
    const headline = document.querySelector("[data-portfolio-headline]");
    if (headline) headline.textContent = String(totals.totalPlants);
    const dc = document.querySelector("[data-cap-dc]");
    const ac = document.querySelector("[data-cap-ac]");
    if (dc) dc.textContent = totals.dcCapacityMw ? totals.dcCapacityMw.toFixed(2) + " MWp" : "—";
    if (ac) ac.textContent = totals.acCapacityMw ? totals.acCapacityMw.toFixed(2) + " MW"  : "—";
    const reportBtn = document.querySelector("[data-overview-report-btn]");
    if (reportBtn) reportBtn.hidden = !canDownloadDailyReport();

    // Three big neutral metric cards: PM, Washing, Issues. Status is signalled
    // only by a 6px dot in the pill — number stays in primary text colour.
    const checklistPM = totals.pmChecklist && totals.pmChecklist.scheduled ? totals.pmChecklist : null;
    const pmPct   = checklistPM ? checklistPM.approvedPercent : totals.pmCompliancePercent;
    const pmLate = checklistPM ? checklistPM.overdue : totals.pmOverdue;
    const wshPct = Number(totals.washingCompliancePercent) || 0;
    const washingWork = totals.washingWork || { done: 0, due: 0, pending: 0, overdue: 0, plants: 0 };
    const washingHasPlan = washingWork.due > 0;
    // How many plants have finished each cycle. Cycles run in sequence -- a plant only starts
    // cycle n+1 once cycle n is complete -- so a plant with k cycles completed has finished
    // cycles 1..k. The fractional part is extra washing, not a finished cycle, hence the floor.
    const washingRows = (state && state.rows) || [];
    const washingPlants = washingRows.filter(({ profile }) =>
      ((profile || {}).washing || {}).monthlyActivities).length;
    const washingCycleDone = [1, 2, 3].map((n) => washingRows.filter(({ profile }) => {
      const activities = ((profile || {}).washing || {}).monthlyActivities;
      return activities && Math.floor(Number(activities.completed) || 0) >= n;
    }).length);
    const openIss = totals.openIssues;

    // Up when the share cleaned beats what it is being measured against, down when it falls
    // short, flat within half a rounding step of it (the figures on screen are already rounded
    // to one decimal, so two numbers that print the same should never disagree about direction).
    function cleaningTrend(current, compare) {
      if (current == null || compare == null) return null;
      const diff = current - compare;
      if (Math.abs(diff) < 0.05) return { arrow: "flat", tone: "neutral" };
      return diff > 0 ? { arrow: "up", tone: "green" } : { arrow: "down", tone: "red" };
    }

    function pill(label, pct, overdueCount) {
      if (pct === null || pct === undefined) return { dot: "", tag: "N/A" };
      if (overdueCount > 0 || pct < 70) return { dot: "red",   tag: "Unhealthy" };
      if (pct < 85) return { dot: "amber", tag: "In Progress" };
      return { dot: "green", tag: "Healthy" };
    }
    function issuePill(critical, open) {
      if (critical > 0) return { dot: "red",   tag: "Unhealthy" };
      if (open > 4)     return { dot: "amber", tag: "In Progress" };
      if (open === 0)   return { dot: "green", tag: "Healthy" };
      return { dot: "green", tag: "Healthy" };
    }

    const inv = inverterTotals();
    const inverterPill = !inv.total && !inv.tickets
      ? { dot: "", tag: "N/A" }
      : inv.down > 0
        ? { dot: "red", tag: "Attention" }
        : { dot: "green", tag: "All running" };

    const str = stringTotals();
    const stringPill = !str.total && !str.tickets
      ? { dot: "", tag: "N/A" }
      : str.down > 0
        ? { dot: "red", tag: "Attention" }
        : { dot: "green", tag: "All working" };

    const pmP  = pill("PM", pmPct, pmLate);
    const wshP = washingHasPlan ? pill("Module Cleaning", wshPct, totals.washingOverdue)
      : { dot: "", tag: "N/A" };
    const isP  = issuePill(totals.criticalIssues, openIss);

    const ICON_PM = `<svg class="ep-metric__icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"></rect><path d="M16 2v4M8 2v4M3 10h18"></path><path d="m9 16 2 2 4-4"></path></svg>`;
    const ICON_WASH = `<svg class="ep-metric__icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 3v5"></path><path d="M15 3v5"></path><path d="M6 8h12v4a6 6 0 0 1-12 0V8z"></path><path d="M12 18v3"></path></svg>`;
    const ICON_PLANTS_CLEANED = `<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 4c-8 0-14 3-14 10a6 6 0 0 0 6 6c7 0 10-6 8-16z"></path><path d="M4 20c2-5 5-8 11-11"></path></svg>`;
    const ICON_TABLES_CLEANED = `<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 4h18l2 15H1L3 4z"></path><path d="M8 4 7 19M16 4l1 15M2 12h20"></path></svg>`;
    const ICON_INVERTER = `<svg class="ep-metric__icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"></rect><path d="M13 7l-4 6h3l-1 4 4-6h-3l1-4z"></path></svg>`;
    const ICON_STRING = `<svg class="ep-metric__icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="4" height="4" rx=".5"></rect><rect x="10" y="5" width="4" height="4" rx=".5"></rect><rect x="18" y="5" width="4" height="4" rx=".5"></rect><rect x="2" y="15" width="4" height="4" rx=".5"></rect><rect x="10" y="15" width="4" height="4" rx=".5"></rect><rect x="18" y="15" width="4" height="4" rx=".5"></rect><path d="M4 9v6M12 9v6M20 9v6"></path></svg>`;
    const ICON_ISSUES = `<svg class="ep-metric__icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path><line x1="12" y1="9" x2="12" y2="13"></line><line x1="12" y1="17" x2="12.01" y2="17"></line></svg>`;
    const ICON_GENERATION = `<svg class="ep-metric__icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 4 14h6l-1 8 11-12h-7l1-8z"></path></svg>`;
    const CHEVRON = `<svg class="ep-metric__chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"></path></svg>`;
    const SECONDARY_CHEVRON = `<svg class="ep-metric__secondary-chevron" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"></path></svg>`;

    // The tile's own state, used for the icon chip, the headline figure and the meter. The
    // thresholds are the pills' above: this only names the colour they already decided.
    const toneOfPill = (pill) => pill.dot === "red" ? "red" : pill.dot === "amber" ? "amber"
      : pill.dot === "green" ? "accent" : "neutral";
    const legacyPmScheduled = totals.pmCompleted + totals.pmPending + totals.pmOverdue;
    const pmScheduled = checklistPM ? checklistPM.scheduled : legacyPmScheduled;
    const pmEmpty = pmPct === null || pmScheduled === 0;
    const issueUnsolved = totals.unsolvedIssues;
    const clamp = (value) => Math.max(0, Math.min(100, Number(value) || 0));
    const generationCoverage = generationCoverageLabel();

    const cards = [
      {
        title: "Preventive Maintenance",
        destination: "pm",
        icon: ICON_PM,
        tone: pmEmpty ? "neutral" : toneOfPill(pmP),
        // Nothing scheduled is not 0% — a bare dash there reads as a broken tile.
        empty: pmEmpty ? "No activities this month" : "",
        figure: pmEmpty ? null : { value: String(pmPct), unit: "%", caption: "" },
        subline: "",
        meter: pmEmpty ? [] : [
          { width: clamp(pmPct), tone: "accent" },
          { width: 100 - clamp(pmPct), tone: "short" }
        ],
        legend: checklistPM ? [
          { dot: "green", label: "Approved", value: fmt.formatNumber(checklistPM.approved), metric: "approved" },
          { dot: "amber", label: "Awaiting review", value: fmt.formatNumber(checklistPM.pendingApproval), metric: "awaiting_review" },
          { dot: pmLate ? "red" : "", label: "Overdue", value: fmt.formatNumber(pmLate), bad: pmLate > 0, metric: "overdue" }
        ] : [
          { dot: pmEmpty ? "" : "green", label: "Completed", value: fmt.formatNumber(totals.pmCompleted) },
          { dot: "", label: "Pending", value: fmt.formatNumber(totals.pmPending) },
          { dot: totals.pmOverdue > 0 ? "red" : "", label: "Overdue", value: fmt.formatNumber(totals.pmOverdue), bad: totals.pmOverdue > 0 }
        ]
      },
      {
        title: "Module Cleaning",
        destination: "washing",
        icon: ICON_WASH,
        tone: washingHasPlan ? toneOfPill(wshP) : "neutral",
        figure: {
          value: wshPct.toFixed(1), unit: "%", caption: ""
        },
        subline: washingPlants
          ? "Cycle 1: " + fmt.formatNumber(washingCycleDone[0]) +
            " · Cycle 2: " + fmt.formatNumber(washingCycleDone[1]) +
            " · Cycle 3: " + fmt.formatNumber(washingCycleDone[2])
          : "",
        meter: washingHasPlan ? [
          { width: clamp(wshPct), tone: "accent" },
          { width: 100 - clamp(wshPct), tone: "washing-track" }
        ] : [],
        legend: [
          { dot: washingWork.completed ? "green" : "", label: "Completed",
            value: fmt.formatNumber(typeof washingWork.completed === "number" ? washingWork.completed : washingWork.done), metric: "washing_completed" },
          { dot: "", label: "Pending", value: fmt.formatNumber(washingWork.pending), metric: "washing_pending" },
          { dot: washingWork.overdue > 0 ? "red" : "", label: "Overdue",
            value: fmt.formatNumber(washingWork.overdue), bad: washingWork.overdue > 0, metric: "washing_overdue" }
        ],
        secondaryPanels: [
          // Yesterday's cleaning, not today's: a day's work is only reported and confirmed as the
          // day goes on, so today's count read as near-empty all morning. The server sends the
          // previous day's figures under these same key names (app/portal/service.py).
          { title: "Plants Cleaned Yesterday", icon: ICON_PLANTS_CLEANED, value: totals.plantsCleanedToday == null ? "—" : fmt.formatNumber(totals.plantsCleanedToday || 0) + " / " + fmt.formatNumber(totals.eligiblePlants || 0), metric: "washing_plants_today", tone: "green" },
          { title: "PV Tables Cleaned Yesterday", icon: ICON_TABLES_CLEANED, value: totals.pvTablesCleaned == null ? "—" : fmt.formatNumber(totals.pvTablesCleaned || 0) + " / " + fmt.formatNumber(totals.totalPvTables || 0),
            percent: (totals.pvTablesCleanedPercent == null ? "" : " (" + Number(totals.pvTablesCleanedPercent).toFixed(1) + "%)"),
            metric: "washing_tables_today", tone: "green",
            // Yesterday's share of the WHOLE portfolio's tables (not just the plants that
            // reported), set against the daily target. The target is absent until a server has
            // ever been asked for one. The day-before comparison used to sit beside it and was
            // taken out of the tile on request; the figure it read is still sent by the server
            // (pvTablesCleanedPercentPrevious) for anything else that wants it.
            trends: totals.pvTablesCleanedPercent == null ? [] : [
              Object.assign({
                // No label and no arrow glyph: the word "Target" and then the triangle were
                // each taken out of the tile on request. The chip's COLOUR and the tooltip below
                // still say how yesterday measured against the daily target, and the pencil is
                // still the only way in to set that target, so the chip itself stays.
                title: totals.pvTablesCleanedPercentTarget == null ? "No target set yet" :
                  Number(totals.pvTablesCleanedPercent).toFixed(1) + "% cleaned vs a " +
                  Number(totals.pvTablesCleanedPercentTarget).toFixed(2) + "% daily target",
                editable: true
              }, cleaningTrend(totals.pvTablesCleanedPercent, totals.pvTablesCleanedPercentTarget) || { arrow: null, tone: "neutral" })
            ] }
        ]
      },
      {
        title: "Inverters",
        destination: "inverters",
        icon: ICON_INVERTER,
        tone: toneOfPill(inverterPill),
        empty: inv.total || inv.tickets ? "" : (inv.restricted
          ? "Unit counts are not available to your role"
          : "No inverter units configured"),
        // Counts, not a percentage: 375 of 376 rounded to "100%" and read as nothing being down,
        // while one inverter was actually off. The raw pair cannot hide a single failed unit.
        figure: inv.total
          ? {
            value: fmt.formatNumber(inv.running) + "/" + fmt.formatNumber(inv.total),
            unit: "", caption: ""
          }
          : (inv.tickets ? { value: fmt.formatNumber(inv.tickets), unit: "", caption: "open inverter issues" } : null),
        meter: inv.total ? [{ width: clamp(inv.runningPercent), tone: "accent" }] : [],
        legend: inv.total
          ? [
            { dot: "green", label: "Total inverters", value: fmt.formatNumber(inv.total) },
            { dot: inv.down > 0 ? "red" : "", label: "Not running", value: fmt.formatNumber(inv.down), bad: inv.down > 0 },
            { dot: inv.tickets > 0 ? "red" : "", label: "Open tickets", value: fmt.formatNumber(inv.tickets), bad: inv.tickets > 0, metric: "inverter_open_tickets" }
          ]
          : [
            { dot: inv.tickets > 0 ? "red" : "", label: "Open tickets", value: fmt.formatNumber(inv.tickets), bad: inv.tickets > 0, metric: "inverter_open_tickets" },
            { dot: "", label: "Plants affected", value: fmt.formatNumber(inv.plants) },
            { dot: "", label: "Units configured", value: fmt.formatNumber(inv.total) }
          ]
      },
      {
        title: "Strings",
        destination: "strings",
        icon: ICON_STRING,
        tone: toneOfPill(stringPill),
        empty: str.total || str.tickets ? "" : (str.restricted
          ? "Unit counts are not available to your role"
          : "No string units configured"),
        figure: str.total
          ? { value: fmt.formatNumber(str.running) + "/" + fmt.formatNumber(str.total),
              unit: "", caption: "" }
          : (str.down ? { value: fmt.formatNumber(str.down), unit: "", caption: "strings not working" }
            : (str.tickets ? { value: fmt.formatNumber(str.tickets), unit: "", caption: "open string issues" } : null)),
        meter: str.total ? [{ width: clamp(str.runningPercent), tone: "accent" }] : [],
        legend: str.total
          ? [
            { dot: "green", label: "Total strings", value: fmt.formatNumber(str.total) },
            { dot: str.down > 0 ? "red" : "", label: "Not working", value: fmt.formatNumber(str.down), bad: str.down > 0 },
            { dot: str.tickets > 0 ? "red" : "", label: "Open tickets", value: fmt.formatNumber(str.tickets), bad: str.tickets > 0 }
          ]
          : [
            { dot: str.down > 0 ? "red" : "", label: "Not working", value: fmt.formatNumber(str.down), bad: str.down > 0 },
            { dot: str.tickets > 0 ? "red" : "", label: "Open tickets", value: fmt.formatNumber(str.tickets), bad: str.tickets > 0 },
            { dot: "", label: "Plants affected", value: fmt.formatNumber(str.plants) },
            { dot: "", label: "Total strings", value: fmt.formatNumber(str.total) }
          ]
      },
      {
        title: "Open Site Issues",
        destination: "health",
        icon: ICON_ISSUES,
        tone: toneOfPill(isP),
        empty: "",
        figure: { value: fmt.formatNumber(openIss), unit: "", caption: "open across the portfolio" },
        // Stacked within the open work only: still unsolved against what is in progress.
        // Closed tickets are not shown here — the Dashboard surfaces open + in-progress only.
        meter: openIss ? [
          { width: clamp(100 * issueUnsolved / openIss), tone: "red" },
          { width: clamp(100 * totals.inProgressIssues / openIss), tone: "accent" }
        ] : [],
        legend: [
          { dot: issueUnsolved > 0 ? "red" : "", label: "Unsolved", value: fmt.formatNumber(issueUnsolved), bad: issueUnsolved > 0, metric: "issues_unsolved" },
          { dot: "", label: "In progress", value: fmt.formatNumber(totals.inProgressIssues), metric: "issues_in_progress" },
          // Both open the register filtered to the tickets they counted, so both are marked as
          // links. `link` only drives the affordance; the click itself is handled by `metric`.
          { dot: "", label: "Raised Today", value: totals.issuesRaisedToday == null ? "—" : fmt.formatNumber(totals.issuesRaisedToday || 0), metric: "issues_raised_today", link: true },
          { dot: "green", label: "Closed Today", value: totals.issuesSolvedToday == null ? "—" : fmt.formatNumber(totals.issuesSolvedToday || 0), metric: "issues_solved_today", link: true }
        ]
      },
      {
        title: generationCoverage ? `Generation (${generationCoverage})` : "Generation",
        icon: ICON_GENERATION,
        tone: "accent",
        // "placeholder" is a layout flag, not a statement about the contents: the tile carries
        // no meter, no legend and no destination, and stays non-interactive by design. The
        // figures, the change against the period before and the trend line are all real.
        placeholder: true,
        generation: generationFigures(),
        generationStatus: generationStatus()
      }
    ];

    /**
     * The stored kWh figure, shown as it is: nothing here scales it, so what is read on the tile
     * is what was reported. The daily average is labelled kWh/day to match that reading;
     * Yesterday's Generation keeps the kW label the O&M team reads and says on site.
     * Whole kilowatts past a hundred -- nobody reads the decimals of 377,192
     * -- and one decimal below, so a single small plant stays legible.
     */
    const kilowattText = (kwh) =>
      fmt.formatNumber(Number(kwh.toFixed(Math.abs(kwh) >= 100 ? 0 : 1)));

    /**
     * The change against the same figure one period earlier, as the server measured it.
     * Null means one of the two periods had no data, and that shows as nothing at all — an
     * arrow pointing at a number nobody has is worse than a blank.
     */
    const generationDelta = (percent) => {
      if (percent === null || percent === undefined) return "";
      const rising = percent >= 0;
      const arrow = rising ? "↑" : "↓";
      return `<span class="ep-generation__delta ${rising ? "is-up" : "is-down"}">
        <span aria-hidden="true">${arrow}</span> ${rising ? "+" : ""}${fmt.escape(String(percent))}%</span>`;
    };

    /**
     * One generation figure. No data keeps the em-dash: a plant with no SolarSmart mapping,
     * or a day the API has no report for, must never read as a zero — zero generation is a
     * fault worth paging someone about, and missing data is not.
     */
    const generationStat = (label, value, unit, percent) => `
      <div class="ep-generation__stat">
        <span class="ep-generation__label">${fmt.escape(label)}</span>
        ${value === null || value === undefined
          ? `<strong class="ep-generation__value">— <small>(${fmt.escape(unit)})</small></strong>`
          : `<strong class="ep-generation__value">${fmt.escape(kilowattText(value))}<small>(${fmt.escape(unit)})</small></strong>`}
        ${value === null || value === undefined ? "" : generationDelta(percent)}
      </div>`;

    /**
     * The window's reported days as one flowing line, scaled to its own range so the shape of
     * the month is visible rather than a flat line near zero. Fewer than two reported days
     * cannot describe a trend, so the tile keeps its plain band instead of drawing one.
     */
    const generationChart = (series) => {
      const points = (series || []).filter((point) => point && typeof point.value === "number");
      if (points.length < 2) return `<div class="ep-generation__chart" aria-hidden="true"></div>`;
      // The curve is drawn across W, while the box runs a little wider so the marker on the
      // last day is not sliced in half by the tile's edge. The fill still closes on the box,
      // so there is no gap in the band.
      const W = 100, BOX = 104, H = 36, TOP = 4, BOTTOM = 2;
      const values = points.map((point) => point.value);
      const low = Math.min.apply(null, values);
      const span = Math.max.apply(null, values) - low || 1;
      const xy = points.map((point, index) => [
        index / (points.length - 1) * W,
        H - BOTTOM - (point.value - low) / span * (H - TOP - BOTTOM)
      ]);
      // A cubic between each pair, with both control points on the midpoint x: the curve keeps
      // every reported value exactly and still reads as a flow rather than a zigzag.
      // The marker on the last day is placed in CSS, not as an SVG circle: the box is scaled
      // to the tile's width with preserveAspectRatio="none", which would squash a circle into
      // an ellipse. The stroke survives it because of vector-effect, a circle would not.
      let line = "M" + xy[0][0].toFixed(2) + "," + xy[0][1].toFixed(2);
      for (let i = 1; i < xy.length; i += 1) {
        const previous = xy[i - 1], current = xy[i];
        const mid = ((previous[0] + current[0]) / 2).toFixed(2);
        line += " C" + mid + "," + previous[1].toFixed(2) + " " + mid + "," + current[1].toFixed(2) +
                " " + current[0].toFixed(2) + "," + current[1].toFixed(2);
      }
      const last = xy[xy.length - 1];
      // An invisible hover column per point, read by the delegated listeners in wireInteractions()
      // to drive the custom ep-generation__tooltip element (see showGenerationTooltip). The date
      // and value are also kept in aria-label so the point still has an accessible name without
      // a native <title> bubble. point.date is a calendar day with no time of day, so the label
      // is DD/MM/YYYY only — inventing a time of day here would misrepresent the stored record.
      const colWidth = points.length > 1 ? W / (points.length - 1) : W;
      const hoverAreas = points.map((point, index) => {
        if (!point.date) return "";
        const x = xy[index][0];
        const left = Math.max(0, x - colWidth / 2);
        const right = Math.min(BOX, x + colWidth / 2);
        const parsed = dateValue(point.date);
        const dateLabel = parsed
          ? String(parsed.getDate()).padStart(2, "0") + "/" +
            String(parsed.getMonth() + 1).padStart(2, "0") + "/" + parsed.getFullYear()
          : point.date;
        const valueLabel = kilowattText(point.value) + " " + (generation.unit || "kWh");
        const xPct = (xy[index][0] / BOX * 100).toFixed(2);
        const yPct = (xy[index][1] / H * 100).toFixed(2);
        return `<rect class="ep-generation__hover" data-x-pct="${xPct}" data-y-pct="${yPct}" ` +
          `data-date-label="${fmt.escape(dateLabel)}" data-value-label="${fmt.escape(valueLabel)}" ` +
          `x="${left.toFixed(2)}" y="0" width="${(right - left).toFixed(2)}" height="${H}" fill="transparent" ` +
          `aria-label="${fmt.escape(dateLabel + " · " + valueLabel)}"></rect>`;
      }).join("");
      return `<div class="ep-generation__chart">
        <svg viewBox="0 0 ${BOX} ${H}" preserveAspectRatio="none" role="img"
             aria-label="Daily generation trend for the period">
          <defs><linearGradient id="ep-generation-fill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="var(--ep-accent)" stop-opacity="0.26"></stop>
            <stop offset="100%" stop-color="var(--ep-accent)" stop-opacity="0"></stop>
          </linearGradient></defs>
          <path class="ep-generation__area" d="${line} L${BOX},${H} L0,${H} Z"></path>
          <path class="ep-generation__line" d="${line}"></path>
          ${hoverAreas}
        </svg>
        <span class="ep-generation__dot" aria-hidden="true" style="left:${
          (last[0] / BOX * 100).toFixed(2)}%;top:${(last[1] / H * 100).toFixed(2)}%"></span>
      </div>
      <div class="ep-generation__tooltip" data-ep-generation-tooltip aria-hidden="true"></div>`;
    };

    // Footer line under a tile, worded from the figures already shown on it.
    const noteFor = (c) => {
      if (c.destination === "pm") {
        const end = state && state.rangeEnd && new Date(state.rangeEnd + "T00:00:00");
        return end ? end.toLocaleString("en-IN", { month: "long", year: "numeric" }) + " maintenance" : "";
      }
      if (c.destination === "inverters" && inv.total) {
        return inv.down ? fmt.formatNumber(inv.down) + " inverters not running" : "All inverters are running";
      }
      if (c.destination === "strings" && str.total) {
        return str.down ? fmt.formatNumber(str.down) + " strings require attention" : "All strings are working";
      }
      return "";
    };

    const TILE_LABELS = { pm: "Portfolio progress", wash: "Completion", inv: "Operational",
      str: "Working", iss: "Total open issues" };

    const meterHTML = (segments) =>
      `<span class="ep-meter" aria-hidden="true">${segments.map((segment) =>
        `<span class="ep-meter__seg ep-meter__seg--${segment.tone}" style="width:${clamp(segment.width)}%"></span>`).join("")}</span>`;

    // Action tiles are real buttons; the empty Generation scaffold is deliberately non-interactive.
    // Because a tile is a <button>, nothing inside it may be a <button> as well: the HTML parser
    // closes an open button at the start tag of a nested one, and everything after that start tag
    // lands outside the card. That is what put Module Cleaning's cleaning-target pencil, its second
    // trend and its whole Completed/Pending/Overdue legend on the page background under the tile.
    // Controls inside a tile (the pencil) therefore use role="button" on a span instead, and the
    // delegated handlers below match on their data attribute rather than on a tag name.
    document.querySelector("[data-overview-metrics]").innerHTML = cards.map((c) => {
      // Which grid slot the tile fills. The stylesheet places the six tiles by these names, so
      // the Module Cleaning tile (the tallest) can span two rows instead of stretching one.
      const slot = { pm: "pm", washing: "wash", inverters: "inv", strings: "str", health: "iss" }[c.destination] || "gen";
      const slotAttr = ` data-tile="${slot}"`;
      const openingTag = c.placeholder
        ? `<div class="ep-metric ep-metric--${c.tone} ep-metric--placeholder"${slotAttr} role="group" aria-label="${fmt.escape(c.title)}">`
        : `<button type="button" class="ep-metric ep-metric--${c.tone}"${c.destination === "washing" ? "" : slotAttr} data-overview-destination="${c.destination}"${c.destination === "pm" && c.figure ? ` style="--p:${clamp(c.figure.value)}" data-pct="${fmt.escape(c.figure.value)}%"` : ""}
        aria-label="${fmt.escape(c.title + (c.figure ? ": " + c.figure.value + c.figure.unit + " " + c.figure.caption : ", " + c.empty))}">`;
      const wrapOpening = c.destination === "washing"
        ? `<div class="ep-metric-wrap ep-metric-wrap--washing"${slotAttr}>`
        : "";
      const wrapClosing = c.destination === "washing" ? "</div>" : "";
      return `${wrapOpening}
      ${openingTag}
        <span class="ep-metric__head">
          <span class="ep-metric__chip">${c.icon || ""}</span>
          <span class="ep-metric__title">${fmt.escape(c.title)}</span>
          ${CHEVRON}
        </span>
        ${c.placeholder ? "" : `<span class="ep-metric__label">${TILE_LABELS[slot]}</span>`}
        ${c.placeholder
          ? `<div class="ep-generation">
              ${generationStat("Avg Daily Generation", c.generation.avgDaily, "kWh/day",
                               (c.generation.change || {}).avgDaily)}
              ${generationStat(generationEndLabel(), c.generation.yesterday, "kW",
                               (c.generation.change || {}).yesterday)}
            </div>
            ${c.generationStatus
              ? `<p class="ep-generation__status" role="status">${fmt.escape(c.generationStatus)}</p>`
              : ""}
            ${generationChart(c.generation.series)}`
          : c.figure
          ? `<span class="ep-metric__figure"><span class="ep-metric__value">${fmt.escape(c.figure.value)}</span>` +
            `${c.figure.unit ? `<span class="ep-metric__unit">${fmt.escape(c.figure.unit)}</span>` : ""}` +
            `${c.figure.caption ? `<span class="ep-metric__caption">${fmt.escape(c.figure.caption)}</span>` : ""}</span>`
          : `<span class="ep-metric__figure"><span class="ep-metric__empty">${fmt.escape(c.empty)}</span></span>`}
        ${c.placeholder ? "" : meterHTML(c.meter)}
        ${c.subline ? `<span class="ep-metric__subline">${c.subline.split(" · ").map((part) => `<i>${fmt.escape(part)}</i>`).join("")}</span>` : ""}
        ${c.secondaryPanels ? `<span class="ep-metric__secondary">
          ${c.secondaryPanels.map((panel) => {
            return `<span class="ep-metric__secondary-panel" data-overview-metric="${panel.metric}">
              <span class="ep-metric__secondary-icon">${panel.icon || ""}</span>
              <span class="ep-metric__secondary-copy">
                <span class="ep-metric__secondary-title">${fmt.escape(panel.title)}</span>
                <span class="ep-metric__secondary-count">
                  <b class="ep-metric__secondary-value">${fmt.escape(panel.value)}</b>
                  ${panel.percent ? `<small class="ep-metric__secondary-percent">${fmt.escape(panel.percent)}</small>` : ""}
                </span>
                ${panel.trends && panel.trends.length ? `<span class="ep-metric__trends">
                  ${panel.trends.map((trend) => `<span class="ep-metric__trend ep-metric__trend--${trend.tone}" title="${fmt.escape(trend.title || "")}">
                    ${trend.label ? `<span class="ep-metric__trend-label">${fmt.escape(trend.label)}</span>` : ""}
                  </span>`).join("")}
                </span>` : ""}
              </span>
              ${SECONDARY_CHEVRON}
            </span>`;
          }).join("")}
        </span>` : ""}
        ${c.placeholder ? "" : `<span class="ep-metric__legend ep-metric__legend--${c.legend.length}">
          ${c.legend.map((item) => `<span class="ep-metric__stat${item.link ? " ep-metric__stat--link" : ""}"${item.metric ? ` data-overview-metric="${item.metric}"` : ""}${item.link ? ` role="button" tabindex="0" title="Show these issues" aria-label="${fmt.escape(item.label)}: ${fmt.escape(String(item.value))} — show these issues"` : ""}>
            <span class="ep-hint-light${item.dot ? " ep-hint-light--" + item.dot : ""}"></span>
            <span class="ep-metric__stat-label">${fmt.escape(item.label)}</span>
            <b class="ep-metric__stat-value${item.bad ? " is-bad" : ""}">${item.value}</b>
          </span>`).join("")}
        </span>`}
        ${noteFor(c) ? `<span class="ep-metric__note">${fmt.escape(noteFor(c))}</span>` : ""}
      ${c.placeholder ? "</div>" : "</button>"}
      ${wrapClosing}`;
    }).join("");
  }

  /**
   * The Generation sparkline's hover/tap tooltip. The hover rects carry the point's position as
   * a percentage of the chart's own box (data-x-pct/data-y-pct), matching how the end-of-line dot
   * is placed, so the tooltip tracks the exact plotted point regardless of how wide the tile is.
   * It is appended next to the chart rather than inside it, because the chart clips to its own
   * rounded corners (overflow: hidden) and would cut the tooltip off.
   */
  function showGenerationTooltip(rect) {
    const chart = rect.closest(".ep-generation__chart");
    const tile = rect.closest(".ep-metric--placeholder");
    const tooltip = tile && tile.querySelector("[data-ep-generation-tooltip]");
    if (!chart || !tooltip) return;
    const xPct = parseFloat(rect.getAttribute("data-x-pct"));
    const yPct = parseFloat(rect.getAttribute("data-y-pct"));
    if (Number.isNaN(xPct) || Number.isNaN(yPct)) return;
    const dateLabel = rect.getAttribute("data-date-label") || "";
    const valueLabel = rect.getAttribute("data-value-label") || "";
    tooltip.innerHTML =
      `<span class="ep-generation__tooltip-date">${dateLabel}</span>` +
      `<span class="ep-generation__tooltip-value"><span class="ep-generation__tooltip-dot" aria-hidden="true"></span>${valueLabel}</span>`;

    const chartRect = chart.getBoundingClientRect();
    const tileRect = tile.getBoundingClientRect();
    const pointX = chartRect.left + (xPct / 100) * chartRect.width - tileRect.left;
    const pointY = chartRect.top + (yPct / 100) * chartRect.height - tileRect.top;
    // Clamped so the box never overhangs the tile's own left or right edge — the chart already
    // spans the tile's full width, so this is also the chart's horizontal boundary.
    tooltip.style.top = pointY + "px";
    tooltip.style.left = pointX + "px";
    tooltip.classList.add("is-visible");
    const half = tooltip.offsetWidth / 2;
    const minLeft = half + 4;
    const maxLeft = Math.max(minLeft, tileRect.width - half - 4);
    tooltip.style.left = Math.min(Math.max(pointX, minLeft), maxLeft) + "px";
  }

  function hideGenerationTooltip() {
    document.querySelectorAll("[data-ep-generation-tooltip].is-visible")
      .forEach((tooltip) => tooltip.classList.remove("is-visible"));
  }

  // The Overview's six panel renderers (Plant Health, PM compliance, Cleaning compliance,
  // the plant-wise comparison table, Critical Issues and Recent activity) used to live here.
  // Their markup is no longer in the page — the same information is reached through the
  // metric tiles and the pages they open — so the functions had no caller and no DOM to
  // write into. Removed with the search and sort handlers that only drove the comparison
  // table, to keep the shell bundle to what the first screen actually renders.
  // ─── Public entry point ──────────────────────────────────────────────
  let rendered = false;
  function render() {
    if (!state) return;
    if (global.Solar91Perf && global.Solar91Perf.enabled) {
      global.Solar91Perf.time("render overview tiles", () => renderTiles(state.totals));
    } else {
      renderTiles(state.totals);
    }
    rendered = true;
  }

  function wireInteractions() {
    const metrics = document.querySelector("[data-overview-metrics]");
    function openMetricDestination(card) {
      if (!state || !state.rangeStart || !state.rangeEnd) return;
      const destination = card.getAttribute("data-overview-destination");
      const dateRange = { startDate: state.rangeStart, endDate: state.rangeEnd };
      if (destination === "inverters") {
        openInverterHealth();
        return;
      }
      if (destination === "strings") {
        openStringHealth();
        return;
      }
      if (destination === "washing") {
        global.Solar91WashingBoardPrefill = {
          plant: filters.plant,
          month: state.rangeEnd.slice(0,7),
          cycle: "all"
        };
        global.Solar91PortalNav.selectView(destination, dateRange);
        return;
      }
      if (destination === "health") {
        // "Open Site Issues" counts the whole open backlog, which this range deliberately does
        // not filter: a ticket raised before the range is still open today. Handing the range
        // to the register would open it on the tickets that OCCURRED in the range, a smaller
        // number than the figure just clicked, so the register opens on every date instead.
        global.Solar91IssuesPrefill = { filtered: true, allDates: true };
        global.Solar91PortalNav.selectView(
          destination,
          dateRange,
          null,
          filters.plant === "__all" ? null : filters.plant
        );
        return;
      }
      if (filters.plant !== "__all") {
        const row = state.allRows.find(({ plant }) => plant.siteCode === filters.plant);
        if (row) global.Solar91PortalNav.selectPlantPage(filters.plant, destination, dateRange, row.plant);
      } else {
        global.Solar91PortalNav.selectView(destination, dateRange);
      }
    }
    if (metrics) {
      metrics.addEventListener("click", (ev) => {
        // Checked first and stopped here: the edit button sits inside the same
        // `[data-overview-metric]` element the handler below opens the washing board from, and
        // without this it would both open the drawer and navigate away from the page it opens on.
        if (ev.target.closest("[data-overview-edit-cleaning-target]")) {
          ev.stopPropagation();
          openCleaningTargetEditor();
          return;
        }
        const metric = ev.target.closest("[data-overview-metric]");
        if (metric && state) {
          const key = metric.getAttribute("data-overview-metric");
          const dateRange = { startDate: state.rangeStart, endDate: state.rangeEnd };
          if (key === "approved" || key === "awaiting_review" || key === "overdue") {
            // No `date`: this opens the status across the whole selected month, not narrowed to
            // today (the range's end date, which for "This month" is always today).
            global.Solar91PMPrefill = {
              status: key === "approved" ? "Approved" : key === "awaiting_review" ? "Awaiting review" : "Overdue",
              plant: filters.plant
            };
            global.Solar91PortalNav.selectView("pm", dateRange);
            ev.stopPropagation();
            return;
          }
          if (key === "inverter_open_tickets") {
            // The panel's ticket table always shows breakdown tickets only.
            openInverterHealth(false);
            ev.stopPropagation();
            return;
          }
          if (key.indexOf("washing_") === 0) {
            global.Solar91WashingBoardPrefill = {
              plant: filters.plant,
              month: state.rangeEnd.slice(0, 7),
              date: state.rangeEnd,
              cycle: "all",
              status: key === "washing_completed" ? "recorded" : key === "washing_pending" ? "awaiting" : "overdue"
            };
            global.Solar91PortalNav.selectView("washing", dateRange);
            ev.stopPropagation();
            return;
          }
          if (key === "issues_raised_today" || key === "issues_solved_today") {
            // Both figures are anchored to the reporting date, which is the range end -- not to
            // "now". Opening "This month" and clicking Raised Today must show the day the tile
            // counted, which is the same date the tile's own number was computed for.
            global.Solar91IssuesPrefill = {
              filtered: true,
              plant: filters.plant === "__all" ? null : filters.plant,
              dayFilter: {
                kind: key === "issues_solved_today" ? "solved" : "raised",
                date: state.rangeEnd
              }
            };
            global.Solar91PortalNav.selectView(
              "health",
              dateRange,
              null,
              filters.plant === "__all" ? null : filters.plant
            );
            ev.stopPropagation();
            return;
          }
          if (key.indexOf("issues_") === 0) {
            global.Solar91IssuesPrefill = {
              filtered: true,
                allDates: true
            };
            global.Solar91PortalNav.selectView(
              "health",
              dateRange,
              null,
              filters.plant === "__all" ? null : filters.plant
            );
            ev.stopPropagation();
            return;
          }
        }
        const card = ev.target.closest("[data-overview-destination]");
        if (card) openMetricDestination(card);
      });
      metrics.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        // The cleaning-target pencil carries role="button" rather than being one, so Enter and
        // Space have to be turned into its activation here.
        if (ev.target.closest("[data-overview-edit-cleaning-target]")) {
          ev.preventDefault();
          ev.stopPropagation();
          openCleaningTargetEditor();
          return;
        }
        // Raised Today / Closed Today are spans with role="button" for the same reason the
        // pencil was: they sit inside the tile's own <button> and cannot be nested buttons.
        // Replay the key as a click so one handler decides what every metric does.
        const linkStat = ev.target.closest(".ep-metric__stat--link[data-overview-metric]");
        if (linkStat) {
          ev.preventDefault();
          ev.stopPropagation();
          linkStat.click();
          return;
        }
        const card = ev.target.closest("[data-overview-destination]");
        // A <button> already fires a click for Enter and Space; handling the key here as well
        // would open the destination twice.
        if (!card || card.tagName === "BUTTON") return;
        ev.preventDefault();
        openMetricDestination(card);
      });

      // The Generation sparkline's tooltip. pointermove covers both mouse hover and a finger
      // dragging across the chart; pointerdown shows it immediately on a plain tap, which would
      // otherwise land and lift without ever firing a move. It only hides on pointerup for touch
      // — lifting a mouse button mid-hover should not dismiss it.
      metrics.addEventListener("pointermove", (ev) => {
        const hit = ev.target.closest(".ep-generation__hover");
        if (hit) showGenerationTooltip(hit);
        else if (!ev.target.closest(".ep-generation__chart")) hideGenerationTooltip();
      });
      metrics.addEventListener("pointerdown", (ev) => {
        const hit = ev.target.closest(".ep-generation__hover");
        if (hit) showGenerationTooltip(hit);
      });
      metrics.addEventListener("pointerup", (ev) => {
        if (ev.pointerType === "touch") hideGenerationTooltip();
      });
      metrics.addEventListener("pointercancel", hideGenerationTooltip);
      metrics.addEventListener("pointerleave", hideGenerationTooltip);
    }

  }

  // ─── Loading, failure and refresh ────────────────────────────────────
  const REFRESH_AFTER_MS = 60 * 1000;   // same freshness window as the data caches (data-adapter.js)
  let lastLoadedAt = 0;
  let loadingPortfolio = false;
  let refreshingPortfolio = false;
  let portfolioRefreshId = 0;
  let pollTimer = null;
  let pollInFlight = false;
  let pollBackoffMs = REFRESH_AFTER_MS;
  let localRefreshPending = false;

  function overviewNotice(html, kind) {
    const metrics = document.querySelector("[data-overview-metrics]");
    if (!metrics || !metrics.parentNode) return;
    let notice = document.querySelector("[data-overview-notice]");
    if (!html) { if (notice) notice.remove(); return; }
    if (!notice) {
      notice = document.createElement("div");
      notice.setAttribute("data-overview-notice", "");
      metrics.parentNode.insertBefore(notice, metrics);
    }
    notice.className = "ep-overview-notice" + (kind === "error" ? " is-error" : "");
    notice.setAttribute("role", kind === "error" ? "alert" : "status");
    notice.innerHTML = html;
  }

  function stampDataTime(asOf) {
    const el = document.querySelector("[data-last-updated]");
    const when = asOf ? new Date(asOf) : null;
    if (!el || !when || isNaN(when.getTime())) return;
    el.textContent = "Updated " + new Intl.DateTimeFormat("en-IN", {
      hour: "2-digit", minute: "2-digit", day: "2-digit", month: "short"
    }).format(when);
    el.title = "When these figures were read from the database";
  }

  function showWarnings(warnings) {
    if ((warnings || []).indexOf("washing_unavailable") !== -1) {
      overviewNotice("Module cleaning figures could not be read just now, so they show as not available. " +
        '<button type="button" data-overview-retry>Retry</button>', "warning");
    } else {
      overviewNotice("");
    }
  }

  /** Read the portfolio. `refresh` = data already on screen is being brought up to date (filters and period kept). */
  function loadPortfolio(refresh) {
    if (loadingPortfolio) return;
    loadingPortfolio = true;
    if (refresh) data.invalidate();
    // One request opens the page. It carries the plants (for the filters), the business date
    // (for the date controls) and the figures for the period the Range selector starts on, so
    // the whole portfolio no longer has to be read first just to learn today's date.
    const period = (document.querySelector('[data-filter="date"]') || {}).value || DEFAULT_PERIOD;
    data.fetchPortfolioPeriod(period, !!refresh).then((portfolio) => {
      loadingPortfolio = false;
      lastLoadedAt = Date.now();
      const first = !state;
      if (first) {
        state = {
          allRows: portfolio.rows,
          periodRows: portfolio.rows,
          rows: portfolio.rows,
          totals: portfolio.totals,
          businessDate: portfolio.businessDate,
          dataVersion: portfolio.dataVersion
        };
      } else {
        state.allRows = portfolio.rows;
        state.periodRows = portfolio.rows;
        state.businessDate = portfolio.businessDate || state.businessDate;
        state.dataVersion = portfolio.dataVersion || state.dataVersion;
        activityCache = null;
      }
      // The dates this period resolved to, recorded so the Range selector agrees with the
      // figures on screen and does not read the same period again.
      state.rangeStart = portfolio.startDate;
      state.rangeEnd = portfolio.endDate;
      state.serverTotals = portfolio.totals || {};
      rangeKey = portfolio.startDate + ":" + portfolio.endDate;
      populateFilterOptions(portfolio.rows, first);
      rangeStatus("", false);
      recomputeAndRender();
      stampDataTime(portfolio.asOf);
      showWarnings(portfolio.warnings);
      updatePortfolioPoller(REFRESH_AFTER_MS);
      if (localRefreshPending && overviewIsShowing() && document.visibilityState === "visible" &&
          !userIsBusy()) {
        localRefreshPending = false;
        refreshPortfolioInPlace(false);
      }
      if (global.Solar91Perf) global.Solar91Perf.mark("overview_usable");
    }).catch((error) => {
      loadingPortfolio = false;
      const message = "The Overview could not be loaded: " + fmt.escape((error && error.message) || "please retry.") +
        ' <button type="button" data-overview-retry>Retry</button>';
      if (!state) {
        const metrics = document.querySelector("[data-overview-metrics]");
        if (metrics) metrics.innerHTML = "";
      }
      overviewNotice(message, "error");
    });
  }

  function refreshPortfolioInPlace(background, version) {
    if (!state || !state.rangeStart || !state.rangeEnd) {
      localRefreshPending = true;
      return Promise.resolve();
    }
    if (refreshingPortfolio) {
      if (!background) localRefreshPending = true;
      return Promise.resolve();
    }
    const startDate = state.rangeStart;
    const endDate = state.rangeEnd;
    const requestId = ++portfolioRefreshId;
    refreshingPortfolio = true;
    data.invalidate();
    let updated = false;
    return data.fetchPortfolioRange(startDate, endDate).then((portfolio) => {
      if (requestId !== portfolioRefreshId || !overviewIsShowing() ||
          state.rangeStart !== startDate || state.rangeEnd !== endDate) return;
      state.allRows = portfolio.rows;
      state.periodRows = portfolio.rows;
      state.businessDate = portfolio.businessDate || state.businessDate;
      state.dataVersion = portfolio.dataVersion || version || state.dataVersion;
      state.rows = applyFilters(state.periodRows);
      state.serverTotals = portfolio.totals || {};
      state.totals = computeTotals(state.rows);
      activityCache = null;
      lastLoadedAt = Date.now();
      render();
      stampDataTime(portfolio.asOf);
      showWarnings(portfolio.warnings);
      updated = true;
    }).catch((error) => {
      if (requestId === portfolioRefreshId) {
        overviewNotice("Showing last successful figures. Refresh could not be completed. " +
          '<button type="button" data-overview-retry>Retry</button>', "warning");
        if (global.console && global.console.warn) {
          global.console.warn("Dashboard refresh after a local update failed.", error);
        }
      }
      if (global.console && global.console.warn && background) {
        global.console.warn("Background Dashboard refresh failed; keeping the current figures.", error);
      }
    }).then(() => {
      if (requestId === portfolioRefreshId) refreshingPortfolio = false;
      if (overviewIsShowing() && document.visibilityState === "visible") {
        updatePortfolioPoller(REFRESH_AFTER_MS);
      }
      if (updated && localRefreshPending && document.visibilityState === "visible" &&
          overviewIsShowing() && !userIsBusy()) {
        localRefreshPending = false;
        refreshPortfolioInPlace(false);
      }
      return updated;
    });
  }

  // Something open or being typed into must never be replaced under the user.
  function userIsBusy() {
    const focused = document.activeElement;
    if (focused && focused.matches && focused.matches("input, textarea, select, [contenteditable='true']")) return true;
    return !!document.querySelector(".ep-pd__overlay, [role='dialog'][aria-modal='true'], .ep-issues__drawer");
  }

  function overviewIsShowing() {
    const metrics = document.querySelector("[data-overview-metrics]");
    return !!(metrics && metrics.offsetParent !== null);
  }

  function stopPortfolioPoller() {
    if (pollTimer !== null) global.clearTimeout(pollTimer);
    pollTimer = null;
  }

  function schedulePortfolioPoll(delay) {
    stopPortfolioPoller();
    if (!state || document.visibilityState !== "visible" || !overviewIsShowing()) return;
    const slow = global.navigator && global.navigator.connection && (global.navigator.connection.saveData || /2g|3g/.test(global.navigator.connection.effectiveType || ""));
    pollTimer = global.setTimeout(checkPortfolioVersion, Math.max(delay, slow ? 120000 : 0) + Math.random() * 5000);
  }

  function checkPortfolioVersion() {
    pollTimer = null;
    if (!state || document.visibilityState !== "visible" || !overviewIsShowing() || pollInFlight) return;
    if (global.navigator && global.navigator.onLine === false) { schedulePortfolioPoll(120000); return; }
    pollInFlight = true;
    data.fetchOverviewVersion().then((version) => {
      pollInFlight = false;
      if (!state || document.visibilityState !== "visible" || !overviewIsShowing()) return;
      if ((version !== state.dataVersion || Date.now() - lastLoadedAt >= 5 * 60 * 1000 || localRefreshPending) && !userIsBusy()) {
        localRefreshPending = false;
        return refreshPortfolioInPlace(true, version).then((updated) => {
          pollBackoffMs = updated ? REFRESH_AFTER_MS : Math.min(5 * 60 * 1000, pollBackoffMs * 2);
          schedulePortfolioPoll(pollBackoffMs);
        });
      }
      pollBackoffMs = REFRESH_AFTER_MS;
      schedulePortfolioPoll(REFRESH_AFTER_MS);
    }).catch(() => {
      pollInFlight = false;
      if (!state || document.visibilityState !== "visible" || !overviewIsShowing()) return;
      pollBackoffMs = Math.min(5 * 60 * 1000, pollBackoffMs * 2);
      schedulePortfolioPoll(pollBackoffMs);
    });
  }

  function updatePortfolioPoller(delay) {
    if (!overviewIsShowing() || document.visibilityState !== "visible") {
      stopPortfolioPoller();
      return;
    }
    schedulePortfolioPoll(delay);
  }

  function wireVisibilityRefresh() {
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState !== "visible") {
        stopPortfolioPoller();
        return;
      }
      if (!overviewIsShowing()) return;
      if (localRefreshPending && !userIsBusy()) {
        localRefreshPending = false;
        refreshPortfolioInPlace(false);
      } else {
        checkPortfolioVersion();
      }
    });
    document.addEventListener("portal:route-changed", () => {
      if (!overviewIsShowing()) {
        stopPortfolioPoller();
        return;
      }
      if (localRefreshPending && !userIsBusy()) {
        localRefreshPending = false;
        refreshPortfolioInPlace(false);
      } else {
        checkPortfolioVersion();
      }
    });
    document.addEventListener("portal:data-invalidated", () => {
      localRefreshPending = true;
      if (document.visibilityState === "visible" && overviewIsShowing() && !userIsBusy()) {
        localRefreshPending = false;
        refreshPortfolioInPlace(false);
      }
    });
    document.addEventListener("click", (ev) => {
      if (ev.target.closest("[data-overview-retry]")) loadPortfolio(true);
    });
    global.addEventListener("pagehide", stopPortfolioPoller);
  }

  function init() {
    wireInteractions();
    wireInverterHealth();
    wireStringHealth();
    wireVisibilityRefresh();
    loadPortfolio(false);
    loadInverters();
    loadStrings();
    loadGeneration();
  }

  global.Solar91PortalOverview = {
    init,
    rerender: render,
    get isRendered() { return rendered; },
    // Called by site-issues.js after an issue changes, so both health tiles and panels stay
    // current. An issue edit moves the ticket totals but not the unit configuration, so only the
    // issues half is dropped -- clearing unitsLoaded as well would refetch /api/pm-plan/unit-config
    // after every ticket edit for an answer that cannot have changed.
    refreshInverterHealth() {
      inverters.loaded = false;
      inverters.issuesLoaded = false;
      return loadInverters(true).then(() => {
        if (inverterPanel && inverterPanel.isOpen()) inverterPanel.reload();
      });
    },
    refreshStringHealth() {
      strings.loaded = false;
      strings.issuesLoaded = false;
      return loadStrings(true).then(() => {
        if (stringPanel && stringPanel.isOpen()) stringPanel.reload();
      });
    }
  };
}(window));