/**
 * app.js — Boots the Solar91 O&M portal behind the sign-in gate.
 *
 * The access panel is frontend/static/js/auth-gate.js: it owns the Supabase
 * client, the Continue-with-Google screen, token refresh and apiFetch. This
 * file only decides what happens *after* a valid session exists.
 *
 * Boot order (same contract as before):
 *   s91AuthReady() → no session ? s91ShowSignIn()
 *                  → GET /api/auth/session → role gate → render portal
 */
(function (global) {
  "use strict";

  var booted = false;

  function setText(selector, value) {
    var el = document.querySelector(selector);
    if (el) el.textContent = value;
  }

  function stampUpdated() {
    setText("[data-last-updated]", "Updated " + new Intl.DateTimeFormat("en-IN", {
      hour: "2-digit", minute: "2-digit", day: "2-digit", month: "short"
    }).format(new Date()));
  }

  /** Lower-left user card: a menu with Close portal and Log out, shown only after a click. */
  function wireUserMenu() {
    var root = document.querySelector("[data-user-menu]");
    var toggle = root && root.querySelector("[data-user-menu-toggle]");
    var menu = root && root.querySelector("[data-user-menu-list]");
    if (!toggle || !menu) return;
    var note = menu.querySelector("[data-user-menu-note]");


    function setOpen(open) {
      menu.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      if (!open && note) note.hidden = true;
      if (open) { var first = menu.querySelector("[data-user-action]"); if (first) first.focus(); }
    }

    toggle.addEventListener("click", function (ev) {
      ev.stopPropagation();
      setOpen(menu.hidden);
    });
    document.addEventListener("click", function (ev) {
      if (!menu.hidden && !root.contains(ev.target)) setOpen(false);
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !menu.hidden) { setOpen(false); toggle.focus(); }
    });

    menu.addEventListener("click", function (ev) {
      var item = ev.target.closest("[data-user-action]");
      if (!item) return;
      var action = item.getAttribute("data-user-action");
      if (action === "logout") {
        item.disabled = true;   // one sign-out request, even on a double click
        if (typeof global.s91SignOut === "function") global.s91SignOut();
        else global.location.assign("/");
      } else if (action === "close") {
        global.close();
        // Browsers only let a page close a tab that a script opened; otherwise say so instead of doing nothing.
        setTimeout(function () { if (note && !global.closed) note.hidden = false; }, 200);
      }
    });
  }

  /**
   * Name the plant everywhere it answers "which plant am I looking at?".
   *
   * The chip stays in the top bar on every page, not just the dashboard, because a site engineer
   * opening the installed app from their home screen lands wherever they left off. The document
   * title carries it too: that is what the phone's app switcher shows, so it answers the question
   * before the page has even painted.
   */
  function showPlantIdentity(plant, role, plantCount) {
    var chip = document.querySelector("[data-topbar-plant]");
    if (chip) {
      if (plant && plant.plant_name) {
        chip.textContent = plant.plant_name + " · " + (plant.site_code || "");
        chip.title = chip.textContent;
        chip.hidden = false;
      } else if (role === "Site Engineer" && plantCount > 1) {
        chip.textContent = "Multiple plants assigned";
        chip.title = "Choose a plant from the navigation";
        chip.hidden = false;
      } else if (role === "Site Engineer") {
        // A Site Engineer with no assignment is pending access, so make that state explicit.
        chip.textContent = "No plant assigned — ask your O&M Head";
        chip.title = chip.textContent;
        chip.hidden = false;
      } else {
        chip.hidden = true;        // a portfolio-wide role has no single plant to name
      }
    }
    if (plant && plant.plant_name) {
      document.title = plant.plant_name + " (" + (plant.site_code || "") + ") — Solar91 O&M";
    }
  }

  var plantTabsWired = false;

  /** Keep the strip's highlight on whichever plant the navigation currently has open. */
  function markActivePlantTab() {
    var host = document.querySelector("[data-topbar-plant-tabs]");
    if (!host || host.hidden) return;
    var nav = global.Solar91PortalNav;
    var current = nav && typeof nav.getState === "function" ? (nav.getState().selectedPlant || "") : "";
    Array.prototype.forEach.call(host.querySelectorAll("[data-plant-tab]"), function (tab) {
      var isCurrent = tab.getAttribute("data-plant-tab") === current;
      tab.classList.toggle("is-active", isCurrent);
      if (isCurrent) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    });
  }

  /**
   * One tab per plant, for a site engineer who looks after more than one.
   *
   * A single-plant engineer is told which plant they are on by the chip; an engineer assigned two,
   * three or four plants was told only "Multiple plants assigned" and had to open the navigation
   * to move between them -- which on a handset is behind the Menu button, on every page. The strip
   * replaces that dead-end text with the plants themselves.
   *
   * `plants` is the scoped catalog the navigation has already loaded: /api/portal/plants returns
   * exactly the plants this account may see, so the strip can never offer one the API would refuse,
   * and reading it from the same cached promise costs no extra request. The number of plants is
   * whatever the assignments say -- nothing here caps it.
   */
  function showPlantTabs(plants, role, plantCount) {
    var host = document.querySelector("[data-topbar-plant-tabs]");
    if (!host) return;
    if (role !== "Site Engineer" || !(Number(plantCount) > 1)) return;
    var list = plants || [];
    if (list.length < 2) return;        // one plant, or a catalog that did not load: leave the chip alone
    var fmt = global.Solar91PortalFormat;
    host.innerHTML = list.map(function (plant) {
      var label = plant.displayCode || plant.siteCode;
      var name = plant.displayName || plant.plantName || label;
      return '<button class="ep-topbar__plant-tab" type="button" data-plant-tab="' +
        fmt.escape(plant.siteCode) + '" title="' + fmt.escape(name + " · " + label) + '">' +
        fmt.escape(label) + "</button>";
    }).join("");
    host.hidden = false;
    // The strip names every plant, so the "Multiple plants assigned" chip would only repeat it.
    var chip = document.querySelector("[data-topbar-plant]");
    if (chip) chip.hidden = true;
    if (!plantTabsWired) {
      plantTabsWired = true;
      host.addEventListener("click", function (ev) {
        var tab = ev.target.closest("[data-plant-tab]");
        if (!tab) return;
        var nav = global.Solar91PortalNav;
        if (nav && typeof nav.selectPlant === "function") nav.selectPlant(tab.getAttribute("data-plant-tab"));
      });
      // Every content-area switch dispatches this, whether it came from the strip or the sidebar.
      document.addEventListener("portal:route-changed", markActivePlantTab);
    }
    markActivePlantTab();
  }

  /**
   * Open a one-plant user on their own plant instead of the all-plants dashboard.
   *
   * Only on a bare launch: an explicit hash is always a deliberate destination (the manifest's
   * Calendar and PM shortcuts included) and is never overridden. This drives the existing
   * navigation API rather than adding a router of its own.
   */
  function openOwnPlantOnLaunch(plant) {
    if (!plant || !plant.site_code) return;
    var hash = String(global.location.hash || "");
    if (hash && hash !== "#" && hash !== "#/") return;
    var nav = global.Solar91PortalNav;
    if (!nav || typeof nav.selectPlant !== "function") return;
    nav.selectPlant(plant.site_code);
  }

  // The hashes the manifest's shortcuts use. Until now the hash was read only to decide whether
  // to override a one-plant launch, so Calendar opened the dashboard like any other launch.
  var LAUNCH_ROUTES = { "#/calendar": "pm", "#/pm": "pm" };

  /** Open the page a shortcut asked for. True when it handled the launch. */
  function openLaunchRoute() {
    var page = LAUNCH_ROUTES[String(global.location.hash || "")];
    var nav = global.Solar91PortalNav;
    if (!page || !nav || typeof nav.selectView !== "function") return false;
    nav.selectView(page);
    return true;
  }

  /** Render the portal for a signed-in user whose role has been granted access. */
  function renderPortal(user) {
    if (booted) return;
    booted = true;

    setText("[data-user-name]", user.name || user.email || "Solar91 User");
    setText("[data-user-role]", user.role || "Viewer");
    var avatar = document.querySelector(".ep-avatar");
    if (avatar) avatar.textContent = (user.name || user.email || "S").trim().charAt(0).toUpperCase();

    // Do not claim fresh figures before the first successful database read.
    setText("[data-last-updated]", "Updated —");
    wireUserMenu();

    // The notification centre is portal-wide: one bell, one shared poller, started once for the
    // session. It is fetched as a module rather than shipped in the shell, so the first paint
    // carries no extra bytes; the bell's markup is already in the top bar either way.
    if (global.Solar91Modules) {
      global.Solar91Modules.load(["notifications", "sidebar-notifications"]).then(function () {
        if (global.Solar91PortalNotifications) global.Solar91PortalNotifications.init();
        if (global.Solar91SidebarNotify) global.Solar91SidebarNotify.init();
      }).catch(function () { /* the portal works without the bell; nothing else depends on it */ });
    }

    // The plant access pop-up: only for the two roles that may decide a request, so a Site
    // Engineer never fetches it, and only after the session's permissions are known. Without it
    // a reviewer had to keep reopening Site Engineer and Security to see whether anyone had
    // asked for a plant; see assets/js/plant-access-alert.js.
    if (global.Solar91Modules && global.Solar91PortalAPI &&
        global.Solar91PortalAPI.can("relocation_requests.manage")) {
      global.Solar91Modules.load(["plant-access-alert"]).then(function () {
        if (global.Solar91PlantAccessAlert) global.Solar91PlantAccessAlert.init();
      }).catch(function () { /* the Security page still shows every request */ });
    }

    showPlantIdentity(user.plant, user.role, user.plant_count);

    // Only here: a valid session whose role has been granted access. It is never reached from
    // the sign-in screen, the pending-access Viewer card or the error card. It is fetched as a
    // module rather than shipped in the shell -- the shell has a hard byte budget and the
    // welcome is not needed until a session exists -- and nothing awaits it, so the portal below
    // carries on loading either way.
    if (global.Solar91Modules) {
      global.Solar91Modules.load(["welcome-splash"]).then(function () {
        if (global.Solar91WelcomeSplash) {
          global.Solar91WelcomeSplash.show(
            { name: user.name, id: AUTH_IDENTITY.userId }, user.plant || null);
        }
      }).catch(function () { /* the portal works perfectly well without a welcome */ });
    }

    global.Solar91PortalNav.wire();
    global.Solar91PortalNav.applyRoleVisibility(user.role || "Viewer");
    global.Solar91PortalNav.loadPlants().then(function () {
      // After the plant list exists, so selectPlant() can find the record it needs.
      if (!openLaunchRoute()) openOwnPlantOnLaunch(user.plant);
      // The same cached catalog the navigation just read, so this adds no request.
      if (!global.Solar91PortalAPI) return null;
      return global.Solar91PortalAPI.plants().then(function (plants) {
        showPlantTabs(plants, user.role, user.plant_count);
      });
    }).catch(function () { /* the dashboard is a fine place to land if the list failed */ });
    // The Dashboard is a page like any other: fetched when it is opened, not shipped in the
    // shell. It is the largest single file the portal has, and a Site Engineer who lands on their
    // own plant never runs it. A failure to fetch it leaves the rest of the portal working.
    global.Solar91Modules.load("overview").then(function () {
      global.Solar91PortalOverview.init();
    }).catch(function () { /* navigation still works; opening the Dashboard retries the fetch */ });

    // "Open →" in the portfolio comparison table jumps to that plant in the sidebar.
    document.addEventListener("click", function (ev) {
      var openBtn = ev.target.closest("[data-open-plant]");
      if (openBtn) {
        var pageId = openBtn.getAttribute("data-open-plant-page");
        if (["health", "pm", "washing"].indexOf(pageId) !== -1) {
          global.Solar91PortalNav.selectPlantPage(openBtn.getAttribute("data-open-plant"), pageId);
        } else {
          global.Solar91PortalNav.selectPlant(openBtn.getAttribute("data-open-plant"));
        }
      }
    });
  }

  /**
   * startSolar91App — the name auth-gate.js calls after a successful sign-in.
   * Kept identical in shape to the previous implementation so the access panel,
   * the pending-access states and the sign-out path behave exactly as before.
   */
  global.startSolar91App = async function startSolar91App() {
    try {
      var ready = await s91AuthReady();
      if (!ready) return;
      if (!(await global.s91HasSession())) { s91ShowSignIn(); return; }

      var session = await apiFetch("/api/auth/session");
      var user = session.user || {};
      if (global.Solar91PortalAPI) global.Solar91PortalAPI.setSession(session);
      AUTH_IDENTITY.name = user.name || user.email || "Solar91 User";
      AUTH_IDENTITY.role = user.role || "Viewer";
      AUTH_IDENTITY.userId = user.id || null;
      AUTH_IDENTITY.email = user.email || null;
      // The one plant this user is scoped to, or null for a portfolio-wide role. The server
      // resolves it from the same scope rule every endpoint uses, so it can never name a plant
      // whose data the API would refuse.
      AUTH_IDENTITY.plant = session.plant || null;

      if (AUTH_IDENTITY.role === "Viewer") {
        authSetupCard(
          "Access pending",
          "Your Google sign-in is valid, but a Solar91 O&amp;M Head must assign your operational role " +
          "before business data is shown." +
          '<button onclick="s91SignOut()" style="margin-left:12px;padding:8px 12px">Sign out</button>'
        );
        return;
      }

      // After a sign-in by code the sign-in panel is still on screen: bring the portal shell back first.
      if (typeof global.s91RestoreShell === "function") global.s91RestoreShell();
      renderPortal({ name: AUTH_IDENTITY.name, email: AUTH_IDENTITY.email, role: AUTH_IDENTITY.role,
                     plant: AUTH_IDENTITY.plant, plant_count: session.plant_count });
    } catch (e) {
      var message = String((e && e.message) || e);
      console.error("Solar91 startup", e);
      if (message.includes("Authentication required")) { s91ShowSignIn(); return; }
      // These two send the person to different people for help, so they never share a message.
      if (/not registered for Solar91/i.test(message)) {
        var address = "";
        try { address = await global.s91SignedInEmail(); } catch (_) {}
        // Signed out so the app does not sit half-logged-in, but the panel still names the
        // address that was refused -- it is the one thing the O&M Head needs to add.
        try { await global.s91DropSession(); } catch (_) {}
        s91ShowSignIn("This Google account isn't registered. Ask your O&M Head to add " +
          (address ? "<b>" + esc(address) + "</b>" : "<b>this exact email</b>") +
          " to Solar91, then press Continue with Google again.");
        return;
      }
      if (/account is disabled|This Solar91 account is disabled/i.test(message)) {
        try { await global.s91DropSession(); } catch (_) {}
        s91ShowSignIn("Your Solar91 access has been removed. Contact your O&M Head if this is unexpected.");
        return;
      }
      // Usually the server waking up or a dropped connection right after sign-in: offer a retry, not a dead end.
      authSetupCard("Solar91 could not start", esc(message) +
        '<span style="display:flex;gap:8px;margin-top:14px">' +
        '<button onclick="startSolar91App()" style="padding:8px 12px">Try again</button>' +
        '<button onclick="s91SignOut()" style="padding:8px 12px">Sign out</button></span>');
    }
  };

  /* ── Refresh after a long idle ───────────────────────────────────────────────
   * A portal left open overnight keeps showing yesterday's figures until somebody reloads it,
   * and a reviewer who comes back to it acts on numbers that have moved. After two hours with
   * no activity the page reloads itself, so what is on screen is what is in the database.
   *
   * It never reloads over work in progress. An open dialog or a focused field defers the reload
   * to the next check a minute later, so a half-typed day's entry is not thrown away. A hidden
   * tab has nothing to lose, so it reloads on the way back regardless -- which is also the check
   * that matters, because browsers throttle timers in a tab nobody is looking at.
   */
  var IDLE_REFRESH_MS = 2 * 60 * 60 * 1000;
  var IDLE_CHECK_MS = 60 * 1000;
  // Reopening the portal is itself a reason to refresh. An installed app resumed from the home
  // screen or the app switcher shows whatever was on screen when it was put down, which for a
  // site engineer can be yesterday's sheet. Coming back after this long reloads on the way in,
  // so the first thing they see is current. Half an hour is long enough that ordinary field
  // work -- a hop to the camera, a call, reading a work order, filling a paper sheet between
  // entries -- never costs a reload mid-task, and short enough that a sheet picked up after
  // lunch is not yesterday's.
  var AWAY_REFRESH_MS = 30 * 60 * 1000;
  var lastActivity = Date.now();
  var hiddenSince = 0;

  function noteActivity() { lastActivity = Date.now(); }

  function busyWithWork() {
    if (document.querySelector('[role="dialog"], [data-calendar-record-modal], [data-issue-overlay]')) {
      return true;
    }
    // A photo on its way to the server is work in progress too, and the one a reload would be
    // most expensive to lose: the engineer is told it is uploading and has no way to get it back.
    var evidence = global.Solar91PhotoEvidence;
    if (evidence && typeof evidence.busy === "function" && evidence.busy()) return true;
    var focused = document.activeElement;
    return !!(focused && focused.matches && focused.matches("input, textarea, select"));
  }

  /** Was the portal away long enough that reopening it should bring back fresh figures? */
  function awayLongEnough() {
    return hiddenSince > 0 && Date.now() - hiddenSince >= AWAY_REFRESH_MS;
  }

  function idleRefreshTick() {
    if (Date.now() - lastActivity < IDLE_REFRESH_MS) return false;
    if (document.visibilityState === "visible" && busyWithWork()) return false;
    global.Solar91IdleRefresh.reload();
    return true;
  }

  ["pointerdown", "keydown", "wheel", "touchstart", "focus"].forEach(function (name) {
    global.addEventListener(name, noteActivity, { capture: true, passive: true });
  });
  global.addEventListener("scroll", noteActivity, { capture: true, passive: true });
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState !== "visible") { hiddenSince = Date.now(); return; }
    var reopened = awayLongEnough();
    // The two-hour rule first: it also covers a portal that was left in the foreground.
    if (idleRefreshTick()) { hiddenSince = 0; return; }
    if (reopened && !busyWithWork()) {
      hiddenSince = 0;
      global.Solar91IdleRefresh.reload();
      return;
    }
    hiddenSince = 0;
    noteActivity();
  });
  global.setInterval(idleRefreshTick, IDLE_CHECK_MS);
  // Named so the behaviour can be driven in a test without waiting two hours. `reload` is held
  // here rather than called directly because a browser does not let a test replace location.
  global.Solar91IdleRefresh = {
    idleMs: IDLE_REFRESH_MS,
    checkMs: IDLE_CHECK_MS,
    awayMs: AWAY_REFRESH_MS,
    idleFor: function () { return Date.now() - lastActivity; },
    hiddenFor: function () { return hiddenSince ? Date.now() - hiddenSince : 0; },
    markHidden: function (at) { hiddenSince = at === undefined ? Date.now() : at; },
    reopened: awayLongEnough,
    noteActivity: noteActivity,
    busy: busyWithWork,
    check: idleRefreshTick,
    reload: function () { global.location.reload(); }
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { global.startSolar91App(); });
  } else {
    global.startSolar91App();
  }
}(window));
