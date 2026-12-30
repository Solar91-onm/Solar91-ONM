/**
 * Login access management backed by the authenticated Solar91 user APIs.
 */
(function (global) {
  "use strict";

  var ROLES = ["O&M Head", "Assignee", "Administration", "Supervisor", "Site Engineer", "Viewer"];
  // The Account column says "Enabled" or "Disabled", so the filter that hides leavers says the
  // same words rather than inventing "active" and "archived" for the same two states.
  var STATUS_FILTERS = [
    ["enabled", "Enabled accounts"],
    ["disabled", "Disabled accounts"],
    ["all", "Enabled and disabled"]
  ];
  var roleClasses = {
    "O&M Head": "om",
    Assignee: "assignee",
    Administration: "admin",
    Supervisor: "supervisor",
    "Site Engineer": "engineer",
    Viewer: "viewer"
  };
  var users = [];
  // A disabled account is a leaver: their records stay in the portal, but they are not part
  // of the team any more, so the list and its count are about the people who can actually
  // sign in. "status" is the one filter that starts narrowed -- the others start at "all" --
  // because a portfolio collects far more leavers than it ever has current people.
  var filters = { search: "", role: "all", status: "enabled" };
  var statusMessage = "";
  var activeHost = null;
  var wiredHost = null;
  var loading = false;
  var storageUsage = null;
  var storageLoading = false;
  var storageError = "";
  var storageMessage = "";
  // How long full-size originals are kept, and what a one-off sweep would remove. Only the
  // originals are ever deleted: thumbnails and the photo records stay, so every gallery keeps
  // its evidence.
  var retention = { loaded: false, saving: false, days: null, settings: null, purgeDays: null, preview: null, category: "", plantId: "", automatic: false, purgeCategory: "", purgePlantId: "" };
  // "Clear photos by date": the panel an O&M Head opens instead of Supabase. `preview` is the
  // dry run just measured; every filter change clears it, so a stale screen can never authorise
  // a deletion bigger than the one the person was shown.
  var clearPanel = {
    from: "", to: "", plantId: "", linkType: "",
    plants: [], plantsLoaded: false, plantsLoading: false,
    checking: false, running: "",
    preview: null,        // POST /bulk-delete dry run — what "Delete permanently" would remove
    purgePreview: null,   // POST /retention/purge dry run — what "Free up space" would reclaim
    purgeNote: "",        // why a purge is unavailable for this range, when it is
    confirmCount: "",     // the typed count that unlocks "Delete permanently"
    error: "", message: "", result: null
  };
  // "Remove person": deleting an accidentally created account outright, row and all. Three
  // stages, because this is the one action on the page that nothing can undo -- stage 1 shows
  // what the server actually found against the account, stage 2 states the consequence, stage 3
  // takes the name and email back by hand. The API checks all three again; this is the part the
  // operator can see.
  var removal = {
    open: false,          // the dialog is up; stage 0 with no person is the picker
    search: "",           // the picker's search box
    person: null,         // the account being removed, as listed
    stage: 0,             // 0 = choose the person, 1 = check, 2 = consequence, 3 = confirm
    loading: false,       // the removal-check request for stage 1
    busy: false,          // the delete itself
    error: "",
    traces: [],           // [{table, label, count}] -- what the portal holds in their name
    registerPlants: [],   // plants whose Site Engineer register still lists them
    canRemove: false,     // the server's verdict, not ours
    blockedReason: "",
    acknowledged: false,  // stage 2's tick
    typedName: "", typedEmail: ""
  };

  // "Hand over responsibilities": one Assignee's standing work moved to another in one step.
  // `report` is the preview just taken from the server; ANY change to who or what clears it,
  // so a stale screen can never authorise a handover the operator was not shown. Mirrors the
  // photo panel's rule, for the same reason.
  var HANDOVER_SCOPES = [
    ["site_issues", "Site issue responsibility", "Plant and equipment routing rules they own"],
    ["equipment", "Equipment responsibility", "Equipment categories they are primary or backup for"],
    ["pm", "Preventive Maintenance plants", "Plants they answer for on PM"],
    ["health", "Health plants", "Plants they answer for on Health"],
    ["washing", "Module cleaning plants", "Plants whose cleaning they own"],
    ["open_work", "Open issues and tasks", "Work already assigned to them and not finished"]
  ];
  var handover = {
    open: false, fromId: "", toId: "",
    scopes: {},               // key -> ticked; every one starts on
    loading: false,           // a preview is being taken
    busy: false,              // the handover itself is running
    error: "",
    report: null              // the preview this screen is showing, or null
  };
  HANDOVER_SCOPES.forEach(function (row) { handover.scopes[row[0]] = true; });

  // Who may measure and clear photo storage. Mirrors PHOTO_STORAGE_ROLES in app/photos/router.py;
  // the API enforces it, this only decides whether to draw the controls.
  var PHOTO_STORAGE_ROLES = ["O&M Head", "Administration", "Assignee"];

  function canClearPhotoStorage() {
    var portal = api();
    // currentUser() is absent until the session has loaded; absence means "not yet", not "no".
    var user = portal && typeof portal.currentUser === "function" ? portal.currentUser() : null;
    return !!user && PHOTO_STORAGE_ROLES.indexOf(user.role) !== -1;
  }
  // Equipment responsibility: who answers for one equipment category on every plant.
  // The matrix below and a person's own dialog write the same rows through the same API.
  var equipment = {
    loading: false, loaded: false, error: "", message: "",
    categories: [], holders: [], byUser: {}, search: "", saving: "",
    history: [], historyOpen: false, historyLoading: false,
    routing: {}, plants: [], routeOpen: false, routeLoading: false, routeLoaded: false, routeSaving: false, routeError: "", routeMessage: "", routeDraft: {plants: [], keys: ["*"], primary: "", backup: "", ownersTouched: false, applyExisting: true}, routeSearch: {plant: "", key: ""}, routeMissing: "", routeLoadedAt: 0, routePromise: null
  };
  // "Plant & engineer assignments". Two views over the SAME data and the same save path, because
  // the panel answers two different questions: "who covers this plant?" and "which plants does
  // this person cover?". A 44 x 90 matrix would answer neither -- nobody can scan 3,960 cells.
  var plantTeams = {
    loaded: false, loading: false, saving: "", error: "", message: "",
    plants: [], supervisors: [], siteEngineers: [], engineerAccounts: [],
    coverage: { plants_without_engineer: 0, engineers_without_plant: 0,
                unlinked_register_rows: 0, pending_requests: 0 },
    openPlantId: "",
    search: "",
    // "plant" | "engineer"
    view: "plant",
    // Which coverage chip is filtering the view below: "" | "no-engineer" | "no-plant" |
    // "unlinked" | "pending". Clicking the active chip again clears it.
    chip: "",
    // Unsaved per-plant edits: {plantId: {supervisorId, engineerIds: []}}. Nothing auto-saves --
    // an assignment change takes someone's access away, so it waits for an explicit Save.
    drafts: Object.create(null),
    // The searchable pickers, one open at a time. `plantId` is "+ Assign engineer" on a plant
    // card; `accountId` is "+ Add plant" on an engineer card. The panel answers the same
    // question from both sides, so a plant can be added from whichever view the reader is in
    // rather than only from By plant.
    picker: { plantId: "", accountId: "", search: "" },
    // The last register removal, offered as an Undo toast rather than applied silently.
    lastRemoval: null
  };

  function escape(value) {
    return global.Solar91PortalFormat.escape(value);
  }

  function api() {
    return global.Solar91PortalAPI;
  }

  function roleClass(role) {
    return roleClasses[role] || "viewer";
  }

  function renderRoleOptions(selected) {
    return ROLES.map(function (role) {
      return '<option value="' + escape(role) + '"' + (selected === role ? " selected" : "") +
        ">" + escape(role) + "</option>";
    }).join("");
  }

  function renderRoleChips() {
    return '<div class="ep-settings__role-legend" aria-label="Available roles">' +
      ROLES.map(function (role) {
        return '<span class="ep-settings__role-chip ep-settings__role-chip--' +
          roleClass(role) + '"><i></i>' + escape(role) + "</span>";
      }).join("") + "</div>";
  }

  function selectedPlantEngineerIds(plant) {
    return (plant.site_engineers || []).map(function (person) {
      return String(person.id);
    });
  }

  // ── Plant & engineer assignments ───────────────────────────────────────────────────────────

  function initials(name) {
    return String(name || "?").split(/\s+/).map(function (part) {
      return part.charAt(0);
    }).join("").slice(0, 2).toUpperCase() || "?";
  }

  /** The draft for one plant, created from what is stored the first time it is touched. */
  function plantDraft(plant) {
    var existing = plantTeams.drafts[plant.id];
    if (existing) return existing;
    return {
      supervisorId: plant.supervisor_user_id || "",
      engineerIds: selectedPlantEngineerIds(plant)
    };
  }

  function plantIsDirty(plant) {
    var draft = plantTeams.drafts[plant.id];
    if (!draft) return false;
    var stored = selectedPlantEngineerIds(plant);
    if ((plant.supervisor_user_id || "") !== draft.supervisorId) return true;
    if (stored.length !== draft.engineerIds.length) return true;
    return stored.some(function (id) { return draft.engineerIds.indexOf(id) === -1; });
  }

  function engineerAccount(id) {
    return plantTeams.engineerAccounts.find(function (row) { return row.id === String(id); }) || null;
  }

  /** This engineer's register row on this plant, if the register holds one. */
  function registerRowFor(plant, engineerId) {
    return (plant.register || []).find(function (row) {
      return row.user_id === String(engineerId);
    }) || null;
  }

  /** Site codes this engineer covers OTHER than this plant, for the chip's "+N" badge. */
  function otherPlantCodes(engineerId, plant) {
    var account = engineerAccount(engineerId);
    var codes = account ? account.plant_codes : [];
    return codes.filter(function (code) { return code !== plant.site_code; });
  }

  // ── Coverage strip ─────────────────────────────────────────────────────────────────────────
  // Four numbers that say whether the portfolio is actually covered, each one a filter. They are
  // real buttons, not decorations: the point of "3 plants with no Site Engineer" is to be able to
  // see WHICH three without hunting.
  var COVERAGE_CHIPS = [
    { key: "no-engineer", tone: "danger", field: "plants_without_engineer",
      label: function (n) { return n === 1 ? "plant with no Site Engineer" : "plants with no Site Engineer"; } },
    { key: "no-plant", tone: "warn", field: "engineers_without_plant",
      label: function (n) { return n === 1 ? "engineer with no plant" : "engineers with no plant"; } },
    { key: "unlinked", tone: "warn", field: "unlinked_register_rows",
      label: function (n) { return n === 1 ? "register row not linked to an account" : "register rows not linked to an account"; } },
    { key: "pending", tone: "accent", field: "pending_requests",
      label: function (n) { return n === 1 ? "pending request" : "pending requests"; } }
  ];

  function renderCoverageStrip() {
    var counts = plantTeams.coverage || {};
    return '<div class="ep-settings__coverage" role="group" aria-label="Coverage summary and filters">' +
      COVERAGE_CHIPS.map(function (chip) {
        var count = Number(counts[chip.field] || 0);
        var active = plantTeams.chip === chip.key;
        // A zero count is shown in a calm tone: "0 plants with no Site Engineer" is good news,
        // and colouring it red would make the strip permanently alarming.
        var tone = count > 0 ? chip.tone : "calm";
        if (chip.key === "pending") {
          return '<a class="ep-settings__chip ep-settings__chip--accent' +
            (count ? "" : " is-zero") + '" href="#/security" ' +
            'aria-label="' + escape(count + " " + chip.label(count) + ". Opens the Site Engineer and Security page.") + '">' +
            '<strong>' + count + '</strong><span>' + escape(chip.label(count)) + '</span></a>';
        }
        return '<button type="button" class="ep-settings__chip ep-settings__chip--' + tone +
          (active ? " is-on" : "") + '" data-settings-chip="' + chip.key + '"' +
          ' aria-pressed="' + (active ? "true" : "false") + '">' +
          '<strong>' + count + '</strong><span>' + escape(chip.label(count)) + '</span></button>';
      }).join("") +
      (plantTeams.chip
        ? '<button type="button" class="ep-settings__chip-clear" data-settings-chip="">' +
          'Clear filter</button>'
        : "") +
    '</div>';
  }

  // ── View 1: by plant ───────────────────────────────────────────────────────────────────────

  function renderEngineerChip(plant, engineerId) {
    var account = engineerAccount(engineerId);
    var stored = (plant.site_engineers || []).find(function (person) {
      return String(person.id) === String(engineerId);
    });
    var name = (account && account.name) || (stored && stored.name) || "Unnamed";
    var row = registerRowFor(plant, engineerId);
    var others = otherPlantCodes(engineerId, plant);
    var disabled = account ? account.active === false : (stored ? stored.active === false : false);
    return '<span class="ep-settings__eng-chip' + (disabled ? " is-disabled" : "") + '">' +
      '<span class="ep-settings__eng-avatar" aria-hidden="true">' + escape(initials(name)) + '</span>' +
      '<span class="ep-settings__eng-text">' +
        '<strong>' + escape(name) + (disabled ? " (disabled)" : "") + '</strong>' +
        '<span>' + (row && row.mobile_no ? escape(row.mobile_no)
          : '<em>no mobile number on the register</em>') + '</span>' +
      '</span>' +
      (others.length
        ? '<span class="ep-settings__eng-count" title="' +
          escape("Also covers " + others.join(", ")) + '">+' + others.length + '</span>'
        : "") +
      '<button type="button" class="ep-settings__eng-remove" data-settings-unassign="' +
        escape(engineerId) + '" data-plant-id="' + escape(plant.id) + '" aria-label="' +
        escape("Unassign " + name + " from " + plant.site_code) + '">\u00d7</button>' +
    '</span>';
  }

  function renderEngineerPicker(plant) {
    if (plantTeams.picker.plantId !== plant.id) {
      return '<button type="button" class="ep-settings__assign-open" data-settings-assign-open="' +
        escape(plant.id) + '">+ Assign engineer</button>';
    }
    var draft = plantDraft(plant);
    var term = plantTeams.picker.search.trim().toLowerCase();
    var listId = "ep-settings-assign-list-" + plant.id;
    var candidates = plantTeams.engineerAccounts.filter(function (row) {
      if (draft.engineerIds.indexOf(row.id) !== -1) return false;
      if (!row.active) return false;
      if (!term) return true;
      return (row.name + " " + row.email).toLowerCase().indexOf(term) !== -1;
    }).slice(0, 20);
    return '<div class="ep-settings__assign" data-settings-assign-panel>' +
      '<label class="ep-settings__assign-search">' +
        '<span class="ep-settings__sr-only">Search Site Engineer accounts for ' +
          escape(plant.site_code) + '</span>' +
        '<input type="search" role="combobox" aria-expanded="true" aria-controls="' + listId +
          '" aria-autocomplete="list" autocomplete="off" placeholder="Search name or e-mail" ' +
          'data-settings-assign-search value="' + escape(plantTeams.picker.search) + '">' +
      '</label>' +
      (candidates.length
        // Each candidate shows how many plants they already cover: handing a sixth plant to
        // someone already on five is a decision, and it cannot be made from a list of bare names.
        ? '<ul class="ep-settings__assign-list" id="' + listId + '" role="listbox" aria-label="' +
          escape("Site Engineer accounts") + '">' + candidates.map(function (row, position) {
            return '<li role="option" aria-selected="false" id="' + listId + "-" + position + '">' +
              '<button type="button" data-settings-assign-pick="' + escape(row.id) +
                '" data-plant-id="' + escape(plant.id) + '">' +
                '<span class="ep-settings__eng-avatar" aria-hidden="true">' +
                  escape(initials(row.name)) + '</span>' +
                '<span class="ep-settings__eng-text"><strong>' + escape(row.name || "Unnamed") +
                  '</strong><span>' + escape(row.email || "no e-mail") + ' \u00b7 ' +
                  (row.plant_count
                    ? row.plant_count + (row.plant_count === 1 ? " plant" : " plants") +
                      " (" + row.plant_codes.join(", ") + ")"
                    : "no plants yet") + '</span></span>' +
              '</button></li>';
          }).join("") + '</ul>'
        : '<p class="ep-settings__assign-empty" role="status">' +
          (plantTeams.engineerAccounts.length
            ? "No unassigned Site Engineer account matches."
            : "No Site Engineer accounts exist yet.") + '</p>') +
      '<button type="button" class="ep-settings__assign-cancel" data-settings-assign-cancel>' +
        'Done</button>' +
    '</div>';
  }

  /**
   * "+ Add plant" on an engineer card: the By engineer mirror of "+ Assign engineer".
   *
   * The panel exists to answer the same question from both sides, but only the plant side could
   * ADD -- from By engineer you could take a plant off an engineer and nothing else, so adding
   * one meant switching views and finding the plant. Both pickers write through the same
   * per-plant save, so there is still one path to assignment and the register follows it as
   * before.
   */
  function renderPlantPicker(account, assigned) {
    if (plantTeams.picker.accountId !== account.id) {
      return '<button type="button" class="ep-settings__assign-open" data-settings-add-plant="' +
        escape(account.id) + '">+ Add plant</button>';
    }
    var held = assigned.map(function (plant) { return String(plant.id); });
    var term = plantTeams.picker.search.trim().toLowerCase();
    var listId = "ep-settings-plant-list-" + account.id;
    var candidates = plantTeams.plants.filter(function (plant) {
      if (held.indexOf(String(plant.id)) !== -1) return false;
      if (!term) return true;
      return (plant.site_code + " " + (plant.plant_name || "")).toLowerCase().indexOf(term) !== -1;
    }).slice(0, 20);
    return '<div class="ep-settings__assign" data-settings-assign-panel>' +
      '<label class="ep-settings__assign-search">' +
        '<span class="ep-settings__sr-only">Search plants to add for ' +
          escape(account.name || "this engineer") + '</span>' +
        '<input type="search" role="combobox" aria-expanded="true" aria-controls="' + listId +
          '" aria-autocomplete="list" autocomplete="off" placeholder="Search plant code or name" ' +
          'data-settings-plant-search value="' + escape(plantTeams.picker.search) + '">' +
      '</label>' +
      (candidates.length
        // Each plant says who is already on it: a plant with nobody is the one this panel exists
        // to surface, and a plant with four engineers is a different decision from an empty one.
        ? '<ul class="ep-settings__assign-list" id="' + listId + '" role="listbox" aria-label="' +
          escape("Plants") + '">' + candidates.map(function (plant, position) {
            var on = selectedPlantEngineerIds(plant).length;
            return '<li role="option" aria-selected="false" id="' + listId + "-" + position + '">' +
              '<button type="button" data-settings-plant-pick="' + escape(plant.id) +
                '" data-account-id="' + escape(account.id) + '">' +
                '<span class="ep-settings__eng-text"><strong>' + escape(plant.site_code) +
                  '</strong><span>' + escape(plant.plant_name || "") +
                  (plant.plant_name ? ' \u00b7 ' : "") +
                  (on ? on + (on === 1 ? " engineer" : " engineers") + " already"
                      : "nobody on it yet") + '</span></span>' +
              '</button></li>';
          }).join("") + '</ul>'
        : '<p class="ep-settings__assign-empty" role="status">' +
          (plantTeams.plants.length
            ? "No plant matches, or this engineer already covers them all."
            : "No plants are available to assign.") + '</p>') +
      '<button type="button" class="ep-settings__assign-cancel" data-settings-assign-cancel>' +
        'Done</button>' +
    '</div>';
  }

  function renderPlantCard(plant) {
    var draft = plantDraft(plant);
    var dirty = plantIsDirty(plant);
    var saving = plantTeams.saving === plant.id;
    var bare = draft.engineerIds.length === 0;
    var supervisorOptions = '<option value="">No Supervisor assigned</option>' +
      plantTeams.supervisors.map(function (person) {
        return '<option value="' + escape(person.id) + '"' +
          (draft.supervisorId === person.id ? " selected" : "") + ">" +
          escape(person.name || "Unnamed") + "</option>";
      }).join("");
    return '<article class="ep-settings__plant-card' + (bare ? " is-bare" : "") +
      '" data-plant-team="' + escape(plant.id) + '">' +
      '<header class="ep-settings__plant-card-head">' +
        '<h3><span class="ep-settings__plant-dot is-' +
          ((plant.status || "active").toLowerCase() === "active" ? "on" : "off") +
          '" aria-hidden="true"></span>' +
          escape(plant.site_code) + ' \u00b7 <span>' + escape(plant.plant_name) + '</span></h3>' +
        (dirty ? '<span class="ep-settings__dirty" role="status">Unsaved</span>' : "") +
      '</header>' +
      '<label class="ep-settings__plant-supervisor">Supervisor' +
        '<select data-settings-supervisor="' + escape(plant.id) + '"' +
        (saving ? " disabled" : "") + '>' + supervisorOptions + '</select></label>' +
      (bare
        ? '<p class="ep-settings__plant-bare">No Site Engineer assigned</p>'
        : '<div class="ep-settings__eng-chips">' +
          draft.engineerIds.map(function (id) { return renderEngineerChip(plant, id); }).join("") +
          '</div>') +
      renderEngineerPicker(plant) +
      '<footer class="ep-settings__plant-card-foot">' +
        '<button type="button" class="ep-settings__button ep-settings__button--primary ' +
          'ep-settings__button--small" data-settings-save-plant="' + escape(plant.id) + '"' +
          (saving || !dirty ? " disabled" : "") + '>' +
          (saving ? "Saving\u2026" : "Save") + '</button>' +
        (dirty ? '<button type="button" class="ep-settings__button ep-settings__button--small" ' +
          'data-settings-discard-plant="' + escape(plant.id) + '"' + (saving ? " disabled" : "") +
          '>Discard</button>' : "") +
      '</footer>' +
    '</article>';
  }

  // ── View 2: by engineer ────────────────────────────────────────────────────────────────────

  function engineerPlantsFromAssignments(account) {
    return plantTeams.plants.filter(function (plant) {
      return selectedPlantEngineerIds(plant).indexOf(account.id) !== -1;
    });
  }

  /** Plants the register lists this account at, which SHOULD equal their assignments. */
  function engineerPlantsFromRegister(account) {
    return plantTeams.plants.filter(function (plant) {
      return (plant.register || []).some(function (row) { return row.user_id === account.id; });
    });
  }

  function renderEngineerCard(account) {
    var assigned = engineerPlantsFromAssignments(account);
    var listed = engineerPlantsFromRegister(account);
    var assignedCodes = assigned.map(function (plant) { return plant.site_code; }).sort();
    var listedCodes = listed.map(function (plant) { return plant.site_code; }).sort();
    var disagree = assignedCodes.join("|") !== listedCodes.join("|");
    var loginStatus = !account.active ? "Disabled"
      : account.invited ? "Not signed in yet" : "Enabled";
    var register = account.register;
    var fixing = plantTeams.saving === "fix:" + account.id;
    return '<article class="ep-settings__eng-card" data-engineer-card="' + escape(account.id) + '">' +
      '<header class="ep-settings__eng-card-head">' +
        '<span class="ep-settings__eng-avatar is-large" aria-hidden="true">' +
          escape(initials(account.name)) + '</span>' +
        '<span class="ep-settings__eng-text">' +
          '<strong>' + escape(account.name || "Unnamed") + '</strong>' +
          '<span>' + escape(account.email || "no e-mail") + '</span>' +
        '</span>' +
        '<span class="ep-settings__eng-login is-' +
          loginStatus.toLowerCase().replace(/[^a-z]+/g, "-") + '">' + escape(loginStatus) + '</span>' +
      '</header>' +
      (assigned.length
        ? '<div class="ep-settings__eng-chips">' + assigned.map(function (plant) {
            return '<span class="ep-settings__plant-chip">' + escape(plant.site_code) +
              '<button type="button" data-settings-unassign="' + escape(account.id) +
              '" data-plant-id="' + escape(plant.id) + '" data-immediate="1" aria-label="' +
              escape("Remove " + (account.name || "this engineer") + " from " + plant.site_code) +
              '">\u00d7</button></span>';
          }).join("") + '</div>'
        : '<p class="ep-settings__plant-bare">No plants assigned</p>') +
      '<dl class="ep-settings__eng-details">' +
        '<dt>Mobile</dt><dd>' + (register && register.mobile_no
          ? escape(register.mobile_no)
          : '<button type="button" class="ep-settings__edit-link" data-settings-add-details="' +
            escape(account.id) + '">Add details</button>') + '</dd>' +
        '<dt>Reporting manager</dt><dd>' + (register && register.reporting_manager
          ? escape(register.reporting_manager)
          : '<button type="button" class="ep-settings__edit-link" data-settings-add-details="' +
            escape(account.id) + '">Add details</button>') + '</dd>' +
      '</dl>' +
      (disagree
        // The safety valve. After the sync covers every path this should be rare, but a register
        // edited by hand, or a plant deleted mid-edit, can still leave the two disagreeing --
        // and an operator needs one button for that, not a support ticket.
        ? '<p class="ep-settings__eng-warning" role="status">' +
          'Access and register disagree: access says ' +
          escape(assignedCodes.join(", ") || "no plants") + ', the register lists ' +
          escape(listedCodes.join(", ") || "no plants") + '. ' +
          '<button type="button" class="ep-settings__button ep-settings__button--small" ' +
            'data-settings-fix-register="' + escape(account.id) + '"' +
            (fixing ? " disabled" : "") + '>' + (fixing ? "Fixing\u2026" : "Fix register") +
          '</button></p>'
        : "") +
      renderPlantPicker(account, assigned) +
      '<footer class="ep-settings__plant-card-foot">' +
        '<button type="button" class="ep-settings__button ep-settings__button--small" ' +
          'data-settings-transfer="' + escape(account.id) + '"' +
          (assigned.length ? "" : " disabled") + '>Transfer\u2026</button>' +
      '</footer>' +
    '</article>';
  }

  // ── The panel ──────────────────────────────────────────────────────────────────────────────

  function renderPlantTeams(canAssign) {
    if (!canAssign) return "";
    var body;
    if (!plantTeams.loaded && plantTeams.loading) {
      body = '<p class="ep-settings__empty" role="status">Loading plant assignments\u2026</p>';
    } else if (plantTeams.view === "engineer") {
      var accounts = filteredEngineerAccounts();
      body = '<div class="ep-settings__card-grid">' + (accounts.length
        ? accounts.map(renderEngineerCard).join("")
        : '<p class="ep-settings__empty">' + escape(plantTeams.engineerAccounts.length
            ? "No Site Engineer account matches this search or filter."
            : "No Site Engineer accounts exist yet.") + '</p>') + '</div>';
    } else {
      var shown = filteredPlants();
      body = '<div class="ep-settings__card-grid">' + (shown.length
        ? shown.map(renderPlantCard).join("")
        : '<p class="ep-settings__empty">' + escape(plantTeams.plants.length
            ? "No plant matches this search or filter."
            : "No plants are available to assign.") + '</p>') + '</div>';
    }
    var totalShown = plantTeams.view === "engineer"
      ? [filteredEngineerAccounts().length, plantTeams.engineerAccounts.length]
      : [filteredPlants().length, plantTeams.plants.length];
    return '<section class="ep-settings__panel ep-settings__plant-teams" aria-labelledby="settings-plant-teams-title">' +
      '<div class="ep-settings__panel-intro"><div class="ep-settings__team-title"><div class="ep-settings__team-copy">' +
      '<h2 id="settings-plant-teams-title">Plant &amp; engineer assignments</h2>' +
      '<p>Login access is what decides who covers a plant. The Site Engineer and Security ' +
        'register follows it automatically.</p>' +
      "</div></div></div>" +
      (plantTeams.message ? '<p class="ep-settings__message" role="status">' + escape(plantTeams.message) + "</p>" : "") +
      (plantTeams.error ? '<p class="ep-settings__form-error" role="alert">' + escape(plantTeams.error) + "</p>" : "") +
      renderCoverageStrip() +
      '<div class="ep-settings__toolbar">' +
      '<div class="ep-settings__view-toggle" role="group" aria-label="Choose how to group assignments">' +
        '<button type="button" data-settings-view="plant" aria-pressed="' +
          (plantTeams.view === "plant" ? "true" : "false") + '"' +
          (plantTeams.view === "plant" ? ' class="is-on"' : "") + '>By plant</button>' +
        '<button type="button" data-settings-view="engineer" aria-pressed="' +
          (plantTeams.view === "engineer" ? "true" : "false") + '"' +
          (plantTeams.view === "engineer" ? ' class="is-on"' : "") + '>By engineer</button>' +
      '</div>' +
      '<label class="ep-settings__sr-only" for="settings-plant-team-search">' +
        (plantTeams.view === "engineer" ? "Search engineer name or e-mail" : "Search plant code or name") +
      '</label>' +
      '<input id="settings-plant-team-search" type="search" placeholder="' +
      (plantTeams.view === "engineer" ? "Search engineer name or e-mail" : "Search plant code or name") +
      '" value="' + escape(plantTeams.search) + '" data-settings-filter="plant-team-search" />' +
      '<button type="button" class="ep-settings__button" data-settings-action="refresh-plant-teams"' +
      (plantTeams.loading ? " disabled" : "") + ">Refresh</button></div>" +
      '<p class="ep-settings__result-count" role="status" data-plant-team-result-count>' +
      resultCount(totalShown[0], totalShown[1]) + "</p>" +
      body + "</section>";
  }

  function plantScope(person) {
    if (person.role === "O&M Head" || person.role === "Administration") return "All plants";
    if (person.role === "Viewer") return "No operational access";
    if (person.role === "Assignee") return "All plants";
    var assigned = (person.plants || []).map(function (plant) {
      return plant.site_code + " · " + plant.plant_name;
    });
    return assigned.length ? assigned.join(", ") : "No plants assigned";
  }

  function plantScopeSummary(person) {
    if (person.role === "O&M Head" || person.role === "Administration") return "All plants";
    if (person.role === "Viewer") return "No operational access";
    if (person.role === "Assignee") return "Portfolio-wide";
    var count = (person.plants || []).length;
    return count ? count + (count === 1 ? " plant assigned" : " plants assigned") : "No plants assigned";
  }

  /**
   * The accounts the status filter admits, before the search box and the role filter narrow it.
   *
   * This is what "of N" in the result count is counted against, so the count never claims to be
   * showing 85 of 88 while three of those 88 can never appear. Disabled people are never thrown
   * away, only set aside: the filter puts them back, and the picker in "Remove person" and the
   * handover dialog read `users` directly and still see everyone.
   */
  function statusPool() {
    if (filters.status === "disabled") {
      return users.filter(function (person) { return !person.active; });
    }
    if (filters.status === "all") return users;
    return users.filter(function (person) { return person.active; });
  }

  function disabledCount() {
    return users.filter(function (person) { return !person.active; }).length;
  }

  function filteredUsers() {
    var term = filters.search.trim().toLowerCase();
    return statusPool().filter(function (person) {
      if (filters.role !== "all" && person.role !== filters.role) return false;
      if (!term) return true;
      return [person.name, person.email, person.role, plantScope(person)]
        .join(" ").toLowerCase().indexOf(term) !== -1;
    });
  }

  function filteredPlants() {
    var term = plantTeams.search.trim().toLowerCase();
    return plantTeams.plants.filter(function (plant) {
      if (plantTeams.chip === "no-engineer" && selectedPlantEngineerIds(plant).length) return false;
      if (plantTeams.chip === "unlinked" &&
          !(plant.register || []).some(function (row) { return !row.user_id; })) return false;
      // "engineers with no plant" is a statement about accounts, so in the By plant view it can
      // only narrow to the plants those accounts are on -- which is none of them. Switching view
      // is the honest response, so the chip does that instead of showing an empty grid.
      if (plantTeams.chip === "no-plant") return false;
      if (!term) return true;
      return [plant.site_code, plant.plant_name].join(" ").toLowerCase().indexOf(term) !== -1;
    });
  }

  function filteredEngineerAccounts() {
    var term = plantTeams.search.trim().toLowerCase();
    return plantTeams.engineerAccounts.filter(function (account) {
      if (plantTeams.chip === "no-plant" && (account.plant_count || !account.active)) return false;
      if (plantTeams.chip === "unlinked" && account.register) return false;
      if (plantTeams.chip === "no-engineer") return false;
      if (!term) return true;
      return [account.name, account.email].join(" ").toLowerCase().indexOf(term) !== -1;
    });
  }

  function resultCount(shown, total) {
    return "Showing " + shown + " of " + total;
  }

  /** What the table says when the filters leave nothing, which names the filter responsible. */
  function emptyListNote() {
    if (!users.length) return "No user accounts were found.";
    if (!statusPool().length) {
      return filters.status === "disabled"
        ? "No account is disabled. Everybody here can sign in."
        : "Every account is disabled. Choose \u201cEnabled and disabled\u201d to see them.";
    }
    return filters.status === "enabled" ? "No enabled account matches this search."
      : filters.status === "disabled" ? "No disabled account matches this search."
      : "No accounts match this search.";
  }

  /**
   * The people count under the toolbar, and -- when leavers are being left out -- how many.
   *
   * Saying only "Showing 85 of 85" would quietly hide the fact that anything was left out, so
   * the number of disabled accounts is stated beside it with the one click that shows them.
   */
  function peopleCount(shown) {
    var hidden = filters.status === "enabled" ? disabledCount() : 0;
    return resultCount(shown, statusPool().length) +
      (hidden
        ? " \u00b7 " + hidden + (hidden === 1 ? " disabled account is" : " disabled accounts are") +
          " not shown. " +
          '<button type="button" class="ep-settings__count-link" ' +
          'data-settings-action="show-disabled">Show them</button>'
        : "");
  }

  /**
   * Re-render just this panel, keeping the search box focused and the caret where it was.
   *
   * The old version hid non-matching `<details>` rows in place, which it had to do because
   * re-rendering would have closed every open form. The cards keep their state in `plantTeams`
   * instead, so a re-render is safe -- and it is the only way a view toggle or a coverage filter
   * can change WHICH cards exist rather than only which are hidden.
   */
  function updatePlantTeamVisibility() {
    var search = activeHost.querySelector('[data-settings-filter="plant-team-search"]');
    var caret = search ? search.selectionStart : null;
    render();
    var again = activeHost.querySelector('[data-settings-filter="plant-team-search"]');
    if (again && search) {
      again.focus();
      if (caret !== null) again.setSelectionRange(caret, caret);
    }
  }

  function renderRow(person) {
    var name = person.name || person.email || "Unnamed user";
    var initials = name.split(/\s+/).map(function (part) {
      return part.charAt(0);
    }).join("").slice(0, 2).toUpperCase();
    var role = roleClass(person.role);
    var loginStatus = person.invited ? "Not signed in yet" : "Google account linked";
    var activeStatus = person.active ? "Enabled" : "Disabled";
    var actions = '<button type="button" class="ep-settings__button ep-settings__button--small" ' +
      'data-settings-action="edit-access" data-user-id="' + escape(person.id) + '">Edit role</button>' +
      '<button type="button" class="ep-settings__button ep-settings__button--small" ' +
      'data-settings-action="edit-profile" data-user-id="' + escape(person.id) + '">Edit details</button>';
    if (person.active && (person.role === "Assignee" || person.role === "O&M Head")) {
      actions += '<button type="button" class="ep-settings__button ep-settings__button--small" ' +
        'data-settings-action="edit-equipment" data-user-id="' + escape(person.id) + '">Equipment</button>';
    }
    if (person.active && person.role === "Assignee") {
      actions += '<button type="button" class="ep-settings__button ep-settings__button--small" ' +
        'data-settings-action="edit-pm-responsibility" data-user-id="' + escape(person.id) + '">PM plants (' + (person.pm_plant_ids || []).length + ')</button>';
    }
    if (person.invited && person.active) {
      actions += '<button type="button" class="ep-settings__button ep-settings__button--small" ' +
        'data-settings-action="resend" data-user-id="' + escape(person.id) + '">Resend invite</button>';
    }
    if (!person.is_self) {
      actions += '<button type="button" class="ep-settings__remove" data-settings-action="toggle-active" ' +
        'data-user-id="' + escape(person.id) + '">' + (person.active ? "Disable login" : "Enable login") + "</button>";
    }
    return '<article class="ep-settings__person ep-settings__person--' + role + '">' +
      '<div class="ep-settings__person-cell">' +
        '<span class="ep-settings__avatar" aria-hidden="true">' + escape(initials) + '</span>' +
        '<div class="ep-settings__identity"><strong>' + escape(name) +
          (person.is_self ? ' <span class="ep-settings__you">You</span>' : "") +
          '</strong><span>' + escape(person.email || "No email address") + '</span></div>' +
      '</div>' +
      '<div class="ep-settings__role-cell"><strong class="ep-settings__role-label">' + escape(person.role) +
        '</strong><span>' + escape(plantScopeSummary(person)) + '</span></div>' +
      '<div class="ep-settings__login-status">' + escape(loginStatus) + '</div>' +
      '<div class="ep-settings__status"><span class="ep-settings__status-pill' +
        (person.active ? "" : " is-removed") + '"><i></i>' + escape(activeStatus) + '</span></div>' +
      '<div class="ep-settings__actions">' + actions + '</div>' +
    "</article>";
  }

  function canRemovePeople() {
    return api().can("users.purge");
  }

  function sameText(typed, stored) {
    // The server compares the same way: the words matter, the case and the stray space do not.
    return String(typed || "").trim().toLowerCase() === String(stored || "").trim().toLowerCase();
  }

  function removalTyped() {
    var person = removal.person;
    if (!person) return false;
    return sameText(removal.typedName, person.name) && sameText(removal.typedEmail, person.email) &&
      String(person.name || "").trim() !== "" && String(person.email || "").trim() !== "";
  }

  function closeRemoval() {
    removal.open = false;
    removal.search = "";
    removal.person = null;
    removal.stage = 0;
    removal.loading = false;
    removal.busy = false;
    removal.error = "";
    removal.traces = [];
    removal.registerPlants = [];
    removal.canRemove = false;
    removal.blockedReason = "";
    removal.acknowledged = false;
    removal.typedName = "";
    removal.typedEmail = "";
  }

  /** Open the dialog on its first step: which account is this about? */
  function openRemovalPicker() {
    closeRemoval();
    removal.open = true;
    statusMessage = "";
    render();
    var box = activeHost && activeHost.querySelector("[data-removal-search]");
    if (box) box.focus();
  }

  /** Who the picker offers: everyone but yourself, narrowed by the search box. */
  function removalCandidates() {
    var term = removal.search.trim().toLowerCase();
    return users.filter(function (person) {
      if (person.is_self) return false;
      if (!term) return true;
      return [person.name, person.email, person.role].join(" ").toLowerCase().indexOf(term) !== -1;
    });
  }

  /** Stage 1: settle on this account and ask the server what removing it would mean. */
  function openRemoval(person) {
    var searchWas = removal.search;
    closeRemoval();
    removal.open = true;
    removal.search = searchWas;
    removal.person = person;
    removal.stage = 1;
    removal.loading = true;
    statusMessage = "";
    render();
    api().request("/api/users/" + encodeURIComponent(person.id) + "/removal-check")
      .then(function (body) {
        if (!removal.person || removal.person.id !== person.id) return;
        removal.traces = Array.isArray(body.traces) ? body.traces : [];
        removal.registerPlants = Array.isArray(body.register_plants) ? body.register_plants : [];
        removal.canRemove = !!body.can_remove;
        removal.blockedReason = body.blocked_reason || "";
        // The listing can be minutes old; the server's copy is the one to show.
        if (body.user) removal.person = body.user;
        removal.loading = false;
        render();
      }).catch(function (error) {
        if (!removal.person || removal.person.id !== person.id) return;
        removal.loading = false;
        removal.error = error.message || "Could not check this account.";
        render();
      });
  }

  function submitRemoval() {
    var person = removal.person;
    if (!person || removal.busy || !removal.canRemove || !removal.acknowledged || !removalTyped()) return;
    removal.busy = true;
    removal.error = "";
    render();
    api().request("/api/users/" + encodeURIComponent(person.id), {
      method: "DELETE",
      body: {
        confirm_name: removal.typedName,
        confirm_email: removal.typedEmail,
        understood: removal.acknowledged
      }
    }).then(function (result) {
      statusMessage = (result && result.message) ||
        ((person.name || person.email) + " has been removed from the portal and the database.");
      closeRemoval();
      if (plantTeams.loaded) loadPlantTeams(true);
      return loadUsers();
    }).catch(function (error) {
      removal.busy = false;
      removal.error = error.message || "Could not remove this account.";
      render();
    });
  }

  function removalTraceList() {
    if (removal.loading) return '<p class="ep-settings__removal-note">Checking what this account holds…</p>';
    if (!removal.traces.length) {
      return '<p class="ep-settings__removal-ok">Nothing is recorded in this account\u2019s name. ' +
        'It has filed, approved and edited nothing.</p>';
    }
    return '<p class="ep-settings__removal-note">The portal still holds work in this account\u2019s name:</p>' +
      '<ul class="ep-settings__removal-traces">' + removal.traces.map(function (trace) {
        return '<li><strong>' + escape(String(trace.count)) + '</strong> ' + escape(trace.label) + '</li>';
      }).join("") + '</ul>';
  }

  function removalPicker() {
    var list = removalCandidates();
    return '<p class="ep-settings__removal-note">Choose the account to remove. This is for a login ' +
        'created by mistake \u2014 to take someone\u2019s access away and keep their records, close ' +
        'this and use <em>Disable login</em> on their row instead.</p>' +
      '<label class="ep-settings__sr-only" for="settings-removal-search">Search the accounts</label>' +
      '<input id="settings-removal-search" type="search" placeholder="Search name, email or role" ' +
        'autocomplete="off" value="' + escape(removal.search) + '" data-removal-search />' +
      '<p class="ep-settings__removal-note" role="status">' +
        resultCount(list.length, users.length) + '</p>' +
      (list.length
        ? '<div class="ep-settings__removal-picks">' + list.map(function (person) {
            return '<button type="button" class="ep-settings__removal-pick" ' +
              'data-settings-action="removal-pick" data-user-id="' + escape(person.id) + '">' +
              '<strong>' + escape(person.name || "Unnamed user") + '</strong>' +
              '<span>' + escape(person.email || "No email address") + ' · ' +
                escape(person.role || "") + ' · ' + (person.active ? "Enabled" : "Disabled") +
              '</span></button>';
          }).join("") + '</div>'
        : '<p class="ep-settings__removal-note">No account matches that search.</p>');
  }

  function removalStageOne() {
    var person = removal.person;
    var register = removal.registerPlants.map(function (row) { return row.site_code; });
    return '<div class="ep-settings__removal-identity">' +
        '<p><span>Name</span><strong>' + escape(person.name || "No name") + '</strong></p>' +
        '<p><span>Email</span><strong>' + escape(person.email || "No email address") + '</strong></p>' +
        '<p><span>Role</span><strong>' + escape(person.role || "") + '</strong></p>' +
        '<p><span>Login</span><strong>' + (person.invited ? "Not signed in yet" : "Google account linked") +
          ' · ' + (person.active ? "Enabled" : "Disabled") + '</strong></p>' +
      '</div>' +
      (register.length
        ? '<p class="ep-settings__removal-note">Listed on the Site Engineer register at ' +
          escape(register.join(", ")) + '. Removing the account takes those entries off too.</p>'
        : "") +
      removalTraceList() +
      (removal.blockedReason
        ? '<p class="ep-settings__removal-blocked" role="alert">' + escape(removal.blockedReason) + '</p>'
        : "");
  }

  function removalStageTwo() {
    var person = removal.person;
    return '<p class="ep-settings__removal-note">Removing <strong>' +
        escape(person.name || person.email || "this account") + '</strong> does all of this at once:</p>' +
      '<ul class="ep-settings__removal-consequences">' +
        '<li>The account row is deleted from the database. It is not disabled or hidden \u2014 it is gone.</li>' +
        '<li>Their plant assignments, notifications, notification settings and equipment ' +
          'responsibility go with it.</li>' +
        '<li>They are taken off every plant\u2019s Site Engineer register.</li>' +
        '<li>They lose access immediately and cannot sign in again. Inviting them back creates ' +
          'a new, separate account.</li>' +
        '<li><strong>This cannot be undone from the portal.</strong> To keep someone\u2019s history ' +
          'and only take their access away, close this and use <em>Disable login</em> instead.</li>' +
      '</ul>' +
      '<label class="ep-settings__removal-ack"><input type="checkbox" data-removal-field="ack"' +
        (removal.acknowledged ? " checked" : "") + ' /> I understand this deletes the account and ' +
        'cannot be undone.</label>';
  }

  function removalStageThree() {
    var person = removal.person;
    var nameOk = sameText(removal.typedName, person.name);
    var emailOk = sameText(removal.typedEmail, person.email);
    return '<p class="ep-settings__removal-note">Last step. Type this account\u2019s name and email ' +
        'address to confirm you are removing the right person.</p>' +
      '<label class="ep-settings__removal-type">Name<br /><span>' + escape(person.name || "") + '</span>' +
        '<input type="text" autocomplete="off" spellcheck="false" maxlength="255" ' +
        'aria-label="Retype the name" value="' + escape(removal.typedName) + '" ' +
        'data-removal-field="name" /></label>' +
      '<label class="ep-settings__removal-type">Email<br /><span>' + escape(person.email || "") + '</span>' +
        '<input type="text" autocomplete="off" spellcheck="false" maxlength="240" ' +
        'aria-label="Retype the email address" value="' + escape(removal.typedEmail) + '" ' +
        'data-removal-field="email" /></label>' +
      '<p class="ep-settings__removal-note" role="status">' +
        (removalTyped() ? "Both match. The button below removes the account."
          : (nameOk ? "" : "The name does not match yet. ") + (emailOk ? "" : "The email does not match yet.")) +
      '</p>';
  }

  function renderRemovalDialog() {
    if (!removal.open) return "";
    var stage = removal.person ? removal.stage : 0;
    var body = stage === 0 ? removalPicker()
      : stage === 1 ? removalStageOne()
      : stage === 2 ? removalStageTwo() : removalStageThree();
    var next = "";
    if (stage === 0) {
      // Nothing to move on to: picking someone is what moves on.
      next = "";
    } else if (stage === 1) {
      next = '<button type="button" class="ep-settings__button ep-settings__button--primary" ' +
        'data-settings-action="removal-next"' +
        (removal.loading || !removal.canRemove ? " disabled" : "") + '>Yes, this is the account</button>';
    } else if (stage === 2) {
      next = '<button type="button" class="ep-settings__button ep-settings__button--primary" ' +
        'data-settings-action="removal-next"' + (removal.acknowledged ? "" : " disabled") +
        '>I understand, continue</button>';
    } else {
      next = '<button type="button" class="ep-settings__danger ep-settings__danger--confirm" ' +
        'data-settings-action="removal-confirm"' +
        (removalTyped() && !removal.busy ? "" : " disabled") + '>' +
        (removal.busy ? "Removing…" : "Remove permanently") + '</button>';
    }
    return '<div class="ep-settings__modal ep-settings__modal--removal" data-removal-dialog>' +
      '<button class="ep-settings__backdrop" type="button" data-settings-action="removal-close" ' +
        'aria-label="Close dialog"></button>' +
      '<section class="ep-settings__dialog ep-settings__dialog--removal" role="dialog" aria-modal="true" ' +
        'aria-labelledby="settings-removal-title">' +
        '<header><div><p>Remove person' +
          (stage ? ' · Step ' + stage + ' of 3' : ' · Choose the person') + '</p>' +
          '<h2 id="settings-removal-title">' +
          (stage === 0 ? "Which account?" : stage === 1 ? "Check the account"
            : stage === 2 ? "What this does" : "Confirm the removal") +
          '</h2></div>' +
          '<button type="button" class="ep-settings__icon-close" data-settings-action="removal-close" ' +
            'aria-label="Close">×</button></header>' +
        '<div class="ep-settings__removal-body">' + body +
          (removal.error ? '<p class="ep-settings__removal-blocked" role="alert">' +
            escape(removal.error) + '</p>' : "") +
        '</div>' +
        '<footer>' +
          (stage >= 1
            ? '<button type="button" class="ep-settings__button" data-settings-action="removal-back">Back</button>'
            : "") +
          '<button type="button" class="ep-settings__button" data-settings-action="removal-close">Cancel</button>' +
          next +
        '</footer>' +
      '</section>' +
    '</div>';
  }

  function assigneeAccounts() {
    return users.filter(function (person) { return person.role === "Assignee"; });
  }

  function handoverPerson(id) {
    return users.find(function (person) { return person.id === id; });
  }

  function handoverScopeList() {
    return HANDOVER_SCOPES.filter(function (row) { return handover.scopes[row[0]]; })
      .map(function (row) { return row[0]; });
  }

  function handoverReady() {
    return !!(handover.fromId && handover.toId && handover.fromId !== handover.toId &&
      handoverScopeList().length);
  }

  /** Any change to who or what invalidates the preview on screen. */
  function handoverChanged() {
    handover.report = null;
    handover.error = "";
  }

  function closeHandover() {
    handover.open = false;
    handover.fromId = "";
    handover.toId = "";
    handover.loading = false;
    handover.busy = false;
    handover.error = "";
    handover.report = null;
    HANDOVER_SCOPES.forEach(function (row) { handover.scopes[row[0]] = true; });
  }

  function runHandover(apply) {
    if (!handoverReady() || handover.loading || handover.busy) return;
    if (apply && (!handover.report || !handover.report.total_moves)) return;
    if (apply) handover.busy = true; else handover.loading = true;
    handover.error = "";
    render();
    api().request("/api/responsibility-handover/" + (apply ? "apply" : "preview"), {
      method: "POST",
      body: {from_user_id: handover.fromId, to_user_id: handover.toId, scopes: handoverScopeList()}
    }).then(function (result) {
      handover.loading = false;
      handover.busy = false;
      if (!apply) {
        handover.report = result;
        render();
        return;
      }
      statusMessage = result.total_moves
        ? result.total_moves + " responsibilit" + (result.total_moves === 1 ? "y" : "ies") +
          " moved from " + (result.from.name || "them") + " to " + (result.to.name || "them") +
          (result.total_skipped ? ", " + result.total_skipped + " left as they were." : ".")
        : "There was nothing to hand over.";
      closeHandover();
      return loadUsers();
    }).catch(function (error) {
      handover.loading = false;
      handover.busy = false;
      handover.error = error.message || "The handover could not be " + (apply ? "completed" : "checked") + ".";
      render();
    });
  }

  function handoverPicker(side, chosen, people, label, help) {
    return '<label class="ep-settings__handover-pick">' + escape(label) +
      '<select data-handover-pick="' + side + '">' +
        '<option value="">Choose a person</option>' +
        people.map(function (person) {
          return '<option value="' + escape(person.id) + '"' +
            (person.id === chosen ? " selected" : "") + '>' +
            escape((person.name || person.email || "Unnamed") +
              (person.active ? "" : " · login disabled")) + '</option>';
        }).join("") +
      '</select><span>' + escape(help) + '</span></label>';
  }

  function handoverGroup(group) {
    var detail = group.items.map(function (item) {
      return '<li>' + escape(item.what) +
        (item.detail ? ' <span>' + escape(item.detail) + '</span>' : "") + '</li>';
    }).join("") + (group.more
      ? '<li class="ep-settings__handover-more">and ' + group.more + ' more</li>' : "");
    var skipped = group.skips.map(function (item) {
      return '<li>' + escape(item.what) + ' <span>' + escape(item.reason) + '</span></li>';
    }).join("");
    return '<section class="ep-settings__handover-group">' +
      '<h4>' + escape(group.label) +
        '<span class="ep-settings__handover-count">' + group.moves + ' moving' +
        (group.skipped ? ' · ' + group.skipped + ' left alone' : "") + '</span></h4>' +
      (detail ? '<ul class="ep-settings__handover-items">' + detail + '</ul>' : "") +
      (skipped ? '<ul class="ep-settings__handover-skips">' + skipped + '</ul>' : "") +
      (!detail && !skipped ? '<p class="ep-settings__handover-note">Nothing of this kind.</p>' : "") +
    '</section>';
  }

  function handoverPreview() {
    if (handover.loading) {
      return '<p class="ep-settings__handover-note" role="status">Checking what would move…</p>';
    }
    if (!handover.report) {
      return '<p class="ep-settings__handover-note">Choose both people and what to move, then ' +
        'check. Nothing changes until the result below is confirmed.</p>';
    }
    var report = handover.report;
    return '<div class="ep-settings__handover-result">' +
      '<p class="ep-settings__handover-headline"' + (report.total_moves ? "" : ' role="status"') + '>' +
        (report.total_moves
          ? '<strong>' + report.total_moves + '</strong> would move to ' +
            escape(report.to.name || "them") +
            (report.total_skipped ? ', <strong>' + report.total_skipped +
              '</strong> would be left exactly as they are.' : '.')
          : 'Nothing to hand over: ' + escape(report.from.name || "they") +
            ' holds none of the selected responsibilities.') +
      '</p>' +
      report.groups.map(handoverGroup).join("") +
    '</div>';
  }

  function renderHandoverDialog() {
    if (!handover.open) return "";
    var people = assigneeAccounts();
    var leaving = people.filter(function (p) { return p.id !== handover.toId; });
    // Only somebody who can still sign in can be given the work.
    var taking = people.filter(function (p) { return p.active && p.id !== handover.fromId; });
    var ready = handoverReady();
    var canApply = !!(handover.report && handover.report.total_moves && !handover.busy);
    return '<div class="ep-settings__modal ep-settings__modal--handover" data-handover-dialog>' +
      '<button class="ep-settings__backdrop" type="button" data-settings-action="handover-close" ' +
        'aria-label="Close dialog"></button>' +
      '<section class="ep-settings__dialog ep-settings__dialog--handover" role="dialog" ' +
        'aria-modal="true" aria-labelledby="settings-handover-title">' +
        '<header><div><p>Login access</p>' +
          '<h2 id="settings-handover-title">Hand over responsibilities</h2></div>' +
          '<button type="button" class="ep-settings__icon-close" data-settings-action="handover-close" ' +
            'aria-label="Close">×</button></header>' +
        '<div class="ep-settings__handover-body">' +
          '<p class="ep-settings__handover-note">Move everything one Assignee answers for to ' +
            'another in one step. Finished work keeps the name of whoever did it, and neither ' +
            'login is changed.</p>' +
          (people.length < 2
            ? '<p class="ep-settings__removal-blocked" role="alert">This needs at least two ' +
              'Assignees. Change someone\u2019s role first.</p>'
            : '<div class="ep-settings__handover-people">' +
                handoverPicker("from", handover.fromId, leaving, "Currently held by",
                  "The person leaving, or handing work on.") +
                handoverPicker("to", handover.toId, taking, "Hand over to",
                  "Must be an Assignee who can still sign in.") +
              '</div>' +
              '<fieldset class="ep-settings__handover-scopes">' +
                '<legend>What to move</legend>' +
                HANDOVER_SCOPES.map(function (row) {
                  return '<label><input type="checkbox" data-handover-scope="' + escape(row[0]) + '"' +
                    (handover.scopes[row[0]] ? " checked" : "") + ' /><span><strong>' +
                    escape(row[1]) + '</strong>' + escape(row[2]) + '</span></label>';
                }).join("") +
              '</fieldset>' +
              handoverPreview()) +
          (handover.error
            ? '<p class="ep-settings__removal-blocked" role="alert">' + escape(handover.error) + '</p>'
            : "") +
        '</div>' +
        '<footer>' +
          '<button type="button" class="ep-settings__button" data-settings-action="handover-close">Cancel</button>' +
          '<button type="button" class="ep-settings__button" data-settings-action="handover-check"' +
            (ready && !handover.loading && !handover.busy ? "" : " disabled") + '>' +
            (handover.loading ? "Checking…" : "Check what would move") + '</button>' +
          '<button type="button" class="ep-settings__button ep-settings__button--primary" ' +
            'data-settings-action="handover-apply"' + (canApply ? "" : " disabled") + '>' +
            (handover.busy ? "Handing over…"
              : handover.report && handover.report.total_moves
                ? "Hand over " + handover.report.total_moves
                : "Hand over") + '</button>' +
        '</footer>' +
      '</section>' +
    '</div>';
  }

  function formatBytes(value) {
    var bytes = Math.max(0, Number(value) || 0);
    if (bytes >= 1000000000) return (bytes / 1000000000).toFixed(2) + " GB";
    if (bytes >= 1000000) return (bytes / 1000000).toFixed(1) + " MB";
    return bytes.toLocaleString("en-IN") + " B";
  }

  function renderStorageCard(canManage) {
    // The retention window belongs to the O&M Head; clearing photos is also the Assignee's and
    // Administration's job, so the section is drawn for them with the window controls left out.
    var canClear = canClearPhotoStorage();
    if (!canManage && !canClear) return "";
    var usage = storageUsage;
    // These three only matter for an instant before the real reading arrives from the server
    // (below, "usage &&" already handles the loading state): they are a reasonable guess at
    // today's plan, not a second place that has to be kept in step with it.
    var capacity = usage ? Number(usage.capacity_bytes) : 100000000000;
    var used = usage ? Number(usage.used_bytes) : 0;
    var warn = usage ? Number(usage.warn_bytes) : 80000000000;
    var block = usage ? Number(usage.block_bytes) : 95000000000;
    var usedPercent = Math.min(100, Math.max(0, used / capacity * 100));
    var warnPercent = Math.min(100, Math.max(0, warn / capacity * 100));
    var blockPercent = Math.min(100, Math.max(0, block / capacity * 100));
    return '<section class="ep-settings__storage" aria-labelledby="settings-photo-storage-title">' +
      '<header><div><h2 id="settings-photo-storage-title">Photo storage</h2>' +
        '<p>Private Supabase Storage usage. Thumbnails and photo records are retained after originals are purged.</p></div>' +
        '<div><button type="button" class="ep-settings__button" data-settings-action="refresh-storage"' +
          (storageLoading ? " disabled" : "") + '>Refresh</button>' +
          (canManage
            ? '<button type="button" class="ep-settings__button" data-settings-action="purge-originals"' +
              (storageLoading ? " disabled" : "") + '>Preview saved policy</button>'
            : "") + '</div></header>' +
      (storageLoading && !usage
        ? '<p class="ep-settings__storage-status" role="status">Reading bucket usage…</p>'
        : storageError
          ? '<p class="ep-settings__storage-error" role="alert">' + escape(storageError) + '</p>'
          : usage && usage.configured === false
            ? '<p class="ep-settings__storage-status" role="status">Supabase Storage is not configured on this environment.</p>'
          : usage
            ? '<div class="ep-settings__storage-meter" role="meter" aria-label="Photo storage used" aria-valuemin="0" aria-valuemax="' +
              capacity + '" aria-valuenow="' + used + '">' +
                '<span class="ep-settings__storage-fill" style="width:' + usedPercent + '%"></span>' +
                '<i class="is-warn" style="left:' + warnPercent + '%" aria-hidden="true"></i>' +
                '<i class="is-block" style="left:' + blockPercent + '%" aria-hidden="true"></i>' +
              '</div><div class="ep-settings__storage-legend"><strong>' + formatBytes(used) +
                ' / ' + formatBytes(capacity) + ' used</strong><span>Warn ' + formatBytes(warn) + '</span><span>Block ' +
                formatBytes(block) + '</span></div>' +
              // The same figure in one glance, large enough to read from the field.
              '<p class="ep-settings__storage-headline"><strong>' + formatBytes(used) + '</strong>' +
                '<span>of ' + formatBytes(capacity) + ' used · ' +
                formatBytes(Math.max(0, capacity - used)) + ' free</span></p>'
            : '<p class="ep-settings__storage-status" role="status">Storage usage is not available yet.</p>') +
      (storageMessage ? '<p class="ep-settings__storage-status" role="status">' + escape(storageMessage) + '</p>' : "") +
      (canManage ? renderRetention() : "") +
      (canClear ? renderClearPanel() : "") +
      '</section>';
  }

  function retentionScope(prefix, category, plantId, info) {
    var modules = [["", "All modules"], ["pm", "Preventive maintenance"], ["washing", "Module cleaning"],
      ["issue", "Site issues"], ["inventory", "Inventory"], ["safety", "Safety"], ["other", "Other"]];
    var plants = [["", "All plants"]].concat((info.plants || []).map(function (p) { return [p.id, p.label]; }));
    function options(items, selected) {
      return items.map(function (item) { return '<option value="' + escape(item[0]) + '"' +
        (item[0] === selected ? ' selected' : '') + '>' + escape(item[1]) + '</option>'; }).join("");
    }
    return '<div class="ep-settings__retention-controls ep-settings__retention-scope">' +
      '<label>Module<select data-retention-field="' + (prefix ? "purgeCategory" : "category") + '">' + options(modules, category) + '</select></label>' +
      '<label>Plant<select data-retention-field="' + (prefix ? "purgePlantId" : "plantId") + '">' + options(plants, plantId) + '</select></label></div>';
  }

  /** The retention window and the on-demand sweep, inside the Photo storage card. */
  function renderRetention() {
    var info = retention.settings;
    if (!info) {
      return '<div class="ep-settings__retention"><p class="ep-settings__storage-status" role="status">' +
        (retention.loaded ? "Retention settings are not available." : "Reading the retention window…") + "</p></div>";
    }
    var days = retention.days == null ? info.days : retention.days;
    var purgeDays = retention.purgeDays == null ? info.days : retention.purgeDays;
    var preview = retention.preview;
    return '<div class="ep-settings__retention">' +
      '<div class="ep-settings__retention-row">' +
        '<label for="settings-retention-days">Keep full-size originals for</label>' +
        '<div class="ep-settings__retention-controls">' +
          '<input id="settings-retention-days" type="number" inputmode="numeric" min="' + info.min_days +
            '" max="' + info.max_days + '" step="1" value="' + escape(days) + '" data-settings-retention-days />' +
          '<span class="ep-settings__retention-unit">days</span>' +
          '<button type="button" class="ep-settings__button ep-settings__button--primary"' +
            (retention.saving ? " disabled" : "") + ' data-settings-action="save-retention">' +
            (retention.saving ? "Saving…" : "Save window") + "</button>" +
        "</div>" +
      "</div>" +
      retentionScope("", retention.category, retention.plantId, info) +
      '<label class="ep-settings__retention-note"><input type="checkbox" data-retention-field="automatic"' +
        (retention.automatic ? ' checked' : '') + '> Enable automatic cleanup (daily while server is running)</label>' +
      '<p class="ep-settings__retention-note">In force: <strong>' + escape(info.days) + ' days</strong> · ' + (info.automatic ? "Automatic enabled" : "Automatic disabled") + " · " + escape(info.category || "All modules") + " · " + escape(((info.plants || []).find(function (p) { return p.id === info.plant_id; }) || {}).label || (info.plant_id ? "Selected plant (unavailable)" : "All plants")) + " · " +
        (info.source === "portal"
          ? "set in the portal" + (info.updated_by ? " by " + escape(info.updated_by) : "") +
            (info.updated_at ? " on " + escape(new Date(info.updated_at).toLocaleDateString("en-IN")) : "")
          : "the deployment default (" + escape(info.default_days) + " days)") + "</p>" +
      '<div class="ep-settings__retention-row">' +
        '<label for="settings-purge-days">Clear space now' +
          '<span>Deletes originals older than this many days, ahead of the standing window.</span></label>' +
        '<div class="ep-settings__retention-controls">' +
          '<input id="settings-purge-days" type="number" inputmode="numeric" min="' + info.min_purge_days +
            '" max="' + info.max_days + '" step="1" value="' + escape(purgeDays) + '" data-settings-purge-days />' +
          '<span class="ep-settings__retention-unit">days</span>' +
          '<button type="button" class="ep-settings__button"' + (storageLoading ? " disabled" : "") +
            ' data-settings-action="preview-purge">Check what this removes</button>' +
          (preview && preview.photos
            ? '<button type="button" class="ep-settings__remove" data-settings-action="purge-older">Delete ' +
              escape(preview.photos) + ' original' + (preview.photos === 1 ? "" : "s") + "</button>"
            : "") +
        "</div>" +
      "</div>" +
      retentionScope("purge", retention.purgeCategory, retention.purgePlantId, info) +
      (preview
        ? '<p class="ep-settings__retention-note" role="status">' + (preview.photos
          ? escape(preview.photos) + " original" + (preview.photos === 1 ? "" : "s") + " older than " +
            escape(preview.retention_days) + " days · " + formatBytes(preview.bytes_reclaimed) +
            " would be reclaimed. Thumbnails and photo records are kept." +
            (preview.more_remaining ? " More remain after this run." : "")
          : "Nothing is older than " + escape(preview.retention_days) + " days.") + "</p>"
        : "") +
      "</div>";
  }

  // The record types a photo can belong to, as an operator names them.
  var CLEAR_RECORD_TYPES = [["", "All record types"], ["pm", "Preventive maintenance"],
    ["washing", "Module cleaning"], ["issue", "Site issue"], ["inventory", "Inventory"],
    ["unlinked", "Unlinked"]];
  var CLEAR_TYPE_LABELS = {pm: "Preventive maintenance", washing: "Module cleaning",
    issue: "Site issue", inventory: "Inventory", unlinked: "Unlinked"};

  function clearRangeChosen() {
    return !!(clearPanel.from && clearPanel.to);
  }

  /** The dry-run summary, in the words the person needs: how many, how big, how spread out. */
  function clearSummaryLine(preview) {
    var plants = (preview.by_plant || []).length;
    return preview.photos.toLocaleString("en-IN") + " photo" + (preview.photos === 1 ? "" : "s") +
      " · " + formatBytes(preview.bytes) + " · across " + plants + " plant" + (plants === 1 ? "" : "s");
  }

  function clearPlantBreakdown(preview) {
    var rows = preview.by_plant || [];
    if (!rows.length) return "";
    return '<ul class="ep-settings__clear-breakdown">' + rows.map(function (row) {
      return '<li><span>' + escape(row.site_code) + ' — ' + escape(row.plant_name) + '</span>' +
        '<strong>' + row.photos.toLocaleString("en-IN") + ' · ' + formatBytes(row.bytes) + '</strong></li>';
    }).join("") + "</ul>";
  }

  /**
   * "Clear photos by date" — pick a range, see exactly what it holds, then choose how much of it
   * to lose. The two actions are deliberately not interchangeable: one frees bytes, the other
   * destroys evidence, and only the second asks the person to type the count back.
   */
  function renderClearPanel() {
    var preview = clearPanel.preview;
    var purge = clearPanel.purgePreview;
    var ready = clearRangeChosen();
    var busy = clearPanel.checking || !!clearPanel.running;
    var typed = String(clearPanel.confirmCount || "").replace(/[\s,]/g, "");
    var confirmed = !!preview && preview.photos > 0 && typed === String(preview.photos);
    var plantOptions = [["", "All plants"]].concat(clearPanel.plants.map(function (p) {
      return [p.id, (p.code ? p.code + " — " : "") + p.name];
    }));
    function options(items, selected) {
      return items.map(function (item) {
        return '<option value="' + escape(item[0]) + '"' +
          (item[0] === selected ? " selected" : "") + ">" + escape(item[1]) + "</option>";
      }).join("");
    }
    return '<div class="ep-settings__clear" data-settings-clear>' +
      '<h3>Clear photos by date</h3>' +
      '<div class="ep-settings__clear-filters">' +
        '<label for="settings-clear-from">From<input id="settings-clear-from" type="date" ' +
          'value="' + escape(clearPanel.from) + '" data-clear-field="from" /></label>' +
        '<label for="settings-clear-to">To<input id="settings-clear-to" type="date" ' +
          'value="' + escape(clearPanel.to) + '" data-clear-field="to" /></label>' +
        '<label for="settings-clear-plant">Plant<select id="settings-clear-plant" data-clear-field="plantId">' +
          options(plantOptions, clearPanel.plantId) + '</select></label>' +
        '<label for="settings-clear-type">Record type<select id="settings-clear-type" data-clear-field="linkType">' +
          options(CLEAR_RECORD_TYPES, clearPanel.linkType) + '</select></label>' +
      '</div>' +
      '<div class="ep-settings__clear-actions">' +
        '<button type="button" class="ep-settings__button ep-settings__button--primary" ' +
          'data-settings-action="clear-check"' + (!ready || busy ? " disabled" : "") + '>' +
          (clearPanel.checking ? "Checking…" : "Check") + '</button>' +
        (ready ? "" : '<span class="ep-settings__clear-hint">Choose a from and a to date first.</span>') +
      '</div>' +
      (clearPanel.error ? '<p class="ep-settings__storage-error" role="alert">' + escape(clearPanel.error) + '</p>' : "") +
      (clearPanel.message ? '<p class="ep-settings__clear-done" role="status">' + escape(clearPanel.message) + '</p>' : "") +
      (preview
        ? '<div class="ep-settings__clear-result" role="status">' +
            '<p class="ep-settings__clear-headline">' + escape(clearSummaryLine(preview)) + '</p>' +
            (preview.photos
              ? '<p class="ep-settings__clear-range">Captured ' + escape(preview.from_date) + ' to ' +
                  escape(preview.to_date) + ' (both days included)' +
                  (clearPanel.linkType ? ' · ' + escape(CLEAR_TYPE_LABELS[clearPanel.linkType] || "") : "") + '.' +
                  (clearPanel.linkType ? "" : ' Site issue and module cleaning photos are left out ' +
                    'unless you choose that record type.') +
                  (preview.truncated ? ' This is the most one run handles — run it again afterwards ' +
                    'to clear the rest.' : "") + '</p>' +
                clearPlantBreakdown(preview)
              : '<p class="ep-settings__clear-range">Nothing in this range matches those filters.</p>') +
          '</div>' +
          (preview.photos ? renderClearChoices(preview, purge, confirmed, typed, busy) : "")
        : "") +
      '</div>';
  }

  /** The two actions, described by what survives them. */
  function renderClearChoices(preview, purge, confirmed, typed, busy) {
    var purgeCount = purge ? Number(purge.photos || 0) : null;
    return '<div class="ep-settings__clear-choices">' +
      '<div class="ep-settings__clear-choice">' +
        '<h4>Free up space</h4>' +
        '<p>Deletes the full-size original and keeps the thumbnail. The photo, its record and its ' +
          'audit trail all survive — only full resolution is lost.</p>' +
        (clearPanel.purgeNote
          ? '<p class="ep-settings__clear-hint">' + escape(clearPanel.purgeNote) + '</p>'
          : purgeCount
            ? '<p class="ep-settings__clear-hint">' + purgeCount.toLocaleString("en-IN") +
              ' original' + (purgeCount === 1 ? "" : "s") + ' · ' + formatBytes(purge.bytes_reclaimed) +
              ' would be reclaimed.</p>'
            : '<p class="ep-settings__clear-hint">No full-size originals are left to reclaim in this range.</p>') +
        '<button type="button" class="ep-settings__button" data-settings-action="clear-purge"' +
          (!purgeCount || busy ? " disabled" : "") + '>' +
          (clearPanel.running === "purge" ? "Freeing space…" : "Free up space") + '</button>' +
      '</div>' +
      '<div class="ep-settings__clear-choice is-destructive">' +
        '<h4>Delete permanently</h4>' +
        '<p>Removes the photos entirely. They will disappear from the records they are attached to ' +
          'and cannot be recovered. Every deletion is recorded in the audit log.</p>' +
        '<label class="ep-settings__clear-confirm" for="settings-clear-confirm">' +
          'Type <strong>' + preview.photos + '</strong> to confirm' +
          '<input id="settings-clear-confirm" type="text" inputmode="numeric" autocomplete="off" ' +
            'value="' + escape(clearPanel.confirmCount) + '" data-clear-field="confirmCount" ' +
            'aria-describedby="settings-clear-confirm-help" /></label>' +
        '<p id="settings-clear-confirm-help" class="ep-settings__clear-hint">' +
          (typed && !confirmed ? "That does not match " + preview.photos + " yet."
            : "The count comes from the check you just ran.") + '</p>' +
        '<button type="button" class="ep-settings__remove" data-settings-action="clear-delete"' +
          (!confirmed || busy ? " disabled" : "") + '>' +
          (clearPanel.running === "delete"
            ? "Deleting…"
            : "Delete " + preview.photos.toLocaleString("en-IN") + " photo" +
              (preview.photos === 1 ? "" : "s") + " permanently") + '</button>' +
      '</div>' +
    '</div>';
  }

  function render() {
    if (!activeHost) return;
    var canManage = api().can("users.manage");
    var canAssign = api().can("plants.assign");
    var existingModal = activeHost.querySelector("[data-settings-modal]");
    var list = filteredUsers();
    var teamAccess = canManage
      ? '<section class="ep-settings__panel ep-settings__team" aria-labelledby="settings-team-title">' +
        '<div class="ep-settings__panel-intro ep-settings__team-intro"><div class="ep-settings__team-title"><div class="ep-settings__team-copy"><h2 id="settings-team-title">Team &amp; access</h2>' +
          '</div>' +
          '<div class="ep-settings__team-launchers">' +
            '<button type="button" class="ep-settings__button ep-settings__button--primary ep-settings__routing-launch" data-settings-action="open-issue-routing" aria-haspopup="dialog">Site Issue Responsibility</button>' +
            // Below it, because it is the same subject read the other way round: that button
            // sets who answers for what, this one moves all of it to somebody else at once.
            '<button type="button" class="ep-settings__button ep-settings__routing-launch" data-settings-action="open-handover" aria-haspopup="dialog">Hand over responsibilities</button>' +
          '</div></div></div>' +
        renderRoleChips() +
        '<div class="ep-settings__toolbar">' +
          '<label class="ep-settings__sr-only" for="settings-search">Search name, email or plant</label>' +
          '<input id="settings-search" type="search" placeholder="Search name, email or plant" value="' + escape(filters.search) + '" data-settings-filter="search" />' +
          '<label class="ep-settings__sr-only" for="settings-role-filter">Filter by role</label>' +
          '<select id="settings-role-filter" data-settings-filter="role"><option value="all"' + (filters.role === "all" ? " selected" : "") + '>All roles</option>' +
            renderRoleOptions(filters.role === "all" ? "" : filters.role) + '</select>' +
          '<label class="ep-settings__sr-only" for="settings-status-filter">Filter by account status</label>' +
          '<select id="settings-status-filter" data-settings-filter="status">' +
            STATUS_FILTERS.map(function (option) {
              return '<option value="' + option[0] + '"' +
                (filters.status === option[0] ? " selected" : "") + '>' +
                escape(option[1]) + '</option>';
            }).join("") + '</select>' +
          '<button type="button" class="ep-settings__button" data-settings-action="refresh">Refresh</button>' +
          '<button type="button" class="ep-settings__button ep-settings__button--primary" data-settings-action="invite">+ Invite person</button>' +
          // Deleting an account is rare and nothing can undo it, so it is one button next to
          // Invite rather than a red button on all 88 rows. The person is chosen inside it.
          (canRemovePeople()
            ? '<button type="button" class="ep-settings__danger" data-settings-action="remove-person">Remove person</button>'
            : "") +
        '</div>' +
        '<p class="ep-settings__result-count" role="status">' + peopleCount(list.length) + '</p>' +
        (statusMessage ? '<p class="ep-settings__message" role="status">' + escape(statusMessage) + '</p>' : "") +
        (loading
          ? '<p class="ep-settings__empty" role="status">Loading real user accounts…</p>'
          : '<div class="ep-settings__table" role="table" aria-label="Login access accounts">' +
            '<div class="ep-settings__table-head" role="row">' +
              '<span role="columnheader">Person</span><span role="columnheader">Access summary</span>' +
              '<span role="columnheader">Login</span><span role="columnheader">Account</span><span role="columnheader">Actions</span>' +
            '</div>' +
            (list.length
              ? list.map(renderRow).join("")
              : '<p class="ep-settings__empty">' + escape(emptyListNote()) + '</p>') +
          '</div>') +
        '<p class="ep-settings__footnote">Sign-in is Google, through Supabase Auth. This page manages Solar91 access: adding a person here is what grants it. No sign-in credentials are shown or stored by Solar91.</p>' +
      '</section>'
      : "";
    var pageHTML = '<div class="ep-settings">' +
      '<header class="ep-settings__page-head"><div><h1>' + (canManage ? "Login access" : "Plant &amp; engineer assignments") + '</h1>' +
        '<p>' + (canManage
          ? "Manage who can sign in with Google, account status, roles, and plant access."
          : "Manage Supervisor and Site Engineer assignments without access to invitations or general role changes.") +
        '</p></div>' + (canManage ? '<span class="ep-settings__access-badge"><i></i>Google sign-in</span>' : "") + '</header>' +
      teamAccess +
      renderPlantTeams(canAssign) +
      renderEquipmentPanel(canManage) +
      renderStorageCard(canManage) +
      // Part of the page, not appended afterwards, so typing into stage 3 can re-render freely.
      renderRemovalDialog() +
      renderHandoverDialog() +
    "</div>";
    // Keep the native routing dialog mounted during async refreshes and form edits.
    var routingDialog = activeHost.querySelector("[data-issue-routing-dialog]");
    var page = activeHost.querySelector(".ep-settings");
    // Where the reader had scrolled the assignments list to. A save rebuilds the whole page, and
    // without this the list jumped back to the top -- past the card they had just edited, which
    // on 70 cards means finding it again by hand.
    var teamGrid = activeHost.querySelector(".ep-settings__plant-teams .ep-settings__card-grid");
    var teamScroll = teamGrid ? teamGrid.scrollTop : 0;
    if (routingDialog && page) page.outerHTML = pageHTML;
    else {
      activeHost.innerHTML = pageHTML;
      if (existingModal) activeHost.appendChild(existingModal);
    }
    if (teamScroll) {
      var freshGrid = activeHost.querySelector(".ep-settings__plant-teams .ep-settings__card-grid");
      if (freshGrid) freshGrid.scrollTop = teamScroll;
    }
    if (canManage && equipment.routeOpen) renderRoutingDialog();
    else if (routingDialog) routingDialog.remove();
  }

  /**
   * Redraw ONLY the Plant & engineer assignments panel.
   *
   * Every interaction in this panel used to call render(), which rewrites the whole page: the
   * Team & access table (one row per account), all 70 engineer cards, Equipment responsibility
   * and the storage card. Taking one plant chip off therefore rebuilt several thousand elements,
   * which is what made the page flash, throw the card list back to the top and drop the caret
   * out of the engineer search on every keystroke. Nothing outside this panel reads plantTeams
   * state, so the panel can be replaced on its own: one section, no flash, and the list stays
   * where the reader left it.
   *
   * Falls back to a full render when the panel is not on the page yet.
   */
  function renderTeams() {
    if (!activeHost) return;
    var current = activeHost.querySelector(".ep-settings__plant-teams");
    var html = api().can("plants.assign") ? renderPlantTeams(true) : "";
    if (!current || !html) { render(); return; }

    // What the reader is doing right now, so the redraw does not take it away from them.
    var scroller = current.querySelector(".ep-settings__card-grid");
    var scrollTop = scroller ? scroller.scrollTop : 0;
    var active = global.document.activeElement;
    var focusKey = "";
    var caret = null;
    if (active && current.contains(active)) {
      focusKey = focusSelectorFor(active);
      if (typeof active.selectionStart === "number") caret = active.selectionStart;
    }

    current.outerHTML = html;

    var fresh = activeHost.querySelector(".ep-settings__plant-teams");
    if (!fresh) return;
    var grid = fresh.querySelector(".ep-settings__card-grid");
    if (grid && scrollTop) grid.scrollTop = scrollTop;
    if (!focusKey) return;
    var again = fresh.querySelector(focusKey);
    if (!again) return;
    again.focus({ preventScroll: true });
    if (caret !== null) { try { again.setSelectionRange(caret, caret); } catch (_) {} }
  }

  /**
   * Open the Site Engineer and Security page.
   *
   * Transfer... and Add details used to set ``location.hash = "#/security"`` and stop there.
   * The portal routes with history.pushState and a state object -- nothing anywhere listens for
   * hashchange -- so the hash was written into the address bar and the page never moved: the
   * buttons said "Opening it now..." and then did nothing at all. The sidebar's own button is
   * the one path that actually navigates, and clicking it runs the same permission check,
   * history entry and highlight update a human click would.
   */
  function openSecurityPage() {
    // `hidden` is how applyRoleVisibility hides a page this role may not open; clicking it then
    // would be a no-op behind a message promising otherwise.
    var navButton = global.document.querySelector('[data-nav="security"]:not([hidden])');
    if (navButton) { navButton.click(); return true; }
    plantTeams.message = "The Site Engineer and Security page is not open to your role, so this " +
      "has to be done by an O&M Head or an Assignee.";
    renderTeams();
    return false;
  }

  /** A selector that finds this element again after its panel is rebuilt, or "" if none can. */
  function focusSelectorFor(element) {
    if (element.id) return "#" + global.CSS.escape(element.id);
    var marks = ["data-settings-assign-search", "data-settings-plant-search",
                 "data-settings-assign-open", "data-settings-add-plant",
                 "data-settings-assign-pick", "data-settings-plant-pick",
                 "data-settings-unassign", "data-settings-transfer",
                 "data-settings-view", "data-settings-chip", "data-settings-action",
                 "data-settings-save-plant", "data-settings-discard-plant"];
    for (var i = 0; i < marks.length; i += 1) {
      if (!element.hasAttribute(marks[i])) continue;
      var value = element.getAttribute(marks[i]);
      var selector = "[" + marks[i] + (value ? '="' + value.replace(/"/g, '\\"') + '"' : "") + "]";
      // A chip's x button repeats its account id once per plant, so the plant must be in it too.
      var plant = element.getAttribute("data-plant-id");
      if (plant) selector += '[data-plant-id="' + plant.replace(/"/g, '\\"') + '"]';
      return selector;
    }
    return "";
  }

  function loadPlantTeams(force) {
    if (!api().can("plants.assign") || plantTeams.loading) return Promise.resolve();
    if (plantTeams.loaded && !force) return Promise.resolve();
    plantTeams.loading = true;
    plantTeams.error = "";
    render();
    return api().request("/api/users/plant-teams").then(function (body) {
      plantTeams.plants = Array.isArray(body.plants) ? body.plants : [];
      plantTeams.supervisors = Array.isArray(body.supervisors) ? body.supervisors : [];
      plantTeams.siteEngineers = Array.isArray(body.site_engineers) ? body.site_engineers : [];
      plantTeams.engineerAccounts = Array.isArray(body.engineer_accounts) ? body.engineer_accounts : [];
      plantTeams.coverage = body.coverage || {
        plants_without_engineer: 0, engineers_without_plant: 0,
        unlinked_register_rows: 0, pending_requests: 0
      };
      // A reload is the stored truth, so any draft it contradicts is stale. Drafts for plants
      // this reload did not change are kept, so a refresh does not discard someone's half-made
      // edit on another card.
      plantTeams.plants.forEach(function (plant) {
        if (plantTeams.drafts[plant.id] && !plantIsDirty(plant)) delete plantTeams.drafts[plant.id];
      });
      plantTeams.loaded = true;
      plantTeams.error = "";
    }).catch(function (error) {
      plantTeams.error = error.message || "Plant assignments could not be loaded.";
    }).finally(function () {
      plantTeams.loading = false;
      render();
    });
  }

  /**
   * Save one plant's team from its draft. Explicit, never on change: assigning or unassigning an
   * engineer changes what that person can sign in to, and the register follows it, so it waits
   * for a button.
   */
  function savePlantTeam(plantId) {
    if (plantTeams.saving) return Promise.resolve();
    var plant = plantTeams.plants.find(function (row) { return String(row.id) === String(plantId); });
    if (!plant) return Promise.resolve();
    var draft = plantDraft(plant);
    var supervisorId = draft.supervisorId || null;
    var previousSupervisor = plant.supervisor_user_id || "";
    if (previousSupervisor && previousSupervisor !== (supervisorId || "") &&
        !global.confirm("Replace or remove the current Supervisor for " + plant.site_code + "?")) {
      return Promise.resolve();
    }

    plantTeams.openPlantId = plantId;
    plantTeams.saving = plantId;
    plantTeams.error = "";
    plantTeams.message = "";
    render();
    return api().request("/api/users/plant-teams/" + encodeURIComponent(plantId), {
      method: "PUT",
      body: { supervisor_user_id: supervisorId, site_engineer_ids: draft.engineerIds }
    }).then(function (result) {
      plantTeams.saving = "";
      delete plantTeams.drafts[plantId];
      // Say what happened to the REGISTER, not just that the team saved: the register change is
      // the part nobody can see from this screen.
      var changes = (result && result.register_changes) || [];
      var summary = changes.map(function (change) {
        return change.name + ": " + (change.summary || "register updated").replace(/^Register entry /, "");
      }).join(" ");
      plantTeams.message = "Plant team saved for " + plant.site_code + "." +
        (summary ? " " + summary : "");
      if (global.Solar91PortalToast) {
        global.Solar91PortalToast.success("Plant team saved for " + plant.site_code, summary || "");
      }
      return loadPlantTeams(true);
    }).catch(function (error) {
      plantTeams.saving = "";
      plantTeams.error = error.message || "Plant assignments could not be saved.";
      render();
    });
  }

  /**
   * "Fix register" on an engineer card: reconcile their register entries against the plants their
   * login actually covers. Re-saving the first plant they are on routes through the same
   * sync_engineer_register the server runs on every other path, so there is no second code path
   * that can disagree with it.
   */
  function fixEngineerRegister(engineerId) {
    if (plantTeams.saving) return Promise.resolve();
    var account = engineerAccount(engineerId);
    if (!account) return Promise.resolve();
    var plant = engineerPlantsFromAssignments(account)[0] ||
      engineerPlantsFromRegister(account)[0];
    if (!plant) {
      plantTeams.error = "There is nothing to reconcile: this account has no plants and no " +
        "register entries.";
      render();
      return Promise.resolve();
    }
    plantTeams.saving = "fix:" + account.id;
    plantTeams.error = "";
    plantTeams.message = "";
    render();
    return api().request("/api/users/plant-teams/" + encodeURIComponent(plant.id), {
      method: "PUT",
      body: {
        supervisor_user_id: plant.supervisor_user_id || null,
        site_engineer_ids: selectedPlantEngineerIds(plant)
      }
    }).then(function () {
      plantTeams.saving = "";
      plantTeams.message = "Register reconciled for " + (account.name || "this engineer") + ".";
      return loadPlantTeams(true);
    }).catch(function (error) {
      plantTeams.saving = "";
      plantTeams.error = error.message || "The register could not be reconciled.";
      render();
    });
  }

  /**
   * Put back the register entries a disable or role change took off.
   *
   * Offered as an Undo on a toast that does NOT time out after a few seconds: deciding whether
   * three plants should still list someone is not a five-second decision, and a toast that has
   * already gone cannot be acted on.
   */
  function restoreRegisterEntries(engineerId, name) {
    return api().request("/api/users/" + encodeURIComponent(engineerId) + "/register-entries/restore", {
      method: "POST", body: {}
    }).then(function (result) {
      plantTeams.lastRemoval = null;
      if (global.Solar91PortalToast) {
        global.Solar91PortalToast.success("Register entries restored",
          (result && result.message) || "");
      }
      return loadPlantTeams(true);
    }).catch(function (error) {
      if (global.Solar91PortalToast) {
        global.Solar91PortalToast.error("Could not undo that",
          (error && error.message) || "Add the entries from the register instead.");
      }
    });
  }

  /**
   * The toast a register removal raises. It NAMES the plants -- "removed from the register" with
   * no list is not something anyone can check or act on -- and stays until it is dismissed.
   */
  function announceRegisterRemoval(engineerId, name, removed) {
    if (!removed || !removed.length) return;
    var codes = removed.map(function (row) { return row.site_code; });
    plantTeams.lastRemoval = { userId: engineerId, name: name, siteCodes: codes };
    if (!global.Solar91PortalToast) return;
    global.Solar91PortalToast.show({
      key: "register-removal-" + engineerId,
      title: "Removed " + (name || "this person") + " from the register at " + codes.join(", ") + ".",
      message: "Their mobile number and reporting manager were kept, so this can be undone.",
      tone: "alert",
      ms: 0,
      action: {
        label: "Undo",
        run: function () { restoreRegisterEntries(engineerId, name); }
      }
    });
  }

  // Declared here, not inside loadUsers: renderPage and the toolbar's own buttons call it.
  function loadStorageUsage(refresh) {
    // Everyone who can clear photo storage needs the figure, not just the O&M Head.
    if (!canClearPhotoStorage()) return Promise.resolve();
    storageLoading = true;
    storageError = "";
    render();
    return api().request("/api/photos/storage-usage" + (refresh ? "?refresh=true" : "")).then(function (result) {
      storageUsage = result;
      storageLoading = false;
      storageError = "";
      render();
    }).catch(function (error) {
      storageLoading = false;
      storageError = error.message || "Photo storage usage could not be loaded.";
      render();
    });
  }

  function loadRetention() {
    if (!api().can("users.manage")) return Promise.resolve();
    return api().request("/api/photos/retention").then(function (info) {
      retention.settings = info;
      retention.loaded = true;
      if (retention.days == null) {
        retention.days = info.days;
        retention.category = info.category || "";
        retention.plantId = info.plant_id || "";
        retention.automatic = !!info.automatic;
        retention.purgeCategory = retention.category;
        retention.purgePlantId = retention.plantId;
      }
      if (retention.purgeDays == null) retention.purgeDays = info.days;
      render();
    }).catch(function (error) {
      retention.loaded = true;
      storageError = error.message || "The photo retention window could not be read.";
      render();
    });
  }

  function saveRetention(host) {
    var input = host.querySelector("[data-settings-retention-days]");
    if (!input || !retention.settings) return;
    var days = Number(input.value);
    var info = retention.settings;
    if (!Number.isInteger(days) || days < info.min_days || days > info.max_days) {
      storageError = "Keep originals for " + info.min_days + "-" + info.max_days + " days.";
      render();
      return;
    }
    if (retention.automatic && !global.confirm("Enable automatic deletion of full-size originals older than " + days + " days for the selected module and plant? Thumbnails and records stay. Originals cannot be recovered.")) return;
    retention.days = days;
    retention.saving = true;
    storageError = "";
    storageMessage = "";
    render();
    api().request("/api/photos/retention", { method: "PUT", body: { days: days, category: retention.category || null, plant_id: retention.plantId || null, automatic: retention.automatic } })
      .then(function (saved) {
        retention.saving = false;
        retention.settings = saved;
        retention.days = saved.days;
        retention.preview = null;
        storageMessage = "Originals are now kept for " + saved.days + " days for the selected scope. The policy was saved; no originals were deleted by this request.";
        if (global.Solar91PortalToast) {
          global.Solar91PortalToast.success("Retention window saved", saved.days + " days");
        }
        render();
      })
      .catch(function (error) {
        retention.saving = false;
        storageError = error.message || "The retention window could not be saved.";
        render();
      });
  }

  /** Ask the server what a sweep would remove. Nothing is deleted by this call. */
  function previewPurge(host) {
    var input = host.querySelector("[data-settings-purge-days]");
    if (!input || !retention.settings) return;
    var days = Number(input.value);
    var info = retention.settings;
    if (!Number.isInteger(days) || days < info.min_purge_days || days > info.max_days) {
      storageError = "Choose between " + info.min_purge_days + " and " + info.max_days + " days.";
      render();
      return;
    }
    retention.purgeDays = days;
    var scope = [retention.purgeCategory, retention.purgePlantId, days].join("|");
    retention.preview = null;
    storageLoading = true;
    storageError = "";
    storageMessage = "";
    render();
    api().request("/api/photos/retention/purge", {
      method: "POST", body: { older_than_days: days, category: retention.purgeCategory || null, plant_id: retention.purgePlantId || null, dry_run: true }
    }).then(function (result) {
      storageLoading = false;
      if (scope === [retention.purgeCategory, retention.purgePlantId, Number(retention.purgeDays)].join("|")) retention.preview = result;
      render();
    }).catch(function (error) {
      storageLoading = false;
      storageError = error.message || "The sweep could not be checked.";
      render();
    });
  }

  function purgeOlderThan() {
    var preview = retention.preview;
    var days = retention.purgeDays;
    if (storageLoading || !preview || !preview.photos || days == null) return;
    if (!global.confirm("Delete " + preview.photos + " full-size original(s) older than " + days +
        " days for the selected module and plant? Thumbnails, PDF reports and photo records are kept, and this cannot be undone.")) return;
    storageLoading = true;
    storageError = "";
    storageMessage = "";
    retention.preview = null;
    render();
    api().request("/api/photos/retention/purge", { method: "POST", body: { older_than_days: days, category: retention.purgeCategory || null, plant_id: retention.purgePlantId || null } })
      .then(function (result) {
        storageMessage = "Deleted " + Number(result.photos || 0) + " original(s); " +
          formatBytes(result.bytes_reclaimed) + " reclaimed." +
          (result.more_remaining ? " More remain: run it again to continue." : "");
        if (global.Solar91PortalToast) {
          global.Solar91PortalToast.success("Originals deleted", formatBytes(result.bytes_reclaimed) + " reclaimed");
        }
        return loadStorageUsage(true);
      })
      .catch(function (error) {
        storageLoading = false;
        storageError = error.message || "The sweep failed.";
        if (global.Solar91PortalToast) {
          global.Solar91PortalToast.error("Originals not deleted", storageError);
        }
        render();
      });
  }

  // ── Clear photos by date ────────────────────────────────────────────────────

  /** The plants this person may see. /api/photos/plants is already plant-scoped by the API. */
  function loadClearPlants() {
    if (clearPanel.plantsLoaded || clearPanel.plantsLoading || !canClearPhotoStorage()) {
      return Promise.resolve();
    }
    clearPanel.plantsLoading = true;
    return api().request("/api/photos/plants").then(function (rows) {
      clearPanel.plants = Array.isArray(rows) ? rows : [];
      clearPanel.plantsLoaded = true;
    }).catch(function () {
      // Not fatal: the range still works, the plant filter just stays on "All plants".
      clearPanel.plants = [];
      clearPanel.plantsLoaded = true;
    }).finally(function () {
      clearPanel.plantsLoading = false;
      render();
    });
  }

  /** Any filter change invalidates the measurement that a deletion would have been authorised by. */
  function resetClearPreview() {
    clearPanel.preview = null;
    clearPanel.purgePreview = null;
    clearPanel.purgeNote = "";
    clearPanel.confirmCount = "";
    clearPanel.error = "";
    clearPanel.message = "";
    clearPanel.result = null;
  }

  function clearFilterBody(extra) {
    var body = {from_date: clearPanel.from, to_date: clearPanel.to};
    if (clearPanel.plantId) body.plant_id = clearPanel.plantId;
    if (clearPanel.linkType) body.link_type = clearPanel.linkType;
    return Object.assign(body, extra || {});
  }

  /**
   * Measure the range. Two dry runs, because the two actions genuinely cover different photos:
   * a purge only has work to do where a full-size original still exists.
   */
  function checkClearRange() {
    if (!clearRangeChosen() || clearPanel.checking) return;
    if (clearPanel.from > clearPanel.to) {
      clearPanel.error = "The from date must not be after the to date.";
      render();
      return;
    }
    resetClearPreview();
    clearPanel.checking = true;
    render();
    var bulk = api().request("/api/photos/bulk-delete", {
      method: "POST", body: clearFilterBody({dry_run: true})
    });
    var purge = api().request("/api/photos/retention/purge", {
      method: "POST", body: clearFilterBody({dry_run: true})
    }).catch(function (error) {
      // A recent range is refused by the purge (it never touches today's uploads) while a
      // permanent delete still applies. Keep the reason visible instead of failing the check.
      clearPanel.purgeNote = error.message || "Freeing space is not available for this range.";
      return null;
    });
    Promise.all([bulk, purge]).then(function (results) {
      clearPanel.preview = results[0];
      clearPanel.purgePreview = results[1];
    }).catch(function (error) {
      clearPanel.error = error.message || "The range could not be checked.";
    }).finally(function () {
      clearPanel.checking = false;
      render();
    });
  }

  /** Free up space: originals go, thumbnails and records stay. */
  function runClearPurge() {
    var purge = clearPanel.purgePreview;
    if (!purge || !purge.photos || clearPanel.running) return;
    if (!global.confirm("Delete " + purge.photos + " full-size original(s) captured between " +
        clearPanel.from + " and " + clearPanel.to + "? Thumbnails, records and audit history are " +
        "kept, and this cannot be undone.")) return;
    clearPanel.running = "purge";
    clearPanel.error = "";
    clearPanel.message = "";
    render();
    api().request("/api/photos/retention/purge", {
      method: "POST", body: clearFilterBody({dry_run: false})
    }).then(function (result) {
      clearPanel.message = "Freed " + formatBytes(result.bytes_reclaimed) + " by deleting " +
        Number(result.photos || 0).toLocaleString("en-IN") + " original(s). Thumbnails and records kept." +
        (result.more_remaining ? " More remain: check and run it again." : "");
      if (global.Solar91PortalToast) {
        global.Solar91PortalToast.success("Space freed", formatBytes(result.bytes_reclaimed) + " reclaimed");
      }
      clearPanel.preview = null;
      clearPanel.purgePreview = null;
      clearPanel.confirmCount = "";
      return loadStorageUsage(true);
    }).catch(function (error) {
      clearPanel.error = error.message || "Freeing space failed.";
      if (global.Solar91PortalToast) global.Solar91PortalToast.error("Space not freed", clearPanel.error);
    }).finally(function () {
      clearPanel.running = "";
      render();
    });
  }

  /**
   * Delete permanently. Guarded by the typed count from the dry run, so the screen the person
   * confirmed against is the screen that authorises the deletion.
   */
  function runClearDelete() {
    var preview = clearPanel.preview;
    if (!preview || !preview.photos || clearPanel.running) return;
    var typed = String(clearPanel.confirmCount || "").replace(/[\s,]/g, "");
    if (typed !== String(preview.photos)) return;
    if (!global.confirm("Permanently delete " + preview.photos + " photo(s) captured between " +
        clearPanel.from + " and " + clearPanel.to + "? They will disappear from the records they " +
        "are attached to and cannot be recovered.")) return;
    clearPanel.running = "delete";
    clearPanel.error = "";
    clearPanel.message = "";
    render();
    api().request("/api/photos/bulk-delete", {
      method: "POST", body: clearFilterBody({dry_run: false})
    }).then(function (result) {
      clearPanel.result = result;
      clearPanel.message = "Deleted " + Number(result.photos || 0).toLocaleString("en-IN") +
        " photo(s) permanently · " + formatBytes(result.bytes) + " reclaimed." +
        (result.truncated ? " More remain in this range: check and run it again." : "");
      if (global.Solar91PortalToast) {
        global.Solar91PortalToast.success("Photos deleted", formatBytes(result.bytes) + " reclaimed");
      }
      clearPanel.preview = null;
      clearPanel.purgePreview = null;
      clearPanel.confirmCount = "";
      return loadStorageUsage(true);
    }).catch(function (error) {
      clearPanel.error = error.message || "The photos were not deleted.";
      if (global.Solar91PortalToast) global.Solar91PortalToast.error("Photos not deleted", clearPanel.error);
    }).finally(function () {
      clearPanel.running = "";
      render();
    });
  }

  function loadUsers() {
    if (!api().can("users.manage")) {
      loading = false;
      render();
      return Promise.resolve();
    }

    loading = true;
    render();
    return api().request("/api/users").then(function (result) {
      users = Array.isArray(result) ? result : [];
      loading = false;
      render();
    }).catch(function (error) {
      loading = false;
      statusMessage = error.message || "Could not load login access accounts.";
      render();
    });
  }

  function selectedPlantOptions(plantList, selected, useCode) {
    return plantList.map(function (plant) {
      var value = useCode ? plant.siteCode : plant.id;
      var label = plant.siteCode + " · " + plant.plantName;
      return '<option value="' + escape(value) + '"' +
        (selected.indexOf(String(value)) !== -1 ? " selected" : "") + ">" + escape(label) + "</option>";
    }).join("");
  }

  function holderOptions(selected, skip) {
    return '<option value="">Not configured</option>' + equipment.holders
      .filter(function (holder) { return holder.id !== skip; })
      .map(function (holder) {
        return '<option value="' + escape(holder.id) + '"' +
          (String(selected || "") === holder.id ? " selected" : "") + ">" +
          escape(holder.name || "Unnamed") + " · " + escape(holder.role === "O&M Head" ? "O&M Head (notifications only)" : holder.role) + "</option>";
      }).join("");
  }

  function matchesCategorySearch(category) {
    var term = equipment.search.trim().toLowerCase();
    if (!term) return true;
    return [category.label, category.area,
            category.primary && category.primary.user_name,
            category.backup && category.backup.user_name]
      .filter(Boolean).join(" ").toLowerCase().indexOf(term) !== -1;
  }

  function equipmentRow(category) {
    var primaryId = category.primary ? category.primary.user_id : "";
    var backupId = category.backup ? category.backup.user_id : "";
    var configured = !!category.primary;
    return '<div class="ep-eqr__row' + (configured ? " is-configured" : "") +
      '" role="row" data-eqr-row="' + escape(category.key) + '">' +
      '<div role="cell"><strong>' + escape(category.label) + "</strong>" +
        '<span class="ep-eqr__area">' + escape(category.area || "Plant side") + "</span></div>" +
      '<div role="cell"><select data-eqr-primary="' + escape(category.key) + '" aria-label="Primary responsible for ' +
        escape(category.label) + '">' + holderOptions(primaryId, backupId) + "</select></div>" +
      '<div role="cell"><select data-eqr-backup="' + escape(category.key) + '" aria-label="Backup responsible for ' +
        escape(category.label) + '">' + holderOptions(backupId, primaryId) + "</select></div>" +
      '<div role="cell"><span class="ep-eqr__coverage">All plants</span></div>' +
      '<div role="cell"><label class="ep-eqr__active"><input type="checkbox" data-eqr-active="' +
        escape(category.key) + '"' + (configured && category.primary.active === false ? "" : " checked") +
        ' />Active</label>' +
        '<span class="ep-eqr__status' + (configured ? " is-on" : "") + '">' +
        escape(category.status || (configured ? "Active" : "Not configured")) + "</span></div>" +
      '<div role="cell"><button type="button" class="ep-settings__button ep-settings__button--small" ' +
        'data-settings-action="save-equipment" data-equipment-key="' + escape(category.key) + '"' +
        (equipment.saving === category.key ? " disabled" : "") + ">" +
        (equipment.saving === category.key ? "Saving…" : "Save") + "</button></div>" +
    "</div>";
  }

  function routingOwnerOptions(selected) {
    return '<option value="">Not configured</option>' + equipment.holders.filter(function (h) { return h.role === "Assignee"; }).map(function (h) {
      return '<option value="' + escape(h.id) + '"' + (h.id === selected ? ' selected' : '') + '>' + escape(h.name || "Unnamed") + '</option>';
    }).join("") + (selected && !equipment.holders.some(function (h) { return h.id === selected && h.role === "Assignee"; }) ? '<option value="' + escape(selected) + '" selected>Inactive / ineligible owner</option>' : '');
  }

  /** The rule identities a draft writes: every selected plant × every selected equipment, or the default. */
  function routeCombos(d) {
    if (d.plants[0] === "*") return ["*:*"];
    var out = [];
    d.plants.forEach(function (plant) { d.keys.forEach(function (key) { out.push(plant + ":" + key); }); });
    return out;
  }

  /** The owners shared by every selected rule; blank (and mixed) when they disagree. */
  function routeOwners(combos) {
    var first = null, mixed = false;
    combos.forEach(function (identity) {
      var rule = equipment.routing[identity] || {};
      var owners = (rule.primary_user_id || "") + "|" + (rule.backup_user_id || "");
      if (first === null) first = owners; else if (owners !== first) mixed = true;
    });
    var parts = mixed || first === null ? ["", ""] : first.split("|");
    return {primary: parts[0], backup: parts[1], mixed: mixed};
  }

  function routePlantLabel(id) {
    if (id === "*") return "Portfolio default (unmatched issues)";
    var plant = equipment.plants.find(function (p) { return p.id === id; });
    return plant ? plant.site_code + " · " + plant.plant_name + (plant.active ? "" : " (inactive)") : "Removed plant";
  }

  function routePlantCode(id) {
    var plant = equipment.plants.find(function (p) { return p.id === id; });
    return plant ? plant.site_code : "Removed plant";
  }

  function routeEquipmentLabel(key) {
    if (key === "*") return "All equipment";
    var match = equipment.categories.find(function (c) { return c.key === key; });
    return match ? match.label : "Removed equipment: " + key;
  }

  function routePickedSummary(values, label, short, noun, none) {
    if (!values.length) return none;
    if (values.length === 1) return label(values[0]);
    return values.length + " " + noun + ": " + values.slice(0, 3).map(short).join(", ") +
      (values.length > 3 ? " +" + (values.length - 3) : "");
  }

  function routeMatches(text, term) { return !term || text.toLowerCase().indexOf(term) !== -1; }

  /** Everything one person answers for, read from the saved rules: portfolio categories,
   *  plant + equipment rules, plant-wide rules and the portfolio default. */
  function routeCoverage(userId) {
    var cover = {portfolio: [], byKey: {}, plantWide: [], isDefault: "", rules: 0};
    if (!userId) return cover;
    equipment.categories.forEach(function (c) {
      var entry = (c.entries || []).find(function (e) { return e.user_id === userId && e.active !== false; });
      if (entry) cover.portfolio.push({label: c.label, position: entry.position});
    });
    Object.keys(equipment.routing).forEach(function (identity) {
      var rule = equipment.routing[identity];
      var position = rule.primary_user_id === userId ? "primary" : rule.backup_user_id === userId ? "backup" : "";
      if (!position) return;
      cover.rules += 1;
      var parts = identity.split(":");
      if (parts[0] === "*") { cover.isDefault = position; return; }
      var item = {plant: parts[0], position: position};
      if (parts[1] === "*") cover.plantWide.push(item);
      else (cover.byKey[parts[1]] = cover.byKey[parts[1]] || []).push(item);
    });
    var byCode = function (a, b) { return routePlantCode(a.plant).localeCompare(routePlantCode(b.plant)); };
    cover.plantWide.sort(byCode);
    Object.keys(cover.byKey).forEach(function (key) { cover.byKey[key].sort(byCode); });
    return cover;
  }

  function coverBackup(position) { return position === "backup" ? ' <small class="ep-cover__backup">(backup)</small>' : ""; }
  function coverPlant(item) { return escape(routePlantCode(item.plant)) + coverBackup(item.position); }

  /** The first `limit` items; "+N more" reveals the rest on hover (mouse) or click (touch, keyboard). */
  function coverList(items, limit, separator) {
    var rest = items.slice(limit);
    return '<span class="ep-cover__list" data-cover-list>' + items.slice(0, limit).join(separator) +
      (rest.length ? '<span class="ep-cover__rest" hidden>' + separator + rest.join(separator) + '</span>' +
        '<button type="button" class="ep-cover__more" data-cover-more data-cover-count="' + rest.length +
        '" aria-expanded="false">+' + rest.length + ' more</button>' : "") + "</span>";
  }

  function coverLine(label, value) {
    return '<span class="ep-cover__line"><b>' + escape(label) + ':</b> ' + value + "</span>";
  }

  /** The routing dialog's read-out for the person picked as primary or backup. */
  function coverageHTML(userId, slot) {
    if (!userId) return '<div class="ep-cover ep-cover--empty"></div>';
    var person = equipment.holders.find(function (h) { return h.id === userId; });
    var name = person ? person.name || "Unnamed" : "This person";
    var c = routeCoverage(userId);
    var lines = [];
    if (c.isDefault) lines.push(coverLine("Portfolio default", "unmatched issues" + coverBackup(c.isDefault)));
    if (c.portfolio.length) lines.push(coverLine("All plants", coverList(c.portfolio.map(function (p) { return escape(p.label) + coverBackup(p.position); }), 3, ", ")));
    if (c.plantWide.length) lines.push(coverLine("All equipment at", coverList(c.plantWide.map(coverPlant), 4, ", ")));
    Object.keys(c.byKey).sort(function (a, b) { return routeEquipmentLabel(a).localeCompare(routeEquipmentLabel(b)); }).forEach(function (key) {
      lines.push(coverLine(routeEquipmentLabel(key), coverList(c.byKey[key].map(coverPlant), 4, ", ")));
    });
    return '<div class="ep-cover" data-cover="' + slot + '"><p class="ep-cover__title"><strong>' + escape(name) + "</strong> " +
      (lines.length ? "already covers" + (c.rules ? " · " + c.rules + " routing rule" + (c.rules === 1 ? "" : "s") : "") : "has no site issue responsibility yet") + "</p>" +
      (lines.length ? coverList(lines, 4, "") : "") + "</div>";
  }

  // A dropdown-shaped checklist. The first option ("default" / "All equipment") excludes the rest.
  function routingPicker(name, label, summary, options) {
    var term = equipment.routeSearch[name].trim().toLowerCase();
    return '<div class="ep-issue-routing__field"><span class="ep-issue-routing__label">' + escape(label) + '</span>' +
      '<details class="ep-issue-routing__picker" data-routing-picker="' + name + '">' +
      '<summary class="ep-issue-routing__picker-button' + (equipment.routeMissing === name ? ' is-invalid" aria-invalid="true' : '') + '">' + escape(summary) + '</summary>' +
      '<div class="ep-issue-routing__picker-panel" role="group" aria-label="' + escape(label) + '">' +
      '<input type="search" class="ep-issue-routing__picker-search" data-routing-search="' + name + '" value="' +
        escape(equipment.routeSearch[name]) + '" placeholder="Search" aria-label="Search ' + escape(label.toLowerCase()) + '" autocomplete="off">' +
      '<div class="ep-issue-routing__picker-actions">' +
        '<button type="button" class="ep-settings__button ep-settings__button--small" data-settings-action="routing-select-all" data-picker="' + name + '">Select all</button>' +
        '<button type="button" class="ep-settings__button ep-settings__button--small" data-settings-action="routing-clear" data-picker="' + name + '">Clear</button></div>' +
      '<div class="ep-issue-routing__picker-list">' + options.map(function (o) {
        return '<label class="ep-issue-routing__option' + (o.lead ? ' is-lead' : '') + '" data-routing-option="' + escape(o.text.toLowerCase()) + '"' +
          (!o.lead && !routeMatches(o.text, term) ? ' hidden' : '') + '><input type="checkbox" data-routing-' + name + '="' + escape(o.value) + '"' +
          (o.checked ? ' checked' : '') + '> ' + escape(o.text) + '</label>';
      }).join("") + '</div></div></details></div>';
  }

  function renderIssueRouting() {
    if (equipment.loading || equipment.routeLoading) return '<div class="ep-issue-routing"><p role="status">Loading assignment rules…</p></div>';
    if (!equipment.loaded || !equipment.routeLoaded) return '<div class="ep-issue-routing"><p role="alert">' + escape(equipment.error || equipment.routeError || 'Assignment rules not loaded.') + '</p><button type="button" class="ep-settings__button" data-settings-action="reload-issue-routing">Retry</button></div>';
    var d = equipment.routeDraft;
    var plants = equipment.plants;
    var isDefault = d.plants[0] === "*";
    var ready = d.plants.length > 0 && (isDefault || d.keys.length > 0);
    var combos = ready ? routeCombos(d) : [];
    var existing = combos.filter(function (identity) { return !!equipment.routing[identity]; }).length;
    var allKeys = Object.keys(equipment.routing).sort();
    var keys = d.plants.length ? allKeys.filter(function (identity) { return d.plants.indexOf(identity.split(":")[0]) !== -1; }) : allKeys.slice(0, 50);
    var ownerLabel = function (id) {
      var match = equipment.holders.find(function (h) { return h.id === id; });
      return match ? match.name : (id ? "Inactive / ineligible" : "Not configured");
    };
    var plantOptions = [{value: "*", text: routePlantLabel("*"), checked: isDefault, lead: true}]
      .concat(plants.filter(function (p) { return p.active || d.plants.indexOf(p.id) !== -1; })
        .map(function (p) { return {value: p.id, text: routePlantLabel(p.id), checked: d.plants.indexOf(p.id) !== -1}; }))
      .concat(d.plants.filter(function (id) { return id !== "*" && !plants.some(function (p) { return p.id === id; }); })
        .map(function (id) { return {value: id, text: "Removed plant", checked: true}; }));
    var keyOptions = [{value: "*", text: "All equipment (plant-wide rule)", checked: d.keys[0] === "*", lead: true}]
      .concat(equipment.categories.map(function (c) { return {value: c.key, text: c.label, checked: d.keys.indexOf(c.key) !== -1}; }))
      .concat(d.keys.filter(function (k) { return k !== "*" && !equipment.categories.some(function (c) { return c.key === k; }); })
        .map(function (k) { return {value: k, text: routeEquipmentLabel(k), checked: true}; }));
    var plantPicker = routingPicker("plant", "Plant or default",
      isDefault ? routePlantLabel("*") : routePickedSummary(d.plants, routePlantLabel, routePlantCode, "plants", "Choose scope"), plantOptions);
    var keyPicker = isDefault
      ? '<div class="ep-issue-routing__field"><span class="ep-issue-routing__label">Equipment</span><div class="ep-issue-routing__picker-button is-disabled" aria-disabled="true">All equipment</div></div>'
      : routingPicker("key", "Equipment", routePickedSummary(d.keys, routeEquipmentLabel, routeEquipmentLabel, "equipment", "Choose equipment"), keyOptions);
    var scope = "";
    if (combos.length > 1) {
      scope = combos.length + " rules will be saved (" + d.plants.length + " plant" + (d.plants.length === 1 ? "" : "s") + " × " +
        d.keys.length + " equipment)" + (existing ? "; " + existing + " already exist and will be replaced" : "") + ".";
    }
    if (combos.length && !d.ownersTouched && routeOwners(combos).mixed) scope += (scope ? " " : "") + "The selected rules have different owners; choose the owners to apply to all of them.";
    return '<div class="ep-issue-routing"><h3>Plant exceptions and portfolio default</h3>' +
      '<p>Plant + equipment overrides take priority, then plant-wide rules, then portfolio equipment owners, then the default. Each rule tries its eligible primary before backup. PM responsibility is separate.</p>' +
      '<fieldset class="ep-issue-routing__editor"' + (equipment.routeSaving ? ' disabled' : '') + '><div class="ep-issue-routing__fields">' +
      plantPicker + keyPicker +
      '<label>Primary Assignee<select data-routing-field="primary">' + routingOwnerOptions(d.primary) + '</select></label>' +
      '<label>Backup Assignee<select data-routing-field="backup">' + routingOwnerOptions(d.backup) + '</select></label>' +
      (d.primary || d.backup ? coverageHTML(d.primary, "primary") + coverageHTML(d.backup, "backup") : "") + '</div>' +
      (scope ?'<p class="ep-issue-routing__scope" role="status">' + escape(scope) + '</p>' : "") +
      (equipment.routeError ? '<p class="ep-settings__form-error" role="alert">' + escape(equipment.routeError) + '</p>' : "") +
      (equipment.routeMessage ? '<p class="ep-settings__message" role="status">' + escape(equipment.routeMessage) + '</p>' : "") +
      '<div class="ep-issue-routing__actions"><label><input type="checkbox" data-routing-field="applyExisting"' + (d.applyExisting ? ' checked' : '') + '> Also assign matching open issues (moves tickets not yet in progress)</label>' +
      '<button type="button" class="ep-settings__button ep-settings__button--primary" data-settings-action="save-issue-routing"' + (equipment.routeSaving ? ' disabled' : '') + '>' + (equipment.routeSaving ? 'Saving…' : routeApplyOnly(d) ? 'Assign open issues' : combos.length > 1 ? 'Save ' + combos.length + ' rules' : 'Save rule') + '</button>' +
      '<button type="button" class="ep-settings__button" data-settings-action="remove-issue-routing"' + (equipment.routeSaving || !existing ? ' disabled' : '') + '>' + (existing > 1 ? 'Remove ' + existing + ' rules' : 'Remove rule') + '</button></div></fieldset>' +
      '<p class="ep-settings__footnote">With "Also assign" ticked, matching Open, Assigned and Acknowledged tickets go to the rule\'s owner, the same tickets you can reassign by hand; tickets In Progress or later stay with their current owner. Unticked, only new issues follow the rule. If no eligible owner is configured, the existing unassigned escalation / Assignee self-assignment remains in place.</p>' +
      '<p class="ep-settings__footnote">' + keys.length + ' rule(s) shown of ' + allKeys.length + ' saved. Choose plants or the default to see their rules.' + '</p>' +
      (keys.length ? '<div class="ep-issue-routing__list">' + keys.map(function (identity) {
        var parts = identity.split(":"), rule = equipment.routing[identity];
        var plant = plants.find(function (p) { return p.id === parts[0]; });
        return '<div class="ep-issue-routing__item' + (combos.indexOf(identity) !== -1 ? ' is-selected' : '') + '"><div><strong>' + escape(plant ? plant.site_code : (parts[0] === "*" ? "Portfolio default" : "Removed plant")) + ' · ' + escape(routeEquipmentLabel(parts[1])) + '</strong><small>Primary: ' + escape(ownerLabel(rule.primary_user_id)) + ' · Backup: ' + escape(ownerLabel(rule.backup_user_id)) + '</small></div><button type="button" class="ep-settings__button" data-settings-action="edit-issue-routing" data-rule-key="' + escape(identity) + '">Edit</button></div>';
      }).join("") + '</div>' : '<p class="ep-settings__empty">No plant exceptions or default configured.</p>') + '</div>';
  }

  function renderRoutingDialog() {
    if (!activeHost || !equipment.routeOpen || !api().can("users.manage")) return;
    var dialog = activeHost.querySelector("[data-issue-routing-dialog]");
    if (!dialog) {
      dialog = document.createElement("dialog");
      dialog.className = "ep-settings__routing-dialog";
      dialog.setAttribute("data-issue-routing-dialog", "");
      dialog.setAttribute("aria-labelledby", "settings-routing-title");
      dialog.innerHTML = '<header class="ep-settings__routing-head"><div><h2 id="settings-routing-title">Site Issue Responsibility</h2><p>Automatic assignment · Primary and backup owners</p></div><button type="button" class="ep-settings__icon-close" data-settings-action="close-issue-routing" aria-label="Close site issue responsibility">×</button></header>' +
        '<div class="ep-settings__routing-body"><div class="ep-settings__routing-links"><button type="button" class="ep-settings__button" data-settings-action="view-portfolio-equipment">Portfolio equipment responsibility</button><span>Plant exceptions &amp; default</span></div><div data-routing-content></div></div>';
      dialog.addEventListener("cancel", function (event) {
        event.preventDefault();
        // Escape closes an open checklist first, then the dialog.
        var picker = dialog.querySelector("[data-routing-picker][open]");
        if (picker) { picker.open = false; picker.querySelector("summary").focus(); return; }
        closeIssueRouting();
      });
      activeHost.appendChild(dialog);
    }
    var body = dialog.querySelector(".ep-settings__routing-body");
    var content = dialog.querySelector("[data-routing-content]");
    var html = renderIssueRouting();
    if (content._routingHTML !== html) {
      var scroll = body.scrollTop;
      var focused = document.activeElement;
      var focusAttr = null, focusValue = null;
      if (content.contains(focused)) {
        ["data-routing-field", "data-routing-plant", "data-routing-key", "data-routing-search"].some(function (attr) {
          if (!focused.hasAttribute(attr)) return false;
          focusAttr = attr; focusValue = focused.getAttribute(attr);
          return true;
        });
      }
      var openPicker = content.querySelector("[data-routing-picker][open]");
      var openName = openPicker && openPicker.getAttribute("data-routing-picker");
      var listScroll = openPicker ? openPicker.querySelector(".ep-issue-routing__picker-list").scrollTop : 0;
      content.innerHTML = html;
      content._routingHTML = html;
      var reopened = openName && content.querySelector('[data-routing-picker="' + openName + '"]');
      if (reopened) {
        reopened.open = true;
        reopened.querySelector(".ep-issue-routing__picker-list").scrollTop = listScroll;
      }
      if (focusAttr) {
        var quoted = global.CSS && global.CSS.escape ? global.CSS.escape(focusValue) : focusValue;
        var next = content.querySelector("[" + focusAttr + '="' + quoted + '"]');
        if (next && !next.disabled) next.focus({preventScroll: true});
      }
      body.scrollTop = scroll;
    }
    if (!dialog.open) dialog.showModal();
  }

  function openIssueRouting() {
    if (!api().can("users.manage") || equipment.routeOpen) return;
    equipment.routeOpen = true;
    equipment.routeMessage = "";
    // The header shortcut is usable even while the initial catalogue is loading.
    if (!equipment.loaded && !equipment.loading) loadEquipment(false);
    loadIssueRouting(true);
    renderRoutingDialog();
  }

  function closeIssueRouting() {
    equipment.routeOpen = false;
    if (!activeHost) return;
    var dialog = activeHost.querySelector("[data-issue-routing-dialog]");
    if (dialog) { dialog.close(); dialog.remove(); }
    var launch = activeHost.querySelector('[data-settings-action="open-issue-routing"]');
    if (launch) launch.focus({preventScroll: true});
  }

  /** A fresh draft for these plants/equipment. Owners the user has already picked survive a
   *  scope change; otherwise they are read from the saved rules (blank when those disagree). */
  function routeDraftFor(plants, keys, keepOwners) {
    var d = equipment.routeDraft;
    var next = {plants: plants, keys: plants[0] === "*" ? ["*"] : keys, primary: d.primary, backup: d.backup,
                // A fresh selection starts with "Also assign" ticked so the backfill is not forgotten.
                ownersTouched: !!keepOwners && d.ownersTouched, applyExisting: keepOwners ? d.applyExisting : true};
    if (!next.ownersTouched) {
      var owners = routeOwners(next.plants.length && next.keys.length ? routeCombos(next) : []);
      next.primary = owners.primary; next.backup = owners.backup;
    }
    return next;
  }

  function selectIssueRouting(plants, keys, keepOwners) {
    if (equipment.routeSaving) return;
    equipment.routeError = ""; equipment.routeMissing = "";
    equipment.routeDraft = routeDraftFor(plants, keys, keepOwners);
    renderRoutingDialog();
  }

  /** Checking the lead option ("*") clears the others; checking any other clears the lead. */
  function toggleRoutePick(list, value, on) {
    if (!on) return list.filter(function (item) { return item !== value; });
    if (value === "*") return ["*"];
    return list.filter(function (item) { return item !== "*" && item !== value; }).concat([value]);
  }

  /** With no scope, a ticked backfill and an owner chosen, Save only applies saved rules. */
  function routeApplyOnly(d) { return !d.plants.length && d.applyExisting && !!(d.primary || d.backup); }

  // Assignments changed issues: let the register and dashboards refetch on their next view.
  function refreshIssueViews() {
    if (global.Solar91PortalIssues && global.Solar91PortalIssues.invalidate) global.Solar91PortalIssues.invalidate();
    if (global.Solar91PortalData && global.Solar91PortalData.invalidate) global.Solar91PortalData.invalidate(true);
  }

  /** " (2 moved from another owner). 1 in-progress ticket left with its current owner." */
  function routeMovedNote(result) {
    var moved = result.issues_reassigned || 0, left = result.issues_left_active || 0;
    return (moved ? " (" + moved + " moved from another owner)" : "") + "." +
      (left ? " " + left + " in-progress ticket" + (left === 1 ? " was" : "s were") + " left with the current owner." : "");
  }

  function applyIssueRouting() {
    var d = equipment.routeDraft;
    var ids = [d.primary, d.backup].filter(function (id, index, all) { return id && all.indexOf(id) === index; });
    var names = ids.map(function (id) {
      var holder = equipment.holders.find(function (h) { return h.id === id; });
      return holder ? holder.name || "Unnamed" : "this person";
    }).join(" and ");
    if (!global.confirm("No plant or equipment is selected, so no rule will change. Assign open issues covered by " + names + "'s saved rules? Unassigned, Assigned and Acknowledged tickets move to the rule's owner; tickets already in progress stay.")) return;
    equipment.routeSaving = true; equipment.routeError = ""; equipment.routeMessage = ""; renderRoutingDialog();
    api().request("/api/equipment-responsibilities/issue-routing/apply", {method: "POST", body: {user_ids: ids}}).then(function (result) {
      var count = result.issues_auto_assigned || 0;
      equipment.routeSaving = false;
      equipment.routeDraft.applyExisting = false;
      equipment.routeMessage = (count
        ? count + " open issue" + (count === 1 ? "" : "s") + " assigned from " + names + "'s saved rules" + routeMovedNote(result)
        : "No open issue needed a new owner under " + names + "'s saved rules" + routeMovedNote(result)) + " No rule was changed.";
      if (count) refreshIssueViews();
      renderRoutingDialog();
    }).catch(function (error) {
      equipment.routeSaving = false;
      equipment.routeError = error.message || "Open issues could not be assigned.";
      renderRoutingDialog();
    });
  }

  function saveIssueRouting(remove) {
    var d = equipment.routeDraft;
    var isDefault = d.plants[0] === "*";
    if (equipment.routeSaving) return;
    if (!remove && routeApplyOnly(d)) { applyIssueRouting(); return; }
    if (!d.plants.length || (!isDefault && !d.keys.length)) {
      // Say what is missing and mark that field; a silent no-op reads as a broken Save. The
      // checklist stays closed so it cannot cover the message.
      equipment.routeMissing = !d.plants.length ? "plant" : "key";
      equipment.routeError = equipment.routeMissing === "plant"
        ? "Choose at least one plant, or the portfolio default, in Plant or default before saving." +
          (d.primary || d.backup ? " To only assign open issues from the chosen person's saved rules, tick \"Also assign matching open issues\" instead." : "")
        : "Choose at least one equipment, or All equipment, before saving.";
      renderRoutingDialog();
      var summary = activeHost && activeHost.querySelector('[data-routing-picker="' + equipment.routeMissing + '"] summary');
      if (summary) { summary.focus({preventScroll: true}); summary.scrollIntoView({block: "nearest"}); }
      return;
    }
    var combos = routeCombos(d);
    var existing = combos.filter(function (identity) { return !!equipment.routing[identity]; }).length;
    if (remove && !existing) return;
    if (!remove && !d.primary && !d.backup) { equipment.routeError = "Choose at least one Assignee, or remove the rule."; renderRoutingDialog(); return; }
    if (!remove && d.primary && d.primary === d.backup) { equipment.routeError = "Primary and backup must be different people."; renderRoutingDialog(); return; }
    if (remove && !global.confirm(existing > 1
        ? "Remove these " + existing + " responsibility rules? Existing assigned issues will not change."
        : "Remove this responsibility rule? Existing assigned issues will not change.")) return;
    if (!remove && combos.length > 1 && !global.confirm("Save this rule for " + combos.length + " plant/equipment combinations? Existing rules for those combinations will be replaced.")) return;
    if (!remove && d.applyExisting && !global.confirm("Also assign matching open issues to these owners? Unassigned, Assigned and Acknowledged tickets move to the rule's owner; tickets already in progress stay.")) return;
    equipment.routeSaving = true; equipment.routeError = ""; equipment.routeMessage = ""; renderRoutingDialog();
    api().request("/api/equipment-responsibilities/issue-routing", {method: "PUT", body: {
      plant_ids: isDefault ? [] : d.plants, equipment_keys: isDefault ? ["*"] : d.keys,
      primary_user_id: remove ? null : d.primary || null, backup_user_id: remove ? null : d.backup || null,
      apply_existing: !remove && d.applyExisting
    }}).then(function (result) {
      equipment.routeSaving = false; equipment.routing = result.rules || {}; equipment.routeLoadedAt = Date.now();
      var count = remove ? existing : combos.length;
      equipment.routeMessage = (count > 1 ? count + (remove ? " rules removed. " : " rules saved. ") : remove ? "Rule removed. " : "Rule saved. ") +
        (result.issues_auto_assigned || 0) + " existing issues assigned" + routeMovedNote(result);
      if (result.issues_auto_assigned) refreshIssueViews();
      selectIssueRouting(d.plants, d.keys);
    }).catch(function (error) { equipment.routeSaving = false; equipment.routeError = error.message || "Could not save the rule."; renderRoutingDialog(); });
  }

  function renderEquipmentPanel(canManage) {
    if (!canManage) return "";
    var rows = equipment.categories.filter(matchesCategorySearch);
    return '<section class="ep-settings__panel ep-eqr" aria-labelledby="settings-equipment-title">' +
      '<div class="ep-settings__panel-intro"><h2 id="settings-equipment-title">Equipment responsibility</h2>' +
        '</div>' +
      '<div class="ep-settings__toolbar">' +
        '<label class="ep-settings__sr-only" for="settings-equipment-search">Search equipment categories</label>' +
        '<input id="settings-equipment-search" type="search" placeholder="Search equipment or person" value="' +
          escape(equipment.search) + '" data-settings-filter="equipment-search" />' +
        '<button type="button" class="ep-settings__button" data-settings-action="refresh-equipment">Refresh</button>' +
        '<button type="button" class="ep-settings__button" data-settings-action="toggle-equipment-history">' +
          (equipment.historyOpen ? "Hide change history" : "Change history") + "</button>" +
        '<button type="button" class="ep-settings__button" data-settings-action="toggle-issue-routing" aria-haspopup="dialog">Manage site issue plant exceptions and default</button>' +
      "</div>" +
      '<p class="ep-settings__result-count" role="status">' + resultCount(rows.length, equipment.categories.length) + '</p>' +
      (equipment.message ? '<p class="ep-settings__message" role="status">' + escape(equipment.message) + "</p>" : "") +
      (equipment.error ? '<p class="ep-settings__form-error" role="alert">' + escape(equipment.error) + "</p>" : "") +
      (equipment.loading && !equipment.loaded
        ? '<p class="ep-settings__empty" role="status">Loading equipment responsibilities…</p>'
        : '<div class="ep-eqr__table" role="table" aria-label="Equipment responsibility matrix">' +
          '<div class="ep-eqr__head" role="row"><span role="columnheader">Equipment category</span>' +
            '<span role="columnheader">Primary Assignee</span><span role="columnheader">Backup Assignee</span>' +
            '<span role="columnheader">Coverage</span><span role="columnheader">Responsibility</span>' +
            '<span role="columnheader">Edit</span></div>' +
          (rows.length ? rows.map(equipmentRow).join("")
            : '<p class="ep-settings__empty">No equipment category matches this search.</p>') +
        "</div>") +
      (equipment.historyOpen
        ? '<div class="ep-eqr__history">' + (equipment.historyLoading
          ? '<p class="ep-settings__empty" role="status">Loading change history…</p>'
          : equipment.history.length
            ? "<ul>" + equipment.history.map(function (entry) {
                return "<li><strong>" + escape(entry.equipment_label || entry.equipment_key) + "</strong> · " +
                  escape(entry.action) + (entry.user_name ? " · " + escape(entry.user_name) : "") +
                  "<span>" + escape(entry.actor || "Unknown") + " · " +
                  escape(entry.created_at ? new Date(entry.created_at).toLocaleString("en-IN") : "") +
                  "</span></li>";
              }).join("") + "</ul>"
            : '<p class="ep-settings__empty">No responsibility change has been recorded yet.</p>') + "</div>"
        : "") +
    "</section>";
  }

  function loadEquipment(force) {
    if (!api().can("users.manage")) return Promise.resolve();
    if (equipment.loading) return Promise.resolve();
    if (equipment.loaded && !force) return Promise.resolve();
    equipment.loading = true;
    equipment.error = "";
    render();
    return api().request("/api/equipment-responsibilities?include_routing=false").then(function (body) {
      equipment.categories = Array.isArray(body.categories) ? body.categories : [];
      equipment.holders = Array.isArray(body.holders) ? body.holders : [];
      equipment.byUser = body.by_user || {};
      equipment.loading = false;
      equipment.loaded = true;
      render();
    }).catch(function (error) {
      equipment.loading = false;
      equipment.error = error.message || "Equipment responsibilities could not be loaded.";
      render();
    });
  }

  function loadIssueRouting(force) {
    if (!api().can("users.manage") || equipment.routeSaving) return Promise.resolve();
    // A caller arriving mid-load waits for that load instead of seeing the rules missing.
    if (equipment.routeLoading) return equipment.routePromise || Promise.resolve();
    if (equipment.routeLoaded && !force) return Promise.resolve();
    equipment.routeLoading = true; equipment.routeError = "";
    renderRoutingDialog();
    equipment.routePromise = api().request("/api/equipment-responsibilities/issue-routing").then(function (body) {
      equipment.routing = body.issue_routing || {};
      equipment.plants = Array.isArray(body.plants) ? body.plants : [];
      equipment.routeLoaded = true;
      equipment.routeLoadedAt = Date.now();
      // Refresh the selected rule as well, so reopening cannot resave an old owner.
      equipment.routeDraft = routeDraftFor(equipment.routeDraft.plants, equipment.routeDraft.keys, false);
    }).catch(function (error) {
      equipment.routeLoaded = false;
      equipment.routeError = error.message || "Assignment rules could not be loaded.";
    }).finally(function () { equipment.routeLoading = false; renderRoutingDialog(); });
    return equipment.routePromise;
  }

  function loadEquipmentHistory() {
    equipment.historyLoading = true;
    render();
    return api().request("/api/equipment-responsibilities/history?limit=40").then(function (body) {
      equipment.history = Array.isArray(body.entries) ? body.entries : [];
      equipment.historyLoading = false;
      render();
    }).catch(function (error) {
      equipment.historyLoading = false;
      equipment.error = error.message || "The change history could not be loaded.";
      render();
    });
  }

  function saveCategory(key, host) {
    var row = host.querySelector('[data-eqr-row="' + key + '"]');
    if (!row) return;
    var primary = row.querySelector("[data-eqr-primary]").value || null;
    var backup = row.querySelector("[data-eqr-backup]").value || null;
    var active = row.querySelector("[data-eqr-active]").checked;
    if (primary && backup && primary === backup) {
      equipment.error = "The backup must be a different person from the primary.";
      render();
      return;
    }
    equipment.saving = key;
    equipment.error = "";
    equipment.message = "";
    render();
    api().request("/api/equipment-responsibilities/category/" + encodeURIComponent(key), {
      method: "PUT",
      body: { primary_user_id: primary, backup_user_id: backup, active: active }
    }).then(function (result) {
      equipment.saving = "";
      equipment.message = "Equipment responsibility saved across all plants. " + (result.issues_auto_assigned || 0) + " existing open issues assigned.";
      if (global.Solar91PortalToast) {
        global.Solar91PortalToast.success("Equipment responsibility saved");
      }
      return loadEquipment(true);
    }).catch(function (error) {
      equipment.saving = "";
      equipment.error = error.message || "The responsibility could not be saved.";
      render();
    });
  }

  function equipmentModalHTML(person) {
    var mine = equipment.byUser[person.id] || [];
    var cover = equipment.routeLoaded ? routeCoverage(person.id) : null;
    var rows = equipment.categories.map(function (category) {
      var entry = (category.entries || []).find(function (item) { return item.user_id === person.id; });
      var value = entry && entry.active ? entry.position : "";
      var plantRules = cover ? cover.byKey[category.key] || [] : [];
      // Plant codes are searchable too, so "PDA01" finds every equipment held there.
      var searchText = [category.label].concat(plantRules.map(function (item) { return routePlantCode(item.plant); })).join(" ").toLowerCase();
      return '<li class="ep-eqr__pick" data-eqr-pick="' + escape(searchText) + '">' +
        "<span><strong>" + escape(category.label) + "</strong><small>" +
          escape(category.area || "Plant side") +
          (category.primary && category.primary.user_id !== person.id
            ? " · primary: " + escape(category.primary.user_name || "") : "") + "</small>" +
          (plantRules.length ? '<small class="ep-cover__row">Plants: ' + coverList(plantRules.map(coverPlant), 3, ", ") + "</small>" : "") +
        "</span>" +
        '<select name="eqr:' + escape(category.key) + '" aria-label="' + escape(category.label) + '">' +
          '<option value=""' + (value ? "" : " selected") + ">None</option>" +
          '<option value="primary"' + (value === "primary" ? " selected" : "") + ">Primary</option>" +
          '<option value="backup"' + (value === "backup" ? " selected" : "") + ">Backup</option>" +
        "</select></li>";
    }).join("");
    var summary = "";
    if (!cover) {
      summary = '<p class="ep-cover ep-cover--modal ep-cover--note" role="status">Plant rules could not be loaded; only all-plant responsibility is shown.</p>';
    } else if (cover.rules) {
      var lines = [];
      if (cover.isDefault) lines.push(coverLine("Portfolio default", "unmatched issues" + coverBackup(cover.isDefault)));
      if (cover.plantWide.length) lines.push(coverLine("All equipment at", coverList(cover.plantWide.map(coverPlant), 4, ", ")));
      summary = '<div class="ep-cover ep-cover--modal"><p class="ep-cover__title">Named in <strong>' + cover.rules +
        " site issue routing rule" + (cover.rules === 1 ? "" : "s") + "</strong>; plant rules are listed under each equipment below. Edit them in Site Issue Responsibility.</p>" +
        (lines.length ? coverList(lines, 2, "") : "") + "</div>";
    }
    return '<p class="ep-eqr__modal-intro">' + escape(person.name || person.email) +
        " answers for the equipment selected here on <strong>every plant</strong>. This routes new tickets" +
        " and notifications; it grants no approval or override authority, and currently holds " + mine.length +
        " categor" + (mine.length === 1 ? "y" : "ies") + ".</p>" + summary +
      '<div class="ep-eqr__modal-tools">' +
        '<input type="search" placeholder="Search equipment" data-eqr-search aria-label="Search equipment categories" />' +
        '<button type="button" class="ep-settings__button ep-settings__button--small" data-eqr-bulk="primary">Select all as primary</button>' +
        '<button type="button" class="ep-settings__button ep-settings__button--small" data-eqr-bulk="none">Clear all</button>' +
      "</div>" +
      '<ul class="ep-eqr__picks">' + rows + "</ul>";
  }

  function modalHTML(mode, person, plantList) {
    var isProfile = mode === "profile";
    var role = person ? person.role : "Viewer";
    var selectedIds = person && person.role === "Site Engineer"
      ? (person.plants || []).map(function (plant) { return String(plant.plant_id); }) : [];
    var selectedCodes = person && person.role === "Site Engineer"
      ? (person.plants || []).map(function (plant) { return String(plant.site_code); }) : [];
    var title = mode === "invite" ? "Invite a person"
      : mode === "equipment" ? "Equipment responsibility"
      : mode === "pm-responsibility" ? "PM plant responsibility"
      : (isProfile ? "Edit person details" : "Change role");
    var plantsRequired = role === "Site Engineer";
    var fields;
    if (mode === "equipment") {
      fields = equipmentModalHTML(person);
    } else if (mode === "pm-responsibility") {
      var owned = person.pm_plant_ids || [];
      var owners = {};
      users.forEach(function (u) { (u.pm_plant_ids || []).forEach(function (id) { owners[id] = u; }); });
      fields = '<p>Choose the plants for which ' + escape(person.name) + ' owns all PM equipment. Selecting a plant transfers responsibility from its current owner; clearing it releases responsibility. Portfolio editing access is unchanged.</p>' +
        '<div class="ep-eqr__picks ep-pm-plant-picks">' + plantList.filter(function (p) {
          return String(p.status || "active").toLowerCase() !== "inactive";
        }).map(function (p) {
          var owner = owners[p.id];
          return '<label class="ep-eqr__pick"><span><strong>' + escape(p.siteCode + " · " + p.plantName) + '</strong><small>' +
            escape(owner ? owner.name + (owner.active ? "" : " (disabled)") : "Unassigned") + '</small></span>' +
            '<input type="checkbox" name="pm_plants" value="' + escape(p.id) + '"' +
            (owned.indexOf(p.id) >= 0 ? ' checked' : '') + ' /></label>';
        }).join("") + '</div>';
    } else if (isProfile) {
      var isInvited = person.invited;
      fields = '<label>Name<input name="name" required maxlength="255" value="' + escape(person.name || "") + '" /></label>' +
        '<label>Email<input name="email" type="email" maxlength="240" value="' + escape(person.email || "") + '"' +
          (isInvited ? "" : " disabled") + ' /></label>' +
        '<p>' + (isInvited ? "Updating the email address re-sends the notification and changes which Google account can sign in." :
          "This person already signs in with this Google-verified address, so it cannot be changed here.") + '</p>';
    } else {
      fields = (mode === "invite"
        ? '<label>Name<input name="name" required maxlength="255" autocomplete="name" /></label>' +
          '<label>Email<input name="email" type="email" required maxlength="240" autocomplete="email" /></label>'
        : "") +
        '<label>Role<select name="role" data-settings-role>' + renderRoleOptions(role) + '</select></label>' +
        '<label class="ep-settings__plant-field' + (plantsRequired ? "" : " is-hidden") + '" data-plant-field>' +
          'Assigned plants<select name="plants" multiple size="7" data-settings-plants' + (plantsRequired ? " required" : "") +
          '>' + selectedPlantOptions(plantList, mode === "invite" ? selectedCodes : selectedIds, mode === "invite") +
          '</select></label>' +
        '<p data-plant-help>' + (role === "Site Engineer" ? "Select one or more plants." :
        role === "Supervisor" ? "Supervisor access is read-only. Assign plants in Plant team assignments." :
        role === "Assignee" ? "All plants and equipment are available. Equipment responsibility is used for automatic assignment." :
        "Portfolio roles have access to all plants.") + '</p>';
    }
    return '<div class="ep-settings__modal" data-settings-modal>' +
      '<button class="ep-settings__backdrop" type="button" data-settings-action="close" aria-label="Close dialog"></button>' +
      '<section class="ep-settings__dialog" role="dialog" aria-modal="true" aria-labelledby="settings-dialog-title">' +
        '<header><div><p>Login access</p><h2 id="settings-dialog-title">' + escape(title) + '</h2></div>' +
          '<button type="button" class="ep-settings__icon-close" data-settings-action="close" aria-label="Close">×</button></header>' +
        '<form data-settings-form data-mode="' + escape(mode) + '"' +
          (person ? ' data-user-id="' + escape(person.id) + '" data-expected-name="' + escape(person.name || "") +
            '" data-expected-email="' + escape(person.email || "") + '"' : "") + '>' +
          fields +
          '<footer><button type="button" class="ep-settings__button" data-settings-action="close">Cancel</button>' +
            '<button type="submit" class="ep-settings__button ep-settings__button--primary">' +
              (mode === "invite" ? "Send invitation" : "Save changes") + '</button></footer>' +
        '</form>' +
      '</section>' +
    '</div>';
  }

  function closeModal() {
    if (!activeHost) return;
    var modal = activeHost.querySelector("[data-settings-modal]");
    if (modal) modal.remove();
  }

  function openModal(mode, person) {
    statusMessage = "";
    var plantsPromise = mode === "profile" ? Promise.resolve([]) : api().plants(mode === "pm-responsibility");
    plantsPromise.then(function (plantList) {
      if (!activeHost) return;
      var wrapper = document.createElement("div");
      wrapper.innerHTML = modalHTML(mode, person, plantList);
      var modal = wrapper.firstElementChild;
      activeHost.appendChild(modal);
      var first = modal.querySelector('input:not([disabled]), select');
      if (first) first.focus();
    }).catch(function (error) {
      statusMessage = error.message || "Could not load plants for access settings.";
      render();
    });
  }

  function updatePlantField(form) {
    var roleSelect = form.querySelector("[data-settings-role]");
    var plantField = form.querySelector("[data-plant-field]");
    var plantSelect = form.querySelector("[data-settings-plants]");
    var help = form.querySelector("[data-plant-help]");
    if (!roleSelect || !plantField || !plantSelect) return;
    var role = roleSelect.value;
    var needsPlants = role === "Site Engineer";
    plantField.classList.toggle("is-hidden", !needsPlants);
    plantSelect.required = needsPlants;
    if (help) {
      help.textContent = role === "Site Engineer" ? "Select one or more plants." :
        role === "Supervisor" ? "Supervisor access is read-only. Assign plants in Plant team assignments." :
        role === "Assignee" ? "All plants and equipment are available. Equipment responsibility is used for automatic assignment." :
        "Portfolio roles have access to all plants.";
    }
  }

  function wire(host) {
    if (wiredHost === host) return;
    wiredHost = host;
    host.addEventListener("change", function (event) {
      var side = event.target.getAttribute("data-handover-pick");
      if (side) {
        if (side === "from") handover.fromId = event.target.value;
        else handover.toId = event.target.value;
        handoverChanged();
        render();
        return;
      }
      var scope = event.target.getAttribute("data-handover-scope");
      if (scope) {
        handover.scopes[scope] = !!event.target.checked;
        handoverChanged();
        render();
        return;
      }
      if (event.target.getAttribute("data-removal-field") !== "ack") return;
      removal.acknowledged = !!event.target.checked;
      render();
    });
    host.addEventListener("input", function (event) {
      // Retyping the name and email that unlock "Remove permanently": the same live re-render
      // as the photo count below, so the button and the help line answer each keystroke.
      if (event.target.hasAttribute("data-removal-search")) {
        var searchAt = event.target.selectionStart;
        removal.search = event.target.value;
        render();
        var searchBox = host.querySelector("[data-removal-search]");
        if (searchBox) {
          searchBox.focus();
          try { searchBox.setSelectionRange(searchAt, searchAt); } catch (_) {}
        }
        return;
      }
      var removalField = event.target.getAttribute("data-removal-field");
      if (removalField === "name" || removalField === "email") {
        var at = event.target.selectionStart;
        if (removalField === "name") removal.typedName = event.target.value;
        else removal.typedEmail = event.target.value;
        render();
        var typed = host.querySelector('[data-removal-field="' + removalField + '"]');
        if (typed) {
          typed.focus();
          try { typed.setSelectionRange(at, at); } catch (_) {}
        }
        return;
      }
      // Typing the photo count that unlocks "Delete permanently": re-render so the button and
      // its help text react as it is typed, then put the caret back where it was.
      if (event.target.dataset.clearField === "confirmCount") {
        var caret = event.target.selectionStart;
        clearPanel.confirmCount = event.target.value;
        render();
        var confirmBox = host.querySelector('[data-clear-field="confirmCount"]');
        if (confirmBox) {
          confirmBox.focus();
          try { confirmBox.setSelectionRange(caret, caret); } catch (_) {}
        }
        return;
      }
      if (event.target.dataset.settingsFilter === "equipment-search") {
        var where = event.target.selectionStart;
        equipment.search = event.target.value;
        render();
        var box = host.querySelector('[data-settings-filter="equipment-search"]');
        if (box) { box.focus(); try { box.setSelectionRange(where, where); } catch (_) {} }
        return;
      }
      if (event.target.dataset.settingsFilter === "plant-team-search") {
        plantTeams.search = event.target.value;
        updatePlantTeamVisibility();
        return;
      }
      if (event.target.matches("[data-settings-plant-search]")) {
        plantTeams.picker.search = event.target.value;
        renderTeams();
        return;
      }
      if (event.target.matches("[data-settings-assign-search]")) {
        // renderTeams() carries the caret across on its own; the panel is all that changed.
        plantTeams.picker.search = event.target.value;
        renderTeams();
        return;
      }
      var routingSearch = event.target.getAttribute("data-routing-search");
      if (routingSearch) {
        // Filters in place: re-rendering would steal the caret and close the checklist.
        equipment.routeSearch[routingSearch] = event.target.value;
        var needle = event.target.value.trim().toLowerCase();
        var picker = event.target.closest("[data-routing-picker]");
        Array.prototype.forEach.call(picker.querySelectorAll("[data-routing-option]"), function (item) {
          item.hidden = !item.classList.contains("is-lead") && !routeMatches(item.getAttribute("data-routing-option"), needle);
        });
        return;
      }
      if (event.target.hasAttribute("data-eqr-search")) {
        var term = event.target.value.trim().toLowerCase();
        Array.prototype.forEach.call(host.querySelectorAll("[data-eqr-pick]"), function (item) {
          item.hidden = !!term && item.getAttribute("data-eqr-pick").indexOf(term) === -1;
        });
        return;
      }
      if (event.target.dataset.settingsFilter !== "search") return;
      var position = event.target.selectionStart;
      filters.search = event.target.value;
      render();
      var input = host.querySelector('[data-settings-filter="search"]');
      if (input) {
        input.focus();
        input.setSelectionRange(position, position);
      }
    });
    host.addEventListener("change", function (event) {
      var pickedPlant = event.target.getAttribute("data-routing-plant");
      var pickedKey = event.target.getAttribute("data-routing-key");
      if (pickedPlant !== null || pickedKey !== null) {
        var current = equipment.routeDraft;
        selectIssueRouting(
          pickedPlant !== null ? toggleRoutePick(current.plants, pickedPlant, event.target.checked) : current.plants,
          pickedKey !== null ? toggleRoutePick(current.keys, pickedKey, event.target.checked) : current.keys,
          true);
        return;
      }
      var routingField = event.target.dataset.routingField;
      if (routingField) {
        var draft = equipment.routeDraft;
        equipment.routeError = ""; equipment.routeMissing = "";
        draft[routingField] = routingField === "applyExisting" ? event.target.checked : event.target.value;
        if (routingField === "primary" || routingField === "backup") draft.ownersTouched = true;
        // Every field can change the Save button's meaning ("Assign open issues"), so redraw.
        renderRoutingDialog();
        return;
      }
      if (event.target.hasAttribute("data-settings-retention-days")) retention.days = event.target.value;
      if (event.target.hasAttribute("data-settings-purge-days")) {
        retention.purgeDays = event.target.value;
        retention.preview = null;
        var stale = host.querySelector('[data-settings-action="purge-older"]');
        if (stale) stale.disabled = true;
        return;
      }
      var field = event.target.dataset.retentionField;
      if (field) {
        retention[field] = field === "automatic" ? event.target.checked : event.target.value;
        retention.preview = null;
        render();
        return;
      }
      var clearField = event.target.dataset.clearField;
      // The typed confirmation is handled on "input" so the button unlocks as it is typed;
      // here only the filters matter, and changing any of them invalidates the measurement
      // a deletion would have been authorised by.
      if (clearField && clearField !== "confirmCount") {
        clearPanel[clearField] = event.target.value;
        resetClearPreview();
        render();
        var again = host.querySelector('[data-clear-field="' + clearField + '"]');
        if (again && again !== event.target) again.focus();
        return;
      }
      if (event.target.dataset.settingsFilter === "role") {
        filters.role = event.target.value;
        render();
      } else if (event.target.dataset.settingsFilter === "status") {
        filters.status = event.target.value;
        render();
      } else if (event.target.matches("[data-settings-supervisor]")) {
        // Into the draft only. Nothing is written until Save -- replacing a Supervisor takes
        // their read access to the plant away.
        var supervisorPlantId = event.target.getAttribute("data-settings-supervisor");
        var supervisorPlant = plantTeams.plants.find(function (row) {
          return String(row.id) === supervisorPlantId;
        });
        if (supervisorPlant) {
          var supervisorDraft = plantDraft(supervisorPlant);
          supervisorDraft.supervisorId = event.target.value;
          plantTeams.drafts[supervisorPlantId] = supervisorDraft;
          render();
        }
      } else if (event.target.matches("[data-settings-role]")) {
        updatePlantField(event.target.form);
      }
    });
    // "+N more" opens on hover and stays open while the pointer is inside that list (the revealed
    // items push the button away). Mouse only: a tap's synthetic hover would open then shut it.
    var coverHover = new Set();
    function setCover(list, open) {
      var rest = list.querySelector(":scope > .ep-cover__rest"), more = list.querySelector(":scope > .ep-cover__more");
      if (!open) { list.removeAttribute("data-cover-hover"); coverHover.delete(list); }
      if (!rest || !more) return;
      rest.hidden = !open;
      more.setAttribute("aria-expanded", String(open));
      more.textContent = open ? "Less" : "+" + more.getAttribute("data-cover-count") + " more";
    }
    host.addEventListener("pointerover", function (event) {
      if (event.pointerType !== "mouse") return;
      var more = event.target.closest("[data-cover-more]");
      if (!more || more.getAttribute("aria-expanded") === "true") return;
      var list = more.closest("[data-cover-list]");
      list.setAttribute("data-cover-hover", "");
      coverHover.add(list);
      setCover(list, true);
    });
    host.addEventListener("pointerout", function (event) {
      if (event.pointerType !== "mouse" || !coverHover.size) return;
      coverHover.forEach(function (list) {
        if (!event.relatedTarget || !list.contains(event.relatedTarget)) setCover(list, false);
      });
    });
    host.addEventListener("click", function (event) {
      // A checklist closes when anything outside it is clicked, including the other checklist.
      Array.prototype.forEach.call(host.querySelectorAll("[data-routing-picker][open]"), function (picker) {
        if (!picker.contains(event.target)) picker.open = false;
      });
      var coverMore = event.target.closest("[data-cover-more]");
      if (coverMore) {
        // A click is deliberate: it toggles and no longer closes when the pointer leaves.
        var coverListEl = coverMore.closest("[data-cover-list]");
        var opening = coverMore.getAttribute("aria-expanded") !== "true";
        setCover(coverListEl, false);
        if (opening) setCover(coverListEl, true);
        return;
      }
      // ── Plant & engineer assignments ──────────────────────────────────────────────────
      var viewButton = event.target.closest("[data-settings-view]");
      if (viewButton) {
        plantTeams.view = viewButton.getAttribute("data-settings-view") === "engineer"
          ? "engineer" : "plant";
        // The filter is deliberately KEPT across the toggle: "3 engineers with no plant" is the
        // reason someone switches to the engineer view in the first place.
        plantTeams.picker = { plantId: "", accountId: "", search: "" };
        renderTeams();
        return;
      }
      var chipButton = event.target.closest("[data-settings-chip]");
      if (chipButton) {
        var chip = chipButton.getAttribute("data-settings-chip");
        // Pressing the active chip again clears it.
        plantTeams.chip = plantTeams.chip === chip ? "" : chip;
        // "engineers with no plant" is only answerable in the engineer view, so it takes you
        // there rather than showing an empty plant grid.
        if (plantTeams.chip === "no-plant") plantTeams.view = "engineer";
        if (plantTeams.chip === "no-engineer") plantTeams.view = "plant";
        plantTeams.picker = { plantId: "", accountId: "", search: "" };
        renderTeams();
        return;
      }
      var addPlant = event.target.closest("[data-settings-add-plant]");
      if (addPlant) {
        plantTeams.picker = { plantId: "",
          accountId: addPlant.getAttribute("data-settings-add-plant"), search: "" };
        renderTeams();
        var plantSearch = host.querySelector("[data-settings-plant-search]");
        // preventScroll: focusing inside the scrollable card grid would otherwise drag the list
        // to this card and undo the scroll position renderTeams() just put back. The reader
        // clicked this card, so it is on screen already.
        if (plantSearch) plantSearch.focus({ preventScroll: true });
        return;
      }
      var plantPick = event.target.closest("[data-settings-plant-pick]");
      if (plantPick) {
        // Adding a plant from the engineer side is the same per-plant save the plant side makes:
        // that plant's engineers, plus this one. There is no Save button on an engineer card, so
        // -- exactly like the chip's x -- it is written straight away.
        var addPlantId = plantPick.getAttribute("data-settings-plant-pick");
        var addAccountId = plantPick.getAttribute("data-account-id");
        var targetPlant = plantTeams.plants.find(function (row) {
          return String(row.id) === addPlantId;
        });
        if (targetPlant) {
          var addDraft = plantDraft(targetPlant);
          if (addDraft.engineerIds.indexOf(addAccountId) === -1) {
            addDraft.engineerIds = addDraft.engineerIds.concat([addAccountId]);
          }
          plantTeams.drafts[addPlantId] = addDraft;
          plantTeams.picker = { plantId: "", accountId: "", search: "" };
          renderTeams();
          savePlantTeam(addPlantId);
        }
        return;
      }
      var assignOpen = event.target.closest("[data-settings-assign-open]");
      if (assignOpen) {
        plantTeams.picker = { plantId: assignOpen.getAttribute("data-settings-assign-open"),
          accountId: "", search: "" };
        renderTeams();
        var pickerSearch = host.querySelector("[data-settings-assign-search]");
        if (pickerSearch) pickerSearch.focus({ preventScroll: true });
        return;
      }
      if (event.target.closest("[data-settings-assign-cancel]")) {
        plantTeams.picker = { plantId: "", accountId: "", search: "" };
        renderTeams();
        return;
      }
      var assignPick = event.target.closest("[data-settings-assign-pick]");
      if (assignPick) {
        var pickPlantId = assignPick.getAttribute("data-plant-id");
        var pickPlant = plantTeams.plants.find(function (row) {
          return String(row.id) === pickPlantId;
        });
        if (pickPlant) {
          var pickDraft = plantDraft(pickPlant);
          var pickedId = assignPick.getAttribute("data-settings-assign-pick");
          if (pickDraft.engineerIds.indexOf(pickedId) === -1) pickDraft.engineerIds.push(pickedId);
          plantTeams.drafts[pickPlantId] = pickDraft;
          plantTeams.picker.search = "";
          renderTeams();
          var reopened = host.querySelector("[data-settings-assign-search]");
          if (reopened) reopened.focus({ preventScroll: true });
        }
        return;
      }
      var unassign = event.target.closest("[data-settings-unassign]");
      if (unassign) {
        var unassignPlantId = unassign.getAttribute("data-plant-id");
        var unassignPlant = plantTeams.plants.find(function (row) {
          return String(row.id) === unassignPlantId;
        });
        if (unassignPlant) {
          var unassignDraft = plantDraft(unassignPlant);
          var removeId = unassign.getAttribute("data-settings-unassign");
          unassignDraft.engineerIds = unassignDraft.engineerIds.filter(function (id) {
            return id !== removeId;
          });
          plantTeams.drafts[unassignPlantId] = unassignDraft;
          renderTeams();
          // From the engineer view there is no per-plant Save button to press, so that chip's ×
          // saves straight away -- after asking, because it takes access away.
          if (unassign.getAttribute("data-immediate") === "1") {
            var who = engineerAccount(removeId);
            if (global.confirm("Remove " + ((who && who.name) || "this engineer") + " from " +
                unassignPlant.site_code + "? Their register entry there is removed too.")) {
              savePlantTeam(unassignPlantId);
            } else {
              delete plantTeams.drafts[unassignPlantId];
              renderTeams();
            }
          }
        }
        return;
      }
      var savePlant = event.target.closest("[data-settings-save-plant]");
      if (savePlant) {
        savePlantTeam(savePlant.getAttribute("data-settings-save-plant"));
        return;
      }
      var discardPlant = event.target.closest("[data-settings-discard-plant]");
      if (discardPlant) {
        delete plantTeams.drafts[discardPlant.getAttribute("data-settings-discard-plant")];
        plantTeams.picker = { plantId: "", accountId: "", search: "" };
        renderTeams();
        return;
      }
      var fixRegister = event.target.closest("[data-settings-fix-register]");
      if (fixRegister) {
        fixEngineerRegister(fixRegister.getAttribute("data-settings-fix-register"));
        return;
      }
      var transfer = event.target.closest("[data-settings-transfer]");
      if (transfer) {
        // The same move the register page performs, so there is ONE move flow rather than two
        // that can drift. An O&M Head can start it here without waiting for a request.
        var transferAccount = engineerAccount(transfer.getAttribute("data-settings-transfer"));
        plantTeams.message = (transferAccount ? transferAccount.name : "This engineer") +
          " is moved from the Site Engineer and Security register, where the move carries their " +
          "mobile number and reporting manager across. Opening it now\u2026";
        renderTeams();
        openSecurityPage();
        return;
      }
      var addDetails = event.target.closest("[data-settings-add-details]");
      if (addDetails) {
        plantTeams.message = "Mobile numbers and reporting managers are filled in on the Site " +
          "Engineer and Security register. Opening it now\u2026";
        renderTeams();
        openSecurityPage();
        return;
      }

      var button = event.target.closest("[data-settings-action]");
      if (!button) return;
      var action = button.dataset.settingsAction;
      var person = users.find(function (item) { return item.id === button.dataset.userId; });
      if (action === "refresh") {
        statusMessage = "";
        loadUsers();
      } else if (action === "show-disabled") {
        filters.status = "all";
        render();
      } else if (action === "refresh-storage") {
        storageMessage = "";
        loadStorageUsage(true);
      } else if (action === "save-retention") {
        saveRetention(host);
      } else if (action === "preview-purge") {
        previewPurge(host);
      } else if (action === "purge-older") {
        purgeOlderThan();
      } else if (action === "clear-check") {
        checkClearRange();
      } else if (action === "clear-purge") {
        runClearPurge();
      } else if (action === "clear-delete") {
        runClearDelete();
      } else if (action === "purge-originals") {
        if (!retention.settings || storageLoading) return;
        retention.purgeDays = retention.settings.days;
        retention.purgeCategory = retention.settings.category || "";
        retention.purgePlantId = retention.settings.plant_id || "";
        retention.preview = null;
        render();
        previewPurge(host);
      } else if (action === "refresh-equipment") {
        equipment.message = "";
        loadEquipment(true);
        if (equipment.routeOpen) loadIssueRouting(true);
      } else if (action === "refresh-plant-teams") {
        plantTeams.message = "";
        loadPlantTeams(true);
      } else if (action === "toggle-issue-routing" || action === "open-issue-routing") {
        openIssueRouting();
      } else if (action === "close-issue-routing") {
        closeIssueRouting();
      } else if (action === "view-portfolio-equipment") {
        closeIssueRouting();
        var portfolio = host.querySelector("#settings-equipment-title");
        if (portfolio) {
          portfolio.setAttribute("tabindex", "-1");
          portfolio.focus({preventScroll: true});
          portfolio.scrollIntoView({block: "start"});
        }
      } else if (action === "reload-issue-routing") {
        if (!equipment.loaded) loadEquipment(false);
        loadIssueRouting(true);
      } else if (action === "toggle-equipment-history") {
        equipment.historyOpen = !equipment.historyOpen;
        if (equipment.historyOpen) loadEquipmentHistory();
        else render();
      } else if (action === "save-issue-routing") {
        saveIssueRouting(false);
      } else if (action === "remove-issue-routing") {
        saveIssueRouting(true);
      } else if (action === "routing-select-all" || action === "routing-clear") {
        var which = button.dataset.picker, chosen = equipment.routeDraft;
        var term = equipment.routeSearch[which].trim().toLowerCase();
        var all = action === "routing-clear" ? [] : which === "plant"
          ? equipment.plants.filter(function (p) { return p.active && routeMatches(routePlantLabel(p.id), term); }).map(function (p) { return p.id; })
          : equipment.categories.filter(function (c) { return routeMatches(c.label, term); }).map(function (c) { return c.key; });
        selectIssueRouting(which === "plant" ? all : chosen.plants, which === "key" ? all : chosen.keys, true);
      } else if (action === "edit-issue-routing") {
        var identity = button.dataset.ruleKey.split(":");
        selectIssueRouting([identity[0]], [identity[1]]);
        var field = host.querySelector('[data-routing-picker="plant"] summary');
        if (field) field.focus();
      } else if (action === "save-equipment") {
        saveCategory(button.dataset.equipmentKey, host);
      } else if (action === "edit-equipment" && person) {
        // Plant rules are only fetched on this explicit open, and reused for a minute.
        var routesStale = !equipment.routeLoaded || Date.now() - (equipment.routeLoadedAt || 0) > 60000;
        Promise.all([loadEquipment(false), loadIssueRouting(routesStale)]).then(function () { openModal("equipment", person); });
      } else if (action === "edit-pm-responsibility" && person && person.active && person.role === "Assignee") {
        openModal("pm-responsibility", person);
      } else if (action === "invite") {
        openModal("invite");
      } else if (action === "edit-access" && person) {
        openModal("access", person);
      } else if (action === "edit-profile" && person) {
        openModal("profile", person);
      } else if (action === "open-handover") {
        closeHandover();
        handover.open = true;
        statusMessage = "";
        render();
      } else if (action === "handover-close") {
        closeHandover();
        render();
      } else if (action === "handover-check") {
        runHandover(false);
      } else if (action === "handover-apply") {
        runHandover(true);
      } else if (action === "remove-person" && canRemovePeople()) {
        openRemovalPicker();
      } else if (action === "removal-pick" && person && !person.is_self && canRemovePeople()) {
        openRemoval(person);
      } else if (action === "removal-close") {
        closeRemoval();
        render();
      } else if (action === "removal-back") {
        // Stepping back gives up everything the later stages collected, so a stage is never
        // arrived at pre-satisfied: the tick and the two typed fields are asked for again.
        removal.acknowledged = false;
        removal.typedName = "";
        removal.typedEmail = "";
        // Back out of step 1 and the choice of person goes with it, returning to the picker
        // with the search still typed.
        if (removal.stage <= 1) {
          removal.person = null;
          removal.stage = 0;
          removal.traces = [];
          removal.registerPlants = [];
          removal.canRemove = false;
          removal.blockedReason = "";
        } else {
          removal.stage = removal.stage - 1;
        }
        removal.error = "";
        render();
        if (!removal.person) {
          var backBox = host.querySelector("[data-removal-search]");
          if (backBox) backBox.focus();
        }
      } else if (action === "removal-next") {
        if (removal.stage === 1 && removal.canRemove && !removal.loading) removal.stage = 2;
        else if (removal.stage === 2 && removal.acknowledged) removal.stage = 3;
        removal.error = "";
        render();
      } else if (action === "removal-confirm") {
        submitRemoval();
      } else if (action === "close") {
        closeModal();
      } else if (action === "resend" && person) {
        button.disabled = true;
        api().request("/api/users/" + encodeURIComponent(person.id) + "/resend-invite", { method: "POST" })
          .then(function (result) {
            statusMessage = result.email_sent ? "Invitation resent to " + person.email + "." :
              (result.email_note || "The invitation could not be sent.");
            render();
          }).catch(function (error) {
            statusMessage = error.message || "Could not resend the invitation.";
            render();
          });
      } else if (action === "toggle-active" && person) {
        var nextActive = !person.active;
        // Disabling a Site Engineer also takes them off every plant's register, so the
        // confirmation says so rather than springing it on the operator afterwards.
        var alsoRegister = !nextActive && person.role === "Site Engineer";
        if (!global.confirm((nextActive ? "Enable" : "Disable") + " login access for " +
            (person.name || person.email) + "?" +
            (alsoRegister
              ? "\n\nThis also removes them from every plant's Site Engineer and Security " +
                "register. You can undo that straight afterwards."
              : ""))) return;
        button.disabled = true;
        api().request("/api/users/" + encodeURIComponent(person.id) + "/active", {
          method: "PATCH",
          body: { is_active: nextActive }
        }).then(function (result) {
          // Disabling someone takes their row out of the list under the default filter, so the
          // message says where they went rather than letting the row appear to vanish.
          statusMessage = nextActive
            ? "Login access enabled."
            : "Login access disabled." + (filters.status === "enabled"
                ? " They are no longer shown in this list \u2014 choose \u201cDisabled accounts\u201d to find them."
                : "");
          announceRegisterRemoval(person.id, person.name,
            ((result && result.register_changes) || {}).removed);
          if (plantTeams.loaded) loadPlantTeams(true);
          return loadUsers();
        }).catch(function (error) {
          statusMessage = error.message || "Could not update login access.";
          render();
        });
      }
    });
    host.addEventListener("click", function (event) {
      var bulk = event.target.closest("[data-eqr-bulk]");
      if (!bulk) return;
      var value = bulk.getAttribute("data-eqr-bulk") === "primary" ? "primary" : "";
      Array.prototype.forEach.call(host.querySelectorAll("[data-eqr-pick]"), function (item) {
        if (item.hidden) return;
        var select = item.querySelector("select");
        if (select) select.value = value;
      });
    });
    host.addEventListener("submit", function (event) {
      var form = event.target;

      if (!form.matches("[data-settings-form]")) return;
      event.preventDefault();
      var submit = form.querySelector('[type="submit"]');
      if (submit.disabled) return;
      submit.disabled = true;
      var values = new FormData(form);
      var mode = form.dataset.mode;
      var request;
      if (mode === "invite") {
        var inviteRole = String(values.get("role") || "Viewer");
        var invitePlantSelect = form.querySelector("[data-settings-plants]");
        var invitePlants = inviteRole === "Site Engineer" && invitePlantSelect
          ? Array.from(invitePlantSelect.selectedOptions).map(function (option) { return option.value; })
          : [];
        request = api().request("/api/users/invite", {
          method: "POST",
          body: {
            name: String(values.get("name") || "").trim(),
            email: String(values.get("email") || "").trim(),
            role: inviteRole,
            plants: invitePlants
          }
        }).then(function (result) {
          statusMessage = result.email_sent
            ? "Invitation sent to " + result.email + "."
            : "Account saved for " + result.email + ". " + (result.email_note || "Invitation email was not sent.");
        });
      } else if (mode === "equipment") {
        var items = [];
        Array.prototype.forEach.call(form.querySelectorAll("[data-eqr-pick] select"), function (select) {
          if (!select.value) return;
          items.push({
            equipment_key: select.name.slice(4),
            position: select.value,
            active: true
          });
        });
        request = api().request("/api/equipment-responsibilities/user/" +
          encodeURIComponent(form.dataset.userId), { method: "PUT", body: { items: items } })
          .then(function (result) {
            statusMessage = "Equipment responsibility saved for every plant. " + (result.issues_auto_assigned || 0) + " existing open issues assigned.";
            equipment.message = "";
            return loadEquipment(true);
          });
      } else if (mode === "pm-responsibility") {
        var pmIds = values.getAll("pm_plants");
        var transfers = users.filter(function (u) { return u.id !== form.dataset.userId; }).reduce(function (n, u) {
          return n + (u.pm_plant_ids || []).filter(function (id) { return pmIds.indexOf(id) >= 0; }).length;
        }, 0);
        if (transfers && !global.confirm("Transfer PM responsibility for " + transfers + " plant(s) from their current Assignee(s)?")) {
          submit.disabled = false; return;
        }
        request = api().request("/api/users/" + encodeURIComponent(form.dataset.userId) + "/pm-responsibility", {
          method: "PUT", body: { plant_ids: pmIds }
        }).then(function () {
          statusMessage = "PM responsibility saved for " + pmIds.length + " plants.";
          if (global.Solar91PortalData && global.Solar91PortalData.invalidate) global.Solar91PortalData.invalidate(true);
          else document.dispatchEvent(new CustomEvent("portal:data-invalidated"));
          return api().plants(true).catch(function () {});
        });
      } else if (mode === "access") {
        var role = String(values.get("role") || "");
        var plantSelect = form.querySelector("[data-settings-plants]");
        var plantIds = role === "Site Engineer" && plantSelect
          ? Array.from(plantSelect.selectedOptions).map(function (option) { return option.value; })
          : [];
        var accessUserId = form.dataset.userId;
        var accessName = (users.find(function (item) { return item.id === accessUserId; }) || {}).name;
        request = api().request("/api/users/" + encodeURIComponent(accessUserId) + "/access", {
          method: "PUT",
          body: { role: role, plant_ids: plantIds }
        }).then(function (result) {
          statusMessage = role === "Assignee"
            ? "Role saved. Equipment responsibility continues to control automatic assignment."
            : "Role and plant access saved.";
          // A disable or a role change away from Site Engineer takes register entries off every
          // plant. That is invisible from this screen, so it is announced by name and by plant,
          // with an Undo that stays up until it is dismissed.
          var changes = (result && result.register_changes) || {};
          announceRegisterRemoval(accessUserId, accessName, changes.removed);
          if (plantTeams.loaded) loadPlantTeams(true);
        });
      } else {
        var profile = {
          name: String(values.get("name") || "").trim(),
          expected_name: form.dataset.expectedName,
          expected_email: form.dataset.expectedEmail
        };
        if (!form.querySelector('[name="email"]').disabled) {
          profile.email = String(values.get("email") || "").trim();
        }
        request = api().request("/api/users/" + encodeURIComponent(form.dataset.userId) + "/profile", {
          method: "PATCH",
          body: profile
        }).then(function (result) {
          statusMessage = result.email_sent
            ? "Person details saved and invitation sent to " + result.email + "."
            : "Person details saved.";
        });
      }
      request.then(function () {
        closeModal();
        return loadUsers();
      }).catch(function (error) {
        submit.disabled = false;
        var errorEl = form.querySelector("[data-form-error]");
        if (!errorEl) {
          errorEl = document.createElement("p");
          errorEl.className = "ep-settings__form-error";
          errorEl.setAttribute("role", "alert");
          errorEl.setAttribute("data-form-error", "");
          form.insertBefore(errorEl, form.querySelector("footer"));
        }
        errorEl.textContent = error.message || "Could not save login access changes.";
      });
    });
    host.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && host.querySelector("[data-settings-modal]")) closeModal();
    });
  }

  function renderPage(host) {
    if (!host) throw new Error("Settings host element is missing.");
    if (activeHost && equipment.routeOpen) closeIssueRouting();
    activeHost = host;
    wire(host);
    statusMessage = "";
    equipment.routeOpen = false;
    loadUsers();
    loadStorageUsage(false);
    loadRetention();
    loadClearPlants();
    loadEquipment(true);
    loadPlantTeams(false);
  }

  global.Solar91PortalSettings = { render: renderPage };
}(window));