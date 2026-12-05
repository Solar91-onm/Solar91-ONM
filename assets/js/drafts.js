/**
 * drafts.js — keep what an engineer typed when the session dies under them.
 *
 * A phone at a plant gets backgrounded mid-entry, the OS freezes the webview, the access token
 * goes stale, and the next Save returns 401. The portal's answer to a 401 is to replace the
 * shell with the sign-in panel, which until now took every unsaved field with it: a day record
 * filled in standing in front of an inverter was simply gone.
 *
 * A form opts in with data-draft="<key>". Its text is mirrored to sessionStorage as it is
 * typed, restored when the form is next drawn, and dropped the moment the record saves.
 *
 * What is deliberately NOT stored: file inputs, passwords, and anything the user did not type.
 * Photos never come near this -- they are already held as pending uploads with their own
 * retry. Entries are namespaced per user id, so a phone shared between two engineers can never
 * show one of them the other's words, and sign-out clears the lot.
 *
 * sessionStorage, not localStorage: a draft is worth surviving a sign-in, not a closed app.
 */
(function (global) {
  "use strict";

  var PREFIX = "solar91.draft.";
  var SAVE_DEBOUNCE_MS = 400;
  var timers = {};

  /**
   * Who the draft belongs to. Anonymous drafts are never written.
   *
   * AUTH_IDENTITY is a top-level `const` in auth-gate.js, so it lives in the global lexical
   * scope and is NOT a property of window -- it has to be read by bare name.
   */
  function userKey() {
    try {
      var id = typeof AUTH_IDENTITY !== "undefined" && AUTH_IDENTITY && AUTH_IDENTITY.userId;
      return id ? String(id) : "";
    } catch (e) { return ""; }
  }

  function storageKey(formKey) {
    var user = userKey();
    return user ? PREFIX + user + "." + formKey : "";
  }

  /** Fields whose value is the engineer's own typing. Files and passwords are excluded. */
  function fieldsOf(form) {
    return Array.prototype.filter.call(
      form.querySelectorAll("input[name], textarea[name], select[name]"),
      function (el) {
        return el.type !== "file" && el.type !== "password" && !el.disabled;
      }
    );
  }

  function readForm(form) {
    var data = {};
    fieldsOf(form).forEach(function (el) {
      if (el.type === "checkbox" || el.type === "radio") {
        if (el.checked) data[el.name + ":" + (el.value || "on")] = true;
      } else if (el.value !== "" && el.value != null) {
        data[el.name] = el.value;
      }
    });
    return data;
  }

  function writeForm(form, data) {
    fieldsOf(form).forEach(function (el) {
      if (el.type === "checkbox" || el.type === "radio") {
        var hit = data[el.name + ":" + (el.value || "on")];
        if (hit) el.checked = true;
      } else if (Object.prototype.hasOwnProperty.call(data, el.name)) {
        el.value = data[el.name];
      }
    });
  }

  /**
   * Store one draft under `key`. Silent on failure: a full or blocked store (private mode,
   * quota, storage disabled entirely) must never stop the engineer saving the actual record.
   */
  function put(key, data) {
    try {
      var slot = storageKey(key);
      if (!slot) return;
      if (!data || !Object.keys(data).length) { global.sessionStorage.removeItem(slot); return; }
      global.sessionStorage.setItem(slot, JSON.stringify(data));
    } catch (e) { /* private mode, quota, or no storage at all */ }
  }

  /** Read one draft back, or null when there is none. */
  function get(key) {
    try {
      var slot = storageKey(key);
      if (!slot) return null;
      var raw = global.sessionStorage.getItem(slot);
      if (!raw) return null;
      var data = JSON.parse(raw);
      return data && typeof data === "object" ? data : null;
    } catch (e) { return null; }
  }

  /** Write one form's text, under the key its data-draft attribute names. */
  function save(form) {
    var key = form && form.getAttribute("data-draft");
    if (key) put(key, readForm(form));
  }

  /** Capture every opted-in form on screen. Called when a 401 is about to tear the shell down. */
  function captureAll() {
    try {
      Array.prototype.forEach.call(document.querySelectorAll("form[data-draft]"), save);
    } catch (e) { /* nothing on screen is better than throwing inside the auth path */ }
  }

  /** Refill a freshly drawn form. Returns true if anything was restored. */
  function restore(form) {
    try {
      var key = form && form.getAttribute("data-draft");
      var data = key && get(key);
      if (!data) return false;
      writeForm(form, data);
      return true;
    } catch (e) { return false; }
  }

  /** Drop one draft: the record it belonged to is saved, so the text is no longer at risk. */
  function clear(formKey) {
    try {
      var slot = storageKey(formKey);
      if (slot) global.sessionStorage.removeItem(slot);
    } catch (e) { /* nothing to do */ }
  }

  /** Drop every draft for every user. Sign-out must not leave one engineer's words on a phone. */
  function clearAll() {
    try {
      var store = global.sessionStorage;
      Object.keys(store)
        .filter(function (k) { return k.indexOf(PREFIX) === 0; })
        .forEach(function (k) { store.removeItem(k); });
    } catch (e) { /* nothing to do */ }
  }

  /**
   * Mirror a form as it is typed, and refill it if a draft is waiting.
   *
   * Debounced, because the alternative is a JSON serialise and a synchronous storage write on
   * every keystroke -- on a low-end phone that is felt in the typing itself.
   */
  function attach(form) {
    if (!form || form.getAttribute("data-draft-wired") === "1") return false;
    form.setAttribute("data-draft-wired", "1");
    var restored = restore(form);
    form.addEventListener("input", function () {
      var key = form.getAttribute("data-draft");
      clearTimeout(timers[key]);
      timers[key] = setTimeout(function () { save(form); }, SAVE_DEBOUNCE_MS);
    });
    return restored;
  }

  /** Wire every opted-in form currently on screen. Safe to call after each render. */
  function attachAll() {
    try {
      Array.prototype.forEach.call(document.querySelectorAll("form[data-draft]"), attach);
    } catch (e) { /* a form that cannot be wired still saves normally */ }
  }

  global.Solar91Drafts = {
    attach: attach,
    attachAll: attachAll,
    restore: restore,
    captureAll: captureAll,
    put: put,
    get: get,
    clear: clear,
    clearAll: clearAll
  };
}(window));
