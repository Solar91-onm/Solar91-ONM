/**
 * Security register: site engineers and guards are stored with their plant.
 * The server scopes plants, redacts contact details by role, and enforces writes.
 */
(function (global) {
  "use strict";

  var api = global.Solar91PortalAPI;
  var fmt = global.Solar91PortalFormat;
  var plants = [];
  var editing = false;
  var drafts = null;
  var dirty = Object.create(null);
  var saving = false;
  var notice = "";
  var noticeIsError = false;
  var registerSearch = "";
  var registerSort = { column: 0, direction: "ascending" };
  var sortableRegisterColumns = [0, 1, 2, 4, 6];
  var filterText = "";
  var filterSiteCode = "";
  var wiredContainer = null;
  // The person currently being moved: which plant they sit on, whether they are an engineer or a
  // guard, and their index in that plant's array. Null when no move is being set up.
  var moving = null;
  var movePending = false;
  // A Site Engineer's self-reported "I need access to another plant" requests, awaiting
  // confirmation by an O&M Head or Assignee -- the same people who can edit this register.
  // Confirming only ADDS the requested plant; it never removes the plant(s) they already have.
  var relocationRequests = [];
  var relocationLoading = false;
  var relocationError = "";
  var relocationBusy = Object.create(null);
  // The reviewer's reason for turning a request down. The reject endpoint has always accepted a
  // note; the page used to post {} and throw the reviewer's words away.
  var relocationRejecting = "";
  var relocationRejectNote = "";
  // Site Engineer accounts, for linking a free-text register row to the person's login. Loaded
  // once, only for roles that can edit the register, and only when the picker is first opened --
  // nobody who cannot link needs the list.
  var accountOptions = { rows: [], loaded: false, loading: false, error: "" };
  // Which register row is being linked: {siteCode, index}, or null.
  var linking = null;
  var linkSearch = "";

  function canEdit() {
    // Editing the register is gated the same as moving a person between plants: the O&M Head and
    // Assignees. The server enforces it too (the security-contacts write, not plants.manage), and
    // scopes an Assignee to their assigned plants.
    var user = api && api.currentUser ? api.currentUser() : null;
    var role = user && user.role;
    return role === "O&M Head" || role === "Assignee";
  }

  // Moving a person between plants is a two-plant write, gated the same way the Inverter Health
  // unit-config save is: the O&M Head and Assignees. Every other role reads the register.
  function canMove() {
    var user = api && api.currentUser ? api.currentUser() : null;
    var role = user && user.role;
    return role === "O&M Head" || role === "Assignee";
  }

  // Reviewing relocation requests is asked of the server, not worked out from the role here: the
  // server sends the permission list it will itself enforce (see app/auth/router.py), so the card
  // can never be offered to someone the API will then refuse. A backend that predates this feature
  // simply does not list the permission, and the card stays away instead of showing a 403.
  function canManageRelocation() {
    return !!(api && api.can && api.can("relocation_requests.manage"));
  }

  function loadRelocationRequests(container) {
    if (!canManageRelocation()) { relocationRequests = []; return; }
    relocationLoading = true;
    relocationError = "";
    api.request("/api/relocation-requests").then(function (rows) {
      relocationLoading = false;
      relocationRequests = rows || [];
      render(container);
    }).catch(function (error) {
      relocationLoading = false;
      relocationError = (error && error.message) || "Could not load relocation requests.";
      render(container);
    });
  }

  function relocationRequestsHTML() {
    if (!canManageRelocation()) return "";
    if (!relocationLoading && !relocationError && !relocationRequests.length) return "";
    var body;
    if (relocationLoading) {
      body = '<p class="ep-security__relocation-status">Loading…</p>';
    } else if (relocationError) {
      body = '<p class="ep-security__relocation-status is-error" role="alert">' + fmt.escape(relocationError) +
        ' <button type="button" data-relocation-retry>Try again</button></p>';
    } else {
      body = '<ul class="ep-security__relocation-list">' + relocationRequests.map(function (req) {
        var busy = !!relocationBusy[req.id];
        var transfer = req.requestKind === "transfer";
        // The two kinds are decided differently -- one withdraws access, the other does not -- so
        // they must never look alike in the queue.
        var badge = transfer
          ? '<span class="ep-security__relocation-kind is-transfer">Transfer</span>'
          : '<span class="ep-security__relocation-kind is-add">Added access</span>';
        var summary = transfer
          ? '<strong>' + fmt.escape(req.userName || "Someone") + '</strong> has moved: ' +
            '<span class="ep-security__relocation-route">' +
              '<span class="ep-security__relocation-from">' + fmt.escape(req.fromSiteCode) + '</span>' +
              '<span aria-hidden="true"> \u2192 </span>' +
              '<span class="ep-security__relocation-to">' + fmt.escape(req.toSiteCode) + '</span>' +
            '</span>' +
            '<span class="ep-security__relocation-consequence">Confirming grants access at ' +
              fmt.escape(req.toSiteCode) + ' and withdraws access at EVERY plant they hold ' +
              'today, starting with ' + fmt.escape(req.fromSiteCode) + '. Their register entry, ' +
              'mobile number and reporting manager move with them.</span>'
          : '<strong>' + fmt.escape(req.userName || "Someone") + '</strong> (currently on ' +
            '<strong>' + fmt.escape(req.fromSiteCode) + '</strong>) wants access to <strong>' +
            fmt.escape(req.toSiteCode) + '</strong> as well' +
            '<span class="ep-security__relocation-consequence">Confirming adds ' +
              fmt.escape(req.toSiteCode) + '. Access at ' + fmt.escape(req.fromSiteCode) +
              ' is kept.</span>';
        var rejecting = relocationRejecting === req.id;
        return '<li class="ep-security__relocation-item">' +
          '<div class="ep-security__relocation-info">' + badge + summary +
            (req.note ? '<div class="ep-security__relocation-note">\u201c' + fmt.escape(req.note) + '\u201d</div>' : "") +
            (rejecting
              ? '<div class="ep-security__relocation-reject-form">' +
                  '<label for="ep-reloc-note-' + fmt.escape(req.id) + '">Why is this being ' +
                    'turned down? The requester sees this.</label>' +
                  '<textarea id="ep-reloc-note-' + fmt.escape(req.id) + '" rows="2" ' +
                    'maxlength="1000" data-relocation-reject-note ' +
                    'placeholder="Optional, but far more use than a bare rejection">' +
                    fmt.escape(relocationRejectNote) + '</textarea>' +
                '</div>'
              : "") +
          '</div>' +
          '<div class="ep-security__relocation-actions">' +
            (rejecting
              ? '<button type="button" class="ep-security__relocation-reject" ' +
                  'data-relocation-reject-send="' + fmt.escape(req.id) + '"' +
                  (busy ? " disabled" : "") + '>' + (busy ? "Working\u2026" : "Send rejection") + '</button>' +
                '<button type="button" data-relocation-reject-cancel' +
                  (busy ? " disabled" : "") + '>Cancel</button>'
              : '<button type="button" class="ep-security__relocation-confirm" data-relocation-confirm="' +
                  fmt.escape(req.id) + '"' + (busy ? " disabled" : "") + '>' +
                  (busy ? "Working\u2026" : "Confirm") + '</button>' +
                '<button type="button" class="ep-security__relocation-reject" data-relocation-reject="' +
                  fmt.escape(req.id) + '"' + (busy ? " disabled" : "") + '>Reject</button>') +
          '</div>' +
        '</li>';
      }).join("") + '</ul>';
    }
    return '<div class="ep-pt__card ep-security__relocation-card" id="ep-security-requests">' +
      '<h2 class="ep-security__relocation-title">Pending plant access requests' +
        (relocationRequests.length
          ? '<span class="ep-security__relocation-count">' + relocationRequests.length + '</span>'
          : "") +
      '</h2>' + body +
    '</div>';
  }

  /** How many requests are waiting, for the badge beside the page title. */
  function pendingRequestCount() {
    return canManageRelocation() ? relocationRequests.length : 0;
  }

  function confirmRelocationRequest(container, id) {
    if (relocationBusy[id]) return;
    relocationBusy[id] = true;
    render(container);
    api.request("/api/relocation-requests/" + id + "/confirm", { method: "POST", body: {} })
      .then(function (result) {
        delete relocationBusy[id];
        relocationRequests = relocationRequests.filter(function (req) { return req.id !== id; });
        render(container);
        // The decision note now states what actually happened to the register -- which plant the
        // entry moved from, and whether the mobile number and reporting manager came with it --
        // so it is the message, not a caveat appended to one.
        var decisionNote = result && result.decisionNote;
        showNotice(container, decisionNote || "Confirmed. The register has been updated.", false);
        // The register entry (added, not moved) is stored; the cached plant list the rest of the
        // portal reads must not stay stale, mirroring the existing manual "Move" button.
        api.plants(true).then(function (rows) {
          plants = rows.slice().sort(function (a, b) { return a.siteCode.localeCompare(b.siteCode); });
          render(container);
        }).catch(function (error) {
          showNotice(container, "Confirmed, but other portal views could not refresh: " +
            ((error && error.message) || "please reload the page."), true);
        });
      }).catch(function (error) {
        delete relocationBusy[id];
        render(container);
        showNotice(container, "Could not confirm this request: " +
          ((error && error.message) || "please try again."), true);
      });
  }

  /**
   * Turn a request down, WITH the reviewer's reason.
   *
   * The reject endpoint has accepted a `note` since it was written; this page used to post an
   * empty body, so every reason a reviewer typed was discarded and the requester saw a bare
   * "rejected" with nothing to act on.
   */
  function rejectRelocationRequest(container, id) {
    if (relocationBusy[id]) return;
    var note = relocationRejectNote.trim();
    relocationBusy[id] = true;
    render(container);
    api.request("/api/relocation-requests/" + id + "/reject", {
      method: "POST",
      body: { note: note || null }
    })
      .then(function () {
        delete relocationBusy[id];
        relocationRequests = relocationRequests.filter(function (req) { return req.id !== id; });
        relocationRejecting = "";
        relocationRejectNote = "";
        render(container);
        showNotice(container, note
          ? "Request rejected, with your reason."
          : "Request rejected.", false);
      }).catch(function (error) {
        delete relocationBusy[id];
        render(container);
        showNotice(container, "Could not reject this request: " +
          ((error && error.message) || "please try again."), true);
      });
  }

  function loadAccountOptions(container) {
    if (accountOptions.loaded || accountOptions.loading || !canEdit()) return;
    accountOptions.loading = true;
    accountOptions.error = "";
    api.request("/api/users/site-engineers").then(function (rows) {
      accountOptions.rows = Array.isArray(rows) ? rows : [];
      accountOptions.loaded = true;
      accountOptions.loading = false;
      render(container);
    }).catch(function (error) {
      accountOptions.loading = false;
      accountOptions.error = (error && error.message) || "The account list could not be loaded.";
      render(container);
    });
  }

  /** The account a register row is linked to, if that account is one we know about. */
  function accountFor(userId) {
    if (!userId) return null;
    return accountOptions.rows.find(function (row) { return row.id === userId; }) || null;
  }

  function isLinking(siteCode, index) {
    return !!linking && linking.siteCode === siteCode && linking.index === index;
  }

  /**
   * Whether one register row is tied to a login account -- shown only while that row is open.
   *
   * A linked row is kept in step automatically: every path that changes a Site Engineer's plants
   * reconciles it. An unlinked row is free text -- valid, and the normal state for the guards and
   * contractors the register also holds, who have no portal login at all.
   *
   * This used to be shown on every row at all times, which put a "Not linked" chip beside fifty
   * names that were never going to have an account and buried the handful that mattered. The state
   * is only ever actionable while a row is being edited -- that is the only place the "Link to
   * account" control can appear -- so that is the only place it is now shown. Nothing about
   * linking itself changed, and a reader with no edit rights sees an uncluttered register.
   */
  function linkIndicator(contact, kind, index, siteCode, editingRow) {
    if (kind !== "engineer") return "";
    if (!editingRow || !canEdit() || isLinking(siteCode, index)) return "";
    var account = accountFor(contact.userId);
    if (contact.userId) {
      var who = account ? (account.name || account.email || "an account") : "an account";
      return '<span class="ep-security__link is-linked" title="' + fmt.escape(
        "Linked to " + who + ". Register entries linked to an account are kept in step " +
        "automatically when that person's plants change.") + '">' +
        '<span aria-hidden="true">\u2713</span> Account linked</span>';
    }
    return '<span class="ep-security__link is-unlinked" title="' + fmt.escape(
      "Not linked to a portal account. This row is free text: it is not kept in step " +
      "automatically when someone's plants change.") + '">Not linked</span>' +
      '<button type="button" class="ep-security__link-open" data-security-link-start="' + index +
      '" data-security-site="' + fmt.escape(siteCode) + '" aria-label="Link ' +
      (fmt.escape(contact.name) || "this site engineer") + ' to a portal account">Link to account</button>';
  }

  /** The searchable account picker, shown in place under the row being linked. */
  function linkPanel(contact, kind, index, siteCode) {
    if (kind !== "engineer" || !isLinking(siteCode, index)) return "";
    var term = linkSearch.trim().toLowerCase();
    var listId = "ep-security-link-list";
    var matches = accountOptions.rows.filter(function (row) {
      if (!term) return true;
      return (row.name + " " + row.email).toLowerCase().indexOf(term) !== -1;
    }).slice(0, 25);
    var body;
    if (accountOptions.loading) {
      body = '<p class="ep-security__link-status" role="status">Loading accounts…</p>';
    } else if (accountOptions.error) {
      body = '<p class="ep-security__link-status is-error" role="alert">' +
        fmt.escape(accountOptions.error) + '</p>';
    } else if (!matches.length) {
      body = '<p class="ep-security__link-status" role="status">No Site Engineer account matches.</p>';
    } else {
      body = '<ul class="ep-security__link-list" id="' + listId + '" role="listbox" ' +
        'aria-label="Site Engineer accounts">' + matches.map(function (row, position) {
        var scope = row.plant_count
          ? row.plant_count + (row.plant_count === 1 ? " plant" : " plants") +
            " (" + row.plant_codes.join(", ") + ")"
          : "no plants assigned";
        return '<li role="option" aria-selected="false" id="' + listId + '-' + position + '">' +
          '<button type="button" data-security-link-pick="' + fmt.escape(row.id) + '">' +
            '<strong>' + fmt.escape(row.name || "Unnamed") + '</strong>' +
            '<span>' + fmt.escape(row.email || "no e-mail") + ' · ' + fmt.escape(scope) +
            (row.active ? "" : " · disabled") + '</span>' +
          '</button></li>';
      }).join("") + '</ul>';
    }
    return '<div class="ep-security__link-panel" data-security-link-panel>' +
      '<label class="ep-security__link-search"><span>Link ' +
        (fmt.escape(contact.name) || "this site engineer") + ' to an account</span>' +
        '<input type="search" role="combobox" aria-expanded="true" aria-controls="' + listId +
        '" aria-autocomplete="list" autocomplete="off" placeholder="Search name or e-mail" ' +
        'data-security-link-search value="' + fmt.escape(linkSearch) + '"></label>' +
      body +
      '<div class="ep-security__link-actions">' +
        '<button type="button" data-security-link-cancel>Cancel</button>' +
      '</div></div>';
  }

  function blankContact() {
    return { name: "", mobile: "", shift: "day", reportingManager: "", userId: "" };
  }

  function normalizeContacts(rows) {
    return Array.isArray(rows) ? rows.map(function (row) {
      row = row && typeof row === "object" ? row : {};
      return {
        name: typeof row.name === "string" ? row.name : "",
        mobile: typeof row.mobile_no === "string" ? row.mobile_no : "",
        shift: row.shift === "night" ? "night" : "day",
        // Site engineers only -- guards are never read through this field, but it's harmless
        // (and simpler) to normalize it the same way for both lists.
        reportingManager: typeof row.reporting_manager === "string" ? row.reporting_manager : "",
        // The link to this person's portal account. Carried through the editor UNCHANGED and
        // written back on save: the editor rebuilds each person from named fields, so a link not
        // carried here is a link destroyed the first time anyone saves this plant. Guards never
        // carry one and the server rejects one on a guard, so it stays "" for them.
        userId: typeof row.user_id === "string" ? row.user_id : ""
      };
    }) : [];
  }

  function contactsFor(plant) {
    var fields = plant.customFields || {};
    var contacts = fields.security_contacts;
    if (contacts && typeof contacts === "object") {
      return {
        engineers: normalizeContacts(contacts.site_engineers),
        guards: normalizeContacts(contacts.guards)
      };
    }
    var guard = fields.security_guard;
    return {
      engineers: [],
      guards: guard && typeof guard === "object" &&
        (guard.guard_name || guard.mobile_no)
        ? [{
          name: typeof guard.guard_name === "string" ? guard.guard_name : "",
          mobile: typeof guard.mobile_no === "string" ? guard.mobile_no : "",
          shift: "day"
        }]
        : []
    };
  }

  function copyContacts(contacts) {
    return {
      engineers: contacts.engineers.map(function (contact) {
        return {
          name: contact.name, mobile: contact.mobile, shift: contact.shift,
          reportingManager: contact.reportingManager, userId: contact.userId || ""
        };
      }),
      guards: contacts.guards.map(function (contact) {
        return { name: contact.name, mobile: contact.mobile, shift: contact.shift };
      })
    };
  }

  /**
   * The person's position in the register as it is STORED, which is what the move endpoint indexes.
   * Returns null when this plant has no stored array of that kind -- a plant still carrying only the
   * legacy single `security_guard` entry, for instance. Such a person has no stored index to move,
   * so the control is not offered rather than sending an index the server would reject.
   */
  function storedContacts(siteCode, kind) {
    var plant = plants.find(function (item) { return item.siteCode === siteCode; });
    var fields = (plant && plant.customFields) || {};
    var contacts = fields.security_contacts;
    if (!contacts || typeof contacts !== "object") return null;
    var rows = kind === "engineer" ? contacts.site_engineers : contacts.guards;
    return Array.isArray(rows) ? rows : null;
  }

  function isMoving(siteCode, kind, index) {
    return !!moving && moving.siteCode === siteCode && moving.kind === kind && moving.index === index;
  }

  /**
   * The move control for one person: a "Move" button, and once chosen, the destination plant, a
   * confirm naming the person and both site codes, and a Cancel. No drag and drop: a drag over a
   * 42-row table is a mis-drop waiting to happen, and the confirm is what makes a mis-click obvious.
   */
  function canMovePerson(siteCode, kind, index) {
    // Only site engineers move between plants. Guards are posted to one site and change over on
    // their own cycle, so a Move control on a guard row is a mis-click waiting to happen; guards
    // are edited in place instead (see guardMode).
    if (kind !== "engineer" || !canMove()) return false;
    var stored = storedContacts(siteCode, kind);
    return !!stored && index < stored.length;
  }

  /**
   * Which kind the editor is currently editing. Site engineers are the day-to-day change, so the
   * register opens on them; guards change rarely (about monthly) and are opened deliberately with
   * the "Change guards" button, with their saved name, number and shift filled in ready to edit.
   */
  var guardMode = false;

  function editingKind(kind) {
    return guardMode ? kind === "guard" : kind === "engineer";
  }

  /** The "Move" control itself, beside the person's name. */
  function moveButton(contact, kind, index, siteCode) {
    if (!canMovePerson(siteCode, kind, index) || isMoving(siteCode, kind, index)) return "";
    var label = kind === "engineer" ? "site engineer" : "guard";
    // An unsaved edit on this plant would make the stored index and the row on screen disagree,
    // so the move waits until the edits are saved rather than moving the wrong person.
    if (dirty[siteCode]) {
      return '<span class="ep-security__move-blocked" title="Save this plant’s edits first">Save first</span>';
    }
    return '<button type="button" class="ep-security__move-open" data-security-move-start="' + kind +
      '" data-security-index="' + index + '" data-security-site="' + fmt.escape(siteCode) +
      '"' + (saving || movePending ? " disabled" : "") + ' aria-label="Move ' +
      (fmt.escape(contact.name) || label) + " to another plant" + '">Move</button>';
  }

  function movePanel(contact, kind, index, siteCode) {
    if (!canMovePerson(siteCode, kind, index) || !isMoving(siteCode, kind, index)) return "";
    var label = kind === "engineer" ? "site engineer" : "guard";
    var targetHasDrafts = !!(moving.target && dirty[moving.target]);
    var options = plants.filter(function (plant) {
      return plant.siteCode !== siteCode;
    }).map(function (plant) {
      return '<option value="' + fmt.escape(plant.siteCode) + '"' +
        (moving.target === plant.siteCode ? " selected" : "") + ">" +
        fmt.escape(plant.siteCode + " · " + (plant.displayName || plant.plantName)) + "</option>";
    }).join("");
    var target = moving.target || "";
    // A linked engineer's LOGIN moves with them; an unlinked (free-text) person has no account
    // to move, so only the register changes. The operator is told which of the two they are about
    // to do, because one of them changes what that person can sign in to and the other does not.
    var linkedAccount = kind === "engineer" && contact.userId;
    var consequence = linkedAccount
      ? "Their plant access moves too: they will lose access to " + fmt.escape(siteCode) +
        " and gain " + fmt.escape(target || "the new plant") + "."
      : "This row is not linked to a portal account, so only the register changes — no login " +
        "access is moved.";
    return '<div class="ep-security__move" data-security-move-panel>' +
      '<label><span class="ep-security__move-label">Move ' + (fmt.escape(contact.name) || label) +
        ' from ' + fmt.escape(siteCode) + ' to</span>' +
        '<select data-security-move-target' + (movePending ? " disabled" : "") + '>' +
        '<option value="">Select plant</option>' + options + "</select></label>" +
      '<p class="ep-security__move-confirm">' + (target
        ? targetHasDrafts
          ? "Save changes for " + fmt.escape(target) + " before moving a person there."
          : "Move <strong>" + (fmt.escape(contact.name) || label) + "</strong> from <strong>" +
            fmt.escape(siteCode) + "</strong> to <strong>" + fmt.escape(target) + "</strong>?" +
            '<span class="ep-security__move-consequence">' + consequence + "</span>"
        : "Choose the plant this " + label + " now works at.") + "</p>" +
      '<div class="ep-security__move-actions">' +
        '<button type="button" class="ep-security__move-confirm-btn" data-security-move-confirm' +
          (movePending || !target || targetHasDrafts ? " disabled" : "") + ">" +
          (movePending ? "Moving…" : "Move") + "</button>" +
        '<button type="button" class="ep-security__move-cancel" data-security-move-cancel' +
          (movePending ? " disabled" : "") + ">Cancel</button>" +
      "</div></div>";
  }

  function contactCell(contacts, kind, field, editingRow, siteCode) {
    if (!contacts.length) return '<span class="ep-pt__dash">—</span>';
    return '<div class="ep-security__stack">' + contacts.map(function (contact, index) {
      if (editingRow && canEdit() && editingKind(kind) && field === "name") {
        return '<div class="ep-security__name-entry">' +
          '<input class="ep-security__input" type="text" maxlength="160" autocomplete="off" data-security-contact-name="' +
          kind + '" data-security-index="' + index + '" value="' + fmt.escape(contact.name) +
          '" aria-label="' + (kind === "engineer" ? "Site engineer" : "Guard") + " name " +
          (index + 1) + " for " + fmt.escape(siteCode) + '"' +
          (saving ? " disabled" : "") + '><button class="ep-security__remove" type="button" data-security-remove="' +
          kind + '" data-security-index="' + index + '" data-security-site="' + fmt.escape(siteCode) +
          '" aria-label="Remove ' + (kind === "engineer" ? "site engineer " : "guard ") +
          (index + 1) + " for " + fmt.escape(siteCode) + '"' +
          (saving ? " disabled" : "") + '>×</button>' +
          moveButton(contact, kind, index, siteCode) + '</div>' +
          linkIndicator(contact, kind, index, siteCode, true) +
          linkPanel(contact, kind, index, siteCode) +
          movePanel(contact, kind, index, siteCode);
      }
      if (editingRow && canEdit() && editingKind(kind) && field === "mobile") {
        return '<input class="ep-security__input ep-security__input--mobile" type="tel" inputmode="numeric" maxlength="10" autocomplete="off" data-security-contact-mobile="' +
          kind + '" data-security-index="' + index + '" value="' + fmt.escape(contact.mobile) +
          '" aria-label="' + (kind === "engineer" ? "Site engineer" : "Guard") + " mobile number " +
          (index + 1) + " for " + fmt.escape(siteCode) + '"' +
          (saving ? " disabled" : "") + ">";
      }
      if (editingRow && canEdit() && editingKind(kind) && field === "reportingManager") {
        return '<input class="ep-security__input" type="text" maxlength="160" autocomplete="off" data-security-contact-manager="' +
          kind + '" data-security-index="' + index + '" value="' + fmt.escape(contact.reportingManager) +
          '" aria-label="Reporting manager ' + (index + 1) + " for " + fmt.escape(siteCode) + '"' +
          (saving ? " disabled" : "") + ">";
      }
      if (editingRow && canEdit() && editingKind(kind) && field === "shift") {
        return '<select class="ep-security__shift" data-security-contact-shift="' + kind +
          '" data-security-index="' + index + '" aria-label="' +
          (kind === "engineer" ? "Site engineer" : "Guard") + " duty shift " +
          (index + 1) + " for " + fmt.escape(siteCode) + '"' + (saving ? " disabled" : "") + ">" +
          '<option value="day"' + (contact.shift === "day" ? " selected" : "") +
          ">Day</option><option value=\"night\"" + (contact.shift === "night" ? " selected" : "") +
          ">Night</option></select>";
      }
      if (field === "shift") {
        return '<span class="ep-security__shift-label is-' + contact.shift + '">' +
          (contact.shift === "night" ? "Night" : "Day") + "</span>";
      }
      return '<div class="ep-security__entry">' +
        (contact[field] ? fmt.escape(contact[field]) : '<span class="ep-pt__dash">—</span>') +
        (field === "name" ? linkIndicator(contact, kind, index, siteCode, editingRow) : "") +
        (editingRow && field === "name"
          ? moveButton(contact, kind, index, siteCode) +
            linkPanel(contact, kind, index, siteCode) +
            movePanel(contact, kind, index, siteCode)
          : "") +
        "</div>";
    }).join("") + "</div>";
  }

  function siteFilterText(plant, contacts) {
    return [
      plant.siteCode, plant.displayName || plant.plantName,
      contacts.engineers.map(function (contact) { return contact.name + " " + contact.mobile; }).join(" "),
      contacts.guards.map(function (contact) { return contact.name + " " + contact.mobile; }).join(" ")
    ].join(" ").toLowerCase();
  }

  function rowHTML(plant, editingRow) {
    var contacts = editingRow && drafts
      ? drafts[plant.siteCode]
      : contactsFor(plant);
    var filter = siteFilterText(plant, contacts);
    // Only the kind being edited can be added to, so the row offers one button, not two.
    var siteControls = editingRow && canEdit()
      ? '<div class="ep-security__site-actions">' +
        (guardMode
          ? '<button type="button" data-security-add="guard" data-security-site="' +
            fmt.escape(plant.siteCode) + '"' + (saving ? " disabled" : "") +
            ' aria-label="Add guard for ' + fmt.escape(plant.siteCode) + '">+ Guard</button>'
          : '<button type="button" data-security-add="engineer" data-security-site="' +
            fmt.escape(plant.siteCode) + '"' + (saving ? " disabled" : "") +
            ' aria-label="Add site engineer for ' + fmt.escape(plant.siteCode) + '">+ Engineer</button>') +
        "</div>"
      : "";
    var engineerNames = contacts.engineers.map(function (contact) { return contact.name; }).join(" ");
    var reportingManagers = contacts.engineers.map(function (contact) {
      return contact.reportingManager;
    }).join(" ");
    var guardNames = contacts.guards.map(function (contact) { return contact.name; }).join(" ");
    var guardShifts = contacts.guards.map(function (contact) {
      return contact.shift === "night" ? "Night" : "Day";
    }).join(" ");
    return '<tr data-security-row="' + fmt.escape(plant.siteCode) +
      '" data-security-filter-base="' + fmt.escape((plant.siteCode + " " +
        (plant.displayName || plant.plantName)).toLowerCase()) +
      '" data-security-filter-text="' + fmt.escape(filter) + '">' +
      '<td class="ep-security__site-code" data-security-sort-value="' + fmt.escape(plant.siteCode) +
        '" data-label="Site Code"><span class="ep-pt__code">' +
        fmt.escape(plant.siteCode) + "</span>" + siteControls + "</td>" +
      '<td data-security-sort-value="' + fmt.escape(engineerNames) + '" data-label="Site Engineer">' +
        contactCell(contacts.engineers, "engineer", "name", editingRow, plant.siteCode) + "</td>" +
      '<td data-security-sort-value="' + fmt.escape(reportingManagers) + '" data-label="Reporting Manager">' +
        contactCell(contacts.engineers, "engineer", "reportingManager", editingRow, plant.siteCode) + "</td>" +
      '<td data-label="Site Engineer No.">' +
        contactCell(contacts.engineers, "engineer", "mobile", editingRow, plant.siteCode) + "</td>" +
      '<td data-security-sort-value="' + fmt.escape(guardNames) + '" data-label="Security Guard">' +
        contactCell(contacts.guards, "guard", "name", editingRow, plant.siteCode) + "</td>" +
      '<td data-label="Mobile No.">' +
        contactCell(contacts.guards, "guard", "mobile", editingRow, plant.siteCode) + "</td>" +
      '<td data-security-sort-value="' + fmt.escape(guardShifts) + '" data-label="Guard Shift">' +
        contactCell(contacts.guards, "guard", "shift", editingRow, plant.siteCode) + "</td>" +
      "</tr>";
  }

  function headerHTML(label, column, editingRows) {
    if (editingRows || sortableRegisterColumns.indexOf(column) === -1) return '<th scope="col">' + label + "</th>";
    var active = registerSort.column === column;
    var direction = active ? registerSort.direction : "none";
    var nextDirection = active && registerSort.direction === "ascending" ? "descending" : "ascending";
    return '<th scope="col" aria-sort="' + direction + '">' +
      '<button type="button" class="ep-security__sort" data-security-sort="' + column +
        '" aria-label="Sort by ' + label + " " + nextDirection + '">' +
        "<span>" + label + '</span><span class="ep-security__sort-indicator" aria-hidden="true"></span>' +
      "</button></th>";
  }

  function registerHeadings(counts) {
    return [
      "Site Code (" + plants.length + ")",
      "Site Engineer (" + counts.engineers + ")",
      "Reporting Manager",
      "Site Engineer No.",
      "Security Guard (" + counts.guards + ")",
      "Mobile No.",
      "Guard Shift"
    ];
  }

  function tableHTML(editingRows, counts) {
    var headings = [
      "Site Code", "Site Engineer", "Reporting Manager", "Site Engineer No.",
      "Security Guard", "Mobile No.", "Guard Shift"
    ];
    if (!editingRows) headings = registerHeadings(counts);
    return '<div class="ep-pt__table-wrap"><div class="ep-pt__scroll ep-security__scroll" data-security-table="' +
      (editingRows ? "editor" : "register") + '" tabindex="0" role="region" aria-label="Site security contact table">' +
      '<table class="ep-pt__table ep-security__table"><thead><tr>' +
        headings.map(function (label, index) {
          return headerHTML(label, index, editingRows);
        }).join("") +
      "</tr></thead><tbody>" +
        (plants.length
          ? plants.map(function (plant) { return rowHTML(plant, editingRows); }).join("")
          : '<tr><td colspan="7" class="ep-pt__empty">No plants are available in your account scope.</td></tr>') +
      "</tbody></table></div></div>";
  }

  function editorHTML() {
    var siteOptions = '<option value="">All sites</option>' +
      plants.map(function (plant) {
        return '<option value="' + fmt.escape(plant.siteCode) + '"' +
          (filterSiteCode === plant.siteCode ? " selected" : "") + ">" +
          fmt.escape(plant.siteCode + " · " + (plant.displayName || plant.plantName)) + "</option>";
      }).join("");
    return '<div class="ep-security__overlay" data-security-overlay>' +
      '<section class="ep-security__modal" role="dialog" aria-modal="true" aria-labelledby="ep-security-editor-title">' +
        '<header class="ep-security__modal-head"><div><h2 id="ep-security-editor-title">' +
          (!canEdit() ? "Move Security Contacts"
            : guardMode ? "Edit Security Guards" : "Edit Security Register") + '</h2>' +
          '<p>' + (!canEdit()
            ? "Move a site engineer to another plant in your assigned scope."
            : guardMode
              ? "Change each guard’s name, mobile number and duty shift. Guards stay at their own site."
              : "Add, edit or move site engineers. Guards are changed from the button above.") + '</p></div>' +
          '<div class="ep-security__head-actions">' +
          (canEdit()
            ? '<button type="button" class="ep-security__guard-toggle' + (guardMode ? " is-on" : "") +
              '" data-security-guard-mode="' + (guardMode ? "off" : "on") + '"' +
              (saving ? " disabled" : "") + '>' +
              (guardMode ? "Edit site engineers" : "Change guards") + "</button>"
            : "") +
          '<button type="button" class="ep-security__close" data-security-close aria-label="Close editor"' +
          (saving ? " disabled" : "") + '>×</button></div></header>' +
        '<div class="ep-security__notice' + (noticeIsError ? " is-error" : "") +
          '" role="' + (noticeIsError ? "alert" : "status") + '"' + (notice ? "" : " hidden") + ">" +
          fmt.escape(notice) + "</div>" +
        '<div class="ep-security__filters"><label><span>Search contacts or site code</span>' +
          '<input type="search" data-security-search value="' + fmt.escape(filterText) +
          '" placeholder="Search..."' + (saving ? " disabled" : "") + '></label>' +
          '<label><span>Filter by site</span><select data-security-site-filter' +
          (saving ? " disabled" : "") + ">" + siteOptions + "</select></label></div>" +
        tableHTML(true) +
        '<footer class="ep-security__modal-foot">' +
          '<button type="button" class="ep-security__cancel" data-security-close' +
          (saving ? " disabled" : "") + '>Cancel</button>' +
          (canEdit() ? '<button type="button" class="ep-pt__edit ep-security__save" data-security-save' +
          (saving || !Object.keys(dirty).length ? " disabled" : "") + '>' +
          (saving ? "Saving..." : "Save changes") + "</button>" : "") + "</footer>" +
      "</section></div>";
  }

  function applyEditorFilters(container) {
    var term = filterText.trim().toLowerCase();
    Array.prototype.forEach.call(container.querySelectorAll("[data-security-row]"), function (row) {
      var matchesText = !term || row.getAttribute("data-security-filter-text").indexOf(term) !== -1;
      var matchesSite = !filterSiteCode || row.getAttribute("data-security-row") === filterSiteCode;
      row.hidden = !(matchesText && matchesSite);
    });
  }

  function applyRegisterFilters(container) {
    var term = registerSearch.trim().toLowerCase();
    Array.prototype.forEach.call(
      container.querySelectorAll('[data-security-table="register"] [data-security-row]'),
      function (row) {
        row.hidden = !!term && row.getAttribute("data-security-filter-text").indexOf(term) === -1;
      }
    );
  }

  function applyRegisterSort(container) {
    var body = container.querySelector('[data-security-table="register"] tbody');
    if (!body) return;
    var rows = Array.prototype.slice.call(body.querySelectorAll("[data-security-row]"));
    rows.sort(function (a, b) {
      var left = (a.cells[registerSort.column].getAttribute("data-security-sort-value") || "").trim();
      var right = (b.cells[registerSort.column].getAttribute("data-security-sort-value") || "").trim();
      if (!left && right) return 1;
      if (left && !right) return -1;
      var result = left.localeCompare(right, undefined, { numeric: true, sensitivity: "base" });
      return registerSort.direction === "ascending" ? result : -result;
    });
    rows.forEach(function (row) { body.appendChild(row); });
  }

  function updateRowFilterText(row) {
    var values = [row.getAttribute("data-security-filter-base") || ""];
    Array.prototype.forEach.call(row.querySelectorAll("[data-security-contact-name], [data-security-contact-mobile]"), function (input) {
      values.push(input.value);
    });
    row.setAttribute("data-security-filter-text", values.join(" ").toLowerCase());
  }

  function updateSaveButton(container) {
    var button = container.querySelector("[data-security-save]");
    if (button) button.disabled = saving || !Object.keys(dirty).length;
  }

  /**
   * How many PEOPLE are on the register, not how many plants have someone. A person listed at two
   * plants counts twice, which is the honest reading of a register kept per plant. Counted from the
   * same lists used to render the columns and rows, so their totals cannot disagree.
   */
  function registerCounts() {
    var engineers = 0;
    var guards = 0;
    plants.forEach(function (plant) {
      var contacts = contactsFor(plant);
      engineers += contacts.engineers.length;
      guards += contacts.guards.length;
    });
    return { engineers: engineers, guards: guards };
  }

  function render(container) {
    if (!container) return;
    var openScroller = container.querySelector('[data-security-table="editor"]');
    var keepScrollTop = openScroller ? openScroller.scrollTop : 0;
    var editable = canEdit();
    var counts = registerCounts();
    container.innerHTML = "" +
      '<div class="ep-pt">' +
        '<div class="ep-pt__head"><h1 class="ep-pt__title">Site Engineer and Security' +
          // The requests card only appears when there ARE requests, so a reviewer who scrolls
          // past the top of the page would otherwise never know one is waiting.
          (pendingRequestCount()
            ? '<a class="ep-security__pending-badge" href="#ep-security-requests">' +
              pendingRequestCount() + ' pending request' +
              (pendingRequestCount() === 1 ? "" : "s") + '</a>'
            : "") +
        '</h1></div>' +
        '<div class="ep-security__filter-row">' +
          '<div class="ep-security__register-filter"><label><span>Search by plant code, site engineer, or security name</span>' +
            '<input type="search" data-security-register-search value="' + fmt.escape(registerSearch) +
            '" placeholder="Plant code, site engineer, security name..." autocomplete="off"></label></div>' +
          (editable || canMove() ? '<button type="button" class="ep-pt__edit ep-security__open" data-security-open-edit' +
            '>Edit register</button>' : "") +
        '</div>' +
        relocationRequestsHTML() +
        '<div class="ep-pt__card">' +
          '<div class="ep-security__notice' + (noticeIsError ? " is-error" : "") +
            '" role="' + (noticeIsError ? "alert" : "status") + '"' +
            (!editing && notice ? "" : " hidden") + ">" + fmt.escape(notice) + "</div>" +
          tableHTML(false, counts) +
        "</div>" +
        (editing ? editorHTML() : "") +
      "</div>";
    applyRegisterFilters(container);
    applyRegisterSort(container);
    if (editing) applyEditorFilters(container);
    if (keepScrollTop) {
      var scroller = container.querySelector('[data-security-table="editor"]');
      if (scroller) scroller.scrollTop = keepScrollTop;
    }
    wire(container);
  }

  function readContactList(row, kind, current) {
    return current.map(function (contact, index) {
      var name = row.querySelector('[data-security-contact-name="' + kind + '"][data-security-index="' + index + '"]');
      var mobile = row.querySelector('[data-security-contact-mobile="' + kind + '"][data-security-index="' + index + '"]');
      var shift = row.querySelector('[data-security-contact-shift="' + kind + '"][data-security-index="' + index + '"]');
      // Only rendered for engineers; the selector simply finds nothing for a guard row.
      var manager = row.querySelector('[data-security-contact-manager="' + kind + '"][data-security-index="' + index + '"]');
      return {
        name: name ? name.value.trim() : contact.name,
        mobile: mobile ? mobile.value.trim() : contact.mobile,
        shift: shift ? shift.value : contact.shift,
        reportingManager: manager ? manager.value.trim() : contact.reportingManager,
        // Never read from an input: there is none. The link is set by "Link to account", and
        // reading the draft back must not drop it.
        userId: contact.userId || ""
      };
    });
  }

  /** The editor's own rows. The read-only register marks its rows the same way and renders first,
   *  so an unscoped lookup finds the wrong row - one with no inputs in it. */
  function editorRows(container) {
    var table = container.querySelector('[data-security-table="editor"]');
    return table ? table.querySelectorAll("[data-security-row]") : [];
  }

  function editorRow(container, siteCode) {
    return Array.prototype.find.call(editorRows(container), function (row) {
      return row.getAttribute("data-security-row") === siteCode;
    }) || null;
  }

  function syncDrafts(container) {
    if (!drafts) return;
    Array.prototype.forEach.call(editorRows(container), function (row) {
      var siteCode = row.getAttribute("data-security-row");
      var draft = drafts[siteCode];
      if (!draft) return;
      draft.engineers = readContactList(row, "engineer", draft.engineers);
      draft.guards = readContactList(row, "guard", draft.guards);
    });
  }

  function checkedContacts(rows, label, includeManager) {
    var checked = [];
    var linkedIds = Object.create(null);
    for (var index = 0; index < rows.length; index += 1) {
      var name = String(rows[index].name || "").trim();
      var mobile = String(rows[index].mobile || "").trim();
      var shift = rows[index].shift;
      if (!name && !mobile) continue;
      if (!name) return { error: label + " " + (index + 1) + " needs a name." };
      if (mobile && !/^\d{10}$/.test(mobile)) {
        return { error: label + " " + (index + 1) + " needs a 10-digit mobile number." };
      }
      if (shift !== "day" && shift !== "night") {
        return { error: label + " " + (index + 1) + " has an invalid duty shift." };
      }
      var person = { name: name, mobile_no: mobile, shift: shift };
      if (includeManager) {
        var manager = String(rows[index].reportingManager || "").trim();
        if (manager.length > 160) {
          return { error: label + " " + (index + 1) + "'s reporting manager is too long." };
        }
        person.reporting_manager = manager;
        // Sent back only when there is one, so an entry that never had a link keeps exactly the
        // keys it always had rather than gaining an explicit null.
        var userId = String(rows[index].userId || "").trim();
        if (userId) {
          if (linkedIds[userId]) {
            return {
              error: "Two site engineer rows are linked to the same account. One account can " +
                "only be listed once on a plant."
            };
          }
          linkedIds[userId] = true;
          person.user_id = userId;
        }
      }
      checked.push(person);
    }
    return { contacts: checked };
  }

  function save(container) {
    syncDrafts(container);
    var changed = plants.filter(function (plant) { return !!dirty[plant.siteCode]; });
    if (!changed.length) return;

    var payloads = [];
    for (var index = 0; index < changed.length; index += 1) {
      var plant = changed[index];
      var draft = drafts[plant.siteCode];
      var engineers = checkedContacts(draft.engineers, "Site engineer", true);
      var guards = checkedContacts(draft.guards, "Guard");
      var error = engineers.error || guards.error;
      if (error) {
        notice = plant.siteCode + ": " + error;
        noticeIsError = true;
        render(container);
        return;
      }
      payloads.push({
        plant: plant,
        contacts: {
          site_engineers: engineers.contacts,
          guards: guards.contacts
        }
      });
    }

    var savedCodes = [];
    var savingSiteCode = "";
    saving = true;
    notice = "";
    noticeIsError = false;
    render(container);
    api.plants(true).then(function (latestPlants) {
      return payloads.reduce(function (request, payload) {
        return request.then(function () {
          savingSiteCode = payload.plant.siteCode;
          var latest = latestPlants.find(function (item) {
            return item.siteCode === savingSiteCode;
          });
          if (!latest) throw new Error("This site is no longer available.");
          // A narrow write: only this plant's security register. The server merges it into the
          // plant's custom_fields, so no other field is touched and it needs no plants.manage.
          return api.request("/api/plants/" + encodeURIComponent(latest.dbId) + "/security-contacts", {
            method: "PATCH",
            body: payload.contacts
          }).then(function () {
            savedCodes.push(savingSiteCode);
            delete dirty[savingSiteCode];
          });
        });
      }, Promise.resolve());
    }).then(function () {
      editing = false;
      drafts = null;
      dirty = Object.create(null);
      notice = "Security contacts saved.";
      noticeIsError = false;
      return api.plants(true).then(function (latestPlants) {
        plants = latestPlants.slice().sort(function (a, b) {
          return a.siteCode.localeCompare(b.siteCode);
        });
      }).catch(function (error) {
        notice = "Security contacts were saved, but the register could not refresh: " +
          ((error && error.message) || "please reload the page.");
        noticeIsError = true;
      });
    }).catch(function (error) {
      var detail = (error && error.message) || "please try again.";
      notice = "Security contacts could not be saved for " + (savingSiteCode || "the selected sites") +
        ": " + detail;
      if (savedCodes.length) {
        notice += " Changes were already saved for " + savedCodes.join(", ") + ".";
      }
      noticeIsError = true;
      return api.plants(true).then(function (latestPlants) {
        plants = latestPlants.slice().sort(function (a, b) {
          return a.siteCode.localeCompare(b.siteCode);
        });
      }).catch(function (refreshError) {
        notice += " The register could not refresh: " +
          ((refreshError && refreshError.message) || "please reload the page.");
      });
    }).then(function () {
      saving = false;
      render(container);
    });
  }

  /**
   * Replace one plant's row in both tables, in place: no re-render of the page, so the editor keeps
   * its scroll position and the register behind it stays where it was.
   */
  function refreshRow(container, siteCode) {
    var plant = plants.find(function (item) { return item.siteCode === siteCode; });
    if (!plant) return;
    Array.prototype.forEach.call(
      container.querySelectorAll("[data-security-row]"),
      function (row) {
        if (row.getAttribute("data-security-row") !== siteCode) return;
        var isEditor = !!row.closest('[data-security-table="editor"]');
        var replacement = document.createElement("tbody");
        replacement.innerHTML = rowHTML(plant, isEditor);
        var fresh = replacement.firstElementChild;
        if (fresh) row.parentNode.replaceChild(fresh, row);
      }
    );
    applyRegisterFilters(container);
    if (editing) applyEditorFilters(container);
  }

  function updateRegisterHeadings(container) {
    var counts = registerCounts();
    var headings = registerHeadings(counts);
    var cells = container.querySelectorAll('[data-security-table="register"] thead th');
    headings.forEach(function (label, index) {
      var cell = cells[index];
      if (!cell) return;
      var sort = cell.querySelector("[data-security-sort]");
      var text = sort && sort.querySelector("span");
      if (text) {
        text.textContent = label;
        var direction = cell.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
        sort.setAttribute("aria-label", "Sort by " + label + " " + direction);
      } else {
        cell.textContent = label;
      }
    });
  }

  function showNotice(container, message, isError) {
    notice = message;
    noticeIsError = !!isError;
    // The editor's own strip when it is open, the register's otherwise: the last one in the DOM is
    // the editor's, because the overlay is appended after the card.
    var strips = container.querySelectorAll(".ep-security__notice");
    var strip = strips.length ? strips[strips.length - 1] : null;
    if (!strip) {
      render(container);
      return;
    }
    strip.textContent = message;
    strip.classList.toggle("is-error", !!isError);
    strip.setAttribute("role", isError ? "alert" : "status");
    strip.hidden = !message;
  }

  /** Apply one plant's custom_fields as the API returned them. */
  function applyPlantFields(siteCode, fields) {
    var plant = plants.find(function (item) { return item.siteCode === siteCode; });
    if (!plant) return;
    plant.customFields = fields && typeof fields === "object" ? fields : {};
    if (drafts) drafts[siteCode] = copyContacts(contactsFor(plant));
  }

  /**
   * One two-plant write. The endpoint moves the person inside a single transaction, so there is no
   * state in which they are on neither plant; on failure the table is left exactly as it was and
   * the reason goes to the notice strip.
   */
  function confirmMove(container) {
    if (!moving || !moving.target || movePending) return;
    var request = {
      from_site_code: moving.siteCode,
      to_site_code: moving.target,
      kind: moving.kind,
      index: moving.index
    };
    movePending = true;
    refreshRow(container, request.from_site_code);
    showNotice(container, "Moving…", false);
    api.request("/api/plants/security/move", { method: "POST", body: request }).then(function (result) {
      var from = (result && result.from_plant) || {};
      var to = (result && result.to_plant) || {};
      applyPlantFields(request.from_site_code, from.custom_fields);
      applyPlantFields(request.to_site_code, to.custom_fields);
      var person = (result && result.person) || {};
      moving = null;
      movePending = false;
      // The source row loses the person and the destination row gains them; nothing else moves.
      refreshRow(container, request.from_site_code);
      refreshRow(container, request.to_site_code);
      updateRegisterHeadings(container);
      showNotice(container, (person.name || "The person") + " moved from " + request.from_site_code +
        " to " + request.to_site_code + ". " + (result && result.access_moved
          ? "Their plant access moved with them."
          : "Register only — this row is not linked to a portal account, so no access changed."),
        false);
      // The move is stored; the cached plant list the rest of the portal reads must not stay stale.
      api.plants(true).catch(function (error) {
        showNotice(container, (person.name || "The person") + " moved, but other portal views could not refresh: " +
          ((error && error.message) || "please reload the page."), true);
      });
    }).catch(function (error) {
      movePending = false;
      refreshRow(container, request.from_site_code);
      showNotice(container, "Could not move this person from " + request.from_site_code + " to " +
        request.to_site_code + ": " + ((error && error.message) || "please try again."), true);
    });
  }

  function openEditor(container) {
    editing = true;
    guardMode = false;   // always opens on site engineers; guards are opened deliberately
    drafts = Object.create(null);
    plants.forEach(function (plant) {
      drafts[plant.siteCode] = copyContacts(contactsFor(plant));
    });
    dirty = Object.create(null);
    moving = null;
    movePending = false;
    linking = null;
    linkSearch = "";
    filterText = "";
    filterSiteCode = "";
    notice = "";
    noticeIsError = false;
    // Needed to NAME the account a linked row points at, not just to pick one, so it loads as
    // the editor opens rather than waiting for someone to press "Link to account".
    loadAccountOptions(container);
    render(container);
    var search = container.querySelector("[data-security-search]");
    if (search) search.focus();
  }

  function closeEditor(container) {
    if (saving || movePending) return;
    editing = false;
    guardMode = false;
    drafts = null;
    dirty = Object.create(null);
    moving = null;
    linking = null;
    linkSearch = "";
    filterText = "";
    filterSiteCode = "";
    notice = "";
    noticeIsError = false;
    render(container);
    var button = container.querySelector("[data-security-open-edit]");
    if (button) button.focus();
  }

  function wire(container) {
    if (wiredContainer === container) return;
    wiredContainer = container;
    container.addEventListener("input", function (event) {
      if (event.target.matches("[data-security-register-search]")) {
        registerSearch = event.target.value;
        applyRegisterFilters(container);
        return;
      }
      if (event.target.matches("[data-security-search]")) {
        filterText = event.target.value;
        applyEditorFilters(container);
        return;
      }
      if (event.target.matches("[data-security-link-search]")) {
        linkSearch = event.target.value;
        if (linking) refreshRow(container, linking.siteCode);
        var search = container.querySelector("[data-security-link-search]");
        if (search) {
          search.focus();
          search.setSelectionRange(search.value.length, search.value.length);
        }
        return;
      }
      if (event.target.matches("[data-relocation-reject-note]")) {
        relocationRejectNote = event.target.value;
        return;
      }
      var field = event.target.closest(
        "[data-security-contact-name], [data-security-contact-mobile], [data-security-contact-manager]"
      );
      if (field) {
        var row = field.closest("[data-security-row]");
        if (row) {
          dirty[row.getAttribute("data-security-row")] = true;
          updateRowFilterText(row);
          applyEditorFilters(container);
        }
        updateSaveButton(container);
      }
    });
    container.addEventListener("change", function (event) {
      if (event.target.matches("[data-security-site-filter]")) {
        filterSiteCode = event.target.value;
        applyEditorFilters(container);
        return;
      }
      if (event.target.matches("[data-security-move-target]")) {
        if (moving) moving.target = event.target.value;
        var panelRow = event.target.closest("[data-security-row]");
        if (panelRow) refreshRow(container, panelRow.getAttribute("data-security-row"));
        var again = container.querySelector("[data-security-move-target]");
        if (again) again.focus();
        return;
      }
      var shift = event.target.closest("[data-security-contact-shift]");
      if (shift) {
        var row = shift.closest("[data-security-row]");
        if (row) dirty[row.getAttribute("data-security-row")] = true;
        updateSaveButton(container);
      }
    });
    container.addEventListener("click", function (event) {
      var sort = event.target.closest("[data-security-sort]");
      if (sort) {
        var column = Number(sort.getAttribute("data-security-sort"));
        if (registerSort.column === column) {
          registerSort.direction = registerSort.direction === "ascending" ? "descending" : "ascending";
        } else {
          registerSort = { column: column, direction: "ascending" };
        }
        render(container);
        return;
      }
      var open = event.target.closest("[data-security-open-edit]");
      if (open) {
        openEditor(container);
        return;
      }
      var close = event.target.closest("[data-security-close]");
      if (close) {
        closeEditor(container);
        return;
      }
      // Switch between editing site engineers and editing guards. Unsaved edits are kept: the
      // drafts hold both kinds, so nothing typed is lost by looking at the other one.
      var guardToggle = event.target.closest("[data-security-guard-mode]");
      if (guardToggle) {
        syncDrafts(container);
        guardMode = guardToggle.getAttribute("data-security-guard-mode") === "on";
        moving = null;
        linking = null;
        linkSearch = "";
        notice = "";
        noticeIsError = false;
        render(container);
        return;
      }
      if (event.target.matches("[data-security-overlay]")) {
        closeEditor(container);
        return;
      }
      var linkStart = event.target.closest("[data-security-link-start]");
      if (linkStart) {
        var linkSite = linkStart.getAttribute("data-security-site");
        var previousLink = linking ? linking.siteCode : "";
        linking = { siteCode: linkSite, index: Number(linkStart.getAttribute("data-security-link-start")) };
        linkSearch = "";
        loadAccountOptions(container);
        if (previousLink && previousLink !== linkSite) refreshRow(container, previousLink);
        refreshRow(container, linkSite);
        var linkInput = container.querySelector("[data-security-link-search]");
        if (linkInput) linkInput.focus();
        return;
      }
      if (event.target.closest("[data-security-link-cancel]")) {
        if (!linking) return;
        var cancelledLink = linking.siteCode;
        linking = null;
        linkSearch = "";
        refreshRow(container, cancelledLink);
        return;
      }
      var linkPick = event.target.closest("[data-security-link-pick]");
      if (linkPick && linking && drafts) {
        syncDrafts(container);
        var pickSite = linking.siteCode;
        var draft = drafts[pickSite];
        var picked = linkPick.getAttribute("data-security-link-pick");
        if (draft && draft.engineers[linking.index]) {
          var clash = draft.engineers.some(function (person, position) {
            return position !== linking.index && person.userId === picked;
          });
          if (clash) {
            showNotice(container, "That account is already linked to another site engineer on " +
              pickSite + ". One account can only be listed once on a plant.", true);
            return;
          }
          draft.engineers[linking.index].userId = picked;
          // The register row keeps whatever name was typed; linking states WHO the row is, it
          // does not rename them. The account's own name is what the sync writes from here on.
          dirty[pickSite] = true;
        }
        linking = null;
        linkSearch = "";
        render(container);
        showNotice(container, "Linked. Save this plant to store the link.", false);
        return;
      }
      var moveStart = event.target.closest("[data-security-move-start]");
      if (moveStart) {
        var startSite = moveStart.getAttribute("data-security-site");
        var previous = moving ? moving.siteCode : "";
        moving = {
          siteCode: startSite,
          kind: moveStart.getAttribute("data-security-move-start"),
          index: Number(moveStart.getAttribute("data-security-index")),
          target: ""
        };
        if (previous && previous !== startSite) refreshRow(container, previous);
        refreshRow(container, startSite);
        var select = container.querySelector("[data-security-move-target]");
        if (select) select.focus();
        return;
      }
      if (event.target.closest("[data-security-move-cancel]")) {
        if (movePending || !moving) return;
        var cancelled = moving.siteCode;
        moving = null;
        refreshRow(container, cancelled);
        return;
      }
      if (event.target.closest("[data-security-move-confirm]")) {
        confirmMove(container);
        return;
      }
      var add = event.target.closest("[data-security-add]");
      if (add && drafts) {
        syncDrafts(container);
        var addSite = add.getAttribute("data-security-site");
        var addKind = add.getAttribute("data-security-add");
        if (!drafts[addSite]) return;
        var addList = addKind === "engineer" ? drafts[addSite].engineers : drafts[addSite].guards;
        addList.push(blankContact());
        dirty[addSite] = true;
        render(container);
        // Put the cursor in the box that was just added, and bring it into view: the editor scrolls,
        // and on a long register a new empty row can otherwise appear well off screen.
        var targetRow = editorRow(container, addSite);
        var nameInput = targetRow && targetRow.querySelector('[data-security-contact-name="' +
          addKind + '"][data-security-index="' + (addList.length - 1) + '"]');
        if (nameInput) {
          if (nameInput.scrollIntoView) nameInput.scrollIntoView({ block: "nearest" });
          nameInput.focus();
        }
        return;
      }
      var remove = event.target.closest("[data-security-remove]");
      if (remove && drafts) {
        syncDrafts(container);
        var removeSite = remove.getAttribute("data-security-site");
        var removeKind = remove.getAttribute("data-security-remove");
        if (!drafts[removeSite]) return;
        var removeList = removeKind === "engineer"
          ? drafts[removeSite].engineers : drafts[removeSite].guards;
        removeList.splice(Number(remove.getAttribute("data-security-index")), 1);
        dirty[removeSite] = true;
        render(container);
        return;
      }
      if (event.target.closest("[data-security-save]")) {
        save(container);
        return;
      }
      if (event.target.closest("[data-security-retry]")) show(container);
      var relocConfirm = event.target.closest("[data-relocation-confirm]");
      if (relocConfirm) {
        confirmRelocationRequest(container, relocConfirm.getAttribute("data-relocation-confirm"));
        return;
      }
      var relocReject = event.target.closest("[data-relocation-reject]");
      if (relocReject) {
        // Opens the reason box; nothing is sent until "Send rejection".
        relocationRejecting = relocReject.getAttribute("data-relocation-reject");
        relocationRejectNote = "";
        render(container);
        var noteBox = container.querySelector("[data-relocation-reject-note]");
        if (noteBox) noteBox.focus();
        return;
      }
      var relocRejectSend = event.target.closest("[data-relocation-reject-send]");
      if (relocRejectSend) {
        rejectRelocationRequest(container, relocRejectSend.getAttribute("data-relocation-reject-send"));
        return;
      }
      if (event.target.closest("[data-relocation-reject-cancel]")) {
        relocationRejecting = "";
        relocationRejectNote = "";
        render(container);
        return;
      }
      if (event.target.closest("[data-relocation-retry]")) {
        loadRelocationRequests(container);
      }
    });
    container.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && editing) closeEditor(container);
    });
  }

  function show(container) {
    if (!container) return;
    container.innerHTML = '<div class="ep-pt__loading">Loading security contacts…</div>';
    api.plants().then(function (rows) {
      plants = rows.slice().sort(function (a, b) {
        return a.siteCode.localeCompare(b.siteCode);
      });
      render(container);
      loadRelocationRequests(container);
    }).catch(function (error) {
      container.innerHTML = '<div class="ep-pt__error">Could not load security contacts. ' +
        fmt.escape((error && error.message) || "Please try again.") +
        ' <button type="button" data-security-retry>Try again</button></div>';
      wire(container);
    });
  }

  global.Solar91PortalSecurity = { show: show };
}(window));