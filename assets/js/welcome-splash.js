/**
 * welcome-splash.js — the short branded welcome a site engineer sees when the portal starts.
 *
 * Why CSS and inline SVG rather than a GIF or an MP4: a 4-5 second GIF at phone-screen size is
 * 1.5-4 MB and an MP4 is still hundreds of KB, needs decoding, and does not reliably autoplay in
 * an iOS standalone PWA. Site engineers open this app many times a day on rural mobile data at a
 * plant. The animation below is a few KB, is sharp at any pixel density, starts instantly and
 * cannot fail to play.
 *
 * It is an overlay, never a gate. The portal boots behind it, nothing awaits it, a tap anywhere
 * clears it, and it removes itself from the DOM when it is done so it can never swallow a later
 * tap. It is shown only after a successful session for a role that has been granted access --
 * never on the sign-in screen, the pending-access card or an error card.
 */
(function (global) {
  "use strict";

  // ── The two knobs ────────────────────────────────────────────────────────
  /** How long the welcome stays up before clearing itself, in milliseconds. */
  var SPLASH_MS = 4000;
  /** true = first launch of each local day per user; false = every launch. */
  var SPLASH_ONCE_PER_DAY = true;

  /**
   * Drop a real asset at frontend/static/pwa/welcome.webm and set this to its URL to play it
   * instead of the built-in animation. Everything after the artwork -- the greeting, the timing,
   * the dismiss, the once-a-day rule -- is shared, so there is only ever one code path.
   */
  var CUSTOM_MEDIA_URL = "";

  var active = null;

  function greeting(date) {
    var hour = date.getHours();
    if (hour >= 5 && hour < 12) return "Good morning";
    if (hour >= 12 && hour < 17) return "Good afternoon";
    // 17:00-03:59 is the evening/night shift; 04:00-04:59 falls through to the neutral greeting.
    if (hour >= 17 || hour < 4) return "Good evening";
    return "Hello";
  }

  /**
   * The name to greet. A single given name reads best, but a shared account like
   * "Gulab & yogesh" names two people and must be shown whole rather than cut at the space.
   */
  function displayName(name) {
    var full = String(name || "").trim();
    if (!full) return "Site Engineer";
    if (full.indexOf("&") !== -1) return full;
    var space = full.indexOf(" ");
    return space === -1 ? full : full.slice(0, space);
  }

  function escapeText(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function storageKey(userId, date) {
    var month = String(date.getMonth() + 1);
    var day = String(date.getDate());
    var stamp = date.getFullYear() + "-" +
      (month.length < 2 ? "0" + month : month) + "-" +
      (day.length < 2 ? "0" + day : day);
    return "s91:splash:" + String(userId || "anonymous") + ":" + stamp;
  }

  /** localStorage throws in some embedded webviews; it must never stop the portal starting. */
  function alreadyShownToday(key) {
    if (!SPLASH_ONCE_PER_DAY) return false;
    try {
      return global.localStorage.getItem(key) === "1";
    } catch (error) {
      return false;        // unreadable storage means show it, never means block startup
    }
  }

  function rememberShown(key) {
    if (!SPLASH_ONCE_PER_DAY) return;
    try {
      global.localStorage.setItem(key, "1");
    } catch (error) { /* the welcome is not worth failing a launch over */ }
  }

  function artwork() {
    if (CUSTOM_MEDIA_URL) {
      return '<video class="s91-splash__media" src="' + escapeText(CUSTOM_MEDIA_URL) +
        '" autoplay muted playsinline aria-hidden="true"></video>';
    }
    return '<div class="s91-splash__mark" aria-hidden="true">' +
        '<img src="/assets/images/solar91-mark.svg" alt="" width="96" height="96" />' +
        '<span class="s91-splash__sweep"></span>' +
      '</div>';
  }

  /**
   * Show the welcome. Returns immediately; the caller never waits on it.
   *
   * @param {{name?: string, id?: string}} user    the signed-in user
   * @param {{site_code?: string, plant_name?: string}|null} plant  their plant, or null
   */
  function show(user, plant) {
    if (active || !global.document || !document.body) return;
    var key = storageKey(user && user.id, new Date());
    if (alreadyShownToday(key)) return;

    var line1 = greeting(new Date()) + ", " + displayName(user && user.name);
    var line2 = plant && plant.site_code
      ? "(" + plant.site_code + " — " + (plant.plant_name || "") + ")"
      : "";

    var overlay = document.createElement("div");
    overlay.className = "s91-splash";
    // role=status + aria-live announces the greeting without stealing focus from the portal
    // booting behind it. Nothing inside is focusable except the one dismiss control.
    overlay.setAttribute("role", "status");
    overlay.setAttribute("aria-live", "polite");
    overlay.innerHTML =
      '<div class="s91-splash__inner">' +
        artwork() +
        '<p class="s91-splash__greeting">' + escapeText(line1) + '</p>' +
        (line2 ? '<p class="s91-splash__plant">' + escapeText(line2) + '</p>' : "") +
      '</div>' +
      '<button type="button" class="s91-splash__skip" data-splash-skip>Skip</button>';

    active = { node: overlay, timer: null };
    document.body.appendChild(overlay);
    rememberShown(key);

    // A tap anywhere clears it: a site engineer is never held behind this.
    overlay.addEventListener("click", dismiss);
    overlay.addEventListener("touchstart", dismiss, { passive: true });
    document.addEventListener("keydown", onKey, true);
    active.timer = global.setTimeout(dismiss, holdFor());
  }

  /**
   * How long to hold it. With motion reduced there is no animation to watch, so the two lines
   * stand for about a second and then clear instead of making the user wait out the full run.
   */
  function holdFor() {
    try {
      if (global.matchMedia && global.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        return 1000;
      }
    } catch (error) { /* an old webview without matchMedia simply gets the normal timing */ }
    return SPLASH_MS;
  }

  function onKey(event) {
    if (event.key === "Escape" || event.key === "Enter" || event.key === " ") dismiss();
  }

  /** Remove it from the DOM, not just hide it, so it cannot intercept a later tap. */
  function dismiss() {
    if (!active) return;
    var node = active.node;
    if (active.timer) global.clearTimeout(active.timer);
    active = null;
    document.removeEventListener("keydown", onKey, true);
    node.classList.add("is-leaving");
    var drop = function () { if (node.parentNode) node.parentNode.removeChild(node); };
    // Remove after the fade, and unconditionally soon after in case transitionend never fires.
    node.addEventListener("transitionend", drop, { once: true });
    global.setTimeout(drop, 400);
  }

  global.Solar91WelcomeSplash = {
    show: show,
    dismiss: dismiss,
    SPLASH_MS: SPLASH_MS,
    SPLASH_ONCE_PER_DAY: SPLASH_ONCE_PER_DAY
  };
}(window));
