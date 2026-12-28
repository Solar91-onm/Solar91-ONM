"use strict";

(function () {
  const installButton = document.querySelector("[data-pwa-install]");
  const updateButton = document.querySelector("[data-pwa-update]");
  const dialog = document.querySelector("[data-pwa-dialog]");
  const message = document.querySelector("[data-pwa-message]");
  const iosHelp = document.querySelector("[data-pwa-ios-help]");
  const confirmInstall = document.querySelector("[data-pwa-confirm]");
  const confirmUpdate = document.querySelector("[data-pwa-update-confirm]");
  const updateNote = document.querySelector("[data-pwa-update-note]");
  let installEvent = null;
  let registration = null;
  let acceptedUpdate = false;
  let reloading = false;
  let dialogIsUpdate = false;

  function isInstalled() {
    return window.matchMedia("(display-mode: standalone)").matches ||
      navigator.standalone === true;
  }

  function showDialog(text, options) {
    const config = options || {};
    message.textContent = text;
    dialogIsUpdate = !!config.update;
    const dismiss = dialog.querySelector("[data-pwa-dismiss]");
    if (dismiss) dismiss.textContent = config.update ? "Later" : "Close";
    if (confirmUpdate) confirmUpdate.disabled = false;
    iosHelp.hidden = !config.ios;
    confirmInstall.hidden = !config.install;
    confirmUpdate.hidden = !config.update;
    updateNote.hidden = !config.update;
    if (!dialog.open) dialog.showModal();
  }

  function syncInstallButton() {
    if (installButton) installButton.hidden = isInstalled();
  }

  // ── New version popup ──────────────────────────────────────────────────────────────────
  // Nobody should need to know how to update Solar91: a Site Engineer on a phone will happily
  // run last week's portal for days. Every open portal asks the server which build it is serving
  // (/health/version, unauthenticated, tiny) and, when that differs from the build this page was
  // loaded from (<meta name="s91-build">), puts a popup in front of everything: "A new version is
  // available -- Refresh now". Nothing reloads on its own, so a half-filled form is never lost;
  // "Later" asks again in ten minutes. A new service worker triggers the same check.
  //
  // A plain reload is enough: page navigations are network-first in sw.js and every asset URL
  // carries a content hash, so the reloaded page is the new build. A waiting service worker is
  // activated on the way.
  const BUILD_META = document.querySelector('meta[name="s91-build"]');
  const LOADED_BUILD = BUILD_META ? BUILD_META.getAttribute("content") || "" : "";
  const VERSION_CHECK_MS = 5 * 60 * 1000;
  const SNOOZE_MS = 10 * 60 * 1000;
  const SNOOZE_KEY = "s91-update-snooze";
  const ANNOUNCE_KEY = "s91-update-announce";
  const UPDATE_MESSAGE = "A new version of Solar91 is available. Tap Refresh now to start using it.";
  let pendingBuild = "";
  let lastCheck = 0;
  let updating = false;

  function session(key, value) {
    try {
      if (value === undefined) return sessionStorage.getItem(key);
      if (value === null) sessionStorage.removeItem(key); else sessionStorage.setItem(key, value);
    } catch (e) { /* private mode: the popup still works, it just forgets "Later" */ }
    return null;
  }

  function photoUploading() {
    const evidence = window.Solar91PhotoEvidence;
    return !!(evidence && typeof evidence.busy === "function" && evidence.busy());
  }

  function reloadNow() {
    if (reloading) return;
    reloading = true;
    session(ANNOUNCE_KEY, LOADED_BUILD || "unknown");
    window.location.reload();
  }

  function applyUpdate() {
    if (updating) return;
    if (photoUploading()) {
      // Reloading now would drop a photo on its way to the server, with no way to get it back.
      message.textContent = "A photo is still uploading. Tap Refresh now again once it has finished.";
      confirmUpdate.disabled = false;
      return;
    }
    updating = true;
    acceptedUpdate = true;   // the controllerchange listener reloads once the new worker takes over
    const waiting = registration && registration.waiting;
    if (waiting) {
      waiting.postMessage({ type: "SKIP_WAITING" });
      window.setTimeout(reloadNow, 4000);   // an old browser may never hand over: reload anyway
      return;
    }
    reloadNow();
  }

  function promptUpdate() {
    if (updating || reloading) return;
    if (updateButton) updateButton.hidden = false;   // the menu item stays as a way back to it
    const snoozedUntil = Number(session(SNOOZE_KEY) || 0);
    if (snoozedUntil > Date.now()) return;
    if (!dialog || dialog.open) return;   // never stack on top of the install dialog
    showDialog(UPDATE_MESSAGE, { update: true });
  }

  function checkForNewBuild(force) {
    if (!LOADED_BUILD || updating || reloading || !navigator.onLine) return;
    const now = Date.now();
    if (!force && now - lastCheck < 60 * 1000) return;
    lastCheck = now;
    fetch("/health/version", { cache: "no-store", credentials: "omit" })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (info) {
        if (!info || !info.frontend_bundle) return;
        const served = (info.commit_short || "local") + "." + info.frontend_bundle;
        if (served === LOADED_BUILD) {
          // This page is already the current build, so there is nothing to refresh for. A worker
          // still waiting is handed over quietly (no reload: acceptedUpdate is false); prompting
          // for it would raise a second popup straight after the first one was acted on.
          if (registration && registration.waiting) registration.waiting.postMessage({ type: "SKIP_WAITING" });
          return;
        }
        pendingBuild = served;
        promptUpdate();
      })
      .catch(function () { /* offline or mid-deploy: the next check tries again */ });
  }

  function announceUpdate() {
    const from = session(ANNOUNCE_KEY);
    if (!from) return;
    session(ANNOUNCE_KEY, null);
    session(SNOOZE_KEY, null);
    if (from === LOADED_BUILD) return;   // the reload did not change anything
    const note = document.createElement("div");
    note.className = "s91-update-note";
    note.setAttribute("role", "status");
    note.textContent = "Solar91 is now on the latest version.";
    note.style.cssText = "position:fixed;left:50%;bottom:20px;transform:translateX(-50%);z-index:2147483000;" +
      "padding:10px 16px;border-radius:8px;background:#17643f;color:#fff;font:600 13px/1.3 system-ui,sans-serif;" +
      "box-shadow:0 6px 20px rgba(0,0,0,.18);max-width:90vw;text-align:center";
    document.body.appendChild(note);
    window.setTimeout(function () { note.remove(); }, 5000);
  }

  window.setInterval(function () {
    if (document.visibilityState === "visible") checkForNewBuild(true);
  }, VERSION_CHECK_MS);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") checkForNewBuild(false);
  });
  window.addEventListener("online", function () { checkForNewBuild(false); });
  window.addEventListener("load", function () {
    announceUpdate();
    // A first check shortly after opening catches an installed app resumed with an old page
    // still in memory, or a page restored from the back/forward cache.
    window.setTimeout(function () { checkForNewBuild(true); }, 15 * 1000);
  });
  // Named for tests: drive the check without waiting five minutes.
  window.Solar91AutoUpdate = {
    loadedBuild: LOADED_BUILD,
    check: function () { checkForNewBuild(true); },
    pending: function () { return pendingBuild; }
  };

  if (dialog) {
    // Closing the new-version popup ("Later", ×, or Escape) asks again in ten minutes.
    dialog.addEventListener("close", function () {
      if (dialogIsUpdate && !updating) session(SNOOZE_KEY, String(Date.now() + SNOOZE_MS));
      dialogIsUpdate = false;
    });
    dialog.querySelector("[data-pwa-close]").addEventListener("click", function () {
      dialog.close();
    });
    dialog.querySelector("[data-pwa-dismiss]").addEventListener("click", function () {
      dialog.close();
    });
  }

  if (installButton && dialog) {
    installButton.addEventListener("click", function () {
      const ua = navigator.userAgent || "";
      const ios = /iPhone|iPad|iPod/.test(ua) ||
        (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
      if (ios) {
        showDialog("Install Solar91 on your Home Screen for a standalone app experience:", { ios: true });
        return;
      }
      if (installEvent) {
        showDialog("Install Solar91 O&M on this device?", { install: true });
        return;
      }
      showDialog("Your browser is not offering an automatic install prompt right now. Use the browser menu to install or add Solar91 to your Home Screen.");
    });
  }

  if (confirmInstall) {
    confirmInstall.addEventListener("click", async function () {
      if (!installEvent) {
        showDialog("The install prompt is no longer available. Use the browser menu to install Solar91.");
        return;
      }
      const prompt = installEvent;
      installEvent = null;
      confirmInstall.disabled = true;
      try {
        await prompt.prompt();
        const choice = await prompt.userChoice;
        dialog.close();
        if (choice.outcome === "accepted") syncInstallButton();
      } catch (error) {
        console.error("Solar91 app installation prompt failed", error);
        showDialog("The automatic install prompt could not be opened. Use the browser menu to install Solar91.");
      } finally {
        confirmInstall.disabled = false;
      }
    });
  }

  if (updateButton && dialog) {
    updateButton.addEventListener("click", function () {
      showDialog(UPDATE_MESSAGE, { update: true });
    });
  }

  if (confirmUpdate) {
    confirmUpdate.addEventListener("click", function () {
      confirmUpdate.disabled = true;
      applyUpdate();
    });
  }

  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();
    installEvent = event;
  });
  window.addEventListener("appinstalled", syncInstallButton);
  syncInstallButton();

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.addEventListener("controllerchange", function () {
      if (acceptedUpdate && !reloading) reloadNow();
    });

    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js")
        .then(function (value) {
          registration = value;
          if (registration.waiting && navigator.serviceWorker.controller) checkForNewBuild(true);
          registration.addEventListener("updatefound", function () {
            const installing = registration.installing;
            if (!installing) return;
            installing.addEventListener("statechange", function () {
              if (installing.state === "installed" && navigator.serviceWorker.controller) checkForNewBuild(true);
            });
          });
        })
        .catch(function (error) {
          console.warn("Solar91 service worker registration failed; offline navigation fallback is unavailable.", error);
        });
    });
  }
}());
