/**
 * Portfolio and plant-scoped PM / Washing calendars.
 *
 * Entries are read through the role-scoped portal API: PM includes saved work
 * orders and cycle-plan markers; washing entries are washing_daily_reports rows.
 * A plant's Washing page additionally loads the full cycle summary from the
 * washing module. Calendar entries are read-only.
 * The PM setup dialog is a front-end-only preview and does not create schedules.
 */
(function (global) {
  "use strict";

  var data = global.Solar91PortalData;
  var format = global.Solar91PortalFormat;
  // Extra cleaning -- its labels, its three actions and its form -- lives in ONE place for this
  // page and the Module Cleaning board alike: assets/js/extra-cleaning.js. Read through `global`
  // on every use so load order can never leave a stale reference behind.
  function extras() {
    return global.Solar91ExtraCleaning;
  }
  var states = {};
  var active = null;
  var WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  // Photographs one Module Cleaning day takes, per phase: two Before, three After. Must equal
  // WASHING_SLOTS and WASHING_AFTER_SLOTS in app/photos/router.py, which enforce them
  // server-side: a sheet that offers a slot the upload API refuses is a day no engineer can
  // finish. Every grid draws washingSlotList(phase); a literal list here would be a second rule.
  var WASHING_SLOTS = 2;
  var WASHING_AFTER_SLOTS = 3;
  var WASHING_SLOT_LIST = Array.from({ length: WASHING_SLOTS }, function (_unused, index) {
    return index + 1;
  });
  var WASHING_AFTER_SLOT_LIST = Array.from({ length: WASHING_AFTER_SLOTS }, function (_unused, index) {
    return index + 1;
  });
  var WASHING_STAFF_SLOT_LIST = [1];
  function washingSlots(phase) {
    if (isStaffPhase(phase)) return WASHING_STAFF_SLOTS;
    return phase === "after" ? WASHING_AFTER_SLOTS : WASHING_SLOTS;
  }
  function washingSlotList(phase) {
    if (isStaffPhase(phase)) return WASHING_STAFF_SLOT_LIST;
    return phase === "after" ? WASHING_AFTER_SLOT_LIST : WASHING_SLOT_LIST;
  }
  // The cleaning staff's own attendance evidence: one photograph arriving, one leaving. Its own
  // phase on the same day, never a Before or After slot, so staff evidence and site evidence are
  // never read as each other. Needs site_photos_phase_check to name them (migration 070).
  var WASHING_STAFF_PHASES = ["entry", "exit"];
  var WASHING_SITE_PHASES = ["before", "after"];
  var WASHING_STAFF_SLOTS = 1;
  var WASHING_PHOTOS_PER_DAY = WASHING_SLOTS + WASHING_AFTER_SLOTS +
    WASHING_STAFF_PHASES.length * WASHING_STAFF_SLOTS;
  var PHASE_LABELS = { before: "Before", after: "After", entry: "Staff Entry", exit: "Staff Exit" };
  function isStaffPhase(phase) {
    return WASHING_STAFF_PHASES.indexOf(phase) !== -1;
  }
  function phaseLabel(phase) {
    return PHASE_LABELS[phase] || phase;
  }
  /** What one slot is called on its button and in its aria-label: "Before 1", "Staff Entry". */
  function slotLabel(phase, slot) {
    return isStaffPhase(phase) ? phaseLabel(phase) : phaseLabel(phase) + " " + slot;
  }
  // How many of a day's photographs one request asks for. Deliberately above
  // WASHING_PHOTOS_PER_DAY: days recorded while four slots per phase were offered hold up to
  // eight, and asking for fewer than a day holds drops its oldest photographs out of the sheet.
  var WASHING_PHOTO_FETCH = 8;

  function pad2(value) {
    return String(value).padStart(2, "0");
  }

  function monthKey(date) {
    return date.getFullYear() + "-" + pad2(date.getMonth() + 1);
  }

  function monthParts(key) {
    var parts = key.split("-").map(Number);
    return { year: parts[0], month: parts[1] };
  }

  function displayDate(key) {
    var parts = key.split("-");
    return pad2(parts[2]) + "-" + pad2(parts[1]) + "-" + parts[0].slice(-2);
  }

  function photoDateLabel(key) {
    var match = String(key || "").slice(0, 10).match(/^(\d{4})-(\d{2})-(\d{2})$/);
    return match ? match[3] + "/" + match[2] + "/" + match[1] : "Date unavailable";
  }

  /** When a photograph was taken, in plant time (Asia/Kolkata), as "02:38 pm".
   *
   *  A cleaning photograph is captured and uploaded in the same step, so the upload stamp the
   *  server returns is the time it was clicked. The tag already names the day; what a reviewer
   *  asks next is when in that day the Before and the After were taken.
   */
  function photoTimeLabel(photo) {
    var raw = photo && (photo.uploadedAt || photo.at);
    if (!raw) return "";
    var when = new Date(raw);
    if (isNaN(when.getTime())) return "";
    return when.toLocaleTimeString("en-IN", {
      timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit"
    });
  }

  /** "Before · 15/12/2026 · 02:38 pm" once there is a photograph with a time to name. */
  function photoTag(label, dateKey, photo) {
    var time = photoTimeLabel(photo);
    return (label ? escape(label) + ' · ' : "") + escape(photoDateLabel(dateKey)) +
      (time ? ' · ' + escape(time) : "");
  }

  /** The Sunday of the week holding `date` (the grid's first column), as YYYY-MM-DD. */
  function weekStartOf(date) {
    var start = new Date(date.getFullYear(), date.getMonth(), date.getDate() - date.getDay());
    return start.getFullYear() + "-" + pad2(start.getMonth() + 1) + "-" + pad2(start.getDate());
  }

  function dateFromKey(key) {
    var parts = String(key).split("-").map(Number);
    return new Date(parts[0], parts[1] - 1, parts[2]);
  }

  function shiftDays(key, days) {
    var moved = dateFromKey(key);
    moved.setDate(moved.getDate() + days);
    return weekStartOf(moved);
  }

  /** "9 – 15 Nov 2026", the heading a one-week grid carries instead of a month name. */
  function displayWeek(startKey) {
    var start = dateFromKey(startKey);
    var end = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 6);
    var sameMonth = start.getMonth() === end.getMonth();
    var month = function (date) {
      return new Intl.DateTimeFormat("en-IN", { month: "short" }).format(date);
    };
    return start.getDate() + (sameMonth ? "" : " " + month(start)) + " – " +
      end.getDate() + " " + month(end) + " " + end.getFullYear();
  }

  function displayMonth(key) {
    var parts = monthParts(key);
    return new Intl.DateTimeFormat("en-IN", {
      month: "long",
      year: "numeric"
    }).format(new Date(parts.year, parts.month - 1, 1));
  }

  function escape(value) {
    return format.escape(value);
  }

  function contextKey(context) {
    return context.type + ":" + (context.plantCode || "portfolio");
  }

  function focusPMEvent(state, eventId) {
    var index = state.events.findIndex(function (event) {
      return String(event.id) === String(eventId);
    });
    if (index < 0) return false;
    state.modalDate = state.events[index].date;
    state.modalPlant = state.events[index].plantSiteCode || "";
    state.modalStatus = "all";
    state.modalEquipment = "";
    state.modalSearch = "";
    state.detailEventIndex = index;
    return true;
  }

  function getState(context) {
    var key = contextKey(context);
    if (!states[key]) {
      var initialMonth = typeof context.initialMonth === "string" &&
        /^\d{4}-\d{2}$/.test(context.initialMonth) ? context.initialMonth : "";
      states[key] = {
        month: initialMonth || (context.startDate
          ? context.startDate.slice(0, 7)
          : monthKey(new Date())),
        span: "month",
        weekStart: weekStartOf(initialMonth
          ? dateFromKey(initialMonth + "-01")
          : context.startDate ? dateFromKey(context.startDate) : new Date()),
        rangeStart: context.startDate || "",
        rangeEnd: context.endDate || "",
        plants: [],
        events: [],
        loaded: false,
        loading: false,
        error: "",
        requestId: 0,
        plantFilter: "",
        statusFilter: "all",
        search: "",
        modalDate: "",
        pinnedDate: "",
        modalPlant: "",
        modalStatus: "all",
        modalEquipment: "",
        modalSearch: "",
        detailEventIndex: null,
        pendingEventId: null,
        liveWashing: false,
        washingPlant: null,
        washingNotConfigured: false,
        washingSetup: null,
        setupAssignees: [],
        setupAssigneesLoaded: false,
        setupOpen: false,
        setupMode: "count",   // "count" = tables 1..N, "range" = tables From..To
        setupHeldNotice: "",  // set when a saved numbering waits for the 1st of next month
        setupLoading: false,
        setupSaving: false,
        setupError: "",
        pmSetupOpen: false,
        pmSetupPreview: false,
        pmSetupPlant: "",
        pmSetupItems: [],
        washingReports: [],
        washingSummary: null,
        // Daily summary -> Filter by status -> Not recorded: who washed on that date, and who did not.
        dayFilter: null,        // the API's answer, tagged with the date it is for
        dayFilterLoading: false,
        dayFilterError: "",
        recordOpen: false,
        recordCycle: 1,
        recordDrafts: {},
        recordPhotos: {},
        recordPhotosLoaded: {},
        recordPhotoLoading: {},
        recordPhotoNeedsReload: {},
        recordPhotoBusy: {},
        recordPhotoProgress: {},
        recordPhotoErrors: {},
        recordPendingPhotos: {},
        recordPhotoOpenId: "",
        recordEdit: null,
        recordSaving: false,
        recordError: "",
        recordNotice: "",
        // Extra cleaning: re-cleaning during a running cycle (dust, fog), recorded from the record
        // sheet's header. It is work done on its date, never progress of the cycle it happened in.
        extraOpen: false,
        extraEditId: "",
        extraDeleteConfirmId: "",
        extraDeleting: false,
        extraDeleteError: "",
        extraConverting: false,
        extraConvertError: "",
        extraDate: "",
        extraList: "",
        extraRemarks: "",
        extraSaving: false,
        extraError: "",
        extraReviewing: "",
        extraReviewError: "",
        extraRejectConfirmId: "",
        tooltips: {}
      };
    }
    return states[key];
  }

  function plantLabel(plant) {
    return plant.displayName || plant.plantName;
  }

  function statusClass(status) {
    if (status === "Completed" || status === "Confirmed") return "ep-calendar__event--complete";
    if (status === "Really behind" || status === "Overdue" || status === "Rejected") {
      return "ep-calendar__event--overdue";
    }
    if (status === "Behind") return "ep-calendar__event--behind";
    if (status === "Awaiting confirmation" || status === "Pending") {
      return "ep-calendar__event--awaiting";
    }
    if (status === "Scheduled") return "ep-calendar__event--scheduled";
    return "ep-calendar__event--pending";
  }

  function isWashingCycleComplete(event, context) {
    if (context.type !== "washing") return false;
    if (event.cycleCompleted === true) return true;
    return event.kind === "washing.done" && event.status === "Confirmed";
  }

  function eventChipTitle(event, context) {
    var title = String(event.title || "");
    if (context.type !== "washing" || !event.cycleNo) return title;
    return (event.isExtra
      ? "Extra · During cycle " + event.cycleNo
      : event.isPostCycle
        ? "After cycle " + event.cycleNo
        : "Cycle " + event.cycleNo) + " · " + title;
  }

  function cycleCompletionTitle(event) {
    var cycle = event.cycleNo;
    if (!cycle) {
      var source = String(event.reference || event.title || "");
      var match = source.match(/cycle\s+(\d+)/i);
      if (match) cycle = match[1];
    }
    return (cycle ? "Cycle " + cycle : "Cycle") + " completed";
  }

  function washingTablesLabel(event, context) {
    if (context.type !== "washing" || event.tablesCleaned === null ||
        event.tablesCleaned === undefined) return "";
    var count = Number(event.tablesCleaned);
    if (!isFinite(count) || count <= 0) return "";
    var tables = String(event.tablesList || "").trim();
    return tables
      ? "Tables: " + tables
      : "Table numbers not recorded";
  }

  function hasWashingReport(events) {
    return events.some(function (event) {
      return event.kind === "report";
    });
  }

  function eventCellDescription(event, context) {
    if (event.source === "cycle_plan") {
      return [
        event.planPhase,
        event.cyclePlanState === "chained" ? "Chained run" : "Planned day",
        (event.categories || []).join(", "),
        event.plannedDate !== event.scheduledDate
          ? "Planned " + displayDate(event.plannedDate) +
            ", runs " + displayDate(event.scheduledDate)
          : ""
      ].filter(Boolean).join(" · ");
    }
    var title = eventChipTitle(event, context);
    var tables = washingTablesLabel(event, context);
    var description = tables ? title + " · " + tables : title;
    return isWashingCycleComplete(event, context)
      ? description + " · " + cycleCompletionTitle(event)
      : description;
  }

  /**
   * How much of one day's PM work is done, for the day box on a PM calendar.
   *
   * Module Cleaning's plant calendar prints what each report covered ("Tables: 1-12") on its chip;
   * PM work is many separate work orders a day, so the day leads with the count and a bar instead
   * and the chips follow. Cancelled work is not counted: it is not work the day owes.
   * Returns null when the day has no PM work at all.
   */
  function pmDayProgress(dayEvents, context) {
    if (context.type !== "pm") return null;
    var total = 0;
    var done = 0;
    var overdue = 0;
    dayEvents.forEach(function (event) {
      if (event.source === "cycle_plan") return;
      if (event.status === "Cancelled") return;
      total += 1;
      if (event.status === "Completed") done += 1;
      else if (event.status === "Overdue") overdue += 1;
    });
    if (!total) return null;
    return {
      done: done, total: total, overdue: overdue,
      percent: Math.round(100 * done / total),
      band: done === total ? "complete" : overdue ? "overdue" : "open"
    };
  }

  function renderPMDayCount(progress) {
    if (!progress) return "";
    return '<span class="ep-calendar__day-count ep-calendar__day-count--' + progress.band + '">' +
      progress.done + "/" + progress.total + "</span>";
  }

  function renderPMDayBar(progress) {
    if (!progress) return "";
    return '<span class="ep-calendar__day-bar ep-calendar__day-bar--' + progress.band +
      '" aria-hidden="true"><span style="width:' + progress.percent + '%"></span></span>';
  }

  function renderCalendarEventChip(event, context) {
    var tables = washingTablesLabel(event, context);
    var cycleComplete = isWashingCycleComplete(event, context);
    var deadline = event.kind === "deadline";
    var cyclePlan = event.source === "cycle_plan";
    var title = eventChipTitle(event, context);
    var chipTitle = cyclePlan && event.cyclePlanState === "chained"
      ? title + " · runs"
      : title;
    var reportChip = '<span class="ep-calendar__event ' + statusClass(event.status) +
      (deadline ? " ep-calendar__event--deadline" : "") +
      (cyclePlan ? " ep-calendar__event--cycle-plan" +
        (event.cyclePlanState === "chained" ? " ep-calendar__event--cycle-chained" : "") : "") +
      // Three different things, three treatments. Extra cleaning (purple) is re-cleaning during a
      // running cycle: work done, but not cycle progress, so it must not read like a confirmed cycle
      // day. Cleaning after all three cycles are complete (blue) is ordinary work the month IS
      // credited for, so it must not read like uncounted re-cleaning either. Everything else is
      // cycle work. A date carrying more than one of them renders a chip for each, because every
      // saved report becomes its own event.
      (event.isExtra ? " ep-calendar__event--extra"
        : event.isPostCycle ? " ep-calendar__event--after-cycles" : "") +
      (tables ? " ep-calendar__event--washing-detail" : "") +
      '" title="' + escape(eventCellDescription(event, context)) + '">' +
      (tables
        ? '<span class="ep-calendar__event-title">' + escape(title) + "</span>" +
          '<span class="ep-calendar__event-tables">' + escape(tables) + "</span>"
        : escape(chipTitle)) +
      "</span>";
    if (!cycleComplete) return reportChip;
    return reportChip + '<span class="ep-calendar__event ep-calendar__event--cycle-complete" title="' +
      escape(cycleCompletionTitle(event)) + '">' + escape(cycleCompletionTitle(event)) + "</span>";
  }

  function visibleEvents(state) {
    var term = state.search.trim().toLowerCase();
    return state.events.filter(function (event) {
      if (state.rangeStart && event.date < state.rangeStart) return false;
      if (state.rangeEnd && event.date > state.rangeEnd) return false;
      if (state.plantFilter && event.plantSiteCode !== state.plantFilter) return false;
      if (state.statusFilter !== "all" && event.status !== state.statusFilter) return false;
      if (!term) return true;
      return [event.title, event.status, event.plantName, event.plantSiteCode, event.equipmentType,
        event.planPhase, (event.categories || []).join(" ")]
        .join(" ").toLowerCase().indexOf(term) !== -1;
    });
  }

  function renderPlantOptions(plants, selected, allLabel) {
    return '<option value="">' + escape(allLabel) + '</option>' +
      plants.map(function (plant) {
        return '<option value="' + escape(plant.siteCode) + '"' +
          (plant.siteCode === selected ? " selected" : "") + ">" +
          escape(plantLabel(plant)) + " (" + escape(plant.displayCode) + ")</option>";
      }).join("");
  }

  // A plant with no entry has no event to carry a status, so "Not recorded" cannot come from the
  // events list the way every other status does. It is offered explicitly and answered by
  // /api/scheduled/washing/day-activity, which reports every visible plant for a date including
  // the ones that reported nothing.
  var NOT_RECORDED = "__not_recorded";

  function renderStatusOptions(events, selected, options) {
    var statuses = [];
    events.forEach(function (event) {
      if (statuses.indexOf(event.status) === -1) statuses.push(event.status);
    });
    if (selected !== "all" && statuses.indexOf(selected) === -1) statuses.push(selected);
    statuses = statuses.filter(function (status) { return status !== NOT_RECORDED; });
    statuses.sort();
    return '<option value="all">All statuses</option>' +
      statuses.map(function (status) {
        return '<option value="' + escape(status) + '"' +
          (status === selected ? " selected" : "") + ">" +
          escape(status) + "</option>";
      }).join("") +
      (options && options.offerNotRecorded
        ? '<option value="' + NOT_RECORDED + '"' +
          (selected === NOT_RECORDED ? " selected" : "") + ">Not recorded</option>"
        : "");
  }

  function equipmentLabel(event, context) {
    return event.equipmentType || (context.type === "washing" ? "Module Cleaning" : "Preventive maintenance");
  }

  function renderEquipmentOptions(events, selected, context) {
    var labels = [];
    events.forEach(function (event) {
      var label = equipmentLabel(event, context);
      if (label && labels.indexOf(label) === -1) labels.push(label);
    });
    labels.sort();
    return '<option value="">All equipment</option>' +
      labels.map(function (label) {
        return '<option value="' + escape(label) + '"' +
          (selected === label ? " selected" : "") + ">" + escape(label) + "</option>";
      }).join("");
  }

  var DAY_STATUS_LABEL = {
    confirmed: "Recorded", awaiting: "Awaiting review", not_done: "Not done",
    rejected: "Rejected", not_reported: "Not recorded", upcoming: "Upcoming", paused: "Paused"
  };

  /**
   * The plants with nothing recorded for the summary's date.
   *
   * "Not done, with a reason" is a report; it is kept out of this list, which is only the plants
   * that said nothing at all, because those are the ones that still need chasing. A plant whose
   * washing is paused is left out for the same reason: nothing is expected of it.
   */
  function renderNotRecorded(state) {
    if (state.dayFilterLoading) {
      return '<p class="ep-calendar__empty">Checking which plants have not recorded…</p>';
    }
    if (state.dayFilterError) {
      return '<p class="ep-calendar__message ep-calendar__message--error" role="alert">' +
        escape(state.dayFilterError) + '</p>';
    }
    var all = (state.dayFilter && state.dayFilter.plants) || [];
    var missing = all.filter(function (row) { return row.status === "not_reported"; });
    if (!all.length) {
      return '<p class="ep-calendar__empty">No module cleaning plants are visible for this date.</p>';
    }
    if (!missing.length) {
      return '<p class="ep-calendar__empty">Every plant has recorded module cleaning for this date.</p>';
    }
    return '<section class="ep-calendar__pm-summary-group ep-calendar__portfolio-summary-group">' +
      '<header><span><i aria-hidden="true"></i><strong>Not recorded</strong></span>' +
        '<span class="ep-calendar__pm-summary-count">' + missing.length + '</span></header>' +
      '<div class="ep-calendar__pm-summary-list">' +
        missing.map(function (row) {
          return '<div class="ep-calendar__pm-summary-item ep-calendar__pm-summary-item--static">' +
            '<span class="ep-calendar__pm-summary-badge ep-calendar__pm-summary-badge--washing">CLEAN</span>' +
            '<strong>' + escape(row.plant) + '</strong>' +
            '<span class="ep-calendar__pm-summary-meta">' + escape(row.site_code) +
              ' · No cleaning details entered</span>' +
            '<span class="ep-calendar__day-chip ep-calendar__day-chip--not_reported">Not recorded</span>' +
          '</div>';
        }).join("") +
      '</div>' +
    '</section>';
  }

  /**
   * Which plants recorded washing on the summary's date, and which did not.
   *
   * Loaded only when the Not recorded filter is chosen, and keyed on the date it was asked for, so
   * clicking through several dates cannot leave an earlier answer on screen.
   */
  function loadDayActivity(host, state, context) {
    var wanted = state.modalDate;
    if (!wanted) return;
    if (state.dayFilter && state.dayFilter.day === wanted) return;   // already have this date
    var api = global.Solar91PortalAPI;
    if (!api) {
      state.dayFilterError = "The portal API client is not loaded.";
      renderView(host, state, context);
      return;
    }
    state.dayFilterLoading = true;
    state.dayFilterError = "";
    renderView(host, state, context);
    api.request("/api/scheduled/washing/day-activity?day=" + encodeURIComponent(wanted))
      .then(function (body) {
        if (state.modalDate !== wanted) return;   // a different date was opened meanwhile
        body.day = wanted;
        state.dayFilter = body;
        state.dayFilterLoading = false;
        renderView(host, state, context);
      })
      .catch(function (error) {
        if (state.modalDate !== wanted) return;
        state.dayFilterLoading = false;
        state.dayFilterError = error.message || "Module Cleaning for this date could not be loaded.";
        renderView(host, state, context);
      });
  }


  function renderToolbar(state, context) {
    var isPortfolio = !context.plantCode;
    return '<div class="ep-calendar__toolbar" aria-label="Calendar filters">' +
      (isPortfolio
        ? '<label class="ep-calendar__filter"><span>Plant</span><select data-calendar-filter="plant">' +
          renderPlantOptions(state.plants, state.plantFilter, "All plants") +
          '</select></label>'
        : '<span class="ep-calendar__scope">Plant calendar</span>') +
      '<label class="ep-calendar__filter ep-calendar__filter--search"><span>Search</span>' +
        '<input type="search" data-calendar-filter="search" value="' + escape(state.search) +
        '" placeholder="Search plant or activity" /></label>' +
      '<label class="ep-calendar__filter"><span>Status</span><select data-calendar-filter="status">' +
        renderStatusOptions(state.events, state.statusFilter) +
        '</select></label>' +
    '</div>';
  }

  /** The status glyphs the day card carries: inline, drawn in currentColor, no asset to load. */
  var HOVER_ICONS = {
    done: '<path d="m5 12.5 4.5 4.5L19 7"/>',
    pending: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.2V12l3 2"/>',
    rejected: '<circle cx="12" cy="12" r="8.5"/><path d="m9 9 6 6m0-6-6 6"/>',
    missed: '<path d="M12 4.5 2.6 20h18.8L12 4.5Z"/><path d="M12 10v4m0 2.4v.1"/>',
    none: '<circle cx="12" cy="12" r="8.5"/><path d="M8.2 12h7.6"/>'
  };

  function hoverIcon(kind) {
    return '<svg class="ep-calendar__hover-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
      (HOVER_ICONS[kind] || HOVER_ICONS.none) + '</svg>';
  }

  /** One fact of a saved day. A value the record does not carry draws nothing at all: the card
   *  never shows an empty row, and never stands in example text for a remark nobody wrote. */
  function hoverFact(label, value) {
    var text = value === null || value === undefined ? "" : String(value).trim();
    if (!text) return "";
    return "<div><dt>" + escape(label) + "</dt><dd>" + escape(text) + "</dd></div>";
  }

  /** The day's saved Module Cleaning records, out of the month already loaded. */
  function washingHoverEntries(state, date) {
    return state.events.filter(function (event) {
      return event.kind === "report" && event.date === date;
    });
  }

  /** How one saved day reads: its own status, never a status invented for it. */
  function washingHoverTone(event) {
    if (event.status === "Awaiting confirmation") return ["pending", "Awaiting review"];
    if (event.status === "Rejected") return ["rejected", "Rejected"];
    if (event.jobStatus !== "Done") return ["missed", "Not done"];
    return ["done", "Completed"];
  }

  /** The cycle a date belongs to: the one its record was saved against, else the one it falls in. */
  function washingCycleForDate(state, date, event) {
    var cycles = (state.washingPlant && state.washingPlant.cycles) || [];
    var saved = event && event.cycleNo
      ? cycles.find(function (cycle) { return Number(cycle.cycle_no) === Number(event.cycleNo); })
      : null;
    return saved || cycles.find(function (cycle) {
      return date >= cycle.start_date && date <= cycle.due_date;
    }) || null;
  }

  /** "Record this date", on the card itself, under exactly the conditions the drawer used to
   *  apply: the viewer may record, the day holds no report, and the date is one the sheet takes. */
  function washingHoverActions(state, date) {
    if (!(state.liveWashing && state.washingPlant)) return "";
    if (!canRecordWashing() || hasWashingReport(washingHoverEntries(state, date))) return "";
    if (date < earliestRecordDate(state) || date > (state.washingDataToday || "")) return "";
    return '<div class="ep-calendar__hover-actions">' +
      '<button type="button" class="ep-calendar__setup-submit" data-calendar-action="record-selected-day" ' +
      'data-date="' + escape(date) + '">Record this date</button></div>';
  }

  /**
   * The actions a saved day carries, under exactly the conditions the removed detail overlay
   * applied: Approve / Reject for an entry awaiting a decision this viewer may make, and extra
   * cleaning's Edit / Count as cleaning / Remove for one the server says this viewer may change.
   * The markup is assets/js/extra-cleaning.js's own, so the card, the record sheet and the Module
   * Cleaning board can never offer different actions or different wording.
   */
  function washingEntryActions(state, event) {
    var reviewReport = (state.washingReports || []).find(function (report) {
      return String(report.id) === String(event.reportId);
    });
    if (reviewReport && reviewReport.can_review) {
      return extras().reviewHTML(reviewReport, state, { attr: "data-calendar-action" });
    }
    if (event.isExtra && event.reportId && event.canEdit) {
      return extras().actionsHTML(event, state, { attr: "data-calendar-action" });
    }
    return "";
  }

  /**
   * The Module Cleaning day card, anchored beside the date it describes.
   *
   * Every value is read from the month already in hand (`state.events` and `state.washingPlant`),
   * so hovering a date asks the server for nothing. Each section is drawn only when the saved
   * record carries it: a day has a remark, a reason, both or neither, and the card says only what
   * was saved. It replaces the date drawer -- there is no overlay on this calendar any more -- so
   * it also carries the day's one action, "Record this date", when the date is eligible for one.
   */
  function renderWashingHoverCard(state, date) {
    var plant = state.washingPlant;
    if (!plant || !date) return "";
    var dayEvents = washingHoverEntries(state, date);
    var today = state.washingDataToday || "";
    // The breakdown a saved day carries (tables cleaned, which tables, the reason, the remark,
    // who recorded it, and the cycle's running confirmation count) is for the O&M Head and the
    // plant's Assignee -- the two roles who review and confirm these records -- not for a Site
    // Engineer or anyone else glancing at the same calendar. Everyone keeps the status itself and
    // the day's one action ("Record this date" when it has none yet, Approve/Reject when a
    // decision is theirs to make): hiding the figures must never hide the ability to act.
    var showFigures = canViewWashingHoverCard();
    var entries = dayEvents.map(function (event) {
      var tone = washingHoverTone(event);
      return '<article class="ep-calendar__hover-entry ep-calendar__hover-entry--' + tone[0] + '">' +
        '<p class="ep-calendar__hover-status">' + hoverIcon(tone[0]) +
          '<strong>' + escape(extras().cycleLabel(event) || "Module Cleaning") + '</strong>' +
          '<span>' + escape(tone[1]) + '</span></p>' +
        (showFigures
          ? '<dl class="ep-calendar__hover-facts">' +
              hoverFact("Tables cleaned", event.jobStatus === "Done" ? event.tablesCleaned : null) +
              hoverFact("Table range", event.jobStatus === "Done" ? event.tablesList : "") +
              hoverFact("Reason", event.exceptionReason) +
              hoverFact("Remark", event.remarks) +
              hoverFact("Recorded by", event.reportedBy) +
            '</dl>'
          : "") +
        (event.isExtra
          ? '<p class="ep-calendar__hover-note">Re-cleaning · calendar record only, never counted</p>'
          : event.isPostCycle
            ? '<p class="ep-calendar__hover-note">Cleaning after the three cycles · counts towards the month</p>'
            : "") +
        washingEntryActions(state, event) +
      '</article>';
    }).join("");
    if (!entries) {
      // Nothing was saved for this date. A day that has been and gone is "Not recorded"; a date
      // still ahead is missing nothing, and neither is given a reason nobody wrote.
      var past = !!today && date <= today;
      entries = '<article class="ep-calendar__hover-entry ep-calendar__hover-entry--none">' +
        '<p class="ep-calendar__hover-status">' + hoverIcon("none") +
          '<strong>' + (past ? "Not recorded" : "Nothing recorded yet") + '</strong></p>' +
        '<p class="ep-calendar__hover-empty">' +
          (past
            ? "No Module Cleaning report has been saved for this date."
            : "This date has not arrived yet.") +
        '</p></article>';
    }
    var cycle = washingCycleForDate(state, date, dayEvents[0]);
    var tableCount = Number(plant.table_count) || 0;
    var cycleLine = cycle && showFigures
      ? [
          "Cycle " + cycle.cycle_no,
          tableCount ? cycle.confirmed + " of " + tableCount + " tables confirmed" : "",
          Number(cycle.pending) ? cycle.pending + " awaiting review" : "",
          cycle.due_date ? "due " + displayDate(cycle.due_date) : ""
        ].filter(Boolean).join(" · ")
      : "";
    return '<div class="ep-calendar__hover-head"><strong>' + escape(displayDate(date)) + '</strong>' +
        '<span>' + escape(plant.site_code || "") + '</span></div>' +
      entries +
      (cycleLine ? '<p class="ep-calendar__hover-cycle">' + escape(cycleLine) + '</p>' : "") +
      washingHoverActions(state, date);
  }

  function renderPreventiveHoverCard(state, date) {
    var jobs = state.events.filter(function (event) {
      return event.date === date;
    });
    if (!jobs.length) return "";

    var plant = state.plants.find(function (item) {
      return item.siteCode === active.context.plantCode;
    });
    var plannedCount = jobs.filter(function (event) {
      return event.source === "cycle_plan";
    }).length;
    var savedCount = jobs.length - plannedCount;
    var assignees = [];
    jobs.forEach(function (event) {
      if (event.source === "cycle_plan") return;
      var name = (event.assignee || "").trim();
      if (name && assignees.indexOf(name) === -1) assignees.push(name);
    });
    var summary = [
      plannedCount ? plannedCount + " planned" : "",
      savedCount ? savedCount + (savedCount === 1 ? " saved job" : " saved jobs") : ""
    ].filter(Boolean).join(" · ");
    var jobCards = jobs.map(function (event) {
      var isPlan = event.source === "cycle_plan";
      var unit = event.unitNo && event.totalUnits
        ? "Unit " + event.unitNo + " of " + event.totalUnits
        : isPlan
          ? (event.cyclePlanState === "chained" ? "Chained run" : "Planned day")
          : event.status;
      var description = [event.title, event.frequency,
        isPlan && event.categories ? event.categories.join(", ") : ""].filter(Boolean).join(" · ");
      return '<div class="ep-calendar__pm-tip-job' +
        (isPlan ? " ep-calendar__pm-tip-job--cycle-plan" : "") + '">' +
        '<div class="ep-calendar__pm-tip-job-head"><strong>' +
          escape(isPlan ? "Planned phase" : equipmentLabel(event, active.context)) +
          '</strong><span>' + escape(unit) + '</span></div>' +
        '<p>' + escape(description) + '</p>' +
        (isPlan && event.plannedDate !== event.scheduledDate
          ? '<small>Planned ' + escape(displayDate(event.plannedDate)) + ' · Runs ' +
            escape(displayDate(event.scheduledDate)) + '</small>'
          : "") +
      '</div>';
    }).join("");
    return '<div class="ep-calendar__pm-tip-head"><strong>' +
        escape(plant ? plantLabel(plant) : jobs[0].plantName || "Selected plant") + '</strong>' +
        '<span>' + escape(plant ? plant.displayCode : jobs[0].plantSiteCode || "") + '</span></div>' +
      '<p class="ep-calendar__pm-tip-date">' + escape(displayDate(date)) + " · " +
        jobs.length + (jobs.length === 1 ? " item" : " items") + '</p>' +
      '<div class="ep-calendar__pm-tip-jobs">' + jobCards + '</div>' +
      '<div class="ep-calendar__pm-tip-foot"><span>' + escape(summary) + '</span>' +
        '<span>' + escape(assignees.join(", ") || "No saved work-order assignee") + '</span></div>';
  }

  function positionWashingTooltip(host, day) {
    var tooltip = host.querySelector("[data-calendar-hover-card]");
    if (!tooltip || !day) return;
    var rect = day.getBoundingClientRect();
    var tipRect = tooltip.getBoundingClientRect();
    var gap = 10;
    var left = Math.max(8, Math.min(rect.left, global.innerWidth - tipRect.width - 8));
    // The Module Cleaning day card sits below its date, so the date it describes stays in sight;
    // it goes above only when there is no room below. The PM card keeps its original placement.
    var below = tooltip.classList.contains("ep-calendar__wash-hover-card--day");
    var top = below ? rect.bottom + gap : rect.top - tipRect.height - gap;
    if (below && top + tipRect.height > global.innerHeight - 8 &&
        rect.top - tipRect.height - gap >= 8) {
      top = rect.top - tipRect.height - gap;
    } else if (!below && top < 8) {
      top = rect.bottom + gap;
    }
    if (top + tipRect.height > global.innerHeight - 8) {
      top = Math.max(8, global.innerHeight - tipRect.height - 8);
    }
    tooltip.style.left = left + "px";
    tooltip.style.top = top + "px";
  }

  /** The plant's own Module Cleaning calendar: the one whose dates open no drawer, only a card. */
  function isPlantWashingCalendar(state, context) {
    return !!(context && context.type === "washing" && context.plantCode &&
      state.liveWashing && state.washingPlant);
  }

  function showCalendarHoverCard(host, state, context, day, pinned) {
    if (!day) return;
    var isWashing = isPlantWashingCalendar(state, context);
    var isPlantPM = context.type === "pm" && !!context.plantCode;
    if (!isWashing && !isPlantPM) return;
    var tooltip = host.querySelector("[data-calendar-hover-card]");
    if (!tooltip) return;
    var content = isWashing
      ? renderWashingHoverCard(state, day.dataset.date)
      : renderPreventiveHoverCard(state, day.dataset.date);
    if (!content) {
      hideWashingTooltip(host, state);
      return;
    }
    // Already showing this very date off this very load: leave it alone rather than rebuild it
    // under the pointer. A pin still has to be applied -- the card itself does not change.
    var unchanged = tooltip.dataset.date === day.dataset.date &&
      tooltip.dataset.requestId === String(state.requestId) && !tooltip.hidden;
    if (!unchanged) {
      tooltip.innerHTML = content;
      tooltip.dataset.hoverKind = isWashing ? "washing" : "pm";
      tooltip.dataset.date = day.dataset.date;
      tooltip.dataset.requestId = String(state.requestId);
      tooltip.classList.toggle(
        "ep-calendar__wash-hover-card--reason",
        isWashing && content.indexOf("ep-calendar__wash-reason") !== -1
      );
      tooltip.classList.toggle("ep-calendar__wash-hover-card--day", isWashing);
      tooltip.hidden = false;
    }
    // Pinned (a click, or a tap on a touch screen, where there is no hovering): the card stays
    // until the date is tapped again, Escape, or a click away from it.
    if (pinned) {
      tooltip.dataset.pinned = "1";
      tooltip.classList.add("is-pinned");
      if (state) state.pinnedDate = day.dataset.date;
    } else if (!tooltip.dataset.pinned) {
      tooltip.classList.remove("is-pinned");
    }
    positionWashingTooltip(host, day);
  }

  function hideWashingTooltip(host, state) {
    var tooltip = host.querySelector("[data-calendar-hover-card]");
    if (state) state.pinnedDate = "";
    if (!tooltip) return;
    tooltip.hidden = true;
    tooltip.dataset.date = "";
    delete tooltip.dataset.pinned;
    tooltip.classList.remove("is-pinned");
  }

  /** True while the card is held open by a click or tap, so hovering away must not close it. */
  function hoverCardPinned(host) {
    var tooltip = host.querySelector("[data-calendar-hover-card]");
    return !!(tooltip && !tooltip.hidden && tooltip.dataset.pinned);
  }

  function renderCalendarGrid(state, events, hoverEnabled, hoverId, context) {
    var parts = monthParts(state.month);
    var firstDay = new Date(parts.year, parts.month - 1, 1).getDay();
    var daysInMonth = new Date(parts.year, parts.month, 0).getDate();
    var week = state.span === "week";
    // In week view the seven cells start at the shown week's Sunday, which may fall in the
    // month before; `dayNumber` stays an offset from the 1st, so a day outside the month is
    // drawn the same way the month grid draws its leading and trailing cells.
    var cells = week ? 7 : Math.ceil((firstDay + daysInMonth) / 7) * 7;
    var offset = week
      ? firstDay + Math.round((dateFromKey(state.weekStart) - new Date(parts.year, parts.month - 1, 1)) / 86400000)
      : 0;
    var eventsByDate = {};
    events.forEach(function (event) {
      if (!eventsByDate[event.date]) eventsByDate[event.date] = [];
      eventsByDate[event.date].push(event);
    });

    var weekdays = WEEKDAYS.map(function (day) {
      return '<div class="ep-calendar__weekday" role="columnheader">' + day + "</div>";
    }).join("");
    var days = "";
    for (var index = 0; index < cells; index += 1) {
      var dayNumber = index + offset - firstDay + 1;
      var inMonth = dayNumber > 0 && dayNumber <= daysInMonth;
      var date = inMonth
        ? state.month + "-" + pad2(dayNumber)
        : "";
      var dayEvents = date ? (eventsByDate[date] || []) : [];
      var dayProgress = pmDayProgress(dayEvents, context);
      var isToday = date === monthKey(new Date()) + "-" + pad2(new Date().getDate());
      var tooltip = date
        ? (state.tooltips[date] || (dayEvents.length
          ? dayEvents.map(function (event) { return eventCellDescription(event, context); }).join("; ")
          : "No module cleaning report or cycle deadline recorded for this date."))
        : "";
      var plainDay = !!(state.liveWashing && state.washingPlant);
      // "Not recorded" is a statement about a day that has been and gone: nothing is missing on a
      // date that has not arrived yet, and saying so turns a whole empty month ahead into a wall
      // of red. The cut-off is the same business date that decides whether a day can be recorded
      // at all (see `recordSelectedDay`), not the browser's clock, and an unknown business date
      // claims nothing. Days outside the shown month are not this month's to report on.
      var washingToday = state.washingDataToday || "";
      var showNotRecorded = plainDay && inMonth && !hasWashingReport(dayEvents) &&
        !!washingToday && date <= washingToday;

      var classes = "ep-calendar__day";
      if (!inMonth) classes += " ep-calendar__day--outside";
      if (isToday) classes += " ep-calendar__day--today";
      // Every in-month day opens its drawer. The plant's Module Cleaning calendar lists its chips
      // in full (see `plainDay` below) instead of "+N more", but it must still OPEN: the drawer is
      // the only way to reach a record's details, and the Edit / Remove / Count-as-cleaning actions
      // on an extra-cleaning entry live there. Without the action the day did nothing at all.
      days += '<button type="button" class="' + classes + '"' +
        (inMonth ? ' data-calendar-action="open-date" data-date="' + date + '"' : " disabled") +
        (inMonth
        ? (hoverEnabled ? ' aria-describedby="' + hoverId + '"' : "") +
          ' aria-label="' + escape(displayDate(date) + ", " + dayEvents.length +
            " calendar items" +
            (dayProgress
              ? ". " + dayProgress.done + " of " + dayProgress.total + " done" +
                (dayProgress.overdue ? ", " + dayProgress.overdue + " overdue" : "")
              : "") +
            (showNotRecorded ? ". No Module Cleaning report recorded" : "") +
            (tooltip ? ". " + tooltip : "")) + '"'
        : ' aria-hidden="true"') +
        '><span class="ep-calendar__day-top">' + renderPMDayCount(dayProgress) +
        '<span class="ep-calendar__day-number">' + (inMonth ? dayNumber : "") + "</span></span>" +
        renderPMDayBar(dayProgress) +
        (dayEvents.length || showNotRecorded
          ? '<span class="ep-calendar__day-events">' + (plainDay ? dayEvents : dayEvents.slice(0, 2)).map(function (event) {
              return renderCalendarEventChip(event, context);
            }).join("") +
            (!plainDay && dayEvents.length > 2
              ? '<span class="ep-calendar__more">+' + (dayEvents.length - 2) + " more</span>"
              : "") +
            (showNotRecorded
              ? '<span class="ep-calendar__not-recorded">Not recorded</span>'
              : "") +
            "</span>"
          : '<span class="ep-calendar__day-empty"></span>') +
      "</button>";
    }
    return '<div class="ep-calendar__grid ep-calendar__grid--weeks-' + (cells / 7) +
      (week ? " ep-calendar__grid--week" : "") +
      '" role="grid" aria-label="' + escape(week ? displayWeek(state.weekStart) : displayMonth(state.month)) + '">' +
      weekdays + days + "</div>";
  }

  function renderEventCards(events, context, state) {
    if (!events.length) {
      return '<p class="ep-calendar__empty">' +
        "No calendar items match this date and filter." + '</p>';
    }
    return '<div class="ep-calendar__event-list">' + events.map(function (event) {
      var typeLabel = context.type === "pm" ? "Preventive maintenance" : "Module Cleaning";
      var activityDay = Number(event.date.slice(8, 10));
      var cycleNumber = event.cycleNo || (activityDay <= 10 ? 1 : (activityDay <= 20 ? 2 : 3));
      var cycle = event.source === "cycle_plan"
        ? (event.cyclePlanState === "chained" ? "Chained run" : "Planned day")
        : context.type === "washing"
        ? "Cycle " + cycleNumber + " · " + event.date.slice(0, 7)
        : "Scheduled activity · " + event.date.slice(0, 7);
      var eventIndex = state.events.indexOf(event);
      // Opening the day must not turn extra cleaning back into an ordinary confirmed day: it carries
      // the same purple as its grid chip and says which cycle it happened DURING, never "Cycle 3" as
      // though it were that cycle's work.
      return '<button type="button" class="ep-calendar__event-card' +
        (event.isExtra ? " ep-calendar__event-card--extra"
          : event.isPostCycle ? " ep-calendar__event-card--after-cycles"
            : event.source === "cycle_plan" ? " ep-calendar__event-card--cycle-plan" : "") +
        '" data-calendar-event-index="' + eventIndex + '">' +
        '<span class="ep-calendar__event-card-top"><strong>' + escape(equipmentLabel(event, context)) +
          '</strong>' + (event.isExtra ? '<span class="ep-calendar__extra-badge">Extra</span>'
            : event.isPostCycle ? '<span class="ep-calendar__after-badge">After cycles</span>'
              : event.source === "cycle_plan" ? '<span class="ep-calendar__plan-badge">' +
                (event.cyclePlanState === "chained" ? "Chained run" : "Planned") + '</span>' : "") +
          '<span class="' + statusClass(event.status) + '">' + escape(event.status) + '</span></span>' +
        '<span class="ep-calendar__event-card-title">' + escape(event.title) + '</span>' +
        '<span class="ep-calendar__event-card-meta">' +
          escape(event.plantName || (context.plantCode ? "Selected plant" : "Plant not provided")) +
          (event.plantSiteCode ? " · " + escape(event.plantSiteCode) : "") +
          " · " + escape(event.isExtra || event.isPostCycle
            ? extras().cycleLabel({ cycleNo: cycleNumber, isExtra: event.isExtra,
                                    isPostCycle: event.isPostCycle })
            : cycle) + '</span>' +
        (event.isExtra
          ? '<span class="ep-calendar__event-card-extra-note">Re-cleaning · calendar record only, never counted</span>'
          : event.isPostCycle
            ? '<span class="ep-calendar__event-card-after-note">Cleaning after the three cycles · counts towards the month</span>'
            : event.source === "cycle_plan"
              ? '<span class="ep-calendar__event-card-plan-note">' +
                escape((event.categories || []).join(", ")) + '</span>'
            : "") +
        '<span class="ep-calendar__event-card-open">View details →</span>' +
      '</button>';
    }).join("") + "</div>";
  }

  function renderPlantPMSummaryEvents(events, state) {
    if (!events.length) {
      return '<p class="ep-calendar__empty">No Preventive Maintenance items match this search.</p>';
    }
    return '<section class="ep-calendar__pm-summary-group">' +
      '<header><span><i aria-hidden="true"></i><strong>Preventive Maintenance</strong></span>' +
        '<span class="ep-calendar__pm-summary-count">' + events.length + '</span></header>' +
      '<div class="ep-calendar__pm-summary-list">' +
        events.map(function (event) {
          var eventIndex = state.events.indexOf(event);
          var unit = event.unitNo && event.totalUnits
            ? "Unit " + event.unitNo + " of " + event.totalUnits
            : "";
          var meta = [
            event.plantName,
            unit,
            event.frequency,
            event.title,
            event.source === "cycle_plan" ? (event.categories || []).join(", ") : "",
            event.source === "cycle_plan"
              ? (event.cyclePlanState === "chained" ? "Chained run" : "Planned day") +
                (event.plannedDate !== event.scheduledDate
                  ? " · Planned " + displayDate(event.plannedDate) +
                    " · Runs " + displayDate(event.scheduledDate)
                  : "")
              : ""
          ].filter(Boolean).join(" · ");
          return '<button type="button" class="ep-calendar__pm-summary-item' +
            (event.source === "cycle_plan" ? " ep-calendar__pm-summary-item--cycle-plan" : "") +
            '" data-calendar-event-index="' +
            eventIndex + '">' +
            '<span class="ep-calendar__pm-summary-badge' +
              (event.source === "cycle_plan" ? " ep-calendar__pm-summary-badge--cycle-plan" : "") + '">' +
              (event.source === "cycle_plan"
                ? (event.cyclePlanState === "chained" ? "RUN" : "PLAN")
                : "PM") + '</span>' +
            '<strong>' + escape(equipmentLabel(event, { type: "pm" })) + '</strong>' +
            '<span class="ep-calendar__pm-summary-meta">' + escape(meta) + '</span>' +
            '<span class="ep-calendar__pm-summary-status">' + escape(event.status) + '</span>' +
          '</button>';
        }).join("") +
      '</div>' +
    '</section>';
  }

  function renderPortfolioSummaryEvents(events, context, state) {
    var title = context.type === "pm" ? "Preventive Maintenance" : "Module Cleaning";
    if (!events.length) {
      return '<p class="ep-calendar__empty">No calendar items match these filters.</p>';
    }

    return '<section class="ep-calendar__pm-summary-group ep-calendar__portfolio-summary-group">' +
      '<header><span><i aria-hidden="true"></i><strong>' + escape(title) + '</strong></span>' +
        '<span class="ep-calendar__pm-summary-count">' + events.length + '</span></header>' +
      '<div class="ep-calendar__pm-summary-list">' +
        events.map(function (event) {
          var eventIndex = state.events.indexOf(event);
          var unit = event.unitNo && event.totalUnits
            ? "Unit " + event.unitNo + " of " + event.totalUnits
            : "";
          var cycle = event.cycleNo
            ? (event.isExtra ? "During cycle " + event.cycleNo
               : event.isPostCycle ? "After cycle " + event.cycleNo
               : "Cycle " + event.cycleNo) : "";
          var meta = [
            event.plantName,
            event.plantSiteCode,
            unit || cycle,
            event.reference,
            event.title,
            event.source === "cycle_plan" ? (event.categories || []).join(", ") : "",
            event.source === "cycle_plan"
              ? (event.cyclePlanState === "chained" ? "Chained run" : "Planned day") +
                (event.plannedDate !== event.scheduledDate
                  ? " · Planned " + displayDate(event.plannedDate) +
                    " · Runs " + displayDate(event.scheduledDate)
                  : "")
              : ""
          ].filter(Boolean).join(" · ");
          return '<button type="button" class="ep-calendar__pm-summary-item' +
            (event.isExtra ? " ep-calendar__pm-summary-item--extra"
              : event.isPostCycle ? " ep-calendar__pm-summary-item--after-cycles"
                : event.source === "cycle_plan" ? " ep-calendar__pm-summary-item--cycle-plan" : "") +
            '" data-calendar-event-index="' + eventIndex + '">' +
            '<span class="ep-calendar__pm-summary-badge' +
              (event.isExtra ? " ep-calendar__pm-summary-badge--extra"
                : event.isPostCycle ? " ep-calendar__pm-summary-badge--after-cycles"
                : event.source === "cycle_plan" ? " ep-calendar__pm-summary-badge--cycle-plan"
                  : context.type === "washing" ? " ep-calendar__pm-summary-badge--washing" : "") + '">' +
              (event.isExtra ? "EXTRA" : event.isPostCycle ? "AFTER"
                : event.source === "cycle_plan" ? (event.cyclePlanState === "chained" ? "RUN" : "PLAN")
                  : context.type === "pm" ? "PM" : "CLEAN") + '</span>' +
            '<strong>' + escape(equipmentLabel(event, context)) + '</strong>' +
            '<span class="ep-calendar__pm-summary-meta">' + escape(meta) + '</span>' +
            '<span class="ep-calendar__pm-summary-status">' + escape(event.status) + '</span>' +
          '</button>';
        }).join("") +
      '</div>' +
    '</section>';
  }

  function renderEventDetail(state, context) {
    // The plant's Module Cleaning calendar has no date drawer, so it has no "View details" overlay
    // inside one either. Its dates are read on the card anchored beside them; the saved record and
    // its own actions stay where they have always also been -- the record sheet and the Module
    // Cleaning board, with the same role checks.
    if (isPlantWashingCalendar(state, context)) return "";
    if (!state.modalDate || state.detailEventIndex === null) return "";
    var event = state.events[Number(state.detailEventIndex)];
    if (!event || event.date !== state.modalDate) return "";
    var fields = [
      ["Plant", event.plantName || "Plant not provided"],
      ["Site code", event.plantSiteCode],
      ["Activity", context.type === "pm" ? "Preventive maintenance" : "Module Cleaning"],
      ["Equipment", equipmentLabel(event, context)],
      ["Reference", event.reference],
      ["Date", displayDate(event.date)],
      ["Status", event.status],
      ["Assigned to", event.assignee || event.reportedBy],
      ["Unit", event.unitNo && event.totalUnits ? event.unitNo + " of " + event.totalUnits : ""],
      ["Frequency", event.frequency],
      ["Completed on", event.completedOn ? displayDate(event.completedOn) : ""],
      ["Work categories", event.categories ? event.categories.join(", ") : ""],
      ["Planned day", event.source === "cycle_plan" && event.plannedDate
        ? displayDate(event.plannedDate) : ""],
      ["Run day", event.source === "cycle_plan" && event.scheduledDate
        ? displayDate(event.scheduledDate) : ""],
      // Extra cleaning belongs to no cycle's progress; naming the cycle plainly would read as if
      // it did. The banner below carries the full explanation. The wording comes from the shared
      // module, so the Module Cleaning board names the same entry the same way.
      ["Cycle", extras().cycleLabel(event)],
      ["Tables cleaned", event.tablesCleaned],
      ["Which tables", event.tablesList],
      ["Exception", event.exceptionReason],
      ["Remarks", event.remarks]
    ].filter(function (field) {
      return field[1] !== "" && field[1] !== null && field[1] !== undefined;
    });
    // Edit / Count as cleaning (not extra) / Remove, and the two-step remove confirm, are drawn
    // by assets/js/extra-cleaning.js -- the same markup, wording and disabled states the Module
    // Cleaning board shows, so the two screens can never offer different actions.
    var extraActions = "";
    var reviewReport = (state.washingReports || []).find(function (report) {
      return String(report.id) === String(event.reportId);
    });
    if (reviewReport && reviewReport.can_review) {
      extraActions = extras().reviewHTML(reviewReport, state, { attr: "data-calendar-action" });
    } else if (event.isExtra && event.reportId && event.canEdit) {
      extraActions = extras().actionsHTML(event, state, { attr: "data-calendar-action" });
    } else if (event.source === "cycle_plan") {
      extraActions = '<p class="ep-calendar__detail-note">Cycle-plan marker only; no work order has been generated from this phase yet.</p>';
    } else {
      extraActions = '<p class="ep-calendar__detail-note">Saved record, shown read-only.</p>';
    }
    return '<div class="ep-calendar__modal ep-calendar__event-detail-modal' +
      (event.isExtra ? " ep-calendar__event-detail-modal--extra"
        : event.isPostCycle ? " ep-calendar__event-detail-modal--after-cycles" : "") + '" data-calendar-event-detail>' +
      '<button class="ep-calendar__backdrop" type="button" data-calendar-action="close-event-detail" aria-label="Close activity details"></button>' +
      '<section class="ep-calendar__dialog ep-calendar__event-detail-dialog" role="dialog" aria-modal="true" aria-labelledby="calendar-event-detail-title">' +
        '<header class="ep-calendar__dialog-head"><div>' +
          '<h2 id="calendar-event-detail-title">' + escape(context.type === "pm" ? "Preventive Maintenance activity" : "Module Cleaning activity") + '</h2>' +
        '</div><button type="button" class="ep-calendar__close" data-calendar-action="close-event-detail" aria-label="Close">×</button></header>' +
        '<div class="ep-calendar__event-detail-body">' +
          '<button type="button" class="ep-calendar__close-button" data-calendar-action="close-event-detail">‹ Back to the day</button>' +
          '<div class="ep-calendar__detail">' +
            '<div class="ep-calendar__detail-banner"><strong>' + escape(event.title) +
              '</strong><span>' + escape(event.reference || displayDate(event.date)) + '</span></div>' +
            '<div class="ep-calendar__detail-chips"><span>' + escape(equipmentLabel(event, context)) +
              '</span>' + (event.isExtra ? '<span class="ep-calendar__extra-badge">Extra cleaning</span>'
                : event.isPostCycle ? '<span class="ep-calendar__after-badge">After the three cycles</span>'
                  : event.source === "cycle_plan" ? '<span class="ep-calendar__plan-badge">' +
                    (event.cyclePlanState === "chained" ? "Chained run" : "Planned") + '</span>' : "") +
              '<span>' + escape(event.status) + '</span></div>' +
            (event.isExtra
              ? '<p class="ep-calendar__detail-extra-note">Extra cleaning is a calendar entry only: it never ' +
                'counts towards cycle progress or plant compliance, whenever it was done. Cleaning carried out ' +
                'after all three cycles are complete belongs on the cycle sheet as an ordinary day, where it does ' +
                'count towards the month.</p>'
              : event.isPostCycle
                ? '<p class="ep-calendar__detail-after-note">Cleaning carried out after all three cycles were ' +
                  'complete. This is ordinary work, not re-cleaning: it counts towards the month and can take the ' +
                  'plant above 100%. It is kept on the last cycle because the month has no fourth cycle.</p>'
                : "") +
            '<dl class="ep-calendar__detail-fields">' +
              fields.map(function (field) {
                var value = field[0] === "Plant" && event.plantSiteCode
                  ? '<button type="button" class="ep-plantlink" data-open-plant="' +
                    escape(event.plantSiteCode) + '" data-open-plant-page="' + context.type +
                    '" title="Open this plant\'s ' +
                    escape(context.type === "pm" ? "Preventive Maintenance" : "Module Cleaning") +
                    ' page">' + escape(field[1]) + '</button>'
                  : escape(field[1]);
                return "<div><dt>" + escape(field[0]) + "</dt><dd>" + value + "</dd></div>";
              }).join("") +
            '</dl>' +
            extraActions +
          '</div>' +
        '</div>' +
      '</section>' +
    '</div>';
  }

  function modalEvents(state, context) {
    var term = state.modalSearch.trim().toLowerCase();
    return state.events.filter(function (event) {
      if (event.date !== state.modalDate) return false;
      if (state.modalPlant && event.plantSiteCode !== state.modalPlant) return false;
      if (state.modalStatus !== "all" && event.status !== state.modalStatus) return false;
      if (state.modalEquipment && equipmentLabel(event, context) !== state.modalEquipment) return false;
      if (!term) return true;
      return [event.title, event.status, event.plantName, event.plantSiteCode,
        event.equipmentType, event.reference, event.assignee, event.reportedBy]
        .join(" ").toLowerCase().indexOf(term) !== -1;
    });
  }

  function renderModal(state, context) {
    if (isPlantWashingCalendar(state, context)) return "";   // the day card replaced this drawer
    if (!state.modalDate) return "";
    var events = modalEvents(state, context);
    var typeLabel = context.type === "pm" ? "Preventive Maintenance" : "Module Cleaning";
    if (!context.plantCode) {
      var totalActivities = state.events.filter(function (event) {
        return event.date === state.modalDate;
      }).length;
      var summaryDate = new Intl.DateTimeFormat("en-IN", {
        weekday: "long", day: "numeric", month: "long", year: "numeric"
      }).format(new Date(state.modalDate + "T12:00:00"));
      var availableEvents = state.events.filter(function (event) {
        return event.date === state.modalDate;
      });
      return '<div class="ep-calendar__modal ep-calendar__pm-summary-modal ep-calendar__portfolio-summary-modal" data-calendar-modal>' +
        '<button class="ep-calendar__backdrop" type="button" data-calendar-action="close-modal" aria-label="Close daily summary"></button>' +
        '<section class="ep-calendar__dialog" role="dialog" aria-modal="true" aria-labelledby="calendar-dialog-title">' +
          '<header class="ep-calendar__pm-summary-head"><h2 id="calendar-dialog-title">Daily summary</h2>' +
            '<button type="button" class="ep-calendar__close" data-calendar-action="close-modal" aria-label="Close">×</button></header>' +
          '<div class="ep-calendar__pm-summary-body">' +
            '<p class="ep-calendar__pm-summary-date">' + escape(summaryDate) + " · " +
              totalActivities + (totalActivities === 1 ? " activity" : " activities") + '</p>' +
            '<label class="ep-calendar__pm-summary-search"><span class="ep-sr-only">Search this date</span>' +
              '<input type="search" data-calendar-filter="modal-search" value="' +
                escape(state.modalSearch) + '" placeholder="Search plant, reference, status..." /></label>' +
            '<div class="ep-calendar__portfolio-summary-filters">' +
              '<label><span class="ep-sr-only">Filter by plant</span><select data-calendar-filter="modal-plant">' +
                renderPlantOptions(state.plants, state.modalPlant, "All plants") +
              '</select></label>' +
              '<label><span class="ep-sr-only">Filter by equipment</span><select data-calendar-filter="modal-equipment">' +
                renderEquipmentOptions(availableEvents, state.modalEquipment, context) +
              '</select></label>' +
              '<label><span class="ep-sr-only">Filter by status</span><select data-calendar-filter="modal-status">' +
                renderStatusOptions(availableEvents, state.modalStatus,
                                    { offerNotRecorded: context.type === "washing" }) +
              '</select></label>' +
            '</div>' +
            (state.modalStatus === NOT_RECORDED
              ? renderNotRecorded(state)
              : renderPortfolioSummaryEvents(events, context, state)) +
          '</div>' +
        '</section>' +
      '</div>';
    }
    if (context.type === "pm" && context.plantCode) {
      var selectedPlant = state.plants.find(function (item) {
        return item.siteCode === context.plantCode;
      });
      var totalActivities = state.events.filter(function (event) {
        return event.date === state.modalDate;
      }).length;
      var summaryDate = new Intl.DateTimeFormat("en-IN", {
        weekday: "long", day: "numeric", month: "long", year: "numeric"
      }).format(new Date(state.modalDate + "T12:00:00"));
      return '<div class="ep-calendar__modal ep-calendar__pm-summary-modal" data-calendar-modal>' +
        '<button class="ep-calendar__backdrop" type="button" data-calendar-action="close-modal" aria-label="Close daily summary"></button>' +
        '<section class="ep-calendar__dialog" role="dialog" aria-modal="true" aria-labelledby="calendar-dialog-title">' +
          '<header class="ep-calendar__pm-summary-head"><h2 id="calendar-dialog-title">Daily summary</h2>' +
            '<button type="button" class="ep-calendar__close" data-calendar-action="close-modal" aria-label="Close">×</button></header>' +
          '<div class="ep-calendar__pm-summary-body">' +
            '<p class="ep-calendar__pm-summary-date">' + escape(summaryDate) + " · " +
              totalActivities + (totalActivities === 1 ? " activity" : " activities") +
              (selectedPlant ? " · " + escape(plantLabel(selectedPlant)) : "") + '</p>' +
            '<label class="ep-calendar__pm-summary-search"><span class="ep-sr-only">Search jobs for this date</span>' +
              '<input type="search" data-calendar-filter="modal-search" value="' +
                escape(state.modalSearch) + '" placeholder="Search plant, reference, status..." /></label>' +
            renderPlantPMSummaryEvents(events, state) +
          '</div>' +
        '</section>' +
      '</div>';
    }
    var filters = !context.plantCode
      ? '<div class="ep-calendar__modal-filters">' +
          '<label><span>Search this date</span><input type="search" data-calendar-filter="modal-search" value="' +
            escape(state.modalSearch) + '" placeholder="Plant, equipment, activity or status" /></label>' +
          '<label><span>Plant</span><select data-calendar-filter="modal-plant">' +
            renderPlantOptions(state.plants, state.modalPlant, "All plants") +
          '</select></label>' +
          '<label><span>Equipment</span><select data-calendar-filter="modal-equipment">' +
            renderEquipmentOptions(state.events.filter(function (event) { return event.date === state.modalDate; }),
              state.modalEquipment, context) +
          '</select></label>' +
          '<label><span>Status</span><select data-calendar-filter="modal-status">' +
            renderStatusOptions(state.events.filter(function (event) { return event.date === state.modalDate; }),
              state.modalStatus) +
          '</select></label></div>'
      : '<p class="ep-calendar__modal-scope">Showing this plant only.</p>';
    var dayHasWashingReport = hasWashingReport(state.events.filter(function (event) {
      return event.date === state.modalDate;
    }));
    var eventCards = renderEventCards(events, context, state);
    if (context.type === "washing" && state.liveWashing && !dayHasWashingReport) {
      eventCards = '<p class="ep-calendar__not-recorded-message">No Module Cleaning report recorded for this date.</p>' +
        (events.length ? eventCards : "");
    }
    var recordSelectedDay = context.type === "washing" && state.liveWashing && state.washingPlant &&
      !dayHasWashingReport && canRecordWashing() &&
      state.modalDate >= earliestRecordDate(state) &&
      state.modalDate <= (state.washingDataToday || "");
    return '<div class="ep-calendar__modal ep-calendar__modal--drawer" data-calendar-modal>' +
      '<button class="ep-calendar__backdrop" type="button" data-calendar-action="close-modal" aria-label="Close date details"></button>' +
      '<section class="ep-calendar__dialog ep-calendar__drawer" role="dialog" aria-modal="true" aria-labelledby="calendar-dialog-title">' +
        '<header class="ep-calendar__dialog-head"><div>' +
          '<h2 id="calendar-dialog-title">' + escape(typeLabel) + '</h2>' +
        '</div><button type="button" class="ep-calendar__close" data-calendar-action="close-modal" aria-label="Close">×</button></header>' +
        '<div class="ep-calendar__drawer-body"><p class="ep-calendar__drawer-date">' +
          escape(displayDate(state.modalDate)) +
          (context.plantCode ? " · " + escape((state.plants.find(function (item) {
            return item.siteCode === context.plantCode;
          }) || {}).displayName || context.plantCode) : " · Portfolio") +
        '</p>' +
        filters +
        eventCards +
        '</div><footer class="ep-calendar__drawer-footer"><span>' +
          (context.type === "pm" ? "Saved work orders and plan markers · Read only" :
            recordSelectedDay ? "Enter the missing report for this date." : "Saved records · Read only") + '</span>' +
          (recordSelectedDay
            ? '<button type="button" class="ep-calendar__setup-submit" data-calendar-action="record-selected-day">Record this date</button>'
            : "") +
          '<button type="button" class="ep-calendar__close-button" data-calendar-action="close-modal">Close</button></footer>' +
      '</section>' +
    '</div>';
  }

  /** Who the server lets change extra cleaning and the sheet: the O&M Head, or an active Assignee. */
  function canManageWashing() {
    return extras().canManage();
  }

  function canRecordWashing() {
    return extras().canRecord();
  }

  /** Who may OPEN "Set up module cleaning". The O&M Head and Assignees may change it; Administration
   *  may only read it, which the dialog enforces by disabling every field for them. Mirrors
   *  _can_view_washing_setup / WASHING_READ_ONLY_ROLES in app/scheduled/washing_cycles.py. */
  function canViewWashingSetup() {
    var user = global.Solar91PortalAPI && global.Solar91PortalAPI.currentUser();
    return !!(user && ["O&M Head", "Assignee", "Administration"].indexOf(user.role) !== -1);
  }

  function canManagePMSetup() {
    var user = global.Solar91PortalAPI && global.Solar91PortalAPI.currentUser();
    return !!(user && ["O&M Head", "Assignee"].indexOf(user.role) !== -1);
  }

  /** The Module Cleaning calendar's hover/tap card (cycle progress, table counts, remarks) is
   *  for the O&M Head and the plant's Assignee only -- not Site Engineers, Supervisors or any
   *  other role looking at the same plant calendar. */
  function canViewWashingHoverCard() {
    var user = global.Solar91PortalAPI && global.Solar91PortalAPI.currentUser();
    return !!(user && ["O&M Head", "Assignee"].indexOf(user.role) !== -1);
  }

  // ── Work categories: equipment, their parts, and each part's maintenance ──
  // Loaded once from /api/categories. Migration 035 fills the equipment and its
  // reportable faults; 036 fills pm_parts, which is what PM setup needs.
  var PM_CATEGORIES = [];

  function loadPMCategories(onReady) {
    if (PM_CATEGORIES.length) { if (onReady) onReady(); return; }
    var api = global.Solar91PortalAPI;
    if (!api) return;
    api.request("/api/categories").then(function (body) {
      PM_CATEGORIES = ((body && body.categories) || []).filter(function (category) {
        // Newly added reporting-only categories do not imply an approved PM plan.
        var issueOnlyCodes = ["PV-MODULE", "LA", "WATER-PIPE", "WATER-PUMP", "VEGETATION", "MODULE-CLEANING", "MMS", "MMS-TIGHTNESS", "GRID-TRIP-VOLTAGE"];
        var issueOnly = String(category.notes || "").indexOf("[site-issue-only]") !== -1 || issueOnlyCodes.indexOf(String(category.code || "").toUpperCase()) !== -1;
        return !issueOnly || (category.pm_parts || []).length > 0;
      });
      if (onReady) onReady();
    }).catch(function () {
      PM_CATEGORIES = [];          // leave the fields as free text rather than blocking setup
      if (onReady) onReady();
    });
  }

  function pmCategory(name) {
    var key = String(name || "").trim().toLowerCase();
    if (!key) return null;
    return PM_CATEGORIES.filter(function (row) {
      return String(row.name || "").trim().toLowerCase() === key;
    })[0] || null;
  }

  /** Part names for one equipment. */
  // "Select everything of this kind" sentinels. The part and task pickers are
  // free-text datalist inputs, so these are ordinary values the operator can
  // type or pick; the plant <select> uses ALL_PLANTS as its option value.
  var ALL_PLANTS = "__all";
  var ALL_PARTS = "All parts";
  var ALL_TASKS = "All tasks";

  function pmPartsFor(equipment) {
    var row = pmCategory(equipment);
    return ((row && row.pm_parts) || []).map(function (entry) { return entry.part; })
      .filter(Boolean);
  }

  /** Maintenance tasks for one part; every task for the equipment when no part is chosen yet. */
  function pmTasksFor(equipment, part) {
    var row = pmCategory(equipment);
    var parts = (row && row.pm_parts) || [];
    var wanted = String(part || "").trim().toLowerCase();
    var out = [];
    parts.forEach(function (entry) {
      if (wanted && String(entry.part || "").trim().toLowerCase() !== wanted) return;
      (entry.tasks || []).forEach(function (task) {
        if (task && out.indexOf(task) === -1) out.push(task);
      });
    });
    return out;
  }

  function newPMSetupItem() {
    return {
      equipment: "",
      part: "",
      numberOfUnits: "",
      unitName: "",
      supervisor: "",
      task: "",
      startDate: "",
      frequency: "Monthly",
      remarks: ""
    };
  }

  function renderPMSetupItems(items) {
    return items.map(function (item, index) {
      var field = function (key, label, type, required) {
        return '<label><span>' + label + '</span><input type="' + type +
          '" data-pm-setup-index="' + index + '" data-pm-setup-field="' + key + '"' +
          (required ? " required" : "") + ' value="' + escape(item[key]) + '"' +
          (type === "text" ? ' maxlength="255"' : "") +
          (key === "unitName" ? ' placeholder="e.g. INV-1, INV-2"' : "") +
          (key === "supervisor" ? ' placeholder="Name (optional)"' : "") +
          (key === "numberOfUnits" ? ' min="1" step="1" inputmode="numeric"' : "") +
          ' /></label>';
      };
      // A datalist-backed input: it drops down the full list, filters as you type,
      // and still accepts anything you type that is not on the list — so an
      // equipment or part the category list does not cover yet is never a blocker.
      var picker = function (key, label, options, required, hint) {
        var listId = "pm-" + key + "-" + index;
        return '<label><span>' + label + '</span>' +
          '<input type="text" list="' + listId + '" autocomplete="off" maxlength="255"' +
            ' data-pm-setup-index="' + index + '" data-pm-setup-field="' + key + '"' +
            (required ? " required" : "") +
            ' placeholder="' + (options.length ? "Search or pick…" : "Type a value") + '"' +
            ' value="' + escape(item[key]) + '" />' +
          '<datalist id="' + listId + '">' +
            options.map(function (option) {
              return '<option value="' + escape(option) + '"></option>';
            }).join("") +
          '</datalist>' +
          (hint ? '<small class="ep-calendar__pm-setup-hint">' + escape(hint) + '</small>' : "") +
        '</label>';
      };

      var partOptions = pmPartsFor(item.equipment);
      // "All parts" means no single part narrows the task list, so pass none.
      var taskOptions = pmTasksFor(item.equipment, item.part === ALL_PARTS ? "" : item.part);
      var equipmentHint = PM_CATEGORIES.length
        ? ""
        : "No categories configured yet — type the equipment, or add the list in Settings → Categories.";
      var partHint = item.equipment && !partOptions.length && PM_CATEGORIES.length
        ? "No parts listed for this equipment yet."
        : item.part === ALL_PARTS ? "Every part of this equipment is scheduled." : "";

      return '<fieldset class="ep-calendar__pm-setup-item"><legend>PM item ' +
        (index + 1) + '</legend>' +
        '<button type="button" class="ep-calendar__pm-setup-remove" data-calendar-action="remove-pm-item" data-pm-setup-index="' +
          index + '"' + (items.length === 1 ? " disabled" : "") + '>Remove</button>' +
        '<div class="ep-calendar__pm-setup-fields">' +
          picker("equipment", "Equipment", PM_CATEGORIES.map(function (row) { return row.name; }),
                 true, equipmentHint) +
          picker("part", "Part", [ALL_PARTS].concat(partOptions), false, partHint) +
          field("numberOfUnits", "Number of units", "number", true) +
          field("unitName", "Unit name(s) (optional)", "text", false) +
          field("supervisor", "Supervisor", "text", false) +
          picker("task", "Maintenance task", [ALL_TASKS].concat(taskOptions), true, "") +
          field("startDate", "First scheduled date", "date", true) +
          '<label><span>Frequency</span><select data-pm-setup-index="' + index +
            '" data-pm-setup-field="frequency">' +
            ["Daily", "Weekly", "Monthly", "Quarterly", "Half-yearly", "Annual"].map(function (frequency) {
              return '<option value="' + frequency + '"' +
                (item.frequency === frequency ? " selected" : "") + ">" + frequency + "</option>";
            }).join("") +
          '</select></label>' +
          '<label class="ep-calendar__pm-setup-remarks"><span>Remarks</span>' +
            '<textarea data-pm-setup-index="' + index + '" data-pm-setup-field="remarks" maxlength="500">' +
              escape(item.remarks) + '</textarea></label>' +
        '</div></fieldset>';
    }).join("");
  }

  function pmSetupPlantName(state, context) {
    var code = context.plantCode || state.pmSetupPlant;
    if (code === ALL_PLANTS) return "All plants (" + state.plants.length + ")";
    var plant = state.plants.find(function (item) { return item.siteCode === code; });
    return plant ? plantLabel(plant) : code;
  }

  function renderPMSetupModal(state, context) {
    if (!state.pmSetupOpen) return "";
    var plantSelector = context.plantCode
      ? '<p class="ep-calendar__pm-setup-plant">' + escape(pmSetupPlantName(state, context) || context.plantCode) + '</p>'
      : '<label class="ep-calendar__pm-setup-plant-select"><span>Plant</span><select name="plant_code" required>' +
        '<option value="">Choose a plant</option>' +
        '<option value="' + ALL_PLANTS + '"' +
          (state.pmSetupPlant === ALL_PLANTS ? " selected" : "") + ">All plants (" +
          state.plants.length + ")</option>" +
        state.plants.map(function (plant) {
          return '<option value="' + escape(plant.siteCode) + '"' +
            (plant.siteCode === state.pmSetupPlant ? " selected" : "") + ">" +
            escape(plantLabel(plant)) + " (" + escape(plant.displayCode) + ")</option>";
        }).join("") +
        '</select></label>';

    return '<div class="ep-calendar__modal ep-calendar__setup-modal ep-calendar__pm-setup-modal" data-pm-setup-modal>' +
      '<button class="ep-calendar__backdrop" type="button" data-calendar-action="close-pm-setup" aria-label="Close PM setup"></button>' +
      '<section class="ep-calendar__dialog" role="dialog" aria-modal="true" aria-labelledby="pm-setup-title">' +
        '<header class="ep-calendar__dialog-head"><div>' +
          '<h2 id="pm-setup-title" tabindex="-1">Set up PM</h2>' +
          '<p>' + (state.pmSetupPreview ? "Review the proposed schedule" : "Add equipment and maintenance details") + '</p>' +
        '</div><button type="button" class="ep-calendar__close" data-calendar-action="close-pm-setup" aria-label="Close">×</button></header>' +
        (state.pmSetupPreview
          ? '<div class="ep-calendar__pm-setup-preview">' +
              '<p class="ep-calendar__pm-setup-notice" role="status">Frontend preview only. Nothing is saved or scheduled yet.</p>' +
              '<p class="ep-calendar__pm-setup-plant">' + escape(pmSetupPlantName(state, context) || "Choose a plant") + '</p>' +
              '<div class="ep-calendar__pm-setup-preview-items">' +
                state.pmSetupItems.map(function (item) {
                  return '<article><h3>' + escape(item.equipment) + ' · ' + escape(item.task) + '</h3>' +
                  '<p>' + escape([item.part, item.numberOfUnits && "Number of units: " + item.numberOfUnits,
                    item.unitName && "Unit name(s): " + item.unitName]
                      .filter(Boolean).join(" · ") || "No part specified") + '</p>' +
                    (item.supervisor ? '<p>Supervisor: ' + escape(item.supervisor) + '</p>' : "") +
                    '<p>' + escape(item.startDate) + ' · ' + escape(item.frequency) + '</p>' +
                    (item.remarks ? '<p>' + escape(item.remarks) + '</p>' : "") +
                  '</article>';
                }).join("") +
              '</div><footer class="ep-calendar__setup-actions">' +
                '<button type="button" class="ep-calendar__close-button" data-calendar-action="edit-pm-setup">Edit details</button>' +
                '<button type="button" class="ep-calendar__setup-submit" data-calendar-action="close-pm-setup">Close preview</button>' +
              '</footer></div>'
          : '<form class="ep-calendar__setup-form ep-calendar__pm-setup-form" data-pm-setup-form>' +
              plantSelector +
              '<p class="ep-calendar__pm-setup-notice" role="status">Frontend preview only. Nothing is saved or scheduled yet.</p>' +
              '<div class="ep-calendar__pm-setup-items">' + renderPMSetupItems(state.pmSetupItems) + '</div>' +
              '<button type="button" class="ep-calendar__close-button ep-calendar__pm-setup-add" data-calendar-action="add-pm-item">Add another PM item</button>' +
              '<footer class="ep-calendar__setup-actions">' +
                '<button type="button" class="ep-calendar__close-button" data-calendar-action="close-pm-setup">Cancel</button>' +
                '<button type="submit" class="ep-calendar__setup-submit">Preview setup</button>' +
              '</footer></form>') +
      '</section>' +
    '</div>';
  }

  function syncPMSetupForm(host, state) {
    var form = host.querySelector("[data-pm-setup-form]");
    if (!form) return;
    var plant = form.querySelector('[name="plant_code"]');
    if (plant) state.pmSetupPlant = plant.value;
    form.querySelectorAll("[data-pm-setup-index][data-pm-setup-field]").forEach(function (input) {
      var index = Number(input.dataset.pmSetupIndex);
      var field = input.dataset.pmSetupField;
      if (state.pmSetupItems[index] && Object.prototype.hasOwnProperty.call(state.pmSetupItems[index], field)) {
        state.pmSetupItems[index][field] = input.value;
      }
    });
  }

  function dateRange(start, end) {
    var dates = [];
    var current = new Date(start + "T12:00:00");
    var last = new Date(end + "T12:00:00");
    while (current <= last && dates.length < 62) {
      dates.push(current.getFullYear() + "-" + pad2(current.getMonth() + 1) + "-" + pad2(current.getDate()));
      current.setDate(current.getDate() + 1);
    }
    return dates;
  }

  function recordCycle(state) {
    var cycles = state.washingPlant && state.washingPlant.cycles || [];
    return cycles.find(function (cycle) { return Number(cycle.cycle_no) === Number(state.recordCycle); });
  }

  /* The sheet used to carry a "Start Cycle N on <date>" button here, and a same-day mode
     behind it: the engineer had to notice the button, press it, and type into a second sheet.
     The roll-over is automatic now -- `planDay` splits a day whose fresh tables finish the
     running cycle and whose repeats begin the next one, in the one entry the engineer types --
     so there is nothing to offer and nothing to cancel. */

  function recordRows(state) {
    var cycle = recordCycle(state);
    if (!cycle || !state.washingPlant) return [];
    var today = state.washingDataToday || new Date().toISOString().slice(0, 10);
    var parts = monthParts(state.month);
    var lastDay = new Date(parts.year, parts.month, 0).getDate();
    var monthLast = state.month + "-" + pad2(lastDay);
    var lastDate = today < monthLast ? today : monthLast;
    var monthStart = state.month + "-01";
    var startDate = cycle.start_date > monthStart ? cycle.start_date : monthStart;
    var cycleReports = (state.washingReports || []).filter(function (report) {
      return Number(report.cycle_no) === Number(cycle.cycle_no) &&
        report.review_status === "Confirmed" && report.cycle_completed;
    });
    var completedOn = cycleReports.reduce(function (latest, report) {
      return !latest || report.report_date > latest ? report.report_date : latest;
    }, "");
    // Cycles 1 and 2 hand the month over to the next cycle on the day they fill, so their
    // grid stops there. The last cycle has nothing to hand over to: the backend keeps any
    // later day on it as extra washing (_cycle_sequence in app/scheduled/washing_cycles.py).
    // Closing its grid on the completion date hid that work — plants that washed again after
    // all three cycles were done had days with no row to show them on, and no row to record
    // the next one. The last cycle therefore stays open to today or the end of the month.
    var cycleCount = (state.washingPlant.cycles || []).length || 3;
    var isLastCycle = Number(cycle.cycle_no) >= cycleCount;
    if (completedOn && completedOn < lastDate && !isLastCycle) lastDate = completedOn;
    // Later-cycle reports start only after the previous cycle reaches the full table count.
    var activeReports = (state.washingReports || []).filter(function (report) {
      return report.review_status === "Pending" || report.review_status === "Confirmed";
    });
    var regularReportByDate = {};
    activeReports.forEach(function (report) {
      if (!isExtraReport(report)) regularReportByDate[report.report_date] = true;
    });
    var nextFirst = activeReports.filter(function (report) {
      return Number(report.cycle_no) > Number(cycle.cycle_no);
    }).reduce(function (first, report) {
      return !first || report.report_date < first ? report.report_date : first;
    }, "");
    if (nextFirst && !isLastCycle) {
      var dayBefore = new Date(nextFirst + "T12:00:00");
      dayBefore.setDate(dayBefore.getDate() - 1);
      var closedOn = dayBefore.getFullYear() + "-" + pad2(dayBefore.getMonth() + 1) + "-" + pad2(dayBefore.getDate());
      if (closedOn < lastDate) lastDate = closedOn;
    }
    var ownReports = activeReports.filter(function (report) {
      return Number(report.cycle_no) === Number(cycle.cycle_no);
    });
    var ownFirst = ownReports.reduce(function (first, report) {
      return !first || report.report_date < first ? report.report_date : first;
    }, "");
    var ownLast = ownReports.reduce(function (last, report) {
      return !last || report.report_date > last ? report.report_date : last;
    }, "");
    if (Number(cycle.cycle_no) > 1) {
      var previousCompletion = (state.washingReports || []).filter(function (report) {
        return Number(report.cycle_no) === Number(cycle.cycle_no) - 1 &&
          report.review_status === "Confirmed" && report.cycle_completed;
      }).reduce(function (latest, report) {
        return !latest || report.report_date > latest ? report.report_date : latest;
      }, "");
      if (previousCompletion) {
        // Include the previous cycle's completion date, but do not offer it as a new ordinary
        // entry when that date already has a report in another cycle.
        startDate = previousCompletion;
      }
    }
    if (ownFirst && ownFirst < startDate) startDate = ownFirst;
    // A cycle's own saved days always have a row, whatever the clamps above decided.
    if (ownLast && ownLast > lastDate) lastDate = ownLast;
    if (!canManageWashing()) {
      var firstAllowed = new Date(today + "T12:00:00");
      firstAllowed.setDate(firstAllowed.getDate() - 44);
      var allowedDate = firstAllowed.getFullYear() + "-" + pad2(firstAllowed.getMonth() + 1) +
        "-" + pad2(firstAllowed.getDate());
      if (startDate < allowedDate) startDate = allowedDate;
    }
    if (startDate > lastDate) return [];

    var dates = dateRange(startDate, lastDate);
    // Saved days of the SELECTED cycle only, by date, keeping the order the API sent them in
    // (report_date, created_at). A date can have regular and extra entries, and historical data may
    // include entries from multiple cycles, so keep every saved report on its own row.
    var savedByDate = {};
    (state.washingReports || []).forEach(function (report) {
      if (report.review_status === "Rejected") return;
      if (Number(report.cycle_no) !== Number(cycle.cycle_no)) return;
      (savedByDate[report.report_date] = savedByDate[report.report_date] || []).push(report);
    });
    var total = Number(state.washingPlant.table_count) || 0;
    var first = firstTableOf(state.washingPlant);
    // Tables this cycle has already taken. EVERY saved day of the cycle counts, whatever its date:
    // the server checks a table against the whole cycle (`_assert_distinct_tables`), not against the
    // days before the one being filled. Seeding only the days above each row left a back-filled date
    // blind to work saved later in the cycle, so the sheet accepted the entry and the save bounced
    // with "Table 1 is already recorded in cycle 3 on 16 Nov" — an error the row could have shown
    // before anyone pressed Save. Legacy count-only days take the lowest free tables, so they are
    // marked once each, in date order, and never re-marked during the walk below.
    //
    // Extra cleaning is tagged to the cycle it happened during but is NOT its progress, so it
    // reserves nothing: the backend leaves it out of the cycle ledger and the sheet agrees. Counting
    // it would mark a table the cycle had not reached as done, with no way left to record it as the
    // cycle work still owed.
    var used = {};
    var savedUsed = {};
    // Once the month's LAST cycle is full the plant keeps cleaning, and the sheet keeps taking
    // readings for the rest of the month. Those days are ordinary records (the backend derives them
    // as the last cycle's surplus and counts them towards the month), tracked in ROUNDS of their
    // own: a table that comes round again opens the next round, exactly as it would inside a cycle.
    var post = null;
    function cycleFull() {
      if (total <= 0) return false;
      for (var n = first; n < first + total; n += 1) if (!used[n]) return false;
      return true;
    }
    function markRound(numbers) {
      (numbers || []).forEach(function (number) {
        if (post.used[number]) { post.used = {}; post.round += 1; }
        post.used[number] = true;
      });
    }
    (state.washingReports || []).filter(function (report) {
      return Number(report.cycle_no) === Number(cycle.cycle_no) &&
        report.review_status !== "Rejected" && !isExtraReport(report);
    }).slice().sort(function (a, b) {
      return a.report_date < b.report_date ? -1 : a.report_date > b.report_date ? 1 : 0;
    }).forEach(function (report) {
      if (!post && isLastCycle && cycleFull()) post = { used: {}, round: 1 };
      if (post) { markRound(tableNumbersOf(report)); return; }
      markUsed(used, total, report, first);
      markUsed(savedUsed, total, report, first);
    });
    if (!post && isLastCycle && cycleFull()) post = { used: {}, round: 1 };
    // The day the last cycle filled on can carry a further round: once all three cycles are
    // achieved the plant often starts the next pass that same afternoon. That is ordinary
    // cleaning the month is credited for -- the backend derives it as the last cycle's surplus
    // (_cycle_sequence) and _assert_single_sheet_report_date lets the date hold it -- so the
    // sheet keeps one open row on that date, under the entry that completed the cycle. One
    // extra row only: a date already carrying its repeat pass is not offered a third.
    var sameDayRoundDate = post && isLastCycle && completedOn ? completedOn : "";
    var sameDayRoundTaken = sameDayRoundDate &&
      (savedByDate[sameDayRoundDate] || []).filter(function (report) {
        return !isExtraReport(report);
      }).length >= 2;
    // A rejected entry gives up its table count -- the date reopens for a corrected entry -- but
    // not its photographs. They are still stored on the rejected report (a rejection never deletes
    // evidence) and stay on the sheet, read-only, under the first row of their date, whether the
    // date is still open or already holds the corrected entry. Without this the sheet skipped the
    // rejected report entirely and the day's photos looked deleted.
    var rejectedByDate = {};
    (state.washingReports || []).forEach(function (report) {
      if (report.review_status !== "Rejected") return;
      (rejectedByDate[report.report_date] = rejectedByDate[report.report_date] || []).push(report);
    });
    var rejectedPlaced = {};
    function takeRejected(date) {
      if (rejectedPlaced[date]) return [];
      rejectedPlaced[date] = true;
      return rejectedByDate[date] || [];
    }
    var rows = [];
    dates.forEach(function (date) {
      var saved = savedByDate[date] || [];
      if (saved.length) {
        saved.forEach(function (report) {
          rows.push({ date: date, report: report, numbers: tableNumbersOf(report), rejected: takeRejected(date) });
        });
        if (date !== sameDayRoundDate || sameDayRoundTaken) return;
      } else if (regularReportByDate[date]) {
        return;
      }
      var draft = state.recordDrafts[date] || {};
      var plan = planDay(state, draft, used, total, post, first);
      if (plan.afterCycles) markRound(plan.numbers);
      else plan.numbers.forEach(function (number) { used[number] = true; });
      rows.push({
        date: date, report: null, draft: draft, numbers: plan.numbers, rejected: takeRejected(date),
        nextNumbers: plan.nextNumbers || [],
        error: plan.error, full: plan.full, zero: plan.zero,
        afterCycles: !!plan.afterCycles,
        note: rollOverNote(state, plan) || plan.roundNote || ""
      });
    });
    rows.cleanedTables = [];
    rows.openTables = [];
    for (var n = first; n < first + total; n += 1) (savedUsed[n] ? rows.cleanedTables : rows.openTables).push(n);
    return rows;
  }

  /** Re-cleaning recorded during a running cycle (migration 048): work done, but not cycle progress. */
  function isExtraReport(report) {
    return !!report && report.is_extra === true;
  }

  /** Ordinary cleaning recorded once all three cycles were complete.
   *
   *  It is NOT re-cleaning: the month is credited for it (the last cycle's surplus). It used to be
   *  shown in the same purple as re-cleaning, which read as "does not count" for work that counts.
   *  It gets its own treatment instead, and the purple now means only re-cleaning between cycles. */
  function isPostCycleReport(report) {
    return !!report && report.post_cycle === true && report.is_extra !== true;
  }

  /** A regular (non-extra) report that was Rejected and then resubmitted leaves its old row in
   *  place: `_assert_single_sheet_report_date` on the server only blocks a second Pending or
   *  Confirmed report for a date, not a second Rejected one, so resubmission is a new row, not an
   *  edit of the old one. Once a Pending or Confirmed report exists for a date, its superseded
   *  Rejected sibling must stop rendering as its own chip -- exactly as the cycle-grade summary
   *  already treats a Rejected row as superseded. Legitimate extra-cleaning entries are untouched:
   *  several of those can genuinely coexist on one date. */
  function dropSupersededRejectedEvents(events) {
    var activeReportDates = {};
    events.forEach(function (event) {
      if (!event.isExtra && (event.reviewStatus === "Pending" || event.reviewStatus === "Confirmed")) {
        activeReportDates[event.date] = true;
      }
    });
    return events.filter(function (event) {
      return event.isExtra || event.reviewStatus !== "Rejected" || !activeReportDates[event.date];
    });
  }

  function tableNumbersOf(report) {
    return extras().tableNumbersOf(report);
  }

  /** "301–506", or "1–128" on a plant numbered the usual way. */
  function rangeLabelOf(plant) {
    var first = firstTableOf(plant);
    var count = Number(plant && plant.table_count) || 0;
    return count > 1 ? first + "–" + (first + count - 1) : String(first);
  }

  /** A worked example in the plant's own table numbers, for the entry hints. A plant numbered
   *  1-128 reads "1-5, 9, 12"; one numbered 301-506 reads "301-305, 309, 312". It is never an
   *  example of tables the plant does not have, and on a small plant it shortens rather than
   *  repeating a table -- the hint must itself be something the sheet would accept. */
  function tableListExample(plant) {
    var first = firstTableOf(plant);
    var count = Number(plant && plant.table_count) || 0;
    if (count >= 12) return first + "-" + (first + 4) + ", " + (first + 8) + ", " + (first + 11);
    if (count >= 4) return first + "-" + (first + 1) + ", " + (first + count - 1);
    if (count >= 2) return first + ", " + (first + count - 1);
    return String(first);
  }

  /** The plant's FIRST table number. 1 on a plant set up by table count, which is most of them;
   *  a plant set up as a range (migration 079) starts wherever its tables are numbered on site,
   *  e.g. 301 for a plant whose tables run 301-506. */
  function firstTableOf(plant) {
    return extras().firstTable(plant && plant.table_start);
  }

  /** Reports saved before table numbers were stored only have a count: they used the lowest free tables. */
  function markUsed(used, total, report, first) {
    var numbers = tableNumbersOf(report);
    if (numbers.length) {
      numbers.forEach(function (number) { used[number] = true; });
      return;
    }
    var low = extras().firstTable(first);
    var left = report.job_status === "Done" ? Number(report.tables_cleaned) || 0 : 0;
    for (var n = low; n < low + total && left > 0; n += 1) {
      if (!used[n]) { used[n] = true; left -= 1; }
    }
  }

  /** "1, 2, 4, 7-8, 13" or "100-91" (either direction) -> ordered unique numbers, or an error
   *  message. The parser itself is shared with the Module Cleaning board's extra-cleaning form
   *  (assets/js/extra-cleaning.js), so both screens accept and reject the same input. */
  function parseTableList(text, total, first) {
    return extras().parseTableList(text, total, first);
  }

  /** Compresses consecutive numbers without changing the order in which the user entered them. */
  function formatTableList(numbers) {
    return extras().formatTableList(numbers);
  }

  /** The cycle after the selected one, or 0 when the selected cycle is the month's last. */
  function nextCycleNo(state) {
    var cycleNo = Number(state.recordCycle) || 1;
    var lastCycle = (state.washingPlant && state.washingPlant.cycles || []).length || 3;
    return cycleNo >= lastCycle ? 0 : cycleNo + 1;
  }

  /** What the sheet tells the user about Cycle 3 completing before more work that same day. */
  function rollOverNote(state, plan) {
    var rolled = plan && plan.nextNumbers || [];
    if (!rolled.length) return "";
    var cycleNo = Number(state.recordCycle) || 1;
    var next = nextCycleNo(state);
    return plan.numbers.length + " table" + (plan.numbers.length === 1 ? "" : "s") +
      " complete cycle " + cycleNo + " · " + rolled.length + " table" +
      (rolled.length === 1 ? "" : "s") + " (" + formatTableList(rolled) + ") " +
      (next ? "start cycle " + next : "are recorded as cleaning after the three cycles and count towards the month") +
      " on this same date.";
  }

  /** Total tables in the regular entry and any same-day extra cleaning after Cycle 3. */
  function rowTableCount(row) {
    return (row.numbers || []).length + ((row.nextNumbers || []).length);
  }

  /** The cycle sheet permits one regular entry per plant/date within a cycle. Between cycles, use
   *  the separate Extra Cleaning action -- that is re-cleaning and never counts towards the score.
   *  Once the month's last cycle is FULL, the sheet keeps taking ordinary readings for the rest of
   *  the month (`post`): that work is credited to the month as the last cycle's surplus. */
  function planDay(state, draft, used, total, post, first) {
    var low = extras().firstTable(first);
    var free = [];
    for (var n = low; n < low + total; n += 1) if (!used[n]) free.push(n);
    var afterCycles = !!post;
    var plan = { numbers: [], nextNumbers: [], error: "", full: free.length === 0 && !afterCycles,
                 zero: !!draft.reason, afterCycles: afterCycles, roundNote: "" };
    if (plan.zero || plan.full) return plan;
    var text = String(draft.list || "").trim();
    if (!text) return plan;
    var parsed = parseTableList(text, total, low);
    if (parsed.error) { plan.error = parsed.error; return plan; }
    if (afterCycles) {
      // All three cycles are complete: every table is free again. A table already cleaned in this
      // round opens the next one, and the day says so rather than refusing the entry.
      var again = parsed.numbers.filter(function (number) { return post.used[number]; });
      plan.numbers = parsed.numbers;
      if (again.length) {
        plan.roundNote = "Table " + again[0] + " was already cleaned in round " + post.round +
          " after the three cycles, so round " + (post.round + 1) + " starts here.";
      }
      return plan;
    }
    var taken = parsed.numbers.filter(function (number) { return used[number]; });
    if (!taken.length) {
      plan.numbers = parsed.numbers;
      return plan;
    }
    var fresh = parsed.numbers.filter(function (number) { return !used[number]; });
    // The day finishes the running cycle and carries straight on into the next one, on the same
    // date. The engineer types what they cleaned -- "87-110", when 87-96 were still open and
    // 97-110 had already been done this cycle -- and the sheet splits it by itself: 87-96
    // complete this cycle, 97-110 start the next. Nothing to click, no mode to choose.
    //
    // The split is offered only when the fresh tables finish the cycle EXACTLY. A repeat while
    // tables are still open is re-cleaning, not a new cycle, and is refused below. In the
    // month's last cycle there is no next cycle to open, so the carried tables are recorded as
    // cleaning after the three cycles, which the month is credited for (_cycle_sequence).
    if (fresh.length === free.length) {
      plan.numbers = fresh;                 // the entered order is kept inside each part
      plan.nextNumbers = taken;
      return plan;
    }
    var short = free.length - fresh.length;
    plan.error = "Table " + taken[0] + " is already cleaned in this cycle, and " + short +
      " table" + (short === 1 ? " is" : "s are") + " still to be cleaned in it. " +
      (nextCycleNo(state)
        ? "The next cycle starts on its own once this one is complete. "
        : "This is the month's last cycle, so there is no next cycle to start. ") +
      "Use + Extra cleaning to record re-cleaning (a calendar record only).";
    return plan;
  }

  /** An unsaved day is ready to save with valid tables, or as a zero-tables day. */
  function rowEntered(row) {
    return !row.report && !row.error && !row.full && (row.zero || row.numbers.length > 0);
  }

  // The "Not done" reasons, in the order the O&M team reads them. Must stay identical to
  // WashingExceptionReason in app/scheduled/schemas.py: a reason this list offers but that
  // Literal does not is a 422 on save. "Other" stays last.
  var NOT_DONE_REASONS = ["Rain", "Water shortage", "Water pipeline connection pending", "Water flexible pipe unavailable", "High water tanker rates", "MOP unavailable", "Water tank fitting pending", "Machine breakdown", "Access restriction", "Safety stand-down", "Cycle Gap", "Other"];

  /** Inline editor for one saved day. Confirmed days stay confirmed: the server keeps the review, audits the change and
   *  moves the following days' table numbers and cycles to match. */
  function renderRecordEditRow(state, row, dateLabel) {
    var edit = state.recordEdit;
    var disabled = edit.saving ? " disabled" : "";
    var done = edit.status === "Done";
    return '<div class="ep-calendar__record-row ep-calendar__record-row--editing" data-record-edit-row="' + escape(edit.id) + '">' +
      '<label><span class="ep-calendar__record-mobile-label">Day</span><strong>' + escape(dateLabel) + '</strong></label>' +
      '<select data-record-edit-status aria-label="Status for ' + escape(dateLabel) + '"' + disabled + '>' +
        '<option value="Done"' + (done ? " selected" : "") + '>Done</option>' +
        '<option value="Not done"' + (done ? "" : " selected") + '>Not done</option></select>' +
      (done
        ? '<div class="ep-calendar__record-range">' +
            '<input type="text" data-record-edit-list placeholder="e.g. ' +
              escape(tableListExample(state.washingPlant)) + '" value="' + escape(edit.list) +
            '" aria-label="Table numbers cleaned on ' + escape(dateLabel) + '"' + disabled + ' />' +
            (edit.legacy
              ? '<input type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="off" data-record-edit-count value="' + escape(edit.count) +
                '" aria-label="Tables cleaned on ' + escape(dateLabel) + ' (no numbers saved)"' + disabled + ' />'
              : "") + '</div>'
        : '<select data-record-edit-reason aria-label="Reason for ' + escape(dateLabel) + '"' + disabled + '>' +
            '<option value="">Reason\u2026</option>' + NOT_DONE_REASONS.map(function (reason) {
              return '<option value="' + escape(reason) + '"' + (edit.reason === reason ? " selected" : "") + '>' + escape(reason) + '</option>';
            }).join("") + '</select>') +
      '<input type="text" data-record-edit-remarks maxlength="4000" placeholder="Remarks" value="' + escape(edit.remarks) +
        '" aria-label="Remarks for ' + escape(dateLabel) + '"' + disabled + ' />' +
      '<div class="ep-calendar__record-edit-actions">' +
        '<button type="button" class="ep-calendar__close-button" data-record-edit-cancel' + disabled + '>Cancel</button>' +
        '<button type="button" class="ep-calendar__setup-submit" data-record-edit-save' + disabled + '>' +
          (edit.saving ? "Saving\u2026" : "Save changes") + '</button></div>' +
      (edit.error ? '<span class="ep-calendar__record-error" role="alert">' + escape(edit.error) + '</span>' : "") +
    '</div>';
  }

  function recordPhotoKey(reportId, phase, slot) {
    return reportId + "|" + phase + "|" + slot;
  }

  /**
   * A viewable URL for a photo that has been chosen but not yet uploaded.
   *
   * Created once per file and cached, because object URLs are a real allocation: minting one on
   * every re-render of the sheet would leak a copy of the picture each time. Released by
   * releaseDraftPhotoPreview() when the photo is removed or the sheet is closed.
   */
  function draftPhotoPreview(state, key, file) {
    state.recordDraftPhotoUrls = state.recordDraftPhotoUrls || {};
    var held = state.recordDraftPhotoUrls[key];
    if (held && held.file === file) return held.url;
    if (held) global.URL.revokeObjectURL(held.url);
    if (!file || !global.URL || typeof global.URL.createObjectURL !== "function") return "";
    var url = global.URL.createObjectURL(file);
    state.recordDraftPhotoUrls[key] = { file: file, url: url };
    return url;
  }

  function releaseDraftPhotoPreview(state, key) {
    var held = state.recordDraftPhotoUrls && state.recordDraftPhotoUrls[key];
    if (!held) return;
    global.URL.revokeObjectURL(held.url);
    delete state.recordDraftPhotoUrls[key];
  }

  function clearDraftRecordPhotos(state) {
    Object.keys(state.recordPendingPhotos).forEach(function (key) {
      if (key.indexOf("draft:") === 0) delete state.recordPendingPhotos[key];
    });
    Object.keys(state.recordDraftPhotoUrls || {}).forEach(function (key) {
      if (key.indexOf("draft:") === 0) releaseDraftPhotoPreview(state, key);
    });
    Object.keys(state.recordPhotos || {}).forEach(function (key) {
      if (key.indexOf("draft:") === 0) {
        delete state.recordPhotos[key];
        delete state.recordPhotosLoaded[key];
        delete state.recordPhotoLoading[key];
        delete state.recordPhotoNeedsReload[key];
        delete state.recordPhotoErrors[key];
      }
    });
    Object.keys(state.recordPhotoErrors || {}).forEach(function (key) {
      if (key.indexOf("draft:") === 0) delete state.recordPhotoErrors[key];
    });
    if (state.recordPhotoOpenId.indexOf("draft:") === 0) state.recordPhotoOpenId = "";
  }

  function draftPhotoSource(row, phase, slot, label) {
    return global.Solar91PhotoEvidence.sourceControl({
      label: label,
      describe: phase + " photo",
      cameraOnly: true,
      attrs: 'data-record-draft-photo data-date="' + escape(row.date) +
        '" data-phase="' + phase + '" data-slot="' + slot + '"'
    });
  }

  /** What an After slot with no Before photo yet asks the engineer to do first. */
  function beforeWaitLabel(slot) {
    return slot <= WASHING_SLOTS
      ? "Save Before " + slot + " first"
      : "Save all " + WASHING_SLOTS + " Before photos first";
  }

  /** Is the Before photo this After slot rests on already saved on the server?
   *
   *  After slots 1 to WASHING_SLOTS wait for the Before photo of the same number. A day takes
   *  three After photographs and two Before ones, so the third has no numbered pair: it waits
   *  for the whole Before set. Same rule as _require_saved_before_photo in app/photos/router.py,
   *  which enforces it; the form only avoids offering a capture the API would refuse.
   */
  function draftBeforeSaved(state, row, slot) {
    var saved = (state.recordPhotos["draft:" + row.date] || []).filter(function (item) {
      return item.phase === "before" && Number(item.slot) >= 1;
    }).map(function (item) { return Number(item.slot); });
    if (slot <= WASHING_SLOTS) return saved.indexOf(slot) !== -1;
    return WASHING_SLOT_LIST.every(function (value) { return saved.indexOf(value) !== -1; });
  }

  function renderDraftPhotoSlot(state, row, phase, slot) {
    var draftId = "draft:" + row.date;
    var photos = state.recordPhotos[draftId] || [];
    var photo = photos.find(function (item) {
      return item.phase === phase && Number(item.slot) === slot;
    });
    var key = recordPhotoKey(draftId, phase, slot);
    var pending = state.recordPendingPhotos[key];
    var busy = state.recordPhotoBusy[key];
    var error = state.recordPhotoErrors[key] || "";
    var label = phaseLabel(phase);
    var named = slotLabel(phase, slot);
    var waits = phase === "after" && !photo && !draftBeforeSaved(state, row, slot);
    var controls = "";
    if (photo) {
      controls = '<button type="button" class="ep-calendar__photo-preview" data-washing-photo-open="' +
        escape(photo.id) + '" data-washing-report="' + escape(draftId) + '" aria-label="Open ' +
        escape(named) + ' photo"><img data-photo-src="' + escape(photo.thumbnailUrl) +
        '" loading="lazy" width="' + Math.max(1, Number(photo.width) || 480) +
        '" height="' + Math.max(1, Number(photo.height) || 360) +
        '" alt="' + escape(named) + ' photo" /></button>' +
        '<small class="ep-calendar__photo-file ep-calendar__photo-saved">Saved · ' + escape(photo.uploader || "Unknown uploader") +
        (photo.uploadedAt ? ' · ' + escape(new Date(photo.uploadedAt).toLocaleString("en-IN",{timeZone:"Asia/Kolkata"})) : "") +
        '</small><div class="ep-calendar__photo-actions">' +
        draftPhotoSource(row, phase, slot, "Replace " + named) +
        '<button type="button" class="ep-calendar__photo-remove" data-record-draft-photo-saved-remove="' +
        escape(photo.id) + '" data-date="' + escape(row.date) + '" data-phase="' + phase +
        '" data-slot="' + slot + '">Remove</button></div>';
    } else if (pending) {
      controls = '<span class="ep-calendar__photo-chosen" title="' + escape(pending.name) + '">' +
        (/^image\//.test(pending.type || "")
          ? '<img class="ep-calendar__photo-thumb" src="' +
            escape(draftPhotoPreview(state, key, pending)) + '" alt="Selected ' + label + ' photo" />'
          : '<span class="ep-calendar__photo-file">' + escape(pending.name) + '</span>') +
        '</span>';
    } else if (waits) {
      // The pair is the point: an After photo with no saved Before proves nothing about the work.
      controls = '<span class="ep-calendar__photo-empty">' + escape(beforeWaitLabel(slot)) + '</span>';
    } else {
      controls = draftPhotoSource(row, phase, slot, "Take " + named);
    }
    if (busy) {
      return '<div class="ep-calendar__photo-slot is-busy" role="status">' +
        escape(state.recordPhotoProgress[key] || "Preparing photo…") + '</div>';
    }
    return '<div class="ep-calendar__photo-slot">' +
      '<small class="ep-calendar__photo-tag">' +
        photoTag(isStaffPhase(phase) ? "" : named, row.date, photo) + '</small>' + controls +
      (pending && error
        ? '<button type="button" class="ep-calendar__photo-remove" data-record-draft-photo-retry="' +
          escape(row.date) + '" data-phase="' + phase + '" data-slot="' + slot + '">Retry upload</button>' +
          '<button type="button" class="ep-calendar__photo-remove" data-record-draft-photo-discard="' +
          escape(row.date) + '" data-phase="' + phase + '" data-slot="' + slot + '">Discard pending photo</button>'
        : "") +
      (error ? '<small class="ep-calendar__photo-error" role="alert">' + escape(error) + '</small>' : "") +
    '</div>';
  }

  function renderRecordPhotoSlot(state, report, phase, slot) {
    var photos = state.recordPhotos[report.id] || [];
    var photo = photos.find(function (item) {
      return item.phase === phase && Number(item.slot) === slot;
    });
    var key = recordPhotoKey(report.id, phase, slot);
    var busy = state.recordPhotoBusy[key];
    var error = state.recordPhotoErrors[key] || "";
    var pending = state.recordPendingPhotos[key];
    var retryAction = error && pending
      ? '<button type="button" class="ep-calendar__photo-remove" data-record-photo-retry="' +
        escape(report.id) + '" data-phase="' + phase + '" data-slot="' + slot + '">Retry upload</button>' +
        '<button type="button" class="ep-calendar__photo-remove" data-record-photo-discard="' +
        escape(report.id) + '" data-phase="' + phase + '" data-slot="' + slot + '">Discard</button>'
      : "";
    if (busy) {
      return '<div class="ep-calendar__photo-slot is-busy" role="status">' +
        escape(state.recordPhotoProgress[key] || "Preparing photo…") + '</div>';
    }
    if (photo) {
      var isPdf = photo.contentType === "application/pdf";
      return '<div class="ep-calendar__photo-slot is-filled">' +
        '<button type="button" class="ep-calendar__photo-preview" data-washing-photo-open="' +
          escape(photo.id) + '" data-washing-report="' + escape(report.id) + '" aria-label="Open ' +
          escape(slotLabel(phase, slot)) + (isPdf ? " PDF" : " photo") + '">' +
          '<img data-photo-src="' + escape(photo.thumbnailUrl) + '" loading="lazy" width="' +
            Math.max(1, Number(photo.width) || 480) + '" height="' +
            Math.max(1, Number(photo.height) || 360) + '" alt="' + escape(slotLabel(phase, slot)) +
            (isPdf ? " PDF file" : " photo") + '" />' +
        '</button>' +
        '<small class="ep-calendar__photo-tag">' +
          photoTag(isStaffPhase(phase) ? "" : slotLabel(phase, slot), report.report_date, photo) +
          '</small>' +
        (isPdf ? '<small class="ep-calendar__photo-file">PDF · ' + escape(photo.fileName || "evidence.pdf") + '</small>' : "") +
        '<small class="ep-calendar__photo-file ep-calendar__photo-saved">Captured · ' + escape(photo.uploader || "Unknown uploader") +
          (photo.uploadedAt ? ' · ' + escape(new Date(photo.uploadedAt).toLocaleString("en-IN",{timeZone:"Asia/Kolkata"})) : "") + '</small>' +
        (photo.originalPurgedAt ? '<small class="ep-calendar__photo-file">Original purged · thumbnail retained</small>' : "") +
        (report.can_add_evidence
            ? '<div class="ep-calendar__photo-actions">' + photoSource(report.id, phase, slot, "Replace") +
              '<button type="button" class="ep-calendar__photo-remove" data-washing-photo-remove="' +
            escape(photo.id) + '" data-washing-report="' + escape(report.id) + '" aria-label="Remove ' +
              escape(slotLabel(phase, slot)) + ' photo">Remove</button>' + retryAction + '</div>'
          : "") +
        (error ? '<small class="ep-calendar__photo-error" role="alert">' + escape(error) + '</small>' : "") +
      '</div>';
    }
    // Same pairing rule as the day with no entry yet: the After photo waits for its Before
    // photo, and the third After photo -- which has no Before of the same number -- waits for
    // the whole Before set.
    var savedBeforeSlots = photos.filter(function (item) {
      return item.phase === "before" && Number(item.slot) >= 1;
    }).map(function (item) { return Number(item.slot); });
    var beforeSaved = phase !== "after" || (slot <= WASHING_SLOTS
      ? savedBeforeSlots.indexOf(slot) !== -1
      : WASHING_SLOT_LIST.every(function (value) { return savedBeforeSlots.indexOf(value) !== -1; }));
    return '<div class="ep-calendar__photo-slot">' +
      (!report.can_add_evidence
        ? '<span class="ep-calendar__photo-empty">Not captured</span>'
        : !beforeSaved
          ? '<span class="ep-calendar__photo-empty">' + escape(beforeWaitLabel(slot)) + '</span>'
          : photoSource(report.id, phase, slot, "Capture " + slotLabel(phase, slot))) +
      retryAction +
      (error ? '<small class="ep-calendar__photo-error" role="alert">' + escape(error) + '</small>' : "") +
    '</div>';
  }

  /** Photographs of a saved day that sit above the slots the sheet now offers.
   *
   * Module Cleaning took four Before and four After photographs for a period. The requirement is
   * two of each, so the grid draws two slots -- but a day already recorded with three or four is
   * evidence, and evidence is never hidden because a form shrank. These tiles are read-only: no
   * Replace, no Remove, no capture control, and nothing writes these slots again.
   */
  function renderArchivedPhotoSlots(state, report, phase) {
    var extra = (state.recordPhotos[report.id] || []).filter(function (item) {
      return item.phase === phase && Number(item.slot) > washingSlots(phase);
    }).sort(function (a, b) { return Number(a.slot) - Number(b.slot); });
    if (!extra.length) return "";
    return '<div class="ep-calendar__photo-row"><strong>' +
      escape(phaseLabel(phase)) + ' · earlier</strong><div>' +
      extra.map(function (photo) {
        var isPdf = photo.contentType === "application/pdf";
        return '<div class="ep-calendar__photo-slot is-filled">' +
          '<button type="button" class="ep-calendar__photo-preview" data-washing-photo-open="' +
            escape(photo.id) + '" data-washing-report="' + escape(report.id) + '" aria-label="Open ' +
            escape(phase) + (isPdf ? " PDF" : " photo") + ' from earlier slot ' + escape(String(photo.slot)) + '">' +
            '<img data-photo-src="' + escape(photo.thumbnailUrl) + '" loading="lazy" width="' +
              Math.max(1, Number(photo.width) || 480) + '" height="' +
              Math.max(1, Number(photo.height) || 360) + '" alt="' + escape(phase) +
              (isPdf ? " PDF file" : " photo") + ' ' + escape(String(photo.slot)) + '" />' +
          '</button>' +
          '<small class="ep-calendar__photo-tag">' + escape(phaseLabel(phase)) +
            ' ' + escape(String(photo.slot)) + ' · recorded earlier' +
            (photoTimeLabel(photo) ? ' · ' + escape(photoTimeLabel(photo)) : "") + '</small>' +
          '<small class="ep-calendar__photo-file ep-calendar__photo-saved">Captured · ' + escape(photo.uploader || "Unknown uploader") +
            (photo.uploadedAt ? ' · ' + escape(new Date(photo.uploadedAt).toLocaleString("en-IN",{timeZone:"Asia/Kolkata"})) : "") + '</small>' +
          (photo.originalPurgedAt ? '<small class="ep-calendar__photo-file">Original purged · thumbnail retained</small>' : "") +
        '</div>';
      }).join("") +
    '</div></div>';
  }

  /** Live-photo control for a saved report's slot. It feeds the existing upload handler. */
  function photoSource(reportId, phase, slot, label) {
    return global.Solar91PhotoEvidence.sourceControl({
      label: label,
      describe: phase + " photo",
      cameraOnly: true,
      attrs: 'data-washing-photo-file data-report-id="' + escape(reportId) +
        '" data-phase="' + phase + '" data-slot="' + slot + '"'
    });
  }

  /** Draft photographs of one phase that sit above the slots the sheet now offers.
   *
   * The same rule as a saved day: a draft taken while four slots per phase were offered is
   * evidence and stays visible, read-only, below the slots in use. Without this the day read
   * "4/2 saved" with two of its photographs nowhere on the sheet.
   */
  function draftPhotosAbove(state, row, phase) {
    return (state.recordPhotos["draft:" + row.date] || []).filter(function (photo) {
      return photo.phase === phase && Number(photo.slot) > washingSlots(phase);
    }).sort(function (a, b) { return Number(a.slot) - Number(b.slot); });
  }

  function renderArchivedDraftSlots(state, row, phase) {
    var extra = draftPhotosAbove(state, row, phase);
    if (!extra.length) return "";
    return '<div class="ep-calendar__photo-row"><strong>' +
      escape(phaseLabel(phase)) + ' · earlier</strong><div>' +
      extra.map(function (photo) {
        return '<div class="ep-calendar__photo-slot is-filled">' +
          '<small class="ep-calendar__photo-tag">' + escape(phaseLabel(phase)) +
            ' ' + escape(String(photo.slot)) + ' · saved earlier' +
            (photoTimeLabel(photo) ? ' · ' + escape(photoTimeLabel(photo)) : "") + '</small>' +
          '<button type="button" class="ep-calendar__photo-preview" data-washing-photo-open="' +
            escape(photo.id) + '" data-washing-report="draft:' + escape(row.date) +
            '" aria-label="Open ' + escape(phase) + ' photo from earlier slot ' +
            escape(String(photo.slot)) + '"><img data-photo-src="' + escape(photo.thumbnailUrl) +
            '" loading="lazy" width="' + Math.max(1, Number(photo.width) || 480) +
            '" height="' + Math.max(1, Number(photo.height) || 360) + '" alt="' + escape(phase) +
            ' photo ' + escape(String(photo.slot)) + '" /></button>' +
          '<small class="ep-calendar__photo-file ep-calendar__photo-saved">Saved · ' + escape(photo.uploader || "Unknown uploader") +
            (photo.uploadedAt ? ' · ' + escape(new Date(photo.uploadedAt).toLocaleString("en-IN",{timeZone:"Asia/Kolkata"})) : "") +
          '</small></div>';
      }).join("") +
    '</div></div>';
  }

  /** Saved drafts of one phase that occupy a slot the sheet offers. The tally counts these, so a
   *  day recorded under an earlier, larger slot set never reads "4/2 saved". */
  function savedDraftCount(state, row, phase) {
    return (state.recordPhotos["draft:" + row.date] || []).filter(function (photo) {
      return photo.phase === phase && Number(photo.slot) <= washingSlots(phase);
    }).length;
  }

  var SITE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' +
    '<rect x="3" y="4.5" width="18" height="15" rx="2"/><path d="m3.5 16 4.5-4.5 3.5 3.5 3-3 6 6"/>' +
    '<circle cx="8.6" cy="9.2" r="1.4"/></svg>';
  var STAFF_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' +
    '<path d="M4.5 20v-1.6a4 4 0 0 1 4-4h7a4 4 0 0 1 4 4V20"/><circle cx="12" cy="7.8" r="3.4"/>' +
    '<path d="M6.6 6.6a5.6 5.6 0 0 1 10.8 0"/></svg>';

  /** One phase's row of slots: its name, how many photographs it takes, and the slots. */
  function photoPhaseRow(phase, slotsHTML, extraHTML) {
    var count = washingSlots(phase);
    return '<div class="ep-calendar__photo-row" data-photo-phase="' + escape(phase) + '">' +
      '<strong>' + escape(phaseLabel(phase)) +
        '<small>(' + count + (count === 1 ? ' photo' : ' photos') + ')</small></strong>' +
      '<div>' + slotsHTML + '</div></div>' + (extraHTML || "");
  }

  /** The photo evidence panel: Site Photos beside Cleaning Staff Photos, one card.
   *
   *  `slotFor(phase, slot)` draws one slot and `archivedFor(phase)` the read-only tiles of a day
   *  recorded when a phase offered more slots than it does now, so the draft day and the saved
   *  entry share this layout instead of writing it twice.
   */
  function photoEvidencePanel(slotFor, archivedFor) {
    function rowsFor(phases) {
      return phases.map(function (phase) {
        return photoPhaseRow(phase, washingSlotList(phase).map(function (slot) {
          return slotFor(phase, slot);
        }).join(""), archivedFor ? archivedFor(phase) : "");
      }).join("");
    }
    return '<div class="ep-calendar__photo-panel">' +
      '<section class="ep-calendar__photo-group">' +
        '<h4 class="ep-calendar__photo-group-head"><span aria-hidden="true">' + SITE_ICON +
          '</span>Site Photos</h4>' +
        '<div class="ep-calendar__photo-rows">' + rowsFor(WASHING_SITE_PHASES) + '</div>' +
      '</section>' +
      '<section class="ep-calendar__photo-group ep-calendar__photo-group--staff">' +
        '<h4 class="ep-calendar__photo-group-head"><span aria-hidden="true">' + STAFF_ICON +
          '</span>Cleaning Staff Photos</h4>' +
        '<div class="ep-calendar__photo-rows ep-calendar__photo-rows--staff">' +
          rowsFor(WASHING_STAFF_PHASES) + '</div>' +
      '</section>' +
    '</div>';
  }

  /** The four counters, each from the photographs actually saved for that phase. */
  function draftPhotoCounts(state, row) {
    return [["before", "Before photos"], ["after", "After photos"],
            ["entry", "Staff entry"], ["exit", "Staff exit"]].map(function (pair) {
      return pair[1] + ' · ' + savedDraftCount(state, row, pair[0]) + '/' + washingSlots(pair[0]) + ' saved';
    }).join(" · ");
  }

  function renderDraftRecordPhotos(state, row) {
    var draftId = "draft:" + row.date;
    var opened = state.recordPhotoOpenId === draftId;
    var savedBefore = savedDraftCount(state, row, "before");
    var savedAfter = savedDraftCount(state, row, "after");
    var savedStaff = WASHING_STAFF_PHASES.reduce(function (total, phase) {
      return total + savedDraftCount(state, row, phase);
    }, 0);
    var earlier = WASHING_SITE_PHASES.reduce(function (total, phase) {
      return total + draftPhotosAbove(state, row, phase).length;
    }, 0);
    var loading = state.recordPhotoLoading[draftId];
    var error = state.recordPhotoErrors[draftId];
    // Today's row opens the step by default: the Before photos are taken before the work, which is
    // before there is any reason to open the day's entry at all.
    var today = state.washingDataToday || new Date().toISOString().slice(0, 10);
    return '<details class="ep-calendar__record-photos" data-record-draft-photos="' + escape(row.date) + '"' +
      (opened || row.date === today || savedBefore || savedAfter || savedStaff ? " open" : "") +
      '><summary>' + escape(draftPhotoCounts(state, row)) +
      (earlier ? ' · ' + earlier + ' earlier' : '') + '</summary>' +
      (loading ? '<p class="ep-calendar__photo-message" role="status">Loading saved Before photos…</p>' : "") +
      (error ? '<p class="ep-calendar__photo-error" role="alert">' + escape(error) +
        ' <button type="button" data-record-draft-photo-retry-load="' + escape(row.date) + '">Retry</button></p>' : "") +
      photoEvidencePanel(function (phase, slot) {
        return renderDraftPhotoSlot(state, row, phase, slot);
      }, function (phase) {
        return renderArchivedDraftSlots(state, row, phase);
      }) + '</details>';
  }

  function renderRecordPhotoContent(state, report) {
    var opened = state.recordPhotoOpenId === report.id;
    var loading = state.recordPhotoLoading[report.id];
    var loaded = state.recordPhotosLoaded[report.id];
    var error = state.recordPhotoErrors[report.id];
    return !opened ? "" : loading
        ? '<p class="ep-calendar__photo-message" role="status">Loading photo slots…</p>'
        : error
          ? '<p class="ep-calendar__photo-error" role="alert">' + escape(error) +
            ' <button type="button" data-washing-photo-retry="' + escape(report.id) + '">Retry</button></p>'
          : loaded
            ? photoEvidencePanel(function (phase, slot) {
                return renderRecordPhotoSlot(state, report, phase, slot);
              }, function (phase) {
                return renderArchivedPhotoSlots(state, report, phase);
              })
            : '<p class="ep-calendar__photo-message">Open to load this day’s photos.</p>';
  }

  /** "3/7 captured", plus "- 2 earlier" when a day holds photographs above today's slots. */
  function washingPhotoTally(state, report) {
    var photos = (state.recordPhotos[report.id] || []).filter(function (p) {
      return p.phase && p.slot;
    });
    var current = photos.filter(function (p) { return Number(p.slot) <= washingSlots(p.phase); }).length;
    var earlier = photos.length - current;
    return current + '/' + WASHING_PHOTOS_PER_DAY + ' captured' +
      (earlier ? ' · ' + earlier + ' earlier' : '');
  }

  /** The saved day's four counters, from the photographs the server actually holds. */
  function savedPhotoCounts(state, report) {
    var photos = state.recordPhotos[report.id] || [];
    return [["before", "Before"], ["after", "After"], ["entry", "Staff entry"], ["exit", "Staff exit"]]
      .map(function (pair) {
        var saved = photos.filter(function (photo) {
          return photo.phase === pair[0] && Number(photo.slot) <= washingSlots(pair[0]);
        }).length;
        return pair[1] + ' ' + saved + '/' + washingSlots(pair[0]);
      }).join(" · ");
  }

  /** A date's rejected entries: what was rejected and why, and the photographs it still holds.
   *  The count is gone on purpose (a rejected day is not cycle progress); the photos are not. They
   *  are read-only here because the server allows no photo changes on a Rejected report. */
  function renderRejectedEntries(state, row) {
    return (row.rejected || []).map(function (report) {
      var who = report.reviewed_by ? " by " + escape(report.reviewed_by) : "";
      var why = report.review_note ? ": " + escape(report.review_note) : "";
      return '<div class="ep-calendar__record-rejected" data-record-rejected="' + escape(report.id) + '">' +
        '<p><strong>Rejected entry</strong>' + who + why +
        ' <span>Its table count was removed; its photos are kept here.</span></p>' +
        renderRecordPhotos(state, report) + '</div>';
    }).join("");
  }

  function renderRecordPhotos(state, report) {
    var opened = state.recordPhotoOpenId === report.id;
    return '<details class="ep-calendar__record-photos" data-record-photos="' + escape(report.id) + '"' +
      (opened ? " open" : "") + '><summary>Photo gallery' +
      (state.recordPhotosLoaded[report.id]
        ? ' · ' + washingPhotoTally(state, report) + ' · ' + savedPhotoCounts(state, report)
        : '') + '</summary>' +
      '<div data-record-photo-content="' + escape(report.id) + '">' +
        renderRecordPhotoContent(state, report) +
      '</div>' +
    '</details>';
  }

  function updateRecordPhotoContent(host, state, reportId) {
    var details = Array.prototype.find.call(host.querySelectorAll("[data-record-photos]"), function (item) {
      return item.dataset.recordPhotos === reportId;
    });
    var container = details && details.querySelector("[data-record-photo-content]");
    var report = (state.washingReports || []).find(function (item) {
      return String(item.id) === reportId;
    });
    if (container && report) {
      container.innerHTML = renderRecordPhotoContent(state, report);
      if (global.Solar91PhotoEvidence) global.Solar91PhotoEvidence.watch(container);
    }
  }

  /**
   * Redraw one day's photo step, and nothing else.
   *
   * A full redraw of the record sheet rebuilds every row's <img data-photo-src>, which sends the
   * thumbnails of every other day back through the loader. Upload progress ticks several times per
   * photo, so that is the difference between one fetch and a dozen.
   */
  function updateDraftPhotoContent(host, state, reportDate) {
    var node = host.querySelector('[data-record-draft-photos="' + reportDate + '"]');
    var row = recordRows(state).find(function (item) {
      return item.date === reportDate && !item.report;
    });
    if (!node || !row) {
      renderView(host, state, active.context);
      return;
    }
    var holder = global.document.createElement("div");
    holder.innerHTML = renderDraftRecordPhotos(state, row);
    var next = holder.firstElementChild;
    if (!next) return;
    next.open = node.open;   // never close the step under the engineer's hands
    node.replaceWith(next);
    if (global.Solar91PhotoEvidence) global.Solar91PhotoEvidence.watch(next);
  }

  function loadRecordPhotos(host, state, reportId, retry) {
    if (!retry && state.recordPhotosLoaded[reportId]) {
      updateRecordPhotoContent(host, state, reportId);
      return;
    }
    if (!retry && state.recordPhotoLoading[reportId]) {
      updateRecordPhotoContent(host, state, reportId);
      return;
    }
    state.recordPhotoLoading[reportId] = true;
    delete state.recordPhotoErrors[reportId];
    updateRecordPhotoContent(host, state, reportId);
    global.Solar91PortalAPI.request(
      "/api/photos?link=washing&link_id=" + encodeURIComponent(reportId) +
      "&phase_slots=true&window=all&limit=" + WASHING_PHOTO_FETCH + "&meta=false"
    ).then(function (result) {
      if (!active || active.host !== host || active.state !== state) return;
      var report = (state.washingReports || []).find(function (item) {
        return String(item.id) === reportId;
      });
      state.recordPhotos[reportId] = (result.items || []).map(function (photo) {
        return Object.assign({}, photo, {
          linkType: "washing",
          reportDate: report && report.report_date
        });
      });
      state.recordPhotosLoaded[reportId] = true;
      delete state.recordPhotoNeedsReload[reportId];
      state.recordPhotoLoading[reportId] = false;
      updateRecordPhotoContent(host, state, reportId);
    }).catch(function (error) {
      if (!active || active.host !== host || active.state !== state) return;
      state.recordPhotoLoading[reportId] = false;
      state.recordPhotoErrors[reportId] = error.message || "Photo slots could not be loaded.";
      updateRecordPhotoContent(host, state, reportId);
    });
  }

  function loadDraftPhotos(host, state, reportDate, retry) {
    var draftId = "draft:" + reportDate;
    if (!retry && (state.recordPhotosLoaded[draftId] || state.recordPhotoLoading[draftId])) return;
    state.recordPhotoLoading[draftId] = true;
    delete state.recordPhotoErrors[draftId];
    updateDraftPhotoContent(host, state, reportDate);
    global.Solar91PortalAPI.request(
      "/api/photos?link=washing_draft&link_id=" +
      encodeURIComponent(state.washingPlant.plant_id + "|" + reportDate) +
      // Every slot of both phases in one request. Asking for one phase's worth returned the
      // newest only, so once the After set started the Before photos dropped out of the sheet
      // and read as never saved. WASHING_PHOTO_FETCH also covers a day recorded while four
      // slots were offered, so an older day's photographs still load in full.
      "&phase_slots=true&window=all&limit=" + WASHING_PHOTO_FETCH + "&meta=false"
    ).then(function (result) {
      if (!active || active.host !== host || active.state !== state) return;
      state.recordPhotos[draftId] = (result.items || []).map(function (photo) {
        return Object.assign({}, photo, { reportDate: reportDate });
      });
      state.recordPhotosLoaded[draftId] = true;
      state.recordPhotoLoading[draftId] = false;
      updateDraftPhotoContent(host, state, reportDate);
      if (global.Solar91PhotoEvidence) global.Solar91PhotoEvidence.watch(host);
    }).catch(function (error) {
      if (!active || active.host !== host || active.state !== state) return;
      state.recordPhotoLoading[draftId] = false;
      state.recordPhotoErrors[draftId] = error.message || "Saved Before photos could not be loaded.";
      updateDraftPhotoContent(host, state, reportDate);
    });
  }

  /**
   * Save one draft photo for a day that has no entry yet.
   *
   * Both phases go to the server as they are taken, not at entry time: a Before photo taken in the
   * morning is already saved when the engineer comes back to record the day, and the After photo
   * carries the time the work actually finished. The server refuses an After photo whose Before
   * photo is not saved, and `_attach_washing_photo_drafts` moves both onto the entry when it is made.
   */
  function uploadDraftPhoto(host, state, reportDate, phase, slot, file) {
    var draftId = "draft:" + reportDate;
    var key = recordPhotoKey(draftId, phase, slot);
    var label = slotLabel(phase, slot);
    if (!file || state.recordPhotoBusy[key]) return Promise.resolve(false);
    if (!global.Solar91PhotoEvidence) {
      state.recordPendingPhotos[key] = file;
      state.recordPhotoErrors[key] = "Photo compression is unavailable. Reload and retry.";
      updateDraftPhotoContent(host, state, reportDate);
      return Promise.resolve(false);
    }
    state.recordPendingPhotos[key] = file;
    state.recordPhotoBusy[key] = true;
    state.recordPhotoSubmissionIds = state.recordPhotoSubmissionIds || new WeakMap();
    if (!state.recordPhotoSubmissionIds.has(file)) {
      state.recordPhotoSubmissionIds.set(file, global.Solar91PhotoEvidence.submissionId());
    }
    delete state.recordPhotoErrors[key];
    state.recordPhotoProgress[key] = "Preparing " + label + " photo for upload…";
    state.recordPhotoOpenId = draftId;
    updateDraftPhotoContent(host, state, reportDate);
    return global.Solar91PhotoEvidence.upload({
      plantId: state.washingPlant.plant_id,
      category: "washing",
      linkType: "washing_draft",
      linkId: state.washingPlant.plant_id + "|" + reportDate,
      phase: phase,
      slot: slot,
      files: [file],
      submissionId: state.recordPhotoSubmissionIds.get(file),
      onProgress: function (progress) {
        state.recordPhotoProgress[key] = progress.message;
        if (active && active.host === host && active.state === state) updateDraftPhotoContent(host, state, reportDate);
      }
    }).then(function (result) {
      if (!active || active.host !== host || active.state !== state) return false;
      var photo = result.records && result.records[0];
      state.recordPhotos[draftId] = (state.recordPhotos[draftId] || []).filter(function (item) {
        return !(item.phase === phase && Number(item.slot) === slot);
      });
      if (photo) state.recordPhotos[draftId].push(Object.assign({}, photo, { reportDate: reportDate }));
      state.recordPhotosLoaded[draftId] = true;
      state.recordPhotoBusy[key] = false;
      delete state.recordPhotoProgress[key];
      delete state.recordPendingPhotos[key];
      delete state.recordPhotoErrors[key];
      if (result.storage_warning && isStorageAdministrator()) state.recordNotice = result.storage_warning;
      updateDraftPhotoContent(host, state, reportDate);
      if (global.Solar91PhotoEvidence) global.Solar91PhotoEvidence.watch(host);
      return true;
    }).catch(function (error) {
      if (!active || active.host !== host || active.state !== state) return false;
      state.recordPhotoBusy[key] = false;
      delete state.recordPhotoProgress[key];
      state.recordPhotoErrors[key] = error.message || (label + " photo upload failed. Retry or remove it.");
      updateDraftPhotoContent(host, state, reportDate);
      return false;
    });
  }

  function uploadRecordPhoto(host, state, input) {
    var reportId = input.dataset.reportId;
    var phase = input.dataset.phase;
    var slot = Number(input.dataset.slot);
    var file = input.files && input.files[0];
    if (!file) return;
    var key = recordPhotoKey(reportId, phase, slot);
    if (state.recordPhotoBusy[key]) return;
    state.recordPendingPhotos[key] = file;
    var report = (state.washingReports || []).find(function (item) {
      return String(item.id) === String(reportId);
    });
    if (report) uploadRecordPhotoFile(host, state, report, phase, slot, file);
  }

  function uploadRecordPhotoFile(host, state, report, phase, slot, file) {
    if (!file || !report || !report.id) return Promise.resolve(false);
    var reportId = String(report.id);
    var key = recordPhotoKey(reportId, phase, slot);
    if (state.recordPhotoBusy[key]) return Promise.resolve(false);
    if (!global.Solar91PhotoEvidence) {
      state.recordPendingPhotos[key] = file;
      state.recordPhotoErrors[key] = "Photo compression is unavailable. Reload and retry.";
      updateRecordPhotoContent(host, state, reportId);
      return Promise.resolve(false);
    }
    state.recordPhotoBusy[key] = true;
    state.recordPhotoSubmissionIds = state.recordPhotoSubmissionIds || new WeakMap();
    if (!state.recordPhotoSubmissionIds.has(file)) state.recordPhotoSubmissionIds.set(file, global.Solar91PhotoEvidence.submissionId());
    delete state.recordPhotoErrors[key];
    state.recordPhotoProgress[key] = "Preparing photo for upload…";
    state.recordPhotoOpenId = reportId;
    updateRecordPhotoContent(host, state, reportId);
    return global.Solar91PhotoEvidence.upload({
      plantId: state.washingPlant.plant_id,
      category: "washing",
      linkType: "washing",
      linkId: reportId,
      phase: phase,
      slot: slot,
      files: [file],
      submissionId: state.recordPhotoSubmissionIds.get(file),
      onProgress: function (progress) {
        state.recordPhotoProgress[key] = progress.message;
        updateRecordPhotoContent(host, state, reportId);
      }
    }).then(function (result) {
      if (!active || active.host !== host || active.state !== state) {
        state.recordPhotoBusy[key] = false;
        delete state.recordPhotoProgress[key];
        return false;
      }
      var photo = result.records && result.records[0];
      state.recordPhotos[reportId] = (state.recordPhotos[reportId] || []).filter(function (item) {
        return !(item.phase === phase && Number(item.slot) === slot);
      });
      if (photo) state.recordPhotos[reportId].push(Object.assign({}, photo, {
        linkType: "washing",
        reportDate: report.report_date
      }));
      state.recordPhotosLoaded[reportId] = true;
      state.recordPhotoBusy[key] = false;
      delete state.recordPhotoProgress[key];
      delete state.recordPendingPhotos[key];
      delete state.recordPhotoErrors[key];
      if (result.storage_warning && isStorageAdministrator()) state.recordNotice = result.storage_warning;
      updateRecordPhotoContent(host, state, reportId);
      return true;
    }).catch(function (error) {
      if (!active || active.host !== host || active.state !== state) {
        state.recordPhotoBusy[key] = false;
        delete state.recordPhotoProgress[key];
        return false;
      }
      state.recordPhotoBusy[key] = false;
      delete state.recordPhotoProgress[key];
      state.recordPhotoErrors[key] = error.message || "Photo upload failed. The cleaning report is still saved.";
      updateRecordPhotoContent(host, state, reportId);
      return false;
    });
  }

  function isStorageAdministrator() {
    var user = global.Solar91PortalAPI.currentUser();
    return !!user && ["O&M Head", "Administration"].indexOf(user.role) !== -1;
  }

  /** Why a cycle's figure can exceed the days on its own sheet.
   *
   *  Cycles 1 and 2 count up to the plant's table count and hand the surplus to the next cycle
   *  (`_cycle_ledger` in app/scheduled/washing_cycles.py), so a cycle's total legitimately
   *  includes tables cleaned on days that belong to the cycle before it — days this sheet does
   *  not list. Left unsaid, the header simply read higher than the rows add up to.
   */
  function carriedInNote(state, cycle) {
    var carried = Number(cycle && cycle.carried_in_confirmed) || 0;
    if (!cycle || carried <= 0) return "";
    var own = Math.max(0, Number(cycle.confirmed || 0) - carried);
    return " (" + escape(own) + " on this sheet + " + escape(carried) +
      " carried over from Cycle " + escape(Number(cycle.cycle_no) - 1) + ")";
  }

  function renderRecordModal(state) {
    if (!state.recordOpen || !state.washingPlant) return "";
    var cycles = state.washingPlant.cycles || [];
    var cycle = recordCycle(state);
    var rows = recordRows(state);
    var summary = state.washingSummary || {};
    var extraTables = Number(summary.extra_tables) || 0;
    var days = rows.map(function (row) {
      var dateLabel = new Intl.DateTimeFormat("en-IN", {
        weekday: "short", day: "2-digit", month: "short"
      }).format(new Date(row.date + "T12:00:00"));
      if (row.report) {
        var numbers = row.numbers && row.numbers.length ? formatTableList(row.numbers) : "\u2014";
        // Extra cleaning is not cycle progress, so keep its label visible beside the table numbers.
        if (row.report.is_extra === true) numbers += " (extra cleaning)";
        else if (isPostCycleReport(row.report)) numbers += " (after the three cycles · counts)";
        var edit = state.recordEdit;
        if (edit && edit.id === row.report.id) return renderRecordEditRow(state, row, dateLabel);
        return '<div class="ep-calendar__record-row ep-calendar__record-row--saved">' +
          '<span>' + escape(dateLabel) + '</span><strong>' +
          (row.report.job_status === "Done" ? Number(row.report.tables_cleaned || 0) : "Not done") +
          '</strong><span>' + escape(numbers) + '</span>' +
          '<span class="ep-calendar__record-remark-cell"><span>' +
          escape(row.report.remarks || row.report.exception_reason || row.report.review_status) + '</span>' +
          (row.report.can_edit && !state.recordSaving
            ? '<button type="button" class="ep-calendar__record-edit" data-record-edit="' + escape(row.report.id) +
              '" aria-label="Edit ' + escape(dateLabel) + '">' + extras().icons.edit + '<span>Edit</span></button>'
            : "") + '</span>' +
          (row.report.review_status === "Pending"
            ? '<span class="ep-calendar__detail-note">Awaiting review</span>' : "") +
          extras().reviewHTML(row.report, state, { attr: "data-calendar-action" }) +
          renderRecordPhotos(state, row.report) + '</div>' + renderRejectedEntries(state, row);
      }
      var reason = row.draft.reason || "";
      var zero = row.zero;
      var off = row.full || state.recordSaving ? " disabled" : "";
      var count = rowTableCount(row);
      // Tables are always entered as the numbers cleaned that day: there is no "from start" or
      // "from end" shortcut, so no mode picker either.
      var inputs = '<input type="text" data-record-list placeholder="e.g. ' +
        escape(tableListExample(state.washingPlant)) + '" value="' + escape(row.draft.list || "") +
        '" aria-label="Table numbers for ' + escape(dateLabel) + '"' + (zero ? " disabled" : off) + ' />';
      // A day with nothing cleaned is a "Not done" day with its reason, not a 0 count: the reason is
      // what the compliance score and the month's records read.
      var notDone = '<select data-record-notdone class="ep-calendar__record-notdone"' + off +
        ' aria-label="Not done reason for ' + escape(dateLabel) + '">' +
        '<option value="">Tables cleaned</option>' +
        '<optgroup label="Not done">' + NOT_DONE_REASONS.map(function (item) {
          return '<option value="' + escape(item) + '"' + (reason === item ? " selected" : "") + '>' + escape(item) + '</option>';
        }).join("") + '</optgroup></select>';
      return '<div class="ep-calendar__record-row" data-record-date="' + row.date + '">' +
        '<label><span class="ep-calendar__record-mobile-label">Day</span><strong>' + escape(dateLabel) + '</strong></label>' +
        '<span class="ep-calendar__record-count" data-record-count>' +
          (zero ? "Not done" : (count ? count : '<span aria-label="Not entered">\u2014</span>')) + '</span>' +
        '<div class="ep-calendar__record-range">' + inputs + notDone + '</div>' +
        '<input type="text" data-record-remarks maxlength="4000" placeholder="Remarks" value="' +
          escape(row.draft.remarks || "") + '" aria-label="Remarks for ' + escape(dateLabel) + '"' + off + ' />' +
        '<span class="ep-calendar__record-error" data-record-error' + (row.error ? "" : " hidden") + '>' +
          escape(row.error) + '</span>' +
        '<span class="ep-calendar__record-note" data-record-note' + (row.note ? "" : " hidden") + '>' +
          escape(row.note || "") + '</span>' +
        '</div>' + (!row.full ? renderDraftRecordPhotos(state, row) : "") + renderRejectedEntries(state, row);
    }).join("");

    return '<div class="ep-calendar__modal ep-calendar__record-modal" data-calendar-record-modal>' +
      '<button class="ep-calendar__backdrop" type="button" data-calendar-action="close-record" aria-label="Close record module cleaning"></button>' +
      '<section class="ep-calendar__dialog" role="dialog" aria-modal="true" aria-labelledby="washing-record-title">' +
        '<header class="ep-calendar__dialog-head"><div><h2 id="washing-record-title">' +
          escape(state.washingPlant.plant) + '</h2><p>' + escape(state.washingPlant.site_code) + " · " +
          escape(state.washingPlant.table_count) + " tables · " +
          escape(state.washingPlant.assignee_name || "No Assignee") + '</p></div>' +
          '<div class="ep-calendar__dialog-head-actions">' +
            (canRecordWashing()
              ? '<button type="button" class="ep-calendar__extra-open" data-calendar-action="open-extra">' +
                '+ Extra cleaning</button>'
              : "") +
            '<button type="button" class="ep-calendar__close" data-calendar-action="close-record" aria-label="Close">×</button>' +
          '</div></header>' +
        '<div class="ep-calendar__record-progress"><strong>Cycle ' + Number(state.recordCycle) + '</strong>' +
          '<span>' + escape(cycle ? cycle.confirmed : 0) + " of " + escape(state.washingPlant.table_count) +
          " tables" + carriedInNote(state, cycle) +
          " · due " + (cycle && cycle.due_date ? escape(displayDate(cycle.due_date)) : "—") +
          (extraTables ? " · " + escape(extraTables) + " extra table" + (extraTables === 1 ? "" : "s") +
            " cleaned this month" : "") + '</span>' +
          '<i><span style="width:' + (cycle && state.washingPlant.table_count
            ? Math.min(100, Math.round(100 * Number(cycle.confirmed || 0) / Number(state.washingPlant.table_count)))
            : 0) + '%"></span></i></div>' +
        '<nav class="ep-calendar__record-tabs" aria-label="Module Cleaning cycle">' +
          cycles.map(function (item) {
            return '<button type="button" data-record-cycle="' + item.cycle_no + '"' +
              (item.state === "Upcoming" ? " disabled" : "") +
              (Number(item.cycle_no) === Number(state.recordCycle) ? ' aria-current="true"' : "") + '>' +
              'Cycle ' + item.cycle_no + '</button>';
          }).join("") +
        '</nav>' +
        '<div class="ep-calendar__record-body">' +
          (state.recordError ? '<p class="ep-calendar__record-error" role="alert">' + escape(state.recordError) + '</p>' : "") +
          (state.recordNotice ? '<p class="ep-calendar__record-notice" role="status">' + escape(state.recordNotice) + '</p>' : "") +
          '<p class="ep-calendar__record-tables"><strong>Cleaned this cycle:</strong> ' +
            escape(rows.cleanedTables && rows.cleanedTables.length ? formatTableList(rows.cleanedTables) : "none yet") +
            '<br><strong>Not cleaned yet:</strong> ' +
            escape(rows.openTables && rows.openTables.length ? formatTableList(rows.openTables) : "none") + '</p>' +
          (rows.length
            ? '<div class="ep-calendar__record-table"><div class="ep-calendar__record-head"><span>Day</span><span>Tables</span><span>Table numbers</span><span>Remarks</span></div>' +
              days + '</div>'
            : '<p class="ep-calendar__empty">No reportable days for this cycle yet.</p>') +
          '<p class="ep-calendar__record-help">Type the tables cleaned that day as numbers or ranges, e.g. ' +
            escape(tableListExample(state.washingPlant)) + ' (this plant\'s tables are ' +
            escape(rangeLabelOf(state.washingPlant)) + '), in either direction. Each table counts once per cycle. The next cycle starts only after all configured tables are cleaned. Use + Extra cleaning for re-cleaning while a cycle is still running; it stays on the calendar and never increases compliance. Once all three cycles are complete the sheet keeps taking readings for the rest of the month: enter those days here and they count towards the month. When nothing was cleaned, choose the not-done reason for that day and add the details in Remarks.' +
            (canManageWashing() ? " Apart from that, tables already cleaned in an incomplete cycle cannot be selected again." : "") + '</p>' +
        '</div>' +
        '<footer class="ep-calendar__record-footer"><button type="button" class="ep-calendar__close-button" data-calendar-action="close-record"' +
          (state.recordSaving ? " disabled" : "") + '>Cancel</button>' +
          '<button type="button" class="ep-calendar__setup-submit" data-calendar-action="save-record"' +
            (state.recordSaving || !rows.some(rowEntered) ? " disabled" : "") + '>' +
            (state.recordSaving ? "Saving…" : "Save") + '</button></footer>' +
      '</section>' +
    '</div>';
  }

  /** How far back this user may record, as the API allows: the O&M team back to the sheet's range,
   *  a Site Engineer the last 45 days (MAX_BACKDATE_DAYS in app/scheduled/washing_cycles.py). */
  function earliestRecordDate(state) {
    return extras().earliestDate(state.month,
      state.washingDataToday || new Date().toISOString().slice(0, 10));
  }

  /**
   * Which plant the shared extra-cleaning form is for, and the hooks this page's markup uses.
   * `plants` is deliberately absent: a plant's calendar is already inside one plant, so the form
   * never has to ask which. The portfolio's Module Cleaning board does pass a list.
   */
  function extraScope(state) {
    var plant = state.washingPlant || {};
    return {
      attr: "data-calendar-action",
      formAttr: "data-calendar-extra-form",
      modalAttr: "data-calendar-extra-modal",
      plantId: (state.washingSetup && state.washingSetup.plantId) || plant.plant_id || "",
      plantName: plant.plant || "",
      plantCode: plant.site_code || "",
      tableCount: plant.table_count || 0,
      tableStart: plant.table_start || 1,
      today: state.washingDataToday || "",
      minDate: earliestRecordDate(state)
    };
  }

  /**
   * Everything assets/js/extra-cleaning.js needs to drive THIS page: the plant in scope, how to
   * redraw it, and how to reload it once an entry changed. Editing, converting or removing an
   * entry moves cycle state, so the page reloads from the server rather than patching a figure.
   */
  function extraContext(host, state, context) {
    var scope = extraScope(state);
    scope.ready = !!(state.washingPlant && state.washingSetup);
    scope.find = function (reportId) {
      return (state.washingReports || []).find(function (report) {
        return report.id === reportId;
      });
    };
    scope.alive = function () {
      return !!active && active.host === host && active.state === state;
    };
    scope.render = function () {
      renderView(host, state, active ? active.context : context);
    };
    scope.focus = function (selector) {
      var field = host.querySelector(selector);
      if (field) field.focus();
    };
    scope.sync = function () {
      syncExtraForm(host, state);
    };
    scope.openedEdit = function () {
      state.detailEventIndex = null;
    };
    scope.prune = function (reportId) {
      state.washingReports = (state.washingReports || []).filter(function (report) {
        return report.id !== reportId;
      });
      state.events = (state.events || []).filter(function (event) {
        return event.reportId !== reportId;
      });
      state.detailEventIndex = null;
    };
    scope.reload = function (keepRecord) {
      state.detailEventIndex = null;
      loadEvents(host, state, active ? active.context : context, keepRecord === true);
    };
    scope.saved = function (saved, notice, editing) {
      if (saved) {
        state.washingReports = (state.washingReports || []).filter(function (item) {
          return item.id !== saved.id;
        });
        state.washingReports.push(saved);
        if (!editing) {
          state.recordPhotos[saved.id] = [];
          state.recordPhotosLoaded[saved.id] = true;
        }
      }
      state.recordNotice = notice;
      renderView(host, state, active ? active.context : context);
      loadEvents(host, state, active ? active.context : context, true);
    };
    return scope;
  }

  /** The extra-cleaning dialog. The form is the shared one the Module Cleaning board opens too
   *  (assets/js/extra-cleaning.js); this page only tells it which plant it is scoped to. */
  function renderExtraModal(state) {
    if (!state.extraOpen || !state.washingPlant) return "";
    return extras().formHTML(state, extraScope(state));
  }

  var MONTH_NAMES = ["January", "February", "March", "April", "May", "June",
                     "July", "August", "September", "October", "November", "December"];

  /** "2027-01" -> "January 2027". Any other value is shown as it came. */
  function monthLabel(key) {
    var match = String(key || "").match(/^(\d{4})-(\d{2})$/);
    if (!match) return String(key || "");
    return MONTH_NAMES[Number(match[2]) - 1] + " " + match[1];
  }

  /** The two ways a plant's tables can be numbered, as the dialog's mode switch.
   *
   *  Table count  tables 1 to N, which is how every plant was set up before migration 079.
   *  Table range  tables From to To, for a site whose tables carry their own numbers -- a plant
   *               numbered 301 to 506 is recorded, reviewed and photographed as 301 to 506,
   *               instead of being squeezed into 1 to 206 and matching nothing on site.
   *
   *  Either way the plant cleans the same NUMBER of tables in a cycle, so compliance, cycle
   *  grades and every figure on the board are computed exactly as before. */
  function renderSetupModeTabs(state, disabled) {
    return '<div class="ep-calendar__setup-modes" role="group" aria-label="How this plant\'s tables are numbered">' +
      ["count", "range"].map(function (mode) {
        var on = (state.setupMode || "count") === mode;
        return '<button type="button" data-calendar-action="setup-mode" data-setup-mode="' + mode + '"' +
          (on ? ' class="is-on" aria-pressed="true"' : ' aria-pressed="false"') +
          (disabled ? " disabled" : "") + ">" +
          (mode === "count" ? "Table count" : "Table range") + "</button>";
      }).join("") +
    '</div>';
  }

  /** What the numbers currently in the dialog add up to, or why they do not work yet. */
  function setupRangeSummary(state) {
    var setup = state.washingSetup || {};
    var range = state.setupMode === "range";
    var start = range ? Number(setup.draftStart !== undefined ? setup.draftStart : setup.tableStart) : 1;
    var end = range
      ? Number(setup.draftEnd !== undefined ? setup.draftEnd : setup.tableEnd)
      : Number(setup.draftCount !== undefined ? setup.draftCount : setup.tableCount);
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < 1) return "";
    if (range && end < start) return "The last table number must not be below the first.";
    if (end > 5000) return "Table numbers stop at 5000.";
    var count = end - start + 1;
    return "Tables " + start + "–" + end + " · " + count + " table" + (count === 1 ? "" : "s") +
      " in each cycle, three cycles a month.";
  }

  /** Keep what is typed in the setup dialog on the state, so switching mode or a re-render does
   *  not throw the numbers away. */
  function syncSetupForm(host, state) {
    var form = host.querySelector("[data-calendar-setup-form]");
    var setup = state.washingSetup;
    if (!form || !setup) return;
    var read = function (name) {
      var node = form.elements[name];
      return node ? node.value : undefined;
    };
    var count = read("table_count");
    if (count !== undefined) setup.draftCount = count;
    var start = read("table_start");
    if (start !== undefined) setup.draftStart = start;
    var end = read("table_end");
    if (end !== undefined) setup.draftEnd = end;
  }

  /** Update the "Tables 301–506 · 206 tables in each cycle" line without redrawing the dialog:
   *  a redraw on every keystroke would replace the field being typed in and lose the caret. */
  function refreshSetupSummary(host, state) {
    syncSetupForm(host, state);
    var line = host.querySelector("[data-setup-summary]");
    if (line) line.textContent = setupRangeSummary(state);
  }

  function renderSetupModal(state) {
    if (!state.setupOpen) return "";
    var setup = state.washingSetup || {};
    var assignees = state.setupAssignees || [];
    var editable = canManageWashing();
    var noAssignees = editable && state.setupAssigneesLoaded && !assignees.length;
    var locked = state.setupSaving || !editable;
    var range = (state.setupMode || "count") === "range";
    var pending = setup.pendingRange;
    var summary = setupRangeSummary(state);
    var countValue = setup.draftCount !== undefined ? setup.draftCount : (setup.tableCount || "");
    var startValue = setup.draftStart !== undefined ? setup.draftStart : (setup.tableStart || 1);
    var endValue = setup.draftEnd !== undefined ? setup.draftEnd
      : (setup.tableEnd || (Number(setup.tableStart) || 1) + (Number(setup.tableCount) || 0) - 1);
    var fields = range
      ? '<div class="ep-calendar__setup-range">' +
          '<label><span>First table number</span>' +
            '<input type="number" name="table_start" min="1" max="5000" step="1" required value="' +
              escape(startValue) + '"' + (locked ? " disabled" : "") + ' /></label>' +
          '<label><span>Last table number</span>' +
            '<input type="number" name="table_end" min="1" max="5000" step="1" required value="' +
              escape(endValue > 0 ? endValue : "") + '"' + (locked ? " disabled" : "") + ' /></label>' +
        '</div>'
      : '<label><span>Tables in each cycle</span>' +
          '<input type="number" name="table_count" min="1" max="5000" step="1" required value="' +
            escape(countValue) + '"' + (locked ? " disabled" : "") + ' /></label>';
    return '<div class="ep-calendar__modal ep-calendar__setup-modal" data-calendar-setup-modal>' +
      '<button class="ep-calendar__backdrop" type="button" data-calendar-action="close-setup" aria-label="Close module cleaning setup"></button>' +
      '<section class="ep-calendar__dialog" role="dialog" aria-modal="true" aria-labelledby="washing-setup-title">' +
        '<header class="ep-calendar__dialog-head"><div>' +
          '<h2 id="washing-setup-title" tabindex="-1">' +
            (editable ? "Set up module cleaning" : "Module cleaning setup") + '</h2>' +
          '<p>' + escape(setup.plantName || "Selected plant") + " · " + escape(setup.siteCode || "") + '</p>' +
        '</div><button type="button" class="ep-calendar__close" data-calendar-action="close-setup" aria-label="Close">×</button></header>' +
        (state.setupLoading
          ? '<p class="ep-calendar__setup-message" role="status">Loading active Assignees…</p>'
          : '<form class="ep-calendar__setup-form" data-calendar-setup-form>' +
              (editable
                ? ""
                : '<p class="ep-calendar__setup-message" role="status">' +
                    'This is how module cleaning is set up for this plant. Only the O&amp;M Head or ' +
                    'an Assignee can change it.</p>') +
              '<fieldset class="ep-calendar__setup-tables">' +
                '<legend>How this plant\'s tables are numbered</legend>' +
                renderSetupModeTabs(state, locked) +
                fields +
                (summary
                  ? '<small class="ep-calendar__setup-hint" data-setup-summary>' + escape(summary) + '</small>'
                  : '<small class="ep-calendar__setup-hint" data-setup-summary></small>') +
              '</fieldset>' +
              (pending && pending.from_month && !state.setupHeldNotice
                ? '<p class="ep-calendar__setup-message" role="status">' +
                    'Tables ' + escape(pending.table_start + "–" + pending.table_end) + ' (' +
                    escape(pending.table_count) + ' in each cycle) take over on 1 ' +
                    escape(monthLabel(pending.from_month)) + '. ' +
                    (editable ? 'Saving replaces that change.' : '') + '</p>'
                : "") +
              '<label><span>Module Cleaning Assignee</span>' +
                (editable
                  ? '<select name="assignee_user_id" required' +
                      (locked || noAssignees ? " disabled" : "") + '>' +
                      '<option value="">Choose an Assignee</option>' +
                      assignees.map(function (assignee) {
                        return '<option value="' + escape(assignee.id) + '"' +
                          (assignee.id === setup.assigneeUserId ? " selected" : "") + ">" +
                          escape(assignee.name) + "</option>";
                      }).join("") +
                    '</select>'
                  : '<input type="text" value="' + escape(setup.assigneeName || "Not assigned") +
                      '" disabled />') +
              '</label>' +
              (noAssignees
                ? '<p class="ep-calendar__setup-message" role="alert">No active Assignees are available. Add an Assignee in Team access first.</p>'
                : "") +
              (state.setupHeldNotice
                ? '<p class="ep-calendar__setup-message ep-calendar__setup-message--held" role="status">' +
                    escape(state.setupHeldNotice) + '</p>'
                : "") +
              (state.setupError
                ? '<p class="ep-calendar__setup-error" role="alert">' + escape(state.setupError) + '</p>'
                : "") +
              '<footer class="ep-calendar__setup-actions">' +
                '<button type="button" class="ep-calendar__close-button" data-calendar-action="close-setup"' +
                  (state.setupSaving ? " disabled" : "") + '>' + (editable ? "Cancel" : "Close") + '</button>' +
                (editable
                  ? '<button type="submit" class="ep-calendar__setup-submit"' +
                      (locked || noAssignees ? " disabled" : "") + '>' +
                      (state.setupSaving ? "Saving…" : "Save setup") + '</button>'
                  : "") +
              '</footer>' +
            '</form>') +
      '</section>' +
    '</div>';
  }

  function renderView(host, state, context) {
    var typeLabel = context.type === "pm" ? "Preventive Maintenance" : "Module Cleaning";
    var plant = context.plantCode && state.plants.find(function (item) {
      return item.siteCode === context.plantCode;
    });
    var isWashingPlant = context.type === "washing" && !!context.plantCode;
    var headerEyebrow = isWashingPlant
      ? '<p class="ep-calendar__eyebrow ep-calendar__eyebrow--plant">' +
        '<span class="ep-calendar__plant-code">' + escape(context.plantCode) + '</span></p>'
      : '<p class="ep-calendar__eyebrow">' + (context.plantCode ? "Plant view" : "Views") + '</p>';
    var subtitle = "";
    if (context.type !== "washing") {
      subtitle = context.plantCode
        ? "Plant calendar for " + (plant ? plantLabel(plant) : context.plantCode) + "."
        : "Portfolio calendar across all plants.";
      if (state.rangeStart && state.rangeEnd) {
        subtitle += " Showing records from " + state.rangeStart + " through " + state.rangeEnd + ".";
      }
    }
    var events = visibleEvents(state);
    var statusCounts = events.length + (events.length === 1
      ? " saved record"
      : " saved records");
    var content = "";
    var hoverEnabled = !!(context.plantCode && (
      context.type === "pm" || (state.liveWashing && state.washingPlant)
    ));
    var hoverId = context.type === "pm"
      ? "calendar-pm-hover-card"
      : "calendar-washing-hover-card";
    if (state.loading) {
      content = '<div class="ep-calendar__message" role="status">' +
        "Loading saved records…" + '</div>';
    } else if (state.error) {
      content = '<div class="ep-calendar__message ep-calendar__message--error" role="alert">' +
        '<p>Calendar could not be loaded: ' + escape(state.error) + '</p>' +
        '<button type="button" data-calendar-action="retry">Try again</button></div>';
    } else {
      content = renderCalendarGrid(state, events, hoverEnabled, hoverId, context);
    }
    var showSetupButton = state.liveWashing && state.washingSetup &&
      context.plantCode && canViewWashingSetup();
    var showRecordButton = state.liveWashing && state.washingPlant &&
      context.plantCode && canRecordWashing();
    var showPMSetupButton = context.type === "pm" && canManagePMSetup();
    // The record modal body scrolls on its own. A full re-render (save, not-done change, an
    // error, a cycle switch) rebuilds host.innerHTML and would reset that scroll to the top,
    // throwing the user back up the day list after every entry. Keep the position across the swap.
    var recordBodyBefore = host.querySelector(".ep-calendar__record-body");
    var recordScrollTop = recordBodyBefore ? recordBodyBefore.scrollTop : null;
    var subtitleMarkup = context.type === "washing" ? "" :
      '<p class="ep-calendar__subtitle">' + escape(subtitle) +
        " Entries are saved records on their scheduled date.</p>";
    host.innerHTML = '<div class="ep-calendar">' +
      '<header class="ep-calendar__head"><div>' + headerEyebrow +
        '<h1' + (isWashingPlant ? ' class="ep-calendar__head-title--quiet"' : '') + '>' +
          escape(typeLabel) + '</h1>' + subtitleMarkup + '</div>' +
        '<div class="ep-calendar__head-actions">' +
        (context.fromPmOverview
          ? '<button type="button" class="ep-calendar__setup-button" data-calendar-action="return-to-pm-overview">Back to Preventive Maintenance</button>'
          : "") +
        '<span class="ep-calendar__count">' + escape(statusCounts) + '</span>' +
          (showRecordButton
            ? '<button type="button" class="ep-calendar__setup-button" data-calendar-action="open-record">Record module cleaning</button>'
            : "") +
          (showSetupButton
            ? '<button type="button" class="ep-calendar__setup-button" data-calendar-action="open-setup">Set up module cleaning</button>'
            : "") +
          (showPMSetupButton
            ? '<button type="button" class="ep-calendar__setup-button" data-calendar-action="open-pm-setup">Set up PM</button>'
            : "") +
          // Import / Export of the PM plan sits beside Set up PM, on the PM calendar only.
          (context.type === "pm" && global.Solar91RegisterIO
            ? global.Solar91RegisterIO.controls("pm", { canImport: canManagePMSetup() })
            : "") +
        '</div></header>' +
        (context.type === "washing" ? "" : renderToolbar(state, context)) +
        '<div class="ep-calendar__monthbar">' +
        '<div class="ep-calendar__month-nav"><button type="button" data-calendar-action="previous" aria-label="' +
          (state.span === "week" ? "Previous week" : "Previous month") + '">‹</button>' +
          '<h2>' + escape(state.span === "week" ? displayWeek(state.weekStart) : displayMonth(state.month)) + '</h2>' +
          '<button type="button" data-calendar-action="next" aria-label="' +
          (state.span === "week" ? "Next week" : "Next month") + '">›</button>' +
        '</div>' +
        // The month is the default for Module Cleaning; the Week button remains available.
        '<div class="ep-calendar__span" role="group" aria-label="Dates shown">' +
          '<button type="button" data-calendar-action="span-week"' +
            (state.span === "week" ? ' class="is-on" aria-pressed="true"' : ' aria-pressed="false"') + ">Week</button>" +
          '<button type="button" data-calendar-action="span-month"' +
            (state.span === "week" ? ' aria-pressed="false"' : ' class="is-on" aria-pressed="true"') + ">Month</button>" +
        "</div>" +
        '<button type="button" class="ep-calendar__today" data-calendar-action="today">Today</button>' +
      '</div>' +
      (state.truncated
        ? '<p class="ep-calendar__truncated" role="status">This month has more than ' + state.truncated +
          ' entries; only the first ' + state.truncated + ' are shown. Open a single plant to see all of its entries.</p>'
        : "") +
      content +
      (hoverEnabled
        ? '<div class="ep-calendar__wash-hover-card' +
          (context.type === "pm" ? ' ep-calendar__pm-hover-card' : "") +
          '" id="' + hoverId + '" ' +
          'data-calendar-hover-card role="tooltip" hidden></div>'
        : '') +
      '<p class="ep-calendar__disclaimer">' +
        (state.liveWashing
          ? "Entries are live and role-scoped. Tap a date to review saved records or record a missing Module Cleaning report when the date is eligible."
          : "Entries are live, role-scoped, read-only records. Scheduling and reporting happen in their own workflows.") +
      '</p>' +
      renderModal(state, context) +
      renderEventDetail(state, context) +
      renderPMSetupModal(state, context) +
      renderSetupModal(state) +
      renderRecordModal(state) +
      renderExtraModal(state) +
    '</div>';
    if (recordScrollTop !== null) {
      var recordBodyAfter = host.querySelector(".ep-calendar__record-body");
      if (recordBodyAfter) recordBodyAfter.scrollTop = recordScrollTop;
    }
    // A pinned day card is part of the host that was just rebuilt. Put it back, with the values
    // this render carries, so saving or reviewing a day does not close the date being read.
    if (state.pinnedDate) {
      var pinnedDay = host.querySelector('.ep-calendar__day[data-date="' + state.pinnedDate + '"]');
      if (pinnedDay) showCalendarHoverCard(host, state, context, pinnedDay, true);
      else state.pinnedDate = "";
    }
    if (global.Solar91PhotoEvidence) global.Solar91PhotoEvidence.watch(host);
  }

  function loadLiveWashing(host, state, context, requestId) {
    var api = global.Solar91PortalAPI;
    return api.plants().then(function (portalPlants) {
      var rows = portalPlants.map(function (p) {
        return { id: p.dbId, site_code: p.siteCode, plant_name: p.plantName, project_company: p.projectCompany };
      });
      state.plants = rows.map(function (plant) {
        return {
          id: String(plant.id),
          dbId: String(plant.id),
          siteCode: plant.site_code,
          displayCode: plant.site_code,
          plantName: plant.plant_name,
          displayName: plant.plant_name
        };
      });
      var selected = state.plants.find(function (plant) { return plant.siteCode === context.plantCode; });
      if (!selected) throw new Error("This plant is not in your authorized plant list.");
      var queryMonth = encodeURIComponent(state.month);
      var cyclesUrl = "/api/scheduled/washing/plants/" + encodeURIComponent(selected.dbId) +
        "/cycles?month=" + queryMonth;
      return Promise.all([
        // Only this plant's figures are read here (the plant's reports come from /cycles), so ask for one plant
        // without the report list instead of the whole portfolio's overview.
        api.request("/api/scheduled/washing/overview?month=" + queryMonth +
          "&plant_id=" + encodeURIComponent(selected.dbId) + "&include_reports=false"),
        api.request(cyclesUrl).catch(function (error) {
          if (error.status === 409 && /not been set up/i.test(error.message)) return null;
          throw error;
        })
      ]).then(function (results) {
        if (requestId !== state.requestId) return;
        var overview = results[0];
        var cyclesData = results[1];
        state.liveWashing = true;
        state.washingNotConfigured = !cyclesData;
        state.washingDataToday = cyclesData ? cyclesData.today : overview.today;
        var overviewPlant = (overview.plants || []).find(function (plant) {
          return String(plant.plant_id) === selected.dbId;
        });
        var setupSource = cyclesData || overviewPlant || {};
        state.washingSetup = {
          plantId: selected.dbId,
          plantName: selected.plantName,
          siteCode: selected.siteCode,
          tableCount: cyclesData ? cyclesData.table_count : (overviewPlant && overviewPlant.table_count) || "",
          // The plant's own numbering, and the numbering held for next month if one is waiting.
          tableStart: Number(setupSource.table_start) || 1,
          tableEnd: Number(setupSource.table_end) || 0,
          pendingRange: setupSource.pending_range || null,
          assigneeUserId: overviewPlant && overviewPlant.assignee_user_id || "",
          assigneeName: (overviewPlant && overviewPlant.assignee_name) || "",
          complianceThreshold: overviewPlant && overviewPlant.compliance_threshold_percent || 85,
          fastWindowDays: overviewPlant && overviewPlant.fast_window_days || 7
        };
        state.washingPlant = cyclesData
          ? overviewPlant || {
            plant_id: selected.dbId,
            plant: selected.plantName,
            site_code: selected.siteCode,
            table_count: cyclesData.table_count,
            table_start: cyclesData.table_start || 1,
            cycles_this_month: cyclesData.summary && cyclesData.summary.cycles_completed || 0,
            monthly_target: 3,
            assignee_name: ""
          }
          : null;

        if (!cyclesData) {
          state.washingReports = [];
          state.events = [];
          state.tooltips = {};
          state.loading = false;
          state.loaded = true;
          state.error = "";
          if (active && active.host === host && active.state === state) renderView(host, state, context);
          return;
        }

        state.washingPlant.cycles = cyclesData.cycles || [];
        state.washingPlant.table_count = cyclesData.table_count;
        // The sheet reads the numbering of the MONTH it is showing: a held change (migration 079)
        // takes over on the 1st, so an older month still lists the tables its days were recorded as.
        state.washingPlant.table_start = cyclesData.table_start || 1;
        state.washingReports = cyclesData.reports || [];
        if (state.recordOpen && state.recordCycle) {
          var selectedCycleData = state.washingPlant.cycles.find(function (cycle) {
            return Number(cycle.cycle_no) === Number(state.recordCycle);
          });
          var inProgressCycle = state.washingPlant.cycles.find(function (cycle) {
            return cycle.state === "In progress";
          });
          if (selectedCycleData && selectedCycleData.state === "Completed" && inProgressCycle) {
            state.recordCycle = Number(inProgressCycle.cycle_no);
          }
        }
        state.washingPlant.monthly_target = 3;
        state.washingSummary = cyclesData.summary || null;
        state.washingPlant.cycles_this_month = (cyclesData.cycles || []).filter(function (cycle) {
          return cycle.state === "Completed";
        }).length;
        var events = [];
        (cyclesData.reports || []).forEach(function (report) {
          var status = report.review_status === "Pending"
            ? "Awaiting confirmation"
            : report.review_status === "Rejected"
              ? "Rejected"
              : report.job_status === "Done" ? "Completed" : "Not done";
          events.push({
            date: report.report_date,
            title: report.is_extra === true
              ? Number(report.tables_cleaned || 0) + " tables re-cleaned (extra)"
              : report.job_status === "Done"
                // The chip and the card already say "After cycle N"; repeating it in the title read
                // as "After cycle 3 - 4 tables cleaned after the three cycles".
                ? Number(report.tables_cleaned || 0) + " tables cleaned"
                : "No module cleaning reported",
            status: status,
            isExtra: report.is_extra === true,
            isPostCycle: isPostCycleReport(report),
            reportId: report.id,
            canEdit: report.can_edit === true,
            canDelete: report.can_delete === true,
            plantSiteCode: selected.siteCode,
            plantName: selected.plantName,
            cycleNo: report.cycle_no,
            cycleCompleted: report.review_status === "Confirmed" && report.cycle_completed === true,
            tablesCleaned: report.tables_cleaned,
            tablesList: formatTableList(tableNumbersOf(report)),
            reviewStatus: report.review_status,
            jobStatus: report.job_status,
            reportedBy: report.reported_by,
            remarks: report.remarks,
            exceptionReason: report.exception_reason,
            source: "Saved daily report",
            kind: "report"
          });
        });
        events = dropSupersededRejectedEvents(events);
        events.sort(function (a, b) {
          return a.date.localeCompare(b.date) || a.title.localeCompare(b.title);
        });
        state.events = events.filter(function (event) {
          return (!state.rangeStart || event.date >= state.rangeStart) &&
            (!state.rangeEnd || event.date <= state.rangeEnd);
        });
        state.tooltips = {};
        events.forEach(function (event) {
          var reportsForDate = events.filter(function (item) { return item.date === event.date; });
          var noCleaning = reportsForDate.length && reportsForDate.every(function (item) {
            return item.jobStatus !== "Done";
          });
          var detail = noCleaning
            ? (event.remarks || "").trim() || (event.exceptionReason || "").trim()
            : eventCellDescription(event, context) + " · " + event.status;
          if (!detail) {
            if (noCleaning && !state.tooltips[event.date]) state.tooltips[event.date] = [];
            return;
          }
          if (noCleaning) {
            if (!state.tooltips[event.date]) state.tooltips[event.date] = [];
            if (state.tooltips[event.date].indexOf(detail) === -1) state.tooltips[event.date].push(detail);
            return;
          }
          if (event.reportedBy) detail += " · " + event.reportedBy;
          if (!state.tooltips[event.date]) state.tooltips[event.date] = [];
          state.tooltips[event.date].push(detail);
        });
        Object.keys(state.tooltips).forEach(function (day) {
          state.tooltips[day] = state.tooltips[day].join("; ");
        });
        state.loading = false;
        state.loaded = true;
        state.error = "";
        if (active && active.host === host && active.state === state) renderView(host, state, context);
      });
    }).catch(function (error) {
      if (requestId !== state.requestId) return;
      state.loading = false;
      state.error = error.message || "Could not load saved module cleaning cycle data.";
      if (active && active.host === host && active.state === state) renderView(host, state, context);
    });
  }

  function loadEvents(host, state, context, keepRecord) {
    // A reload that keeps the day sheet open refreshes in place: the sheet and the month
    // behind it stay on screen with the data they already have until the new data lands.
    // Blanking them first takes the sheet off the screen and puts it back, which is what
    // made a reviewer reopen it for every date they approved.
    var quiet = keepRecord === true && state.loaded && !!state.washingPlant;
    state.loading = !quiet;
    state.loaded = quiet;
    state.error = "";
    state.truncated = 0;
    state.liveWashing = !!(
      context.type === "washing" &&
      context.plantCode &&
      global.Solar91PortalAPI &&
      global.Solar91PortalAPI.isPortalRoute()
    );
    if (!quiet) {
      state.events = [];
      state.washingPlant = null;
      state.washingReports = [];
      state.washingSetup = null;
    }
    state.washingNotConfigured = false;
    state.extraOpen = false;
    state.extraEditId = "";
    state.extraDeleteConfirmId = "";
    state.extraDeleting = false;
    state.extraDeleteError = "";
    state.setupOpen = false;
    state.setupLoading = false;
    state.setupSaving = false;
    state.setupError = "";
    state.setupHeldNotice = "";
    if (!keepRecord) {
      state.recordOpen = false;
      state.recordSaving = false;
      state.recordError = "";
      state.recordNotice = "";
      state.recordDrafts = {};
      state.recordEdit = null;
    }
    if (!quiet) {
      state.washingDataToday = "";
      state.tooltips = {};
    }
    state.requestId += 1;
    var requestId = state.requestId;
    renderView(host, state, context);

    if (state.liveWashing) {
      loadLiveWashing(host, state, context, requestId);
      return;
    }

    data.fetchPortfolio().then(function (portfolio) {
      state.plants = portfolio.rows.map(function (row) { return row.plant; });
      var rows = context.plantCode
        ? portfolio.rows.filter(function (row) { return row.plant.siteCode === context.plantCode; })
        : portfolio.rows;
      if (context.plantCode && !rows.length) {
        throw new Error("The selected plant is not in the portal catalogue.");
      }
      // One request for the month: the plant's own records on a plant tab, every visible plant otherwise.
      return data.fetchCalendarMonth(context.type, state.month, context.plantCode || "");
    }).then(function (page) {
      if (requestId !== state.requestId) return;
      state.truncated = page.truncated ? (page.limit || page.entries.length) : 0;
      state.events = page.entries.filter(function (event) {
        return !(context.type === "washing" && event.source === "cycle") &&
          (!state.rangeStart || event.date >= state.rangeStart) &&
          (!state.rangeEnd || event.date <= state.rangeEnd);
      }).sort(function (a, b) {
        return a.date.localeCompare(b.date) ||
          a.plantName.localeCompare(b.plantName) ||
          a.title.localeCompare(b.title);
      });
      if (state.pendingEventId) {
        var pendingEventId = state.pendingEventId;
        state.pendingEventId = null;
        if (!focusPMEvent(state, pendingEventId)) {
          state.error = "The selected PM task is no longer available in this calendar.";
        }
      }
      state.loading = false;
      state.loaded = true;
      if (active && active.host === host && active.state === state) renderView(host, state, context);
    }).catch(function (error) {
      if (requestId !== state.requestId) return;
      state.loading = false;
      state.error = error.message || "Unknown data error.";
      if (active && active.host === host && active.state === state) renderView(host, state, context);
    });
  }

  function refreshKeepingFocus(host, state, context, selector) {
    var oldInput = host.querySelector(selector);
    var position = oldInput && typeof oldInput.selectionStart === "number"
      ? oldInput.selectionStart
      : null;
    renderView(host, state, context);
    var newInput = host.querySelector(selector);
    if (newInput) {
      newInput.focus();
      if (position !== null && typeof newInput.setSelectionRange === "function") {
        newInput.setSelectionRange(position, position);
      }
    }
  }

  function syncRecordEdit(host, state) {
    var edit = state.recordEdit;
    var form = edit && host.querySelector("[data-record-edit-row]");
    if (!form) return;
    var value = function (selector) { var node = form.querySelector(selector); return node ? node.value : null; };
    edit.status = value("[data-record-edit-status]") || edit.status;
    var list = value("[data-record-edit-list]"); if (list !== null) edit.list = list;
    var count = value("[data-record-edit-count]"); if (count !== null) edit.count = count;
    var reason = value("[data-record-edit-reason]"); if (reason !== null) edit.reason = reason;
    var remarks = value("[data-record-edit-remarks]"); if (remarks !== null) edit.remarks = remarks;
    if (edit.id) global.Solar91Drafts?.put("washing-record:" + edit.id, edit);
  }

  function recordEditBody(state) {
    var edit = state.recordEdit;
    var total = Number(state.washingPlant.table_count) || 0;
    var body = { job_status: edit.status, remarks: edit.remarks || "" };
    if (edit.status === "Done") {
      if (String(edit.list || "").trim()) {
        var parsed = parseTableList(edit.list, total, firstTableOf(state.washingPlant));
        if (parsed.error) return { error: parsed.error };
        body.table_numbers = parsed.numbers;
      } else if (edit.legacy) {
        var count = Number(edit.count);
        if (edit.count === "" || !Number.isInteger(count) || count < 1 || count > 5000) {
          return { error: "Enter the table numbers cleaned, or how many tables were cleaned." };
        }
        body.tables_cleaned = count;
      } else {
        return { error: "Enter the tables cleaned that day, e.g. 1-10, 100-91 or 1, 2, 4, 7-8, 13." };
      }
    } else {
      if (!edit.reason) return { error: "Choose the reason the work was not done." };
      body.exception_reason = edit.reason;
    }
    return { body: body };
  }

  /** Read the extra-cleaning form back into state, so a re-render never loses what was typed. */
  function syncExtraForm(host, state) {
    extras().syncForm(host, state, extraScope(state));
  }

  function refreshExtraPreview(host, state) {
    extras().refreshPreview(host, state, extraScope(state));
  }

  function syncRecordRangeInputs(host, state) {
    host.querySelectorAll("[data-record-date]").forEach(function (row) {
      var date = row.dataset.recordDate;
      var listInput = row.querySelector("[data-record-list]");
      var remarksInput = row.querySelector("[data-record-remarks]");
      var reasonInput = row.querySelector("[data-record-notdone]");
      var reason = reasonInput ? reasonInput.value : "";
      state.recordDrafts[date] = {
        list: reason || !listInput ? "" : listInput.value,
        reason: reason,
        remarks: remarksInput ? remarksInput.value : ""
      };
    });
    var rows = recordRows(state);
    rows.forEach(function (item) {
      if (item.report) return;
      var row = host.querySelector('[data-record-date="' + item.date + '"]');
      if (!row) return;
      row.querySelector("[data-record-count]").textContent = item.zero ? "Not done" : (rowTableCount(item) || "\u2014");
      var error = row.querySelector("[data-record-error]");
      if (error) {
        error.hidden = !item.error;
        error.textContent = item.error;
      }
      var note = row.querySelector("[data-record-note]");
      if (note) {
        note.hidden = !item.note;
        note.textContent = item.note || "";
      }
      var listInput = row.querySelector("[data-record-list]");
      if (listInput) {
        listInput.disabled = item.full || item.zero || state.recordSaving;
        if (item.zero) listInput.value = "";
      }
    });
    var summary = host.querySelector(".ep-calendar__record-tables");
    if (summary) {
      summary.innerHTML = "<strong>Cleaned this cycle:</strong> " +
        escape(rows.cleanedTables.length ? formatTableList(rows.cleanedTables) : "none yet") +
        "<br><strong>Not cleaned yet:</strong> " +
        escape(rows.openTables.length ? formatTableList(rows.openTables) : "none");
    }
    var save = host.querySelector('[data-calendar-action="save-record"]');
    if (save) save.disabled = state.recordSaving || !rows.some(rowEntered);
  }

  function wire(host) {
    if (host.dataset.calendarWired === "true") return;
    host.dataset.calendarWired = "true";

    host.addEventListener("click", function (event) {
      if (!active || active.host !== host) return;
      var photoOpen = event.target.closest("[data-washing-photo-open]");
      if (photoOpen) {
        var photoList = active.state.recordPhotos[photoOpen.dataset.washingReport] || [];
        var selectedPhoto = photoList.find(function (item) {
          return item.id === photoOpen.dataset.washingPhotoOpen;
        });
        if (selectedPhoto && global.Solar91PhotoEvidence) global.Solar91PhotoEvidence.open(selectedPhoto);
        return;
      }
      var retryDraftLoad = event.target.closest("[data-record-draft-photo-retry-load]");
      if (retryDraftLoad) {
        loadDraftPhotos(host, active.state, retryDraftLoad.dataset.recordDraftPhotoRetryLoad, true);
        return;
      }
      var retryDraftPhoto = event.target.closest("[data-record-draft-photo-retry]");
      if (retryDraftPhoto) {
        var retryDraftDate = retryDraftPhoto.dataset.recordDraftPhotoRetry;
        var retryDraftKey = recordPhotoKey(
          "draft:" + retryDraftDate, retryDraftPhoto.dataset.phase, Number(retryDraftPhoto.dataset.slot)
        );
        uploadDraftPhoto(host, active.state, retryDraftDate, retryDraftPhoto.dataset.phase,
          Number(retryDraftPhoto.dataset.slot), active.state.recordPendingPhotos[retryDraftKey]);
        return;
      }
      var discardDraftPhoto = event.target.closest("[data-record-draft-photo-discard]");
      if (discardDraftPhoto) {
        var discardDraftKey = recordPhotoKey(
          "draft:" + discardDraftPhoto.dataset.recordDraftPhotoDiscard,
          discardDraftPhoto.dataset.phase, Number(discardDraftPhoto.dataset.slot)
        );
        delete active.state.recordPendingPhotos[discardDraftKey];
        delete active.state.recordPhotoErrors[discardDraftKey];
        releaseDraftPhotoPreview(active.state, discardDraftKey);
        renderView(host, active.state, active.context);
        return;
      }
      var photoRetry = event.target.closest("[data-washing-photo-retry]");
      if (photoRetry) {
        loadRecordPhotos(host, active.state, photoRetry.dataset.washingPhotoRetry, true);
        return;
      }
      var retryRecordPhoto = event.target.closest("[data-record-photo-retry]");
      if (retryRecordPhoto) {
        var retryState = active.state;
        var retryReport = (retryState.washingReports || []).find(function (item) {
          return String(item.id) === retryRecordPhoto.dataset.recordPhotoRetry;
        });
        var retryPhase = retryRecordPhoto.dataset.phase;
        var retrySlot = Number(retryRecordPhoto.dataset.slot);
        var retryKey = recordPhotoKey(retryRecordPhoto.dataset.recordPhotoRetry, retryPhase, retrySlot);
        if (retryReport) uploadRecordPhotoFile(host, retryState, retryReport, retryPhase, retrySlot,
          retryState.recordPendingPhotos[retryKey]);
        return;
      }
      var discardRecordPhoto = event.target.closest("[data-record-photo-discard]");
      if (discardRecordPhoto) {
        var discardState = active.state;
        var discardKey = recordPhotoKey(discardRecordPhoto.dataset.recordPhotoDiscard,
          discardRecordPhoto.dataset.phase, Number(discardRecordPhoto.dataset.slot));
        delete discardState.recordPendingPhotos[discardKey];
        delete discardState.recordPhotoErrors[discardKey];
        updateRecordPhotoContent(host, discardState, discardRecordPhoto.dataset.recordPhotoDiscard);
        return;
      }
      var removeDraftPhoto = event.target.closest("[data-record-draft-photo-remove]");
      if (removeDraftPhoto) {
        var removeDate = removeDraftPhoto.dataset.recordDraftPhotoRemove;
        var removeKey = recordPhotoKey(
          "draft:" + removeDate, removeDraftPhoto.dataset.phase, Number(removeDraftPhoto.dataset.slot)
        );
        delete active.state.recordPendingPhotos[removeKey];
        releaseDraftPhotoPreview(active.state, removeKey);   // the preview holds the picture in memory
        renderView(host, active.state, active.context);
        return;
      }
      var removeSavedDraftPhoto = event.target.closest("[data-record-draft-photo-saved-remove]");
      if (removeSavedDraftPhoto) {
        var savedDraftState = active.state;
        var savedDraftDate = removeSavedDraftPhoto.dataset.date;
        var savedDraftId = removeSavedDraftPhoto.dataset.recordDraftPhotoSavedRemove;
        var savedDraftSlot = Number(removeSavedDraftPhoto.dataset.slot);
        var savedDraftKey = recordPhotoKey("draft:" + savedDraftDate,
          removeSavedDraftPhoto.dataset.phase || "before", savedDraftSlot);
        if (savedDraftState.recordPhotoBusy[savedDraftKey]) return;
        savedDraftState.recordPhotoBusy[savedDraftKey] = true;
        delete savedDraftState.recordPhotoErrors[savedDraftKey];
        renderView(host, savedDraftState, active.context);
        global.Solar91PortalAPI.request("/api/photos/" + encodeURIComponent(savedDraftId), { method: "DELETE" })
          .then(function (result) {
            if (!active || active.host !== host || active.state !== savedDraftState) return;
            var savedDraftKeyId = "draft:" + savedDraftDate;
            savedDraftState.recordPhotos[savedDraftKeyId] =
              (savedDraftState.recordPhotos[savedDraftKeyId] || []).filter(function (item) {
                return item.id !== savedDraftId;
              });
            savedDraftState.recordPhotoBusy[savedDraftKey] = false;
            if (result.cleanup_warning) savedDraftState.recordPhotoErrors[savedDraftKey] = result.cleanup_warning;
            renderView(host, savedDraftState, active.context);
          }).catch(function (error) {
            if (!active || active.host !== host || active.state !== savedDraftState) return;
            savedDraftState.recordPhotoBusy[savedDraftKey] = false;
            savedDraftState.recordPhotoErrors[savedDraftKey] = error.message || "Before photo could not be removed.";
            renderView(host, savedDraftState, active.context);
          });
        return;
      }
      var photoRemove = event.target.closest("[data-washing-photo-remove]");
      if (photoRemove) {
        var photoState = active.state;
        var reportId = photoRemove.dataset.washingReport;
        var photoId = photoRemove.dataset.washingPhotoRemove;
        var removable = (photoState.recordPhotos[reportId] || []).find(function (item) {
          return item.id === photoId;
        });
        if (!removable) return;
        var removeKey = recordPhotoKey(reportId, removable.phase, removable.slot);
        if (photoState.recordPhotoBusy[removeKey]) return;
        photoState.recordPhotoBusy[removeKey] = true;
        delete photoState.recordPhotoErrors[removeKey];
        renderView(host, photoState, active.context);
        global.Solar91PortalAPI.request("/api/photos/" + encodeURIComponent(photoId), { method: "DELETE" })
          .then(function (result) {
            if (!active || active.host !== host || active.state !== photoState) return;
            photoState.recordPhotos[reportId] = (photoState.recordPhotos[reportId] || []).filter(function (item) {
              return item.id !== photoId;
            });
            photoState.recordPhotoBusy[removeKey] = false;
            if (result.cleanup_warning) photoState.recordPhotoErrors[removeKey] = result.cleanup_warning;
            renderView(host, photoState, active.context);
          }).catch(function (error) {
            if (!active || active.host !== host || active.state !== photoState) return;
            photoState.recordPhotoBusy[removeKey] = false;
            photoState.recordPhotoErrors[removeKey] = error.message || "Photo could not be removed.";
            renderView(host, photoState, active.context);
          });
        return;
      }
      var cycleTab = event.target.closest("[data-record-cycle]");
      if (cycleTab && active.state.recordOpen) {
        active.state.recordCycle = Number(cycleTab.dataset.recordCycle);
        active.state.recordDrafts = {};
        active.state.recordEdit = null;
        active.state.recordError = "";
        renderView(host, active.state, active.context);
        return;
      }
      var editButton = event.target.closest("[data-record-edit]");
      if (editButton && active.state.recordOpen && !active.state.recordSaving) {
        var editState = active.state;
        var editRow = recordRows(editState).filter(function (item) {
          return item.report && item.report.id === editButton.dataset.recordEdit;
        })[0];
        if (!editRow) return;
        syncRecordRangeInputs(host, editState);
        var saved = editRow.report;
        editState.recordEdit = {
          id: saved.id,
          status: saved.job_status,
          list: formatTableList(editRow.numbers || []),
          legacy: saved.job_status === "Done" && !(editRow.numbers || []).length && Number(saved.tables_cleaned) > 0,
          count: saved.job_status === "Done" ? String(saved.tables_cleaned || "") : "",
          reason: saved.exception_reason || "",
          remarks: saved.remarks || "",
          saving: false,
          error: ""
        };
        var keptRecord = global.Solar91Drafts && global.Solar91Drafts.get("washing-record:" + saved.id);
        if (keptRecord) ["status", "list", "count", "reason", "remarks"].forEach(function (name) {
          if (Object.prototype.hasOwnProperty.call(keptRecord, name)) editState.recordEdit[name] = keptRecord[name];
        });
        editState.recordError = "";
        editState.recordNotice = "";
        renderView(host, editState, active.context);
        return;
      }
      if (event.target.closest("[data-record-edit-cancel]") && active.state.recordEdit &&
          !active.state.recordEdit.saving) {
        global.Solar91Drafts?.clear("washing-record:" + active.state.recordEdit.id);
        active.state.recordEdit = null;
        renderView(host, active.state, active.context);
        return;
      }
      if (event.target.closest("[data-record-edit-save]") && active.state.recordEdit) {
        var saveState = active.state;
        var pending = saveState.recordEdit;
        if (pending.saving) return;
        syncRecordEdit(host, saveState);
        var built = recordEditBody(saveState);
        if (built.error) {
          pending.error = built.error;
          renderView(host, saveState, active.context);
          return;
        }
        pending.saving = true;
        pending.error = "";
        renderView(host, saveState, active.context);
        global.Solar91PortalAPI.request("/api/scheduled/washing/daily-reports/" + encodeURIComponent(pending.id), {
          method: "PATCH",
          body: built.body
        }).then(function () {
          if (!active || active.host !== host || active.state !== saveState) return;
          if (data && data.invalidate) data.invalidate(true);
          global.Solar91Drafts?.clear("washing-record:" + pending.id);
          saveState.recordEdit = null;
          saveState.recordNotice = "Day updated.";
          loadEvents(host, saveState, active.context, true);
        }).catch(function (error) {
          if (!active || active.host !== host || active.state !== saveState || !saveState.recordEdit) return;
          saveState.recordEdit.saving = false;
          saveState.recordEdit.error = "Not saved. " + (error && error.message ? error.message : "Please retry.");
          renderView(host, saveState, active.context);
        });
        return;
      }
      var clickedCard = event.target.closest("[data-calendar-hover-card]");
      if (clickedCard && !clickedCard.hidden && !clickedCard.dataset.pinned) {
        clickedCard.dataset.pinned = "1";
        clickedCard.classList.add("is-pinned");
        active.state.pinnedDate = clickedCard.dataset.date || "";
      }
      if (hoverCardPinned(host) && !event.target.closest("[data-calendar-hover-card]") &&
          !event.target.closest('.ep-calendar__day[data-calendar-action="open-date"]')) {
        hideWashingTooltip(host, active.state);
        active.state.modalDate = "";
      }
      var eventCard = event.target.closest("[data-calendar-event-index]");
      if (eventCard && active.state.modalDate) {
        active.state.detailEventIndex = Number(eventCard.dataset.calendarEventIndex);
        renderView(host, active.state, active.context);
        var detailClose = host.querySelector('[data-calendar-event-detail] .ep-calendar__close');
        if (detailClose) detailClose.focus();
        return;
      }
      // The shared Import / Export control handles its own clicks.
      if (global.Solar91RegisterIO && global.Solar91RegisterIO.handleClick(event, {
        siteCode: (active.context && active.context.plantCode) || "",
        onImported: function () { loadEvents(host, active.state, active.context); }
      })) return;
      var action = event.target.closest("[data-calendar-action]");
      if (!action) return;
      var state = active.state;
      var context = active.context;

      if (action.dataset.calendarAction === "return-to-pm-overview") {
        if (global.Solar91PortalNav) global.Solar91PortalNav.closePMCalendar();
      } else if (action.dataset.calendarAction === "previous" || action.dataset.calendarAction === "next") {
        var shift = action.dataset.calendarAction === "previous" ? -1 : 1;
        if (state.span === "week") {
          state.weekStart = shiftDays(state.weekStart, shift * 7);
          // A week that starts in the previous month is read from that month's records.
          state.month = state.weekStart.slice(0, 7);
        } else {
          var parts = monthParts(state.month);
          state.month = monthKey(new Date(parts.year, parts.month - 1 + shift, 1));
          state.weekStart = weekStartOf(new Date(monthParts(state.month).year, monthParts(state.month).month - 1, 1));
        }
        state.modalDate = "";
        state.pinnedDate = "";
        state.detailEventIndex = null;
        loadEvents(host, state, context);
      } else if (action.dataset.calendarAction === "today") {
        state.month = monthKey(new Date());
        state.weekStart = weekStartOf(new Date());
        state.modalDate = "";
        state.pinnedDate = "";
        state.detailEventIndex = null;
        loadEvents(host, state, context);
      } else if (action.dataset.calendarAction === "span-week" ||
                 action.dataset.calendarAction === "span-month") {
        state.span = action.dataset.calendarAction === "span-week" ? "week" : "month";
        if (state.span === "week" && state.weekStart.slice(0, 7) !== state.month) {
          // Switching to Week lands on the first week of the month being read.
          state.weekStart = weekStartOf(new Date(monthParts(state.month).year, monthParts(state.month).month - 1, 1));
        }
        state.modalDate = "";
        state.pinnedDate = "";
        state.detailEventIndex = null;
        renderView(host, state, context);
      } else if (action.dataset.calendarAction === "open-date") {
        if (isPlantWashingCalendar(state, context)) {
          // No drawer and no modal on this calendar: the date's own card carries what was saved
          // and the one action the day has. A click pins it (a tap is the only way to see it at
          // all on a touch screen); the same date again puts it away. `modalDate` still names the
          // selected date, which is what "Record this date" opens the sheet on.
          var alreadyPinned = state.pinnedDate === action.dataset.date && hoverCardPinned(host);
          if (alreadyPinned) {
            state.modalDate = "";
            hideWashingTooltip(host, state);
          } else {
            state.modalDate = action.dataset.date;
            showCalendarHoverCard(host, state, context, action, true);
            // The drawer used to take focus; the card does the same when it has something to do,
            // so "Record this date" or a review decision is one key away from the date itself.
            var firstAction = host.querySelector("[data-calendar-hover-card] button");
            if (firstAction) firstAction.focus();
          }
          return;
        }
        state.modalDate = action.dataset.date;
        state.modalPlant = "";
        state.modalStatus = "all";
        state.modalEquipment = "";
        state.modalSearch = "";
        state.detailEventIndex = null;
        renderView(host, state, context);
        var closeButton = host.querySelector(".ep-calendar__close");
        if (closeButton) closeButton.focus();
      } else if (action.dataset.calendarAction === "close-event-detail") {
        state.detailEventIndex = null;
        renderView(host, state, context);
        var summaryClose = host.querySelector('[data-calendar-modal] .ep-calendar__close');
        if (summaryClose) summaryClose.focus();
      } else if (action.dataset.calendarAction === "close-modal") {
        state.detailEventIndex = null;
        state.modalDate = "";
        renderView(host, state, context);
      } else if (action.dataset.calendarAction === "retry") {
        loadEvents(host, state, context);
      } else if (action.dataset.calendarAction === "open-pm-setup") {
        if (!canManagePMSetup()) return;
        state.pmSetupOpen = true;
        state.pmSetupPreview = false;
        state.pmSetupPlant = context.plantCode || "";
        state.pmSetupItems = [newPMSetupItem()];
        renderView(host, state, context);
        // Equipment, parts and tasks come from the category list; fetch it the
        // first time the dialog is opened and redraw once it lands.
        loadPMCategories(function () {
          if (state.pmSetupOpen && !state.pmSetupPreview) {
            syncPMSetupForm(host, state);
            renderView(host, state, context);
          }
        });
        var firstEquipment = host.querySelector('[data-pm-setup-field="equipment"]');
        if (firstEquipment) firstEquipment.focus();
      } else if (action.dataset.calendarAction === "close-pm-setup") {
        state.pmSetupOpen = false;
        state.pmSetupPreview = false;
        renderView(host, state, context);
      } else if (action.dataset.calendarAction === "edit-pm-setup") {
        state.pmSetupPreview = false;
        renderView(host, state, context);
      } else if (action.dataset.calendarAction === "add-pm-item") {
        syncPMSetupForm(host, state);
        state.pmSetupItems.push(newPMSetupItem());
        renderView(host, state, context);
        var newEquipment = host.querySelector('[data-pm-setup-index="' +
          (state.pmSetupItems.length - 1) + '"][data-pm-setup-field="equipment"]');
        if (newEquipment) newEquipment.focus();
      } else if (action.dataset.calendarAction === "remove-pm-item") {
        syncPMSetupForm(host, state);
        state.pmSetupItems.splice(Number(action.dataset.pmSetupIndex), 1);
        renderView(host, state, context);
      } else if (action.dataset.calendarAction === "open-setup") {
        if (!canViewWashingSetup() || !state.washingSetup) return;
        state.setupOpen = true;
        state.setupError = "";
        state.setupHeldNotice = "";
        // The dialog opens on whichever footing the plant is already on, showing its own numbers,
        // so simply pressing Save never silently renumbers a plant.
        var open = state.washingSetup;
        var openStart = Number(open.tableStart) || 1;
        var openCount = Number(open.tableCount) || 0;
        state.setupMode = openStart > 1 ? "range" : "count";
        open.draftCount = openCount || "";
        open.draftStart = openStart;
        open.draftEnd = openCount ? openStart + openCount - 1 : "";
        if (!canManageWashing()) {
          // Administration reads the setup. The assignee list is an O&M-team endpoint (403 for
          // them) and the read-only dialog shows the assignee's name instead, so it is not asked for.
          state.setupLoading = false;
          renderView(host, state, context);
          var heading = host.querySelector("#washing-setup-title");
          if (heading) heading.focus();
          return;
        }
        state.setupLoading = true;
        renderView(host, state, context);
        global.Solar91PortalAPI.request("/api/scheduled/washing/assignees").then(function (assignees) {
          if (!active || active.host !== host || active.state !== state || !state.setupOpen) return;
          state.setupAssignees = assignees;
          state.setupAssigneesLoaded = true;
          state.setupLoading = false;
          renderView(host, state, context);
          var countInput = host.querySelector('[data-calendar-setup-form] [name="table_count"], ' +
            '[data-calendar-setup-form] [name="table_start"]');
          if (countInput) countInput.focus();
        }).catch(function (error) {
          if (!active || active.host !== host || active.state !== state || !state.setupOpen) return;
          state.setupLoading = false;
          state.setupError = "Could not load active Assignees. " +
            (error && error.message ? error.message : "Please retry.");
          renderView(host, state, context);
        });
      } else if (action.dataset.calendarAction === "setup-mode") {
        if (state.setupSaving || !canManageWashing() || !state.washingSetup) return;
        syncSetupForm(host, state);
        var mode = action.dataset.setupMode === "range" ? "range" : "count";
        if (mode === state.setupMode) return;
        var setup = state.washingSetup;
        if (mode === "range") {
          // Carry the count across: a plant on 128 tables offers 1–128, ready to be renumbered.
          var carried = Number(setup.draftCount !== undefined ? setup.draftCount : setup.tableCount);
          var from = Number(setup.draftStart) || Number(setup.tableStart) || 1;
          setup.draftStart = from;
          setup.draftEnd = Number.isInteger(carried) && carried > 0 ? from + carried - 1 : "";
        } else {
          // Back to a plain count: the tables stay the same number of tables, starting at 1 again.
          var span = Number(setup.draftEnd) - Number(setup.draftStart) + 1;
          setup.draftCount = Number.isInteger(span) && span > 0
            ? span
            : (setup.draftCount !== undefined ? setup.draftCount : setup.tableCount || "");
        }
        state.setupMode = mode;
        state.setupError = "";
        renderView(host, state, context);
        var firstField = host.querySelector('[data-calendar-setup-form] [name="' +
          (mode === "range" ? "table_start" : "table_count") + '"]');
        if (firstField) firstField.focus();
      } else if (action.dataset.calendarAction === "close-setup") {
        if (state.setupSaving) return;
        state.setupOpen = false;
        state.setupError = "";
        state.setupHeldNotice = "";
        renderView(host, state, context);
      } else if (action.dataset.calendarAction === "open-record" ||
                 action.dataset.calendarAction === "record-selected-day") {
        if (!canRecordWashing() || !state.washingPlant) return;
        var focusDate = action.dataset.calendarAction === "record-selected-day"
          ? (action.dataset.date || state.modalDate) : "";
        if (focusDate) hideWashingTooltip(host, state);
        clearDraftRecordPhotos(state);
        var cycles = state.washingPlant.cycles || [];
        var selectedCycle = cycles.find(function (cycle) { return cycle.state === "In progress"; }) ||
          cycles.find(function (cycle) { return cycle.state === "Upcoming"; }) ||
          cycles.find(function (cycle) { return cycle.state === "Missed"; }) || cycles[0];
        state.recordCycle = selectedCycle ? Number(selectedCycle.cycle_no) : 1;
        state.recordOpen = true;
        state.recordEdit = null;
        state.recordDrafts = {};
        state.recordError = "";
        state.recordNotice = "";
        if (focusDate) state.modalDate = "";
        renderView(host, state, context);
        if (focusDate) {
          var focusRow = host.querySelector('[data-record-date="' + focusDate + '"]');
          if (focusRow) {
            focusRow.scrollIntoView({ block: "center" });
            focusRow.querySelector("[data-record-list]")?.focus();
          }
        }
      } else if (extras().isAction(action.dataset.calendarAction)) {
        // "+ Extra cleaning" is offered from inside the record sheet. The two are separate forms,
        // so the sheet closes as the extra-cleaning form opens; otherwise the sheet stayed on top
        // and the form could only be reached by closing the sheet by hand first.
        if (action.dataset.calendarAction === extras().ACTIONS.openForm && state.recordOpen) {
          if (state.recordSaving || (state.recordEdit && state.recordEdit.saving)) return;
          clearDraftRecordPhotos(state);
          state.recordOpen = false;
          state.recordEdit = null;
          state.recordError = "";
          state.recordNotice = "";
        }
        // Open / close / save the form, edit, "Count as cleaning (not extra)" and the two-step
        // remove: every one of them is assets/js/extra-cleaning.js's, so this page and the Module
        // Cleaning board perform the identical request, role check and state change.
        extras().act(action.dataset.calendarAction, action.dataset.reportId, state,
          extraContext(host, state, context));
      } else if (action.dataset.calendarAction === "close-record") {
        if (state.recordSaving || (state.recordEdit && state.recordEdit.saving)) return;
        clearDraftRecordPhotos(state);
        state.recordOpen = false;
        state.recordEdit = null;
        state.recordError = "";
        state.recordNotice = "";
        renderView(host, state, context);
      } else if (action.dataset.calendarAction === "save-record") {
        if (state.recordSaving || !canRecordWashing() || !state.washingSetup) return;
        if (Object.keys(state.recordPhotoBusy).some(function (key) {
          return key.indexOf("draft:") === 0 && state.recordPhotoBusy[key];
        })) {
          state.recordError = "Wait for Before photo uploads to finish, or retry/remove the photo before saving.";
          renderView(host, state, context);
          return;
        }
        syncRecordRangeInputs(host, state);
        var rows = recordRows(state);
        var entries = [];
        var invalidRange = false;
        rows.forEach(function (row) {
          if (row.report) return;
          if (row.zero) {
            // A day with nothing cleaned is saved as not done with the reason chosen for it, and the
            // details go in Remarks. It never takes a table number.
            entries.push({
              report_date: row.date,
              job_status: "Not done",
              exception_reason: row.draft.reason,
              tables_cleaned: 0,
              remarks: row.draft.remarks || null
            });
            return;
          }
          if (row.error) { invalidRange = true; return; }
          if (!row.numbers.length) return;
          entries.push({
            report_date: row.date,
            job_status: "Done",
            tables_cleaned: row.numbers.length,
            table_numbers: row.numbers,
            remarks: row.draft.remarks || null
          });
          // The day that fills the last cycle can carry more tables cleaned after it. That is
          // ordinary cleaning the month is credited for, so it is saved WITHOUT the extra flag:
          // the backend derives it as the last cycle's surplus (_cycle_sequence) and counts it.
          // Only the "+ Extra cleaning" action marks an entry extra, and that never counts.
          if (row.nextNumbers && row.nextNumbers.length) {
            entries.push({
              report_date: row.date,
              job_status: "Done",
              tables_cleaned: row.nextNumbers.length,
              table_numbers: row.nextNumbers,
              remarks: row.draft.remarks || null,
              is_extra: false
            });
          }
        });
        if (invalidRange || !entries.length) {
          state.recordError = invalidRange
            ? "Check the days marked in red: a table can be cleaned only once per cycle, and each number must be a table of this plant."
            : "Enter the tables cleaned, or choose a not-done reason, for at least one day.";
          renderView(host, state, context);
          return;
        }
        state.recordSaving = true;
        state.recordError = "";
        renderView(host, state, context);
        global.Solar91PortalAPI.request("/api/scheduled/washing/daily-reports/sheet", {
          method: "POST",
          body: { plant_id: state.washingSetup.plantId, entries: entries }
        }).then(function (result) {
          if (!active || active.host !== host || active.state !== state) return;
          if (data && data.invalidate) data.invalidate(true);
          state.recordSaving = false;
          state.recordDrafts = {};
          var reports = Array.isArray(result.reports) ? result.reports : [];
          // Replace by id, not by date. A date can now hold more than one entry -- the day a cycle
          // fills and the next round starts carries one entry per cycle -- and dropping every entry
          // of the date deleted the one saved a moment earlier from the sheet.
          var savedIds = reports.map(function (report) { return report.id; });
          state.washingReports = (state.washingReports || []).filter(function (item) {
            return savedIds.indexOf(item.id) === -1;
          });
          reports.forEach(function (report) {
            state.washingReports.push(report);
            var draftId = "draft:" + report.report_date;
            var savedDraftPhotos = state.recordPhotos[draftId] || [];
            state.recordPhotos[report.id] = savedDraftPhotos.map(function (photo) {
              return Object.assign({}, photo, {
                linkType: "washing",
                reportDate: report.report_date
              });
            });
            state.recordPhotosLoaded[report.id] = !!state.recordPhotosLoaded[draftId];
            state.recordPhotoNeedsReload[report.id] = !state.recordPhotosLoaded[report.id];
            delete state.recordPhotos[draftId];
            delete state.recordPhotosLoaded[draftId];
            delete state.recordPhotoLoading[draftId];
            delete state.recordPhotoErrors[draftId];
          });
          var uploads = [];
          reports.forEach(function (report) {
            // Every phase the day takes, staff Entry and Exit included: a staff photo whose
            // draft upload had not finished when the day was saved is carried onto the entry too,
            // not silently left behind.
            ["before", "after", "entry", "exit"].forEach(function (phase) {
              [1, 2, 3, 4].forEach(function (slot) {
                var draftKey = recordPhotoKey("draft:" + report.report_date, phase, slot);
                var file = state.recordPendingPhotos[draftKey];
                if (!file) return;
                var key = recordPhotoKey(String(report.id), phase, slot);
                delete state.recordPendingPhotos[draftKey];
                state.recordPendingPhotos[key] = file;
                uploads.push({ report: report, phase: phase, slot: slot, file: file });
              });
            });
          });
          state.recordPhotoOpenId = uploads.length ? String(uploads[0].report.id) : "";
          state.recordNotice = "Saved " + result.saved + " module cleaning day" +
            (result.saved === 1 ? "" : "s") + (uploads.length ? ". Uploading selected photos…" : ".");
          if (!reports.length && Object.keys(state.recordPendingPhotos).some(function (key) {
            return key.indexOf("draft:") === 0;
          })) {
            state.recordNotice = "The cleaning record was saved, but photo slots could not be matched to the saved days. Refresh the record and add the photos again.";
          }
          renderView(host, state, active.context);
          var failed = 0;
          uploads.reduce(function (chain, item) {
            return chain.then(function () {
              if (!active || active.host !== host || active.state !== state) return false;
              return uploadRecordPhotoFile(host, state, item.report, item.phase, item.slot, item.file)
                .then(function (ok) { if (!ok) failed += 1; });
            });
          }, Promise.resolve()).then(function () {
            if (!active || active.host !== host || active.state !== state) return;
            reports.forEach(function (report) {
              if (!state.recordPhotoNeedsReload[report.id] || !uploads.some(function (item) {
                return String(item.report.id) === String(report.id);
              })) return;
              state.recordPhotosLoaded[report.id] = false;
              loadRecordPhotos(host, state, String(report.id), true);
            });
            state.recordNotice = "Saved " + result.saved + " module cleaning day" +
              (result.saved === 1 ? "" : "s") + ".";
            if (uploads.length) {
              state.recordNotice += failed
                ? " " + failed + " photo upload(s) failed; open Photos on those days to retry."
                : " Photos uploaded.";
            }
            renderView(host, state, active.context);
            loadEvents(host, state, active.context, true);
          });
        }).catch(function (error) {
          if (!active || active.host !== host || active.state !== state) return;
          state.recordSaving = false;
          state.recordError = "Module Cleaning was not saved. " +
            (error && error.message ? error.message : "Please retry.");
          renderView(host, state, active.context);
        });
      }
    });

    host.addEventListener("toggle", function (event) {
      if (!active || active.host !== host) return;
      if (event.target.matches("[data-record-draft-photos]")) {
        active.state.recordPhotoOpenId = event.target.open
          ? "draft:" + event.target.dataset.recordDraftPhotos : "";
        if (event.target.open) loadDraftPhotos(
          host, active.state, event.target.dataset.recordDraftPhotos, false
        );
        return;
      }
      if (!event.target.matches("[data-record-photos]")) return;
      if (!event.target.open) {
        if (active.state.recordPhotoOpenId === event.target.dataset.recordPhotos) {
          active.state.recordPhotoOpenId = "";
        }
        return;
      }
      var reportId = event.target.dataset.recordPhotos;
      active.state.recordPhotoOpenId = reportId;
      loadRecordPhotos(host, active.state, reportId, false);
    }, true);

    host.addEventListener("change", function (event) {
      if (!active || active.host !== host || !active.state.recordOpen) return;
      if (event.target.matches("[data-record-draft-photo]")) {
        var draftState = active.state;
        var draftDate = event.target.dataset.date;
        var draftPhase = event.target.dataset.phase;
        var draftSlot = Number(event.target.dataset.slot);
        var draftFile = event.target.files && event.target.files[0];
        if (!draftFile) return;
        syncRecordRangeInputs(host, draftState);
        var draftRow = recordRows(draftState).find(function (item) {
          return item.date === draftDate && !item.report;
        });
        if (!draftRow || draftRow.full) return;
        draftState.recordPhotoOpenId = "draft:" + draftDate;
        uploadDraftPhoto(host, draftState, draftDate, draftPhase, draftSlot, draftFile);
        return;
      }
      if (event.target.matches("[data-washing-photo-file]")) {
        uploadRecordPhoto(host, active.state, event.target);
        return;
      }
    });

    host.addEventListener("submit", function (event) {
      var pmForm = event.target.closest("[data-pm-setup-form]");
      if (pmForm && active && active.host === host) {
        event.preventDefault();
        syncPMSetupForm(host, active.state);
        active.state.pmSetupPreview = true;
        renderView(host, active.state, active.context);
        var previewTitle = host.querySelector("#pm-setup-title");
        if (previewTitle) previewTitle.focus();
        return;
      }
      var form = event.target.closest("[data-calendar-setup-form]");
      if (!form || !active || active.host !== host) return;
      event.preventDefault();
      var state = active.state;
      var setup = state.washingSetup;
      if (state.setupSaving || !setup || !canManageWashing()) return;
      syncSetupForm(host, state);
      // Either footing gives the same two numbers: where the plant's tables start, and how many
      // of them one cycle covers. "Table count" is simply a range that starts at 1.
      var rangeMode = state.setupMode === "range";
      var start = rangeMode ? Number(form.elements.table_start.value) : 1;
      var end = rangeMode ? Number(form.elements.table_end.value) : Number(form.elements.table_count.value);
      var assigneeId = form.elements.assignee_user_id.value;
      if (!Number.isInteger(start) || start < 1 || start > 5000) {
        state.setupError = "Enter a first table number between 1 and 5000.";
        renderView(host, state, active.context);
        return;
      }
      if (!Number.isInteger(end) || end < 1 || end > 5000) {
        state.setupError = rangeMode
          ? "Enter a last table number between 1 and 5000."
          : "Enter a table count between 1 and 5000.";
        renderView(host, state, active.context);
        return;
      }
      if (end < start) {
        state.setupError = "The last table number (" + end + ") must not be below the first (" + start + ").";
        renderView(host, state, active.context);
        return;
      }
      var count = end - start + 1;
      if (!assigneeId) {
        state.setupError = "Choose an active Assignee.";
        renderView(host, state, active.context);
        return;
      }
      state.setupSaving = true;
      state.setupError = "";
      renderView(host, state, active.context);
      global.Solar91PortalAPI.request("/api/scheduled/washing/setup", {
        method: "POST",
        body: {
          plant_id: setup.plantId,
          table_count: count,
          table_start: start,
          assignee_user_id: assigneeId,
          compliance_threshold_percent: setup.complianceThreshold || 85,
          fast_window_days: setup.fastWindowDays || 7
        }
      }).then(function (saved) {
        if (!active || active.host !== host || active.state !== state) return;
        if (data && data.invalidate) data.invalidate(true);
        state.setupSaving = false;
        // Renumbering a plant that has ALREADY recorded cleaning this month would strand this
        // month's records on tables the plant no longer has, so the server holds the change until
        // the 1st of next month. That is not what the person pressed Save expecting, so the dialog
        // stays open and says so rather than closing on a silent half-success. Nothing about this
        // month changed, so the calendar behind it is left exactly as it is.
        var held = saved && saved.pending_range;
        if (held && state.washingSetup) {
          state.washingSetup.pendingRange = held;
          state.washingSetup.assigneeUserId = saved.assignee_user_id || state.washingSetup.assigneeUserId;
          state.washingSetup.assigneeName = saved.assignee_name || state.washingSetup.assigneeName;
          delete state.washingSetup.draftCount;
          delete state.washingSetup.draftStart;
          delete state.washingSetup.draftEnd;
          // The fields go back to the numbering that is still running this month; the notice below
          // carries the one that is waiting.
          state.setupMode = Number(state.washingSetup.tableStart) > 1 ? "range" : "count";
          state.setupHeldNotice = "Saved. This plant has already recorded cleaning this month, so " +
            "tables " + held.table_start + "–" + held.table_end + " (" + held.table_count +
            " in each cycle) take over on 1 " + monthLabel(held.from_month) +
            ". This month keeps the numbering its records were made under.";
          renderView(host, state, active.context);
          return;
        }
        state.setupHeldNotice = "";
        state.setupOpen = false;
        loadEvents(host, state, active.context);
      }).catch(function (error) {
        if (!active || active.host !== host || active.state !== state) return;
        state.setupSaving = false;
        state.setupError = "Setup was not saved. " +
          (error && error.message ? error.message : "Please retry.");
        renderView(host, state, active.context);
      });
    });

    host.addEventListener("pointerover", function (event) {
      if (!active || active.host !== host) return;
      var day = event.target.closest(".ep-calendar__day[data-date]");
      // A pinned card follows the date under the pointer and stays pinned there; moving onto the
      // card itself (to read it, or to press its button) changes nothing.
      if (day) showCalendarHoverCard(host, active.state, active.context, day, hoverCardPinned(host));
    });

    host.addEventListener("pointerout", function (event) {
      if (!active || active.host !== host) return;
      if (hoverCardPinned(host)) return;
      var tooltip = event.target.closest("[data-calendar-hover-card]");
      var day = event.target.closest(".ep-calendar__day[data-date]");
      var related = event.relatedTarget;
      var relatedElement = related && typeof related.closest === "function" ? related : null;
      if (relatedElement && (
        (day && day.contains(relatedElement)) ||
        (tooltip && tooltip.contains(relatedElement)) ||
        relatedElement.closest(".ep-calendar__day[data-date]") ||
        relatedElement.closest("[data-calendar-hover-card]")
      )) return;
      hideWashingTooltip(host, active.state);
    });

    host.addEventListener("focusin", function (event) {
      if (!active || active.host !== host) return;
      var day = event.target.closest(".ep-calendar__day[data-date]");
      if (day) showCalendarHoverCard(host, active.state, active.context, day, hoverCardPinned(host));
    });

    host.addEventListener("focusout", function (event) {
      var related = event.relatedTarget;
      if (related && typeof related.closest === "function" &&
          (related.closest(".ep-calendar__day[data-date]") ||
           related.closest("[data-calendar-hover-card]"))) return;
      if (hoverCardPinned(host)) return;
      hideWashingTooltip(host, active && active.state);
    });

    host.addEventListener("input", function (event) {
      if (!active || active.host !== host) return;
      var filter = event.target.dataset.calendarFilter;
      if (filter === "search") {
        active.state.search = event.target.value;
        refreshKeepingFocus(host, active.state, active.context, '[data-calendar-filter="search"]');
      } else if (filter === "modal-search") {
        active.state.modalSearch = event.target.value;
        refreshKeepingFocus(host, active.state, active.context, '[data-calendar-filter="modal-search"]');
      } else if (event.target.matches("[data-record-list], [data-record-remarks]") &&
                 active.state.recordOpen) {
        syncRecordRangeInputs(host, active.state);
        var enteredRow = event.target.closest("[data-record-date]");
        if (event.target.matches("[data-record-list]") && enteredRow) {
          var enteredDate = enteredRow.dataset.recordDate;
          var draftRow = recordRows(active.state).find(function (item) {
            return item.date === enteredDate && !item.report;
          });
          if (draftRow && rowEntered(draftRow) &&
              !enteredRow.querySelector("[data-record-draft-photos]")) {
            refreshKeepingFocus(host, active.state, active.context,
              '[data-record-date="' + enteredDate + '"] [data-record-list]');
          }
        }
      } else if (event.target.matches("[data-extra-list], [data-extra-remarks], [data-extra-date]") &&
                 active.state.extraOpen) {
        refreshExtraPreview(host, active.state);
      } else if (active.state.setupOpen &&
                 event.target.matches('[data-calendar-setup-form] [name="table_count"], ' +
                                      '[data-calendar-setup-form] [name="table_start"], ' +
                                      '[data-calendar-setup-form] [name="table_end"]')) {
        refreshSetupSummary(host, active.state);
      }
    });

    host.addEventListener("change", function (event) {
      if (!active || active.host !== host) return;
      if (active.state.extraOpen &&
          event.target.matches("[data-extra-date], [data-extra-list], [data-extra-remarks]")) {
        refreshExtraPreview(host, active.state);
        return;
      }
      var filter = event.target.dataset.calendarFilter;
      if (filter === "plant") active.state.plantFilter = event.target.value;
      else if (filter === "status") active.state.statusFilter = event.target.value;

      else if (filter === "modal-plant") active.state.modalPlant = event.target.value;
      else if (filter === "modal-equipment") active.state.modalEquipment = event.target.value;
      else if (filter === "modal-status") {
        active.state.modalStatus = event.target.value;
        // Not recorded is an absence, so it needs the server's list of every visible plant.
        if (event.target.value === NOT_RECORDED) {
          loadDayActivity(host, active.state, active.context);
          return;
        }
      }
      else {
        // PM setup cascade: a new Equipment changes which Parts are offered, and
        // a new Part changes which Maintenance tasks are offered. Clear the
        // choices below the one that changed, then redraw so the lists match.
        var field = event.target.dataset.pmSetupField;
        if ((field === "equipment" || field === "part") && active.state.pmSetupOpen) {
          syncPMSetupForm(host, active.state);
          var item = active.state.pmSetupItems[Number(event.target.dataset.pmSetupIndex)];
          if (item) {
            if (field === "equipment") { item.part = ""; item.unitName = ""; }
            item.task = "";
          }
          refreshKeepingFocus(host, active.state, active.context,
            '[data-pm-setup-index="' + event.target.dataset.pmSetupIndex +
            '"][data-pm-setup-field="' + field + '"]');
        }
        return;
      }
      if (filter.indexOf("modal-") === 0) active.state.detailEventIndex = null;
      renderView(host, active.state, active.context);
    });

    host.addEventListener("change", function (event) {
      if (!active || active.host !== host || !active.state.recordOpen) return;
      if (!event.target.matches("[data-record-notdone]")) return;
      // Marking a day not done clears the tables typed for it, and clearing the reason opens them again.
      syncRecordRangeInputs(host, active.state);
      active.state.recordError = "";
      renderView(host, active.state, active.context);
    });

    host.addEventListener("change", function (event) {
      if (!active || active.host !== host || !active.state.recordEdit) return;
      if (!event.target.matches("[data-record-edit-status]")) return;
      syncRecordEdit(host, active.state);
      active.state.recordEdit.error = "";
      renderView(host, active.state, active.context);
    });

    host.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && active && active.host === host && hoverCardPinned(host)) {
        var pinnedDate = active.state.pinnedDate;
        hideWashingTooltip(host, active.state);
        active.state.modalDate = "";
        var pinnedCell = pinnedDate &&
          host.querySelector('.ep-calendar__day[data-date="' + pinnedDate + '"]');
        if (pinnedCell) pinnedCell.focus();
        return;
      }
      if (event.key === "Escape" && active && active.host === host &&
          (active.state.detailEventIndex !== null || active.state.modalDate ||
            active.state.setupOpen || active.state.recordOpen || active.state.pmSetupOpen)) {
        if (active.state.setupSaving || active.state.recordSaving) return;
        if (active.state.detailEventIndex !== null) {
          active.state.detailEventIndex = null;
        } else {
          active.state.modalDate = "";
          active.state.setupOpen = false;
          active.state.recordOpen = false;
          active.state.pmSetupOpen = false;
          active.state.pmSetupPreview = false;
        }
        renderView(host, active.state, active.context);
      }
    });
  }

  function render(host, context) {
    if (!host) throw new Error("Calendar host element is missing.");
    if (!context || (context.type !== "pm" && context.type !== "washing")) {
      throw new Error("Calendar requires a PM or Module Cleaning context.");
    }
    var key = contextKey(context);
    if (active && active.state !== states[key]) active.state.modalDate = "";
    wire(host);
    var state = getState(context);
    var initialMonth = typeof context.initialMonth === "string" &&
      /^\d{4}-\d{2}$/.test(context.initialMonth) ? context.initialMonth : "";
    if (initialMonth && state.month !== initialMonth) {
      state.month = initialMonth;
      state.weekStart = weekStartOf(dateFromKey(initialMonth + "-01"));
      state.loaded = false;
    }
    var rangeStart = context.startDate || "";
    var rangeEnd = context.endDate || "";
    if (state.rangeStart !== rangeStart || state.rangeEnd !== rangeEnd) {
      state.rangeStart = rangeStart;
      state.rangeEnd = rangeEnd;
      if (rangeStart) state.month = rangeStart.slice(0, 7);
      state.loaded = false;
    }
    if (context.eventId) {
      if (state.loaded && !focusPMEvent(state, context.eventId)) {
        state.loaded = false;
        state.pendingEventId = context.eventId;
      } else if (!state.loaded) {
        state.pendingEventId = context.eventId;
      }
    } else {
      state.pendingEventId = null;
      state.modalDate = "";
      state.pinnedDate = "";
      state.detailEventIndex = null;
    }
    active = { host: host, state: state, context: context };
    if (state.loaded) {
      renderView(host, state, context);
    } else {
      loadEvents(host, state, context);
    }
  }

  // A new/edited plant can affect portfolio calendar selectors. Drop only
  // loaded flags; do not fetch every calendar or discard recorded data.
  if (global.document && typeof global.document.addEventListener === "function") {
    global.document.addEventListener("portal:plants-changed", function () {
      Object.keys(states).forEach(function (key) {
        states[key].loaded = false;
        states[key].loading = false;
        states[key].requestId += 1;
      });
    });
  }

  global.Solar91PortalCalendar = { render: render };
}(window));