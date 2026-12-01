(function (global) {
  "use strict";

  function submissionId() {
    if (global.crypto && typeof global.crypto.randomUUID === "function") return global.crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (char) {
      var value = Math.random() * 16 | 0;
      return (char === "x" ? value : (value & 3 | 8)).toString(16);
    });
  }

  function scaled(file) {
    if (file.type === "application/pdf") return Promise.resolve({ blob: file, name: file.name });
    function encode(image, close) {
      var width = image.width || image.naturalWidth;
      var height = image.height || image.naturalHeight;
      if (!width || !height || !global.document.createElement) {
        if (close) close();
        return Promise.resolve({ blob: file, name: file.name });
      }
      var scale = Math.min(1, 2048 / Math.max(width, height));
      if (scale === 1) {
        if (close) close();
        return Promise.resolve({ blob: file, name: file.name });
      }
      var canvas = global.document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(width * scale));
      canvas.height = Math.max(1, Math.round(height * scale));
      var context = canvas.getContext("2d");
      if (!context) {
        if (close) close();
        return Promise.resolve({ blob: file, name: file.name });
      }
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      if (close) close();
      return new Promise(function (resolve) {
        try {
          canvas.toBlob(function (blob) {
            resolve(blob ? {
              blob: blob,
              name: file.name.replace(/\.[^.]+$/, "") + ".webp"
            } : { blob: file, name: file.name });
          }, "image/webp", 0.8);
        } catch (_error) {
          resolve({ blob: file, name: file.name });
        }
      });
    }

    if (typeof global.createImageBitmap === "function") {
      return global.createImageBitmap(file).then(function (image) {
        try {
          return encode(image, function () { image.close(); });
        } catch (error) {
          // encode() releases the bitmap on every path it returns from, but not if it throws --
          // drawImage does, on a canvas the device will not allocate. A decoded phone photo is
          // tens of megabytes, so holding one until GC is exactly where a low-memory Android
          // webview gets killed, which looks to the engineer like the app closing itself.
          try { image.close(); } catch (closeError) { /* already gone */ }
          return { blob: file, name: file.name };
        }
      }).catch(function () {
        return { blob: file, name: file.name };
      });
    }
    return new Promise(function (resolve) {
      var url = global.URL.createObjectURL(file);
      var image = new Image();
      image.onload = function () {
        encode(image, function () { global.URL.revokeObjectURL(url); }).then(resolve);
      };
      image.onerror = function () {
        global.URL.revokeObjectURL(url);
        resolve({ blob: file, name: file.name });
      };
      image.src = url;
    });
  }

  function upload(options) {
    return prepare(options.files).then(function (files) {
      var body = new FormData();
      body.append("plant_id", options.plantId);
      body.append("category", options.category);
      body.append("link_type", options.linkType);
      body.append("link_id", options.linkId);
      body.append("submission_id", options.submissionId || submissionId());
      if (options.checklistItemId) body.append("checklist_item_id", options.checklistItemId);
      if (options.phase) body.append("phase", options.phase);
      if (options.slot !== undefined && options.slot !== null) body.append("slot", String(options.slot));
      files.forEach(function (file) { body.append("files", file.blob, file.name); });
      return global.Solar91PortalAPI.request("/api/photos", { method: "POST", body: body });
    });
  }

  function fetchBlob(url) {
    if (typeof global.clerkToken !== "function") {
      return Promise.reject(new Error("Solar91 sign-in is not ready. Reload the page."));
    }
    return global.clerkToken().then(function (token) {
      var headers = {};
      if (token) headers.Authorization = "Bearer " + token;
      return fetch(url, { headers: headers });
    }).then(function (response) {
      if (!response.ok) {
        return response.json().catch(function () { return {}; }).then(function (body) {
          throw new Error(body.detail || "Photo could not be loaded.");
        });
      }
      return response.blob();
    });
  }

  function watch(root) {
    if (!root || !root.querySelectorAll) return;
    var images = Array.prototype.slice.call(root.querySelectorAll("img[data-photo-src]:not([data-photo-observed])"));
    if (!images.length) return;
    if (!global.IntersectionObserver) {
      images.forEach(function (image) {
        if (image.getBoundingClientRect().top < global.innerHeight + 100) loadThumbnail(image);
      });
      return;
    }
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        observer.unobserve(entry.target);
        loadThumbnail(entry.target);
      });
    }, { rootMargin: "100px" });
    images.forEach(function (image) {
      image.dataset.photoObserved = "true";
      observer.observe(image);
    });
  }

  function loadThumbnail(image) {
    image.dataset.photoLoading = "true";
    fetchBlob(image.dataset.photoSrc).then(function (blob) {
      image.src = global.URL.createObjectURL(blob);
      image.dataset.photoLoaded = "true";
    }).catch(function () {
      image.alt = "Photo preview unavailable";
    });
  }

  function open(photo) {
    var isPdf = photo.contentType === "application/pdf";
    var overlay = global.document.createElement("div");
    overlay.className = "ep-photo-viewer";
    overlay.innerHTML = '<div class="ep-photo-viewer__backdrop" data-photo-close></div>' +
      '<section class="ep-photo-viewer__dialog" role="dialog" aria-modal="true" aria-label="' +
        (isPdf ? "PDF evidence" : "Photo evidence") + '">' +
        '<button type="button" class="ep-photo-viewer__close" data-photo-close aria-label="Close evidence">×</button>' +
        '<p class="ep-photo-viewer__status" role="status">' + (isPdf ? "Loading PDF…" : "Loading photo…") + '</p>' +
        '<img alt="Photo evidence" width="' + Math.max(1, Number(photo.width) || 480) +
          '" height="' + Math.max(1, Number(photo.height) || 360) + '" hidden />' +
        (isPdf
          ? '<div class="ep-photo-viewer__document" hidden><p></p><a class="ep-photo-viewer__download" download>Download PDF</a></div>'
          : "") +
        (photo.originalPurgedAt
          ? '<p class="ep-photo-viewer__notice">' +
            (isPdf ? "The original PDF was removed after 30 days." : "Full-resolution photo was removed after 30 days.") +
            '</p>' : "") +
      '</section>';
    global.document.body.appendChild(overlay);
    var image = overlay.querySelector("img");
    var status = overlay.querySelector(".ep-photo-viewer__status");
    var objectUrl = "";
    function close() {
      global.document.removeEventListener("keydown", onKey);
      if (objectUrl) global.URL.revokeObjectURL(objectUrl);
      overlay.remove();
    }
    function onKey(event) {
      if (event.key === "Escape") close();
    }
    overlay.addEventListener("click", function (event) {
      if (event.target.closest("[data-photo-close]")) close();
    });
    global.document.addEventListener("keydown", onKey);
    if (isPdf && photo.originalPurgedAt) {
      status.textContent = "The original PDF is no longer available.";
      return;
    }
    fetchBlob(photo.originalUrl).then(function (blob) {
      objectUrl = global.URL.createObjectURL(blob);
      if (isPdf) {
        var documentPreview = overlay.querySelector(".ep-photo-viewer__document");
        var download = overlay.querySelector(".ep-photo-viewer__download");
        documentPreview.querySelector("p").textContent = photo.fileName || "Module Cleaning evidence";
        download.href = objectUrl;
        download.download = photo.fileName || "evidence.pdf";
        documentPreview.hidden = false;
      } else {
        image.src = objectUrl;
        image.hidden = false;
      }
      status.remove();
    }).catch(function (error) {
      status.textContent = error.message || "Photo could not be loaded.";
    });
  }

  /**
   * Downscale a set of files without sending them anywhere, for the one upload that still
   * posts raw bytes (a ticket's resolution photos, whose ids the resolve call needs). The
   * bytes that reach Storage are the prepared ones either way.
   */
  function prepare(files) {
    return files.reduce(function (pending, file) {
      return pending.then(function (prepared) { return scaled(file).then(function (item) { prepared.push(item); return prepared; }); });
    }, Promise.resolve([]));
  }

  /* ── Choosing where a photo comes from ────────────────────────────────────
     An engineer attaching evidence wants one of two things, and the portal used to guess
     differently in each place: module cleaning opened the gallery (so a photo just taken had
     to be hunted for), while Raise Issue opened the camera (so an existing file could not be
     picked at all). `capture="environment"` is the whole difference.

     One visible button now offers both. They have to stay two separate inputs: `capture` on an
     input that also accepts PDFs makes the PDF unselectable on some Android builds, so the
     camera option is images-only and the file option carries the full accept list. */

  var SOURCE_IMAGE_TYPES = "image/jpeg,image/png,image/webp";

  /**
   * Markup for a two-source photo control.
   *
   * `attrs` is the data-* string the calling module's existing change handler already listens
   * for, so both inputs flow into the upload path that module already has -- downscale,
   * idempotent submission id and pending-retry included.
   */
  function sourceControl(options) {
    var o = options || {};
    var attrs = o.attrs || "";
    var label = o.label || "Add photo";
    var many = o.multiple ? " multiple" : "";
    var fileTypes = o.accept || SOURCE_IMAGE_TYPES;
    var describe = o.describe || label;
    // Before/after evidence is camera-only on purpose: the record is a claim that someone stood
    // at the array and photographed it, which choosing an existing file does not support. One
    // button straight to the camera, with no menu to step through.
    if (o.cameraOnly) {
      return '<label class="ep-photo-source__item ep-photo-source__item--solo">' + label +
        '<input type="file" accept="' + SOURCE_IMAGE_TYPES + '" capture="environment"' + many +
        ' aria-label="Take ' + describe + ' with the camera" ' + attrs + ' /></label>';
    }
    return '<span class="ep-photo-source" data-photo-source>' +
      '<button type="button" class="ep-photo-source__toggle" data-photo-source-toggle ' +
        'aria-haspopup="true" aria-expanded="false">' + label + '</button>' +
      '<span class="ep-photo-source__menu" data-photo-source-menu hidden>' +
        '<label class="ep-photo-source__item">Take photo' +
          '<input type="file" accept="' + SOURCE_IMAGE_TYPES + '" capture="environment"' + many +
          ' aria-label="Take ' + describe + ' with the camera" ' + attrs + ' /></label>' +
        '<label class="ep-photo-source__item">Choose file' +
          '<input type="file" accept="' + fileTypes + '"' + many +
          ' aria-label="Choose ' + describe + ' from this device" ' + attrs + ' /></label>' +
      '</span></span>';
  }

  /** Open or close one control, keeping aria-expanded honest. */
  function setSourceOpen(root, open) {
    var toggle = root.querySelector("[data-photo-source-toggle]");
    var menu = root.querySelector("[data-photo-source-menu]");
    if (!toggle || !menu) return;
    menu.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
  }

  function closeAllSources(except) {
    Array.prototype.forEach.call(document.querySelectorAll("[data-photo-source]"), function (root) {
      if (root !== except) setSourceOpen(root, false);
    });
  }

  /* One delegated set of listeners for every control on the page, wired once. Each module
     re-renders its own markup freely; nothing has to be re-wired after a render. */
  if (!global.__s91PhotoSourceWired) {
    global.__s91PhotoSourceWired = true;
    document.addEventListener("click", function (event) {
      var toggle = event.target.closest && event.target.closest("[data-photo-source-toggle]");
      if (toggle) {
        var root = toggle.closest("[data-photo-source]");
        var menu = root && root.querySelector("[data-photo-source-menu]");
        if (!menu) return;
        event.preventDefault();
        var opening = menu.hidden;
        closeAllSources(root);
        setSourceOpen(root, opening);
        return;
      }
      // A click anywhere else closes any open menu, including the one just used to pick a file.
      closeAllSources(event.target.closest && event.target.closest("[data-photo-source]"));
    });
    document.addEventListener("change", function (event) {
      if (event.target && event.target.type === "file") closeAllSources(null);
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") closeAllSources(null);
    });
  }

  global.Solar91PhotoEvidence = {
    submissionId: submissionId,
    prepare: prepare,
    upload: upload,
    watch: watch,
    open: open,
    sourceControl: sourceControl
  };
}(window));
