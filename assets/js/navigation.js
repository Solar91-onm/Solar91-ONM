(function (global) {
  "use strict";

  var data = global.Solar91PortalData;

  var PLANT_SUB_PAGES = [
    { id: "details",         label: "Info & Health" },
    { id: "pm",              label: "Preventive Maintenance" },
    { id: "washing",         label: "Module Cleaning" },
    { id: "movable-assets",  label: "Movable Assets" }
  ];

  var VIEW_SUB_PAGES = [
    { id: "details",         label: "Info" },
    { id: "pm",              label: "Preventive Maintenance" },
    { id: "washing",         label: "Module Cleaning" },
    { id: "movable-assets",  label: "Movable Assets" }
  ];

  var DETAIL_SECTIONS = [
    { id: "design-mdl", label: "Design/MDL" },
    { id: "liasoning", label: "Liasoning" },
    { id: "bom", label: "BOM" }
  ];

  var ROLE_TAB_VISIBILITY = {
    "O&M Head":        "*",
    "Assignee":        "*",
    "Administration":  "*",
    "Site Engineer":   ["health", "pm", "washing", "movable-assets"],
    "Supervisor":      ["details", "health", "pm", "washing", "movable-assets"],
    "Viewer":          "*"
  };

  var currentRole = null;

  var SECURITY_PAGE_ROLES = ["O&M Head", "Assignee", "Administration"];
  var REQUIREMENTS_PAGE_ROLES = ["O&M Head", "Assignee", "Administration", "Site Engineer", "Supervisor"];
  function canOpenSecurity(role) {
    return SECURITY_PAGE_ROLES.indexOf(role) !== -1;
  }

  function canOpenRequirements(role) {
    return REQUIREMENTS_PAGE_ROLES.indexOf(role) !== -1;
  }

  // Spare Parts sits beside Requirements under Inventory Management and is read-scoped on the
  // server (a Site Engineer sees their own plant only, never the Central Warehouse), so the
  // sidebar uses the same role list rather than inventing a second one.
  function canOpenSpareParts(role) {
    return REQUIREMENTS_PAGE_ROLES.indexOf(role) !== -1;
  }

  function canOpenInventory(role) {
    return canOpenRequirements(role) || canOpenSpareParts(role);
  }

  function restrictedPages() {
    var rule = ROLE_TAB_VISIBILITY[currentRole];
    return Array.isArray(rule) ? rule : null;
  }

  function normalizePlantPage(pageId) {
    return pageId === "health" ? "details" : pageId;
  }

  function canShowPlantDetailSections() {
    var allowed = restrictedPages();
    return !allowed || allowed.indexOf("details") !== -1;
  }

  function plantPages() {
    var allowed = restrictedPages();
    return allowed ? PLANT_SUB_PAGES.filter(function (p) {
      return allowed.indexOf(p.id) !== -1 || (p.id === "details" && allowed.indexOf("health") !== -1);
    }) : PLANT_SUB_PAGES;
  }

  function isPlantPageAllowed(pageId) {
    var allowed = restrictedPages();
    pageId = normalizePlantPage(pageId);
    return !allowed || allowed.indexOf(pageId) !== -1 ||
      (pageId === "details" && allowed.indexOf("health") !== -1);
  }

  function defaultPlantPage() {
    return plantPages()[0].id;
  }

  var navState = {
    activeView: "overview",      // overview, plant-sub, view-sub, requirements, security, settings
    selectedPlant: null,         // siteCode
    selectedSubPage: null,       // e.g. "details", "health"
    selectedViewPage: null,      // e.g. "details", "health"
    selectedViewPlant: null,     // plant scope for an Overview Health view
    selectedDetailSection: "details",
    infoHealthOpen: { info: false, health: false },
    selectedRange: null,         // { startDate, endDate } when opened from Overview
    pmParent: "overview",
    pmPlantView: "mine",
    pmCalendarOpen: false,
    pmCalendarMonth: null,
    pmCalendarDate: null,
    pmCalendarEventId: null,
    pmCalendarParent: "plant",
    washingMonth: null,
    expandedGroups: {},          // { plants: true/false, views: true/false }
    expandedPlants: {},          // { siteCode: true } plants whose sub-menu is open (user's choice)
    detailsOpen: { plant: {}, view: false }   // Details sub-sections dropdown: per plant ({siteCode: true}) and for Views; closed until the user opens it
  };
  var HISTORY_KEY = "solar91PortalNavigation";
  var plantsLoaded = false;

  function navigationSnapshot() {
    return {
      version: 1,
      activeView: navState.activeView,
      selectedPlant: navState.selectedPlant,
      selectedSubPage: navState.selectedSubPage,
      selectedViewPage: navState.selectedViewPage,
      selectedViewPlant: navState.selectedViewPlant,
      selectedDetailSection: navState.selectedDetailSection,
      infoHealthOpen: {
        info: navState.infoHealthOpen.info,
        health: navState.infoHealthOpen.health
      },
      selectedRange: navState.selectedRange ? {
        startDate: navState.selectedRange.startDate,
        endDate: navState.selectedRange.endDate
      } : null,
      pmParent: navState.pmParent,
      pmPlantView: navState.pmPlantView,
      pmCalendarOpen: navState.pmCalendarOpen,
      pmCalendarMonth: navState.pmCalendarMonth,
      pmCalendarDate: navState.pmCalendarDate,
      pmCalendarEventId: navState.pmCalendarEventId,
      pmCalendarParent: navState.pmCalendarParent,
      washingMonth: navState.washingMonth
    };
  }

  function writeNavigationHistory(replace) {
    var current = global.history.state;
    var next = current && typeof current === "object" ? Object.assign({}, current) : {};
    var previous = next[HISTORY_KEY];
    var snapshot = navigationSnapshot();
    if (!replace && previous && JSON.stringify(previous) === JSON.stringify(snapshot)) return;
    next[HISTORY_KEY] = snapshot;
    if (replace) global.history.replaceState(next, "");
    else global.history.pushState(next, "");
  }

  function validHistorySnapshot(snapshot) {
    if (!snapshot || snapshot.version !== 1) return null;
    var details = snapshot.selectedDetailSection || "details";
    var viewHealthSection = snapshot.activeView === "view-sub" &&
      (snapshot.selectedViewPage === "details" || snapshot.selectedViewPage === "health");
    if (details === "health" && !viewHealthSection) details = "details";
    if (details !== "details" && details !== "health" &&
        !DETAIL_SECTIONS.some(function (item) { return item.id === details; })) {
      details = "details";
    }
    if (snapshot.activeView === "overview" || snapshot.activeView === "settings" ||
        snapshot.activeView === "security" || snapshot.activeView === "requirements" ||
        snapshot.activeView === "spare-parts") {
      return {
        activeView: snapshot.activeView,
        selectedPlant: null,
        selectedSubPage: null,
        selectedViewPage: null,
        selectedViewPlant: null,
        selectedDetailSection: "details",
        infoHealthOpen: { info: false, health: false },
        selectedRange: null,
        pmParent: "overview",
        pmPlantView: "mine",
        pmCalendarOpen: false,
        pmCalendarMonth: null,
        pmCalendarDate: null,
        pmCalendarEventId: null,
        pmCalendarParent: "plant",
        washingMonth: null
      };
    }
    var viewPage = snapshot.selectedViewPage === "health" ? "details" : snapshot.selectedViewPage;
    if (snapshot.activeView === "view-sub" &&
        (VIEW_SUB_PAGES.some(function (item) { return item.id === viewPage; }) ||
          snapshot.selectedViewPage === "health")) {
      return {
        activeView: "view-sub",
        selectedPlant: null,
        selectedSubPage: null,
        selectedViewPage: viewPage,
        selectedViewPlant: (snapshot.selectedViewPage === "health" ||
          (snapshot.selectedViewPage === "details" && details === "health")) &&
          typeof snapshot.selectedViewPlant === "string" ? snapshot.selectedViewPlant : null,
        selectedDetailSection: snapshot.selectedViewPage === "health"
          ? "health" : viewPage === "details" ? details : "details",
        infoHealthOpen: snapshot.infoHealthOpen &&
          typeof snapshot.infoHealthOpen.info === "boolean" &&
          typeof snapshot.infoHealthOpen.health === "boolean"
          ? {
            info: snapshot.infoHealthOpen.info,
            health: snapshot.infoHealthOpen.health
          }
          : details === "health" ? { info: false, health: true } : { info: false, health: false },
        selectedRange: snapshot.selectedRange &&
          typeof snapshot.selectedRange.startDate === "string" &&
          typeof snapshot.selectedRange.endDate === "string"
          ? { startDate: snapshot.selectedRange.startDate, endDate: snapshot.selectedRange.endDate }
          : null,
        pmParent: "overview",
        pmPlantView: viewPage === "pm" && snapshot.pmPlantView === "all" ? "all" : "mine",
        pmCalendarOpen: viewPage === "pm" && snapshot.pmCalendarOpen === true,
        pmCalendarMonth: viewPage === "pm" &&
          typeof snapshot.pmCalendarMonth === "string" &&
          /^\d{4}-\d{2}$/.test(snapshot.pmCalendarMonth) ? snapshot.pmCalendarMonth : null,
        pmCalendarDate: viewPage === "pm" &&
          typeof snapshot.pmCalendarDate === "string" &&
          /^\d{4}-\d{2}-\d{2}$/.test(snapshot.pmCalendarDate) ? snapshot.pmCalendarDate : null,
        pmCalendarEventId: viewPage === "pm" && typeof snapshot.pmCalendarEventId === "string"
          ? snapshot.pmCalendarEventId : null,
        pmCalendarParent: "plant"
      };
    }
    var plantSubPage = normalizePlantPage(snapshot.selectedSubPage);
    if (snapshot.activeView === "plant-sub" && typeof snapshot.selectedPlant === "string" &&
        snapshot.selectedPlant && PLANT_SUB_PAGES.some(function (item) { return item.id === plantSubPage; })) {
      return {
        activeView: "plant-sub",
        selectedPlant: snapshot.selectedPlant,
        selectedSubPage: plantSubPage,
        selectedViewPage: null,
        selectedViewPlant: null,
        selectedDetailSection: plantSubPage === "details" ? details : "details",
        infoHealthOpen: { info: true, health: false },
        selectedRange: snapshot.selectedRange &&
          typeof snapshot.selectedRange.startDate === "string" &&
          typeof snapshot.selectedRange.endDate === "string"
          ? { startDate: snapshot.selectedRange.startDate, endDate: snapshot.selectedRange.endDate }
          : null,
        pmParent: plantSubPage === "pm" && snapshot.pmParent === "overview" ? "overview" : "plants",
        pmPlantView: snapshot.pmPlantView === "all" ? "all" : "mine",
        pmCalendarOpen: plantSubPage === "pm" && snapshot.pmCalendarOpen === true,
        pmCalendarMonth: plantSubPage === "pm" &&
          typeof snapshot.pmCalendarMonth === "string" &&
          /^\d{4}-\d{2}$/.test(snapshot.pmCalendarMonth) ? snapshot.pmCalendarMonth : null,
        pmCalendarDate: plantSubPage === "pm" &&
          typeof snapshot.pmCalendarDate === "string" &&
          /^\d{4}-\d{2}-\d{2}$/.test(snapshot.pmCalendarDate) ? snapshot.pmCalendarDate : null,
        pmCalendarEventId: plantSubPage === "pm" && typeof snapshot.pmCalendarEventId === "string"
          ? snapshot.pmCalendarEventId : null,
        pmCalendarParent: plantSubPage === "pm" && snapshot.pmCalendarParent === "overview"
          ? "overview" : "plant",
        washingMonth: plantSubPage === "washing" &&
          typeof snapshot.washingMonth === "string" &&
          /^\d{4}-\d{2}$/.test(snapshot.washingMonth) ? snapshot.washingMonth : null
      };
    }
    return null;
  }

  function setNavigationState(snapshot) {
    navState.activeView = snapshot.activeView;
    navState.selectedPlant = snapshot.selectedPlant;
    navState.selectedSubPage = snapshot.selectedSubPage;
    navState.selectedViewPage = snapshot.selectedViewPage;
    navState.selectedViewPlant = snapshot.selectedViewPlant || null;
    navState.selectedDetailSection = snapshot.selectedDetailSection;
    navState.infoHealthOpen = snapshot.infoHealthOpen || { info: false, health: false };
    navState.selectedRange = snapshot.selectedRange;
    navState.pmParent = snapshot.pmParent || "overview";
    navState.pmPlantView = snapshot.pmPlantView === "all" ? "all" : "mine";
    navState.pmCalendarOpen = snapshot.pmCalendarOpen === true;
    navState.pmCalendarMonth = snapshot.pmCalendarMonth || null;
    navState.pmCalendarDate = snapshot.pmCalendarDate || null;
    navState.pmCalendarEventId = snapshot.pmCalendarEventId || null;
    navState.pmCalendarParent = snapshot.pmCalendarParent === "overview" ? "overview" : "plant";
    navState.washingMonth = snapshot.washingMonth || null;
    pmCalendarPushed = false;
    if (snapshot.activeView === "plant-sub") {
      navState.expandedPlants[snapshot.selectedPlant] = true;
      navState.detailsOpen.plant[snapshot.selectedPlant] = snapshot.selectedDetailSection !== "details";
      setGroupExpanded("plants", true);
    } else if (snapshot.activeView === "view-sub") {
      navState.detailsOpen.view = snapshot.selectedDetailSection !== "details" &&
        snapshot.selectedDetailSection !== "health";
      setGroupExpanded("views", true);
    }
  }

  function setOverviewState() {
    navState.activeView = "overview";
    navState.selectedPlant = null;
    navState.selectedSubPage = null;
    navState.selectedViewPage = null;
    navState.selectedViewPlant = null;
    navState.selectedDetailSection = "details";
    navState.selectedRange = null;
    navState.pmParent = "overview";
    navState.pmCalendarOpen = false;
    navState.pmCalendarMonth = null;
    navState.pmCalendarDate = null;
    navState.pmCalendarEventId = null;
    navState.pmCalendarParent = "plant";
    navState.washingMonth = null;
    pmCalendarPushed = false;
  }

  function restoreNavigationHistory(state) {
    var snapshot = state && typeof state === "object"
      ? validHistorySnapshot(state[HISTORY_KEY]) : null;
    if (snapshot && (!plantsLoaded || snapshot.activeView !== "plant-sub" ||
        allPlants.some(function (plant) { return plant.siteCode === snapshot.selectedPlant; }))) {
      setNavigationState(snapshot);
    } else {
      setOverviewState();
    }
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
    updateContentArea();
    updateHighlights();
    writeNavigationHistory(true);
  }

  var CHEVRON_SVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"></path></svg>';

  function isDetailsOpen(kind, code) {
    return kind === "plant" ? !!navState.detailsOpen.plant[code] : !!navState.detailsOpen.view;
  }

  function detailsToggleHTML(kind, code) {
    var open = isDetailsOpen(kind, code);
    return '<button class="ep-nav-chevron ep-nav-details-toggle' + (open ? ' is-open' : '') + '" type="button" data-details-toggle="' + kind + '" data-details-plant="' + (code || "") +
      '" aria-expanded="' + open + '" aria-label="Show or hide ' + (kind === "view" ? "Info" : "Details") +
      ' sections" title="Show or hide sections">' + CHEVRON_SVG + '</button>';
  }

  function setDetailsOpen(kind, open, code) {
    if (kind === "plant") navState.detailsOpen.plant[code] = open; else navState.detailsOpen.view = open;
    document.querySelectorAll('[data-details-toggle="' + kind + '"]').forEach(function (btn) {
      if (kind === "plant" && btn.getAttribute("data-details-plant") !== code) return;
      btn.classList.toggle("is-open", open);
      btn.setAttribute("aria-expanded", String(open));
      var sub = btn.closest(".ep-nav-details-row");
      sub = sub && sub.nextElementSibling;
      if (sub && sub.classList.contains("ep-nav-detail-sub")) sub.classList.toggle("is-open", open);
    });
  }

  var allPlants = [];            // populated from catalog
  var plantAlerts = {};

  function toggleGroup(groupName) {
    navState.expandedGroups[groupName] = !navState.expandedGroups[groupName];
    var groupEl = document.querySelector('[data-nav-group="' + groupName + '"]');
    if (groupEl) groupEl.classList.toggle("is-expanded", navState.expandedGroups[groupName]);
    if (groupName === "plants" && navState.expandedGroups[groupName]) {
      loadPlants().catch(function () {});
    }
  }

  function setGroupExpanded(groupName, expanded) {
    navState.expandedGroups[groupName] = expanded;
    var groupEl = document.querySelector('[data-nav-group="' + groupName + '"]');
    if (groupEl) groupEl.classList.toggle("is-expanded", expanded);
  }

  function populatePlantList(plants) {
    if (plantsLoaded && allPlants === plants) return;
    allPlants = plants;
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
  }

  function plantAlertHTML(siteCode) {
    var alert = plantAlerts[siteCode];
    var down = alert ? Number(alert.down) || 0 : 0;
    if (down <= 0) return "";
    var label = down + (down === 1 ? " inverter in breakdown" : " inverters in breakdown");
    return '<span class="ep-hint-light ep-hint-light--red ep-nav-plant__alert" role="img"' +
      ' data-plant-alert="down"' +
      ' title="' + global.Solar91PortalFormat.escape(label) + '"' +
      ' aria-label="' + global.Solar91PortalFormat.escape(label) + '"></span>';
  }

  function setPlantAlerts(alerts) {
    plantAlerts = alerts || {};
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
  }

  var plantNotify = {};

  function setPlantNotifications(bySiteCode) {
    plantNotify = bySiteCode || {};
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
  }

  function plantNotifyHTML(siteCode, pageId) {
    var entry = plantNotify[siteCode];
    if (!entry) return "";
    var count = 0;
    var tone = "amber";
    var parts = [];
    if (pageId === "details") {
      // Breakdowns only, matching the portfolio Health dot in the sidebar above. The plant's
      // open-site-issue count used to be added in here, which made this dot a standing backlog
      // figure that never cleared -- a plant with a long tail of open tickets wore a permanent
      // amber badge and nothing about it was news. The per-plant open-ticket count is still
      // returned by /api/notifications/sidebar; it is simply not drawn here. A breakdown is
      // the exception worth
      // a dot, so the tone is always red when there is one and the badge is absent otherwise.
      count = (Number(entry.inverter) || 0) + (Number(entry.string) || 0);
      tone = "red";
      if (entry.inverter) parts.push(entry.inverter + " inverter " + (entry.inverter === 1 ? "breakdown" : "breakdowns"));
      if (entry.string) parts.push(entry.string + " string " + (entry.string === 1 ? "breakdown" : "breakdowns"));
    } else if (pageId === "pm") {
      count = Number(entry.pm) || 0;
      parts.push(count + " PM " + (count === 1 ? "activity" : "activities") + " awaiting approval");
    } else if (pageId === "washing") {
      count = Number(entry.washing) || 0;
      parts.push(count + " Module Cleaning " + (count === 1 ? "report" : "reports") + " awaiting approval");
    }
    if (!count) return "";
    var label = parts.join(", ");
    return '<span class="ep-nav-notify ep-nav-notify--' + tone + '" data-nav-notify-plant' +
      ' title="' + global.Solar91PortalFormat.escape(label) + '"' +
      ' aria-label="' + global.Solar91PortalFormat.escape(label) + '">' +
      '<span class="ep-nav-notify__dot" aria-hidden="true"></span>' +
      '<span class="ep-nav-notify__count">' + count + '</span></span>';
  }

  function renderPlantList(searchTerm) {
    var container = document.querySelector("[data-plant-nav-list]");
    if (!container) return;

    var term = (searchTerm || "").trim().toLowerCase();
    var filtered = allPlants.filter(function (p) {
      if (!term) return true;
      return (p.displayName || p.plantName).toLowerCase().indexOf(term) !== -1 ||
             p.displayCode.toLowerCase().indexOf(term) !== -1 ||
             p.siteCode.toLowerCase().indexOf(term) !== -1;
    });

    var fmt = global.Solar91PortalFormat;
    container.innerHTML = filtered.map(function (plant) {
      var isSelected = navState.selectedPlant === plant.siteCode;
      var isOpen = !!navState.expandedPlants[plant.siteCode];
      return '<div class="ep-nav-plant' + (isSelected ? ' is-selected' : '') + (isOpen ? ' is-open' : '') + '" data-plant-code="' + plant.siteCode + '">' +
        '<div class="ep-nav-plant__row">' +
          '<button class="ep-nav-plant__toggle" type="button">' +
            '<span class="ep-nav-plant__name">' + fmt.escape(plant.displayName || plant.plantName) + '</span>' +
            plantAlertHTML(plant.siteCode) +
            '<span class="ep-nav-plant__code">' + fmt.escape(plant.displayCode) + '</span>' +
          '</button>' +
          '<button class="ep-nav-chevron ep-nav-plant__chevron' + (isOpen ? ' is-open' : '') + '" type="button" data-plant-chevron ' +
            'aria-expanded="' + isOpen + '" aria-label="Show or hide pages of ' + fmt.escape(plant.displayName || plant.plantName) +
            '" title="Show or hide pages">' + CHEVRON_SVG + '</button>' +
        '</div>' +
        (isOpen ? renderPlantSubNav(plant.siteCode) : '') +
      '</div>';
    }).join("");

    if (filtered.length === 0) {
      container.innerHTML = '<div class="ep-nav-group__empty">No plants match this search.</div>';
    }
  }

  function renderPlantSubNav(siteCode) {
    var selectedDetailSubpage = navState.activeView === "plant-sub" &&
      navState.selectedPlant === siteCode &&
      navState.selectedSubPage === "details" &&
      DETAIL_SECTIONS.some(function (section) { return section.id === navState.selectedDetailSection; });
    return '<div class="ep-nav-plant__sub">' +
      plantPages().map(function (page) {
        var navId = "plant:" + siteCode + ":" + page.id;
        var isActive = navState.activeView === "plant-sub" &&
                       navState.selectedPlant === siteCode &&
                       navState.selectedSubPage === page.id &&
                       (page.id !== "details" || navState.selectedDetailSection === "details");
        var item = '<button class="ep-nav-item ep-nav-item--sub' + (isActive ? ' is-active' : '') + '" type="button" data-nav="' + navId + '">' +
          '<span class="ep-nav-item__label">' + page.label + '</span>' +
          plantNotifyHTML(siteCode, page.id) +
        '</button>';
        if (page.id === "details" && canShowPlantDetailSections()) {
          if (!selectedDetailSubpage) {
            item = '<div class="ep-nav-details-row">' + item + detailsToggleHTML("plant", siteCode) + '</div>';
          } else {
            item = "";
          }
          item += '<div class="ep-nav-detail-sub' +
            (isDetailsOpen('plant', siteCode) || selectedDetailSubpage ? ' is-open' : '') + '">' + DETAIL_SECTIONS.map(function (section) {
            var sectionActive = navState.activeView === "plant-sub" &&
              navState.selectedPlant === siteCode &&
              navState.selectedSubPage === "details" &&
              navState.selectedDetailSection === section.id;
            return '<button class="ep-nav-item ep-nav-item--sub ep-nav-item--detail' +
              (sectionActive ? ' is-active' : '') + '" type="button" data-nav="' +
              navId + ":" + section.id + '">' +
              '<span class="ep-nav-item__label">' + section.label + '</span></button>';
          }).join("") + '</div>';
        } else if (page.id === "details") {
          item = '<div class="ep-nav-details-row">' + item + '</div>';
        }
        return item;
      }).join("") +
    '</div>';
  }

  function selectPlant(siteCode) {
    var plant = allPlants.find(function (p) { return p.siteCode === siteCode; });
    if (!plant) return;

    navState.selectedRange = null;
    navState.selectedPlant = siteCode;
    navState.expandedPlants[siteCode] = true;
    navState.selectedSubPage = defaultPlantPage();
    navState.selectedDetailSection = "details";
    navState.activeView = "plant-sub";
    navState.selectedViewPage = null;
    navState.selectedViewPlant = null;

    writeNavigationHistory(false);
    setGroupExpanded("plants", true);
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
    updateContentArea();
    updateHighlights();
  }

  function selectView(pageId, dateRange, detailSection, plantCode) {
    if (restrictedPages()) {
      if (allPlants.length === 1 && isPlantPageAllowed(pageId)) {
        selectPlantPage(allPlants[0].siteCode, pageId, dateRange);
      } else {
        activateOverview();
      }
      return;
    }
    var healthView = pageId === "health";
    if (pageId === "health") {
      pageId = "details";
      detailSection = "health";
    }
    var returningToPortfolioPM = pageId === "pm" && navState.pmPlantView === "all" &&
      ((navState.activeView === "view-sub" && navState.selectedViewPage === "pm") ||
       (navState.activeView === "plant-sub" && navState.selectedSubPage === "pm" &&
        navState.pmParent === "overview"));
    if (pageId === "pm" && !returningToPortfolioPM) navState.pmPlantView = "mine";
    navState.activeView = "view-sub";
    navState.selectedViewPage = pageId;
    navState.selectedViewPlant = healthView && typeof plantCode === "string" ? plantCode : null;
    navState.selectedDetailSection = pageId === "details" &&
      (detailSection === "health" || DETAIL_SECTIONS.some(function (item) { return item.id === detailSection; }))
      ? detailSection : "details";
    navState.infoHealthOpen = pageId === "details"
      ? detailSection === "health"
        ? { info: false, health: true }
        : { info: false, health: false }
      : { info: true, health: false };
    navState.selectedPlant = null;
    navState.selectedSubPage = null;
    navState.selectedRange = dateRange || null;
    navState.pmParent = "overview";
    navState.pmCalendarOpen = false;
    navState.pmCalendarMonth = null;
    navState.pmCalendarDate = null;
    navState.pmCalendarEventId = null;
    navState.pmCalendarParent = "plant";
    navState.washingMonth = null;
    pmCalendarPushed = false;

    writeNavigationHistory(false);
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
    updateContentArea();
    updateHighlights();
  }

  function toggleViewInfoHealthSection(section) {
    if (navState.activeView !== "view-sub" || navState.selectedViewPage !== "details" ||
        (section !== "info" && section !== "health")) return;

    var otherSection = section === "info" ? "health" : "info";

    if (navState.infoHealthOpen[section]) return;

    navState.infoHealthOpen[section] = true;
    navState.infoHealthOpen[otherSection] = false;
    navState.selectedDetailSection = section === "health" ? "health" : "details";

    ["info", "health"].forEach(function (s) {
      var button = document.querySelector('[data-view-section="' + s + '"]');
      var panel = document.querySelector('[data-view-section-panel="' + s + '"]');
      if (button) button.setAttribute("aria-expanded", String(navState.infoHealthOpen[s]));
      if (panel) panel.hidden = !navState.infoHealthOpen[s];
    });

    document.dispatchEvent(new CustomEvent("portal:info-health-panel-opened", { detail: { section: section } }));
    writeNavigationHistory(false);
    try { sessionStorage.setItem("solar91Portal.navState", JSON.stringify(navState)); } catch (_) {}
    updateHighlights();
  }

  function selectPlantPage(siteCode, pageId, dateRange, plantRecord, options) {
    pageId = normalizePlantPage(pageId);
    var plant = allPlants.find(function (p) { return p.siteCode === siteCode; }) ||
      (plantRecord && plantRecord.siteCode === siteCode ? plantRecord : null);
    if (!plant) return;
    if (!allPlants.some(function (item) { return item.siteCode === siteCode; })) {
      allPlants.push(plant);
    }
    var page = plantPages().find(function (s) { return s.id === pageId; });
    navState.selectedPlant = siteCode;
    navState.expandedPlants[siteCode] = true;
    navState.selectedSubPage = page ? page.id : defaultPlantPage();
    navState.selectedDetailSection = "details";
    navState.activeView = "plant-sub";
    navState.selectedViewPage = null;
    navState.selectedViewPlant = null;
    navState.selectedRange = dateRange || null;
    navState.pmParent = pageId === "pm" && options && options.pmParent === "overview"
      ? "overview" : "plants";
    var openCalendar = navState.selectedSubPage === "pm" && !!(options && options.pmCalendar);
    navState.pmCalendarOpen = openCalendar;
    navState.pmCalendarMonth = openCalendar && options && typeof options.pmCalendarMonth === "string" &&
      /^\d{4}-\d{2}$/.test(options.pmCalendarMonth) ? options.pmCalendarMonth : null;
    navState.pmCalendarDate = openCalendar && options && typeof options.pmCalendarDate === "string" &&
      /^\d{4}-\d{2}-\d{2}$/.test(options.pmCalendarDate) &&
      (!navState.pmCalendarMonth || options.pmCalendarDate.slice(0, 7) === navState.pmCalendarMonth)
      ? options.pmCalendarDate : null;
    navState.pmCalendarEventId = openCalendar && options && typeof options.pmCalendarEventId === "string"
      ? options.pmCalendarEventId : null;
    navState.pmCalendarParent = openCalendar && navState.pmParent === "overview" ? "overview" : "plant";
    navState.washingMonth = navState.selectedSubPage === "washing" && options &&
      typeof options.washingMonth === "string" && /^\d{4}-\d{2}$/.test(options.washingMonth)
      ? options.washingMonth : null;
    pmCalendarPushed = openCalendar;
    setGroupExpanded("plants", true);
    writeNavigationHistory(false);
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
    updateContentArea();
    updateHighlights();
  }

  function refresh() {
    updateContentArea();
  }

  function openPMCalendar(month, eventId) {
    var isPMPage = navState.activeView === "plant-sub"
      ? navState.selectedSubPage === "pm"
      : navState.activeView === "view-sub" && navState.selectedViewPage === "pm";
    if (!isPMPage) return;
    navState.pmCalendarOpen = true;
    navState.pmCalendarMonth = typeof month === "string" && /^\d{4}-\d{2}$/.test(month)
      ? month : null;
    navState.pmCalendarDate = null;
    navState.pmCalendarEventId = typeof eventId === "string" ? eventId : null;
    navState.pmCalendarParent = "plant";
    pmCalendarPushed = true;
    writeNavigationHistory(false);
    updateContentArea();
    updateHighlights();
  }

  function setPMPlantView(view) {
    navState.pmPlantView = view === "all" ? "all" : "mine";
    writeNavigationHistory(true);
  }

  var pmCalendarPushed = false;

  function closePMCalendar() {
    if (!navState.pmCalendarOpen) return;
    if (pmCalendarPushed) {
      global.history.back();
      return;
    }
    if (navState.pmCalendarParent === "overview" && !restrictedPages()) {
      selectView("pm");
      return;
    }
    navState.pmCalendarOpen = false;
    navState.pmCalendarMonth = null;
    navState.pmCalendarDate = null;
    navState.pmCalendarEventId = null;
    navState.pmCalendarParent = "plant";
    writeNavigationHistory(false);
    updateContentArea();
    updateHighlights();
  }

  function activateOverview() {
    setOverviewState();

    writeNavigationHistory(false);
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
    updateContentArea();
    updateHighlights();

    document.dispatchEvent(new CustomEvent("portal:tab-activated", { detail: { tabId: "overview" } }));
  }


  function modulesForState() {
    if (navState.activeView === "overview") return [];
    if (navState.activeView === "requirements") return ["requirements"];
    if (navState.activeView === "spare-parts") return ["spare-parts"];
    if (navState.activeView === "security") return ["security"];
    if (navState.activeView === "settings") return ["settings"];

    if (navState.activeView === "plant-sub") {
      navState.selectedSubPage = normalizePlantPage(navState.selectedSubPage);
    }
    var plantCode = navState.activeView === "plant-sub" ? navState.selectedPlant : null;
    var pageId = navState.activeView === "plant-sub" ? navState.selectedSubPage
      : navState.activeView === "view-sub" ? navState.selectedViewPage : null;
    if (!pageId) return [];

    if (pageId === "washing") return plantCode ? ["operations-calendar"] : ["washing-board"];
    if (pageId === "pm") return ["pm-tracking"];
    if (pageId === "health") return ["site-issues"];
    if (pageId === "movable-assets") return ["movable-assets"];
    if (pageId === "details") {
      var section = navState.selectedDetailSection;
      if (!plantCode && navState.activeView === "view-sub" &&
          (section === "details" || section === "health")) {
        return ["plants-table", "site-issues"];
      }
      if (section === "design-mdl") return ["plants-table", "design"];
      if (section === "liasoning") return ["plants-table", "liasoning"];
      if (section === "bom") return ["plants-table", "bom"];
      return plantCode ? ["plants-table", "site-issues"] : ["plants-table"];
    }
    return [];
  }

  function hostForState() {
    if (navState.activeView === "requirements") return document.querySelector("[data-requirements-host]");
    if (navState.activeView === "security") return document.querySelector("[data-security-host]");
    if (navState.activeView === "settings") return document.querySelector("[data-settings-host]");
    var plantCode = navState.activeView === "plant-sub" ? navState.selectedPlant : null;
    var pageId = navState.activeView === "plant-sub" ? navState.selectedSubPage
      : navState.activeView === "view-sub" ? navState.selectedViewPage : null;
    if (pageId === "washing" && !plantCode) return document.querySelector("[data-washing-board-host]");
    if (pageId === "pm" && !navState.pmCalendarOpen) {
      return document.querySelector("[data-pm-overview-host]");
    }
    if (pageId === "washing" || pageId === "pm") return document.querySelector("[data-calendar-host]");
    if (pageId === "health") return document.querySelector("[data-issues-host]");
    if (pageId === "details" && !plantCode && navState.selectedDetailSection === "health") {
      return document.querySelector("[data-issues-host]");
    }
    if (pageId === "movable-assets") return document.querySelector("[data-movable-assets-host]");
    if (pageId === "details") {
      return document.querySelector(plantCode ? "[data-plant-details-host]" : "[data-plants-table-host]");
    }
    return null;
  }

  var SKELETON = '<div class="ep-skeleton" role="status" aria-live="polite">' +
    '<span class="ep-sr-only">Loading this page…</span>' +
    '<div class="ep-skeleton__bar ep-skeleton__bar--title"></div>' +
    '<div class="ep-skeleton__bar ep-skeleton__bar--sub"></div>' +
    '<div class="ep-skeleton__block"></div></div>';

  function timedRender() {
    var perf = global.Solar91Perf;
    if (!perf || !perf.enabled) return renderContentArea();
    var page = navState.activeView === "plant-sub" ? "plant " + navState.selectedSubPage
      : navState.activeView === "view-sub" ? "view " + navState.selectedViewPage : navState.activeView;
    if ((page === "plant details" || page === "view details") && navState.selectedDetailSection !== "details") {
      page += ":" + navState.selectedDetailSection;
    }
    return perf.time("navigate " + page, renderContentArea);
  }

  function updateContentArea() {
    enforceRolePages();
    var token = ++navToken; // invalidate older loads even when the new route is already loaded
    var needed = modulesForState();
    if (!global.Solar91Modules || !needed.length || needed.every(global.Solar91Modules.isLoaded)) {
      return timedRender();
    }
    var host = hostForState();
    if (host && !host.childElementCount) host.innerHTML = SKELETON;
    renderContentArea();                       // the page frame and title appear at once
    if (host) host.innerHTML = SKELETON;
    return global.Solar91Modules.load(needed).then(function () {
      if (token !== navToken) return;          // the user moved on while this was loading
      timedRender();
    }).catch(function (error) {
      if (token !== navToken || !host) return;
      host.innerHTML = '<div class="ep-pt__error">' +
        (error && error.message ? error.message : "This page could not be loaded.") +
        ' <button type="button" data-nav-retry>Try again</button></div>';
    });
  }

  var navToken = 0;

  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-nav-retry]")) updateContentArea();
  });

  function enforceRolePages() {
    if (navState.activeView === "security" && !canOpenSecurity(currentRole)) {
      navState.activeView = "overview";
    }
    if (navState.activeView === "requirements") {
      if (!canOpenRequirements(currentRole)) setOverviewState();
      return;
    }
    if (navState.activeView === "plant-sub") {
      navState.selectedSubPage = normalizePlantPage(navState.selectedSubPage);
    }
    if (!restrictedPages()) return;
    if (navState.activeView === "view-sub" || navState.activeView === "settings" ||
        navState.activeView === "security") {
      navState.activeView = "overview";
      navState.selectedViewPage = null;
    }
    if (navState.activeView === "plant-sub" && !isPlantPageAllowed(navState.selectedSubPage)) {
      navState.selectedSubPage = defaultPlantPage();
      navState.selectedDetailSection = "details";
    }
    if (navState.activeView === "plant-sub") {
      if (navState.selectedSubPage === "details" && !canShowPlantDetailSections()) {
        navState.selectedDetailSection = "details";
      }
    }
  }

  var lastIssueRoute = null;
  function renderContentArea() {
    enforceRolePages();
    var issueRoute = [navState.activeView, navState.selectedPlant || "", navState.selectedSubPage || "",
      navState.selectedViewPage || "", navState.selectedViewPlant || "",
      navState.selectedDetailSection || ""].join("|");
    var resetIssueOwnerView = lastIssueRoute !== issueRoute;
    lastIssueRoute = issueRoute;
    var shell = document.querySelector(".ep-shell");
    if (shell) shell.classList.toggle("is-login-access", navState.activeView === "settings");
    var overviewEl = document.querySelector('[data-tab-view="overview"]');
    var infoHealthEl = document.querySelector('[data-tab-view="info-health"]');
    var calendarEl = document.querySelector('[data-tab-view="calendar"]');
    var washingBoardEl = document.querySelector('[data-tab-view="washing-board"]');
    var pmOverviewEl = document.querySelector('[data-tab-view="pm-overview"]');
    var movableAssetsEl = document.querySelector('[data-tab-view="movable-assets"]');
    var detailsEl = document.querySelector('[data-tab-view="plant-details"]');
    var requirementsEl = document.querySelector('[data-tab-view="requirements"]');
    var sparePartsEl = document.querySelector('[data-tab-view="spare-parts"]');
    var securityEl = document.querySelector('[data-tab-view="security"]');
    var settingsEl = document.querySelector('[data-tab-view="settings"]');
    var placeholderEl = document.querySelector('[data-tab-view="placeholder"]');
    var titleEl = document.querySelector("[data-topbar-title]");
    var phTitle = document.querySelector("[data-placeholder-title]");
    var phSubtitle = document.querySelector("[data-placeholder-subtitle]");
    var phContext = document.querySelector("[data-placeholder-context]");
    var viewInfoPanel = document.querySelector('[data-view-section-panel="info"]');
    var viewHealthPanel = document.querySelector('[data-view-section-panel="health"]');

    function showOnly(el) {
      [overviewEl, infoHealthEl, pmOverviewEl, calendarEl, washingBoardEl, movableAssetsEl, detailsEl, requirementsEl, sparePartsEl, securityEl, settingsEl, placeholderEl].forEach(function (section) {
        if (section) section.classList.toggle("is-visible", section === el);
      });
      document.dispatchEvent(new CustomEvent("portal:route-changed"));
    }

    function showViewInfoHealthSection(showSections) {
      if (showSections) {
        if (!navState.infoHealthOpen.info && !navState.infoHealthOpen.health) {
          navState.infoHealthOpen.info = true;
        }
        if (navState.infoHealthOpen.info && navState.infoHealthOpen.health) {
          navState.infoHealthOpen.health = false;
        }
      }
      var infoOpen = showSections ? navState.infoHealthOpen.info : true;
      var healthOpen = showSections ? navState.infoHealthOpen.health : false;
      if (viewInfoPanel) viewInfoPanel.hidden = !infoOpen;
      if (viewHealthPanel) viewHealthPanel.hidden = !healthOpen;
      document.querySelectorAll("[data-view-section]").forEach(function (button) {
        var section = button.getAttribute("data-view-section");
        button.hidden = !showSections;
        button.setAttribute("aria-expanded", String(section === "health" ? healthOpen : infoOpen));
      });
      var healthItem = document.querySelector('[data-view-section-item="health"]');
      if (healthItem) healthItem.hidden = !showSections;
    }

    if (navState.activeView === "overview") {
      showOnly(overviewEl);
      if (titleEl) titleEl.textContent = "Dashboard";
      try { sessionStorage.setItem("solar91Portal.navState", JSON.stringify(navState)); } catch (_) {}
      return;
    }
    if (navState.activeView === "settings") {
      showOnly(settingsEl);
      if (titleEl) titleEl.textContent = "Login access";
      navState.selectedRange = null;
      if (global.Solar91PortalSettings) {
        global.Solar91PortalSettings.render(document.querySelector("[data-settings-host]"));
      }
      try { sessionStorage.setItem("solar91Portal.navState", JSON.stringify(navState)); } catch (_) {}
      return;
    }
    if (navState.activeView === "requirements") {
      showOnly(requirementsEl);
      if (titleEl) titleEl.textContent = "Requirements";
      if (global.Solar91PortalRequirements) {
        global.Solar91PortalRequirements.show(document.querySelector("[data-requirements-host]"));
      }
      try { sessionStorage.setItem("solar91Portal.navState", JSON.stringify(navState)); } catch (_) {}
      return;
    }
    if (navState.activeView === "spare-parts") {
      showOnly(sparePartsEl);
      if (titleEl) titleEl.textContent = "Spare Parts";
      if (global.Solar91PortalSpareParts) {
        global.Solar91PortalSpareParts.show(document.querySelector("[data-spare-parts-host]"));
      }
      try { sessionStorage.setItem("solar91Portal.navState", JSON.stringify(navState)); } catch (_) {}
      return;
    }
    if (navState.activeView === "security") {
      showOnly(securityEl);
      if (titleEl) titleEl.textContent = "Site Engineer and Security";
      if (global.Solar91PortalSecurity) {
        global.Solar91PortalSecurity.show(document.querySelector("[data-security-host]"));
      }
      try { sessionStorage.setItem("solar91Portal.navState", JSON.stringify(navState)); } catch (_) {}
      return;
    }

    var pageLabel = "";
    var contextText = "";
    var isDetails = false;
    var calendarType = null;
    var plantCode = null;
    var pageId = null;

    if (navState.activeView === "plant-sub" && navState.selectedPlant) {
      var plant = allPlants.find(function (p) { return p.siteCode === navState.selectedPlant; });
      var subPage = PLANT_SUB_PAGES.find(function (s) { return s.id === navState.selectedSubPage; });
      pageLabel = subPage ? subPage.label : "Details";
      if (navState.selectedSubPage === "details" && navState.selectedDetailSection !== "details") {
        var plantDetailSection = DETAIL_SECTIONS.find(function (section) {
          return section.id === navState.selectedDetailSection;
        });
        if (plantDetailSection) pageLabel = plantDetailSection.label;
      }
      pageId = navState.selectedSubPage;
      contextText = plant ? (plant.displayName || plant.plantName) + " · " + plant.displayCode : "";
      isDetails = navState.selectedSubPage === "details";
      if (navState.selectedSubPage === "pm" && navState.pmCalendarOpen) {
        calendarType = "pm";
      } else if (navState.selectedSubPage === "washing") {
        calendarType = navState.selectedSubPage;
      }
      plantCode = navState.selectedPlant;
    } else if (navState.activeView === "view-sub") {
      var viewPage = VIEW_SUB_PAGES.find(function (s) { return s.id === navState.selectedViewPage; });
      pageLabel = viewPage ? viewPage.label : "Details";
      if (navState.selectedViewPage === "details" && navState.selectedDetailSection !== "details") {
        var viewDetailSection = DETAIL_SECTIONS.find(function (section) {
          return section.id === navState.selectedDetailSection;
        });
        if (viewDetailSection) pageLabel = viewDetailSection.label;
        else if (navState.selectedDetailSection === "health") pageLabel = "Health";
      }
      pageId = navState.selectedViewPage;
      contextText = "Portfolio-wide View";
      isDetails = navState.selectedViewPage === "details";
      if (navState.selectedViewPage === "pm" && navState.pmCalendarOpen) {
        calendarType = "pm";
      } else if (navState.selectedViewPage === "washing") {
        calendarType = navState.selectedViewPage;
      }
      if (pageId === "details" && navState.selectedDetailSection === "health") {
        plantCode = navState.selectedViewPlant;
      }
    }

    if (titleEl) titleEl.textContent = pageLabel;

    if (calendarType === "washing" && !plantCode && global.Solar91PortalWashingBoard) {
      showOnly(washingBoardEl);
      global.Solar91PortalWashingBoard.show(document.querySelector("[data-washing-board-host]"));
      try { sessionStorage.setItem("solar91Portal.navState", JSON.stringify(navState)); } catch (_) {}
      return;
    }

    if (pageId === "pm") {
      showOnly(navState.pmCalendarOpen ? calendarEl : pmOverviewEl);
      if (titleEl) titleEl.textContent = "Preventive Maintenance";
      if (global.Solar91PMTracking) {
        global.Solar91PMTracking.show(
          document.querySelector(navState.pmCalendarOpen ? "[data-calendar-host]" : "[data-pm-overview-host]"),
          { siteCode: plantCode, parent: navState.pmParent, calendar: navState.pmCalendarOpen,
            calendarParent: navState.pmCalendarParent,
            pmPlantView: navState.pmPlantView,
            initialMonth: navState.pmCalendarOpen ? navState.pmCalendarMonth : (navState.selectedRange?.endDate || "").slice(0,7) || null,
            initialDate: navState.pmCalendarOpen ? navState.pmCalendarDate : null,
            eventId: navState.pmCalendarOpen ? navState.pmCalendarEventId : null,
            prefill: global.Solar91PMPrefill || null }
        );
      }
    } else if (calendarType && global.Solar91PortalCalendar) {
      showOnly(calendarEl);
      var washingInitialMonth = calendarType === "washing" ? navState.washingMonth : null;
      navState.washingMonth = null;
      global.Solar91PortalCalendar.render(
        document.querySelector("[data-calendar-host]"),
        {
          type: calendarType,
          plantCode: plantCode,
          startDate: navState.selectedRange && navState.selectedRange.startDate,
          endDate: navState.selectedRange && navState.selectedRange.endDate,
          fromPmOverview: calendarType === "pm" && navState.pmCalendarOpen,
          initialMonth: calendarType === "pm" && navState.pmCalendarOpen
            ? navState.pmCalendarMonth : washingInitialMonth,
          eventId: calendarType === "pm" && navState.pmCalendarOpen
            ? navState.pmCalendarEventId : null
        }
      );
    } else if (isDetails) {
      var viewHealth = navState.activeView === "view-sub" &&
        navState.selectedDetailSection === "health";
      var viewSectionPicker = navState.activeView === "view-sub" &&
        (navState.selectedDetailSection === "details" || viewHealth);
      showOnly(viewSectionPicker || !plantCode ? infoHealthEl : detailsEl);
      showViewInfoHealthSection(viewSectionPicker);
      if (viewSectionPicker) {
        if (global.Solar91PortalPlantsTable) {
          global.Solar91PortalPlantsTable.show(
            document.querySelector("[data-plants-table-host]"),
            { section: "details" }
          );
        }
        if (global.Solar91PortalIssues) {
          global.Solar91PortalIssues.render(
            document.querySelector("[data-issues-host]"),
            {
              plantCode: navState.selectedViewPlant,
              resetOwnerView: resetIssueOwnerView
            }
          );
        }
      } else if (!viewHealth && global.Solar91PortalPlantsTable) {
        global.Solar91PortalPlantsTable.show(
          document.querySelector(plantCode ? "[data-plant-details-host]" : "[data-plants-table-host]"),
          {
            siteCode: plantCode,
            section: navState.selectedDetailSection,
            merged: !!plantCode && navState.selectedDetailSection === "details"
          }
        );
      }
      if (plantCode && navState.selectedDetailSection === "details" && global.Solar91PortalIssues) {
        global.Solar91PortalIssues.render(
          document.querySelector("[data-plant-issues-host]"),
          {
            plantCode: plantCode,
            plantDetailsMerged: true,
            resetOwnerView: resetIssueOwnerView
          }
        );
      } else if (plantCode) {
        var plantIssuesHost = document.querySelector("[data-plant-issues-host]");
        if (plantIssuesHost) plantIssuesHost.innerHTML = "";
      }
    } else if (pageId === "health" && global.Solar91PortalIssues) {
      showOnly(infoHealthEl);
      navState.infoHealthOpen = { info: false, health: true };
      showViewInfoHealthSection(true);
      global.Solar91PortalIssues.render(
        document.querySelector("[data-issues-host]"),
        {
          plantCode: plantCode,
          resetOwnerView: resetIssueOwnerView
        }
      );
    } else if (pageId === "movable-assets" && global.Solar91PortalMovableAssets) {
      showOnly(movableAssetsEl);
      global.Solar91PortalMovableAssets.show(
        document.querySelector("[data-movable-assets-host]"),
        { siteCode: plantCode }
      );
    } else if (pageId === "pm") {
      showOnly(pmOverviewEl);
    } else if (calendarType) {
      showOnly(calendarEl);                      // script still loading; the skeleton is already there
    } else if (isDetails) {
      showOnly(plantCode ? detailsEl : infoHealthEl);
    } else if (pageId === "health") {
      showOnly(infoHealthEl);
      navState.infoHealthOpen = { info: false, health: true };
      showViewInfoHealthSection(true);
    } else if (pageId === "movable-assets") {
      showOnly(movableAssetsEl);
    } else {
      showOnly(placeholderEl);
      if (phTitle) phTitle.textContent = pageLabel;
      if (phSubtitle) phSubtitle.textContent = "Page configuration will be added in a future phase.";
      if (phContext) phContext.textContent = contextText;
    }

    try { sessionStorage.setItem("solar91Portal.navState", JSON.stringify(navState)); } catch (_) {}
  }

  function updateHighlights() {
    var overviewBtn = document.querySelector('[data-nav="overview"]');
    if (overviewBtn) overviewBtn.classList.toggle("is-active", navState.activeView === "overview");

    document.querySelectorAll("[data-nav]").forEach(function (btn) {
      var nav = btn.getAttribute("data-nav");
      if (nav === "overview") return; // handled above
      if (nav === "settings") {
        btn.classList.toggle("is-active", navState.activeView === "settings");
        return;
      }
      if (nav === "security") {
        btn.classList.toggle("is-active", navState.activeView === "security");
        return;
      }
      if (nav === "requirements") {
        btn.classList.toggle("is-active", navState.activeView === "requirements");
        return;
      }
      if (nav.indexOf("plant:") === 0) return; // rendered with the selected plant sub-navigation

      var isActive = false;
      if (nav.indexOf("view:") === 0) {
        var viewParts = nav.substring(5).split(":");
        isActive = navState.activeView === "view-sub" &&
          navState.selectedViewPage === viewParts[0] &&
          (viewParts[0] !== "details" ||
            // "Info" (view:details, length 1) is only active on the Info section -- Health now
            // has its own sibling button (view:details:health) that lights up on its own.
            (viewParts.length === 1 && navState.selectedDetailSection === "details") ||
            (viewParts.length === 2 && navState.selectedDetailSection === viewParts[1]));
      }
      btn.classList.toggle("is-active", isActive);
    });

    var viewDetailsRow = document.querySelector('[data-nav-details-row="view"]');
    if (viewDetailsRow) viewDetailsRow.hidden = false;

    var plantsToggle = document.querySelector('[data-nav-group="plants"] .ep-nav-group__toggle');
    if (plantsToggle) plantsToggle.classList.toggle("has-active-child", navState.activeView === "plant-sub");

    var viewsToggle = document.querySelector('[data-nav-group="views"] .ep-nav-group__toggle');
    if (viewsToggle) viewsToggle.classList.toggle("has-active-child", navState.activeView === "view-sub");
  }

  function applyRoleVisibility(role) {
    currentRole = role || null;
    var restricted = !!restrictedPages();
    var views = document.querySelector('[data-nav-group="views"]');
    if (views) views.hidden = restricted;
    var settings = document.querySelector(".ep-sidebar__settings");
    if (settings) settings.hidden = restricted;
    var security = document.querySelector('[data-nav="security"]');
    if (security) security.hidden = !canOpenSecurity(role);
    var requirements = document.querySelector('[data-nav="requirements"]');
    if (requirements) requirements.hidden = !canOpenRequirements(role);
    var spareParts = document.querySelector('[data-nav="spare-parts"]');
    // Spare Parts now also holds each plant's equipment numbers, which a Site Engineer keeps up
    // to date for their own plant, so the page opens for them too. Everything on it is scoped by
    // the server: their own plant's store and their own plant's items, never the warehouse.
    if (spareParts) spareParts.hidden = !canOpenSpareParts(role);
    var inventoryGroup = document.querySelector('[data-nav-group="inventory"]');
    if (inventoryGroup) inventoryGroup.hidden = !canOpenInventory(role);
    if (navState.activeView === "security" && security && security.hidden) {
      setOverviewState();
    }
    if (navState.activeView === "requirements" && requirements && requirements.hidden) {
      setOverviewState();
    }
    if (navState.activeView === "spare-parts" && spareParts && spareParts.hidden) {
      setOverviewState();
    }
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
    updateContentArea();
    updateHighlights();
    writeNavigationHistory(true);
  }

  function wire() {
    var overviewBtn = document.querySelector('[data-nav="overview"]');
    if (overviewBtn) overviewBtn.addEventListener("click", activateOverview);
    var settingsBtn = document.querySelector('[data-nav="settings"]');
    if (settingsBtn) settingsBtn.addEventListener("click", function () {
      navState.activeView = "settings";
      navState.selectedPlant = null;
      navState.selectedSubPage = null;
      navState.selectedViewPage = null;
      navState.selectedRange = null;
      writeNavigationHistory(false);
      renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
      updateContentArea();
      updateHighlights();
    });
    var requirementsBtn = document.querySelector('[data-nav="requirements"]');
    if (requirementsBtn) requirementsBtn.addEventListener("click", function () { openRequirements(); });
    var sparePartsBtn = document.querySelector('[data-nav="spare-parts"]');
    if (sparePartsBtn) sparePartsBtn.addEventListener("click", function () {
      if (!canOpenSpareParts(currentRole)) return;
      navState.activeView = "spare-parts";
      navState.selectedPlant = null;
      navState.selectedSubPage = null;
      navState.selectedViewPage = null;
      navState.selectedRange = null;
      writeNavigationHistory(false);
      renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
      updateContentArea();
      updateHighlights();
    });
    var securityBtn = document.querySelector('[data-nav="security"]');
    if (securityBtn) securityBtn.addEventListener("click", function () {
      if (!canOpenSecurity(currentRole)) return;
      navState.activeView = "security";
      navState.selectedPlant = null;
      navState.selectedSubPage = null;
      navState.selectedViewPage = null;
      navState.selectedRange = null;
      writeNavigationHistory(false);
      renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
      updateContentArea();
      updateHighlights();
    });

    document.querySelectorAll(".ep-nav-group__toggle").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var group = btn.closest("[data-nav-group]");
        if (group) toggleGroup(group.getAttribute("data-nav-group"));
      });
    });

    document.querySelectorAll("[data-view-section]").forEach(function (button) {
      button.addEventListener("click", function () {
        if (navState.activeView !== "view-sub" || navState.selectedViewPage !== "details") return;
        toggleViewInfoHealthSection(button.getAttribute("data-view-section"));
      });
    });

    var searchInput = document.querySelector("[data-plant-search]");
    if (searchInput) {
      searchInput.addEventListener("input", function () {
        renderPlantList(searchInput.value);
      });
    }

    var plantList = document.querySelector("[data-plant-nav-list]");
    if (plantList) {
      plantList.addEventListener("click", function (ev) {
        var pChevron = ev.target.closest("[data-plant-chevron]");
        if (pChevron) {
          var pEl = pChevron.closest("[data-plant-code]");
          if (pEl) {
            var pCode = pEl.getAttribute("data-plant-code");
            navState.expandedPlants[pCode] = !navState.expandedPlants[pCode];
            renderPlantList(searchInput ? searchInput.value : "");
          }
          return;
        }
        var dToggle = ev.target.closest("[data-details-toggle]");
        if (dToggle) {
          var dCode = dToggle.getAttribute("data-details-plant");
          setDetailsOpen("plant", !isDetailsOpen("plant", dCode), dCode);
          return;
        }
        var subBtn = ev.target.closest("[data-nav]");
        if (subBtn) {
          var nav = subBtn.getAttribute("data-nav");
          var parts = nav.split(":");
          if (parts[0] === "plant" && (parts.length === 3 || parts.length === 4)) {
            navState.selectedRange = null;
            navState.selectedPlant = parts[1];
            navState.expandedPlants[parts[1]] = true;
            navState.selectedSubPage = normalizePlantPage(parts[2]);
            navState.selectedDetailSection = parts[2] === "details" && parts[3]
              ? parts[3] : "details";
            if (parts[2] === "details" && parts[3]) navState.detailsOpen.plant[parts[1]] = true;   // keep the chosen section visible
            navState.activeView = "plant-sub";
            navState.selectedViewPage = null;
            writeNavigationHistory(false);
            renderPlantList(searchInput ? searchInput.value : "");
            updateContentArea();
            updateHighlights();
            return;
          }
        }

        var plantToggle = ev.target.closest(".ep-nav-plant__toggle");
        if (plantToggle) {
          var plantEl = plantToggle.closest("[data-plant-code]");
          if (plantEl) {
            var code = plantEl.getAttribute("data-plant-code");
            if (navState.selectedPlant === code) {
              navState.expandedPlants[code] = false;
              navState.selectedPlant = null;
              navState.selectedSubPage = null;
              if (navState.activeView === "plant-sub") {
                setOverviewState();
                writeNavigationHistory(false);
                updateContentArea();
              }
              renderPlantList(searchInput ? searchInput.value : "");
              updateHighlights();
            } else {
              selectPlant(code);
            }
          }
        }
      });
    }

    var viewsToggle = document.querySelector('[data-details-toggle="view"]');
    if (viewsToggle) viewsToggle.addEventListener("click", function (ev) {
      ev.stopPropagation();
      setDetailsOpen("view", !isDetailsOpen("view"));
    });

    document.querySelectorAll('[data-nav-group="views"] [data-nav]').forEach(function (btn) {
      btn.addEventListener("click", function (ev) {
        var nav = btn.getAttribute("data-nav");
        if (nav.indexOf("view:") === 0) {
          var parts = nav.substring(5).split(":");
          // Auto-expand the Info disclosure only for its own nested items (Design/MDL, Liasoning,
          // BOM). Health is a flat sibling of Info, not nested under it, even though it shares
          // the same view:details:<section> route shape, so it must not force Info open too.
          if (parts[0] === "details" && parts[1] &&
              DETAIL_SECTIONS.some(function (item) { return item.id === parts[1]; })) {
            setDetailsOpen("view", true);
          }
          if (global.Solar91SidebarNotify) global.Solar91SidebarNotify.applyPrefillForClick(ev.target, parts[0]);
          selectView(parts[0], null, parts[1]);
        }
      });
    });

    var mobileMenu = document.querySelector("[data-mobile-nav-toggle]");
    var mobileShell = document.querySelector(".ep-shell");
    var mobileSidebar = document.querySelector("#portal-primary-nav");
    if (mobileMenu && mobileShell && mobileSidebar) {
      function setMobileMenu(open) {
        mobileShell.classList.toggle("is-mobile-nav-open", open);
        mobileMenu.setAttribute("aria-expanded", String(open));
        mobileMenu.setAttribute("aria-label", open ? "Close navigation" : "Open navigation");
      }
      mobileMenu.addEventListener("click", function () {
        var open = mobileMenu.getAttribute("aria-expanded") !== "true";
        if (open) mobileShell.classList.remove("is-sidebar-collapsed");
        setMobileMenu(open);
      });
      mobileSidebar.addEventListener("click", function (ev) {
        if (ev.target.closest("[data-nav], [data-navigation-history]")) setMobileMenu(false);
      });
      document.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && mobileMenu.getAttribute("aria-expanded") === "true") {
          setMobileMenu(false); mobileMenu.focus();
        }
      });
    }

    var collapseBtn = document.querySelector("[data-sidebar-toggle]");
    if (collapseBtn) {
      collapseBtn.addEventListener("click", function () {
        document.querySelector(".ep-shell").classList.toggle("is-sidebar-collapsed");
      });
    }

    document.querySelectorAll("[data-navigation-history]").forEach(function (button) {
      button.addEventListener("click", function () {
        var direction = button.getAttribute("data-navigation-history");
        if (direction === "back") global.history.back();
        else if (direction === "forward") global.history.forward();
      });
    });

    global.addEventListener("popstate", function (event) {
      restoreNavigationHistory(event.state);
    });
    var initialState = global.history.state && typeof global.history.state === "object"
      ? validHistorySnapshot(global.history.state[HISTORY_KEY]) : null;
    if (initialState) setNavigationState(initialState);
    else {
      setOverviewState();
      writeNavigationHistory(true);
    }
  }

  function loadPlants() {
    return data.listPlants().then(function (plants) {
      populatePlantList(plants);
      plantsLoaded = true;
      if (navState.activeView === "plant-sub" &&
          !allPlants.some(function (plant) { return plant.siteCode === navState.selectedPlant; })) {
        setOverviewState();
        updateContentArea();
        updateHighlights();
        writeNavigationHistory(true);
      }
    });
  }

  /**
   * Open the Requirements page, as its sidebar item does. Spare Parts > All Plants calls this
   * when a reader follows a count of open requirements to the tickets behind it.
   */
  function openRequirements() {
    if (!canOpenRequirements(currentRole)) return false;
    navState.activeView = "requirements";
    navState.selectedPlant = null;
    navState.selectedSubPage = null;
    navState.selectedViewPage = null;
    navState.selectedRange = null;
    writeNavigationHistory(false);
    setGroupExpanded("inventory", true);
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
    updateContentArea();
    updateHighlights();
    return true;
  }

  /** Open one plant's Info section (e.g. its BOM), as the sidebar's own link does. */
  function openPlantDetail(siteCode, section) {
    if (!siteCode || !DETAIL_SECTIONS.some(function (item) { return item.id === section; })) return false;
    if (!allPlants.some(function (p) { return p.siteCode === siteCode; })) return false;
    navState.selectedRange = null;
    navState.selectedPlant = siteCode;
    navState.expandedPlants[siteCode] = true;
    navState.selectedSubPage = normalizePlantPage("details");
    navState.selectedDetailSection = section;
    navState.detailsOpen.plant[siteCode] = true;
    navState.activeView = "plant-sub";
    navState.selectedViewPage = null;
    writeNavigationHistory(false);
    setGroupExpanded("plants", true);
    renderPlantList(document.querySelector("[data-plant-search]")?.value || "");
    updateContentArea();
    updateHighlights();
    return true;
  }

  function activate(tabId) {
    if (tabId === "overview") {
      activateOverview();
    } else if (tabId === "plants") {
      setGroupExpanded("plants", true);
    }
  }

  global.Solar91PortalNav = {
    ROLE_TAB_VISIBILITY: ROLE_TAB_VISIBILITY,
    activate: activate,
    applyRoleVisibility: applyRoleVisibility,
    wire: wire,
    loadPlants: loadPlants,
    selectPlant: selectPlant,
    selectView: selectView,
    selectPlantPage: selectPlantPage,
    openRequirements: openRequirements,
    openPlantDetail: openPlantDetail,
    openPMCalendar: openPMCalendar,
    closePMCalendar: closePMCalendar,
    setPMPlantView: setPMPlantView,
    refresh: refresh,
    setPlantAlerts: setPlantAlerts,
    setPlantNotifications: setPlantNotifications,
    getState: function () { return navState; }
  };
}(window));