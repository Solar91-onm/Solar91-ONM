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

  function isInstalled() {
    return window.matchMedia("(display-mode: standalone)").matches ||
      navigator.standalone === true;
  }

  function showDialog(text, options) {
    const config = options || {};
    message.textContent = text;
    iosHelp.hidden = !config.ios;
    confirmInstall.hidden = !config.install;
    confirmUpdate.hidden = !config.update;
    updateNote.hidden = !config.update;
    if (!dialog.open) dialog.showModal();
  }

  function syncInstallButton() {
    if (installButton) installButton.hidden = isInstalled();
  }

  function showUpdate() {
    if (updateButton && navigator.serviceWorker.controller) updateButton.hidden = false;
  }

  if (dialog) {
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
      showDialog("A Solar91 update is ready. Updating reloads this page.", { update: true });
    });
  }

  if (confirmUpdate) {
    confirmUpdate.addEventListener("click", function () {
      if (!registration || !registration.waiting) {
        dialog.close();
        updateButton.hidden = true;
        return;
      }
      acceptedUpdate = true;
      confirmUpdate.disabled = true;
      registration.waiting.postMessage({ type: "SKIP_WAITING" });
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
      if (acceptedUpdate && !reloading) {
        reloading = true;
        window.location.reload();
      }
    });

    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js")
        .then(function (value) {
          registration = value;
          if (registration.waiting && navigator.serviceWorker.controller) showUpdate();
          registration.addEventListener("updatefound", function () {
            const installing = registration.installing;
            if (!installing) return;
            installing.addEventListener("statechange", function () {
              if (installing.state === "installed" && navigator.serviceWorker.controller) showUpdate();
            });
          });
        })
        .catch(function (error) {
          console.warn("Solar91 service worker registration failed; offline navigation fallback is unavailable.", error);
        });
    });
  }
}());
