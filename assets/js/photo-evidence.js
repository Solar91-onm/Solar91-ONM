(function (global) {
  "use strict";

  var MAX_IMAGE_SIDE = 1600;
  var TARGET_MAX_BYTES = 300 * 1024;
  var PHOTO_QUALITY = 0.8;
  // Walked only when the first encode overshoots the target. Each step is a full re-encode on a phone,
  // so there are two of them, far enough apart to matter, and the floor keeps evidence readable.
  var RETRY_QUALITIES = [0.62, 0.5];

  function submissionId() {
    if (global.crypto && typeof global.crypto.randomUUID === "function") return global.crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (char) {
      var value = Math.random() * 16 | 0;
      return (char === "x" ? value : (value & 3 | 8)).toString(16);
    });
  }

  function photoDateLabel(value) {
    var match = String(value || "").slice(0, 10).match(/^(\d{4})-(\d{2})-(\d{2})$/);
    return match ? match[3] + "/" + match[2] + "/" + match[1] : String(value || "");
  }

  function decodeImageElement(file) {
    return new Promise(function (resolve, reject) {
      var url = global.URL.createObjectURL(file);
      var image = new global.Image();
      image.onload = function () {
        global.URL.revokeObjectURL(url);
        resolve({
          image: image,
          close: function () {
            image.onload = null;
            image.onerror = null;
            image.src = "data:,";
          }
        });
      };
      image.onerror = function () {
        global.URL.revokeObjectURL(url);
        reject(new Error("The selected image could not be decoded."));
      };
      image.src = url;
    });
  }

  function decodeImage(file) {
    if (typeof global.createImageBitmap !== "function") return decodeImageElement(file);
    return global.createImageBitmap(file, { imageOrientation: "from-image" }).then(function (image) {
      return { image: image, close: function () { image.close(); } };
    }).catch(function () {
      return global.createImageBitmap(file).then(function (image) {
        return { image: image, close: function () { image.close(); } };
      });
    }).catch(function () {
      return decodeImageElement(file);
    });
  }

  function canvasBlob(canvas, type, quality) {
    return new Promise(function (resolve, reject) {
      if (typeof canvas.toBlob !== "function") {
        reject(new Error("This browser cannot encode photos."));
        return;
      }
      try {
        canvas.toBlob(function (blob) {
          if (!blob) {
            reject(new Error("This browser could not encode the photo."));
            return;
          }
          resolve(blob);
        }, type, quality);
      } catch (error) {
        reject(error);
      }
    });
  }

  function fileName(file, extension) {
    return (file.name || "photo").replace(/\.[^.]+$/, "") + extension;
  }

  /**
   * Bring the encode within the upload target, best effort.
   *
   * The quality steps run only while the photo is still over the target, and the smallest result wins even
   * when none of them fits -- a photo that will not compress is still uploaded far smaller than it arrived,
   * and the server applies its own storage budget to whatever lands there.
   */
  function withinTarget(canvas, first, type) {
    return RETRY_QUALITIES.reduce(function (pending, quality) {
      return pending.then(function (best) {
        if (best.size <= TARGET_MAX_BYTES) return best;
        return canvasBlob(canvas, type, quality).then(function (candidate) {
          return candidate.type === type && candidate.size < best.size ? candidate : best;
        }, function () {
          return best;
        });
      });
    }, Promise.resolve(first));
  }

  function compressPhoto(file) {
    if (file.type === "application/pdf") return Promise.resolve({ blob: file, name: file.name });
    if (["image/jpeg", "image/png", "image/webp"].indexOf(file.type) === -1) {
      return Promise.reject(new Error("Choose a JPEG, PNG, or WebP photo and retry."));
    }

    return decodeImage(file).then(function (decoded) {
      var image = decoded.image;
      var canvas = null;
      var context = null;
      var released = false;
      function release() {
        if (released) return;
        released = true;
        decoded.close();
      }
      function cleanCanvas() {
        if (!canvas) return;
        canvas.width = 0;
        canvas.height = 0;
      }
      function draw(whiteBackground) {
        context.clearRect(0, 0, canvas.width, canvas.height);
        if (whiteBackground) {
          context.fillStyle = "#fff";
          context.fillRect(0, 0, canvas.width, canvas.height);
        }
        context.drawImage(image, 0, 0, canvas.width, canvas.height);
      }
      try {
        var width = image.width || image.naturalWidth;
        var height = image.height || image.naturalHeight;
        if (!width || !height || !global.document.createElement) {
          throw new Error("The selected image has invalid dimensions.");
        }
        var scale = Math.min(1, MAX_IMAGE_SIDE / Math.max(width, height));
        canvas = global.document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(width * scale));
        canvas.height = Math.max(1, Math.round(height * scale));
        context = canvas.getContext("2d");
        if (!context) throw new Error("This device could not prepare the photo.");
        if (scale < 1) context.imageSmoothingQuality = "high";
        draw(false);
      } catch (error) {
        cleanCanvas();
        release();
        if (error && /invalid dimensions|could not prepare/.test(error.message || "")) throw error;
        throw new Error("This device could not prepare the photo. Retake it or choose it again.");
      }

      function encodeJpeg() {
        draw(true);
        return canvasBlob(canvas, "image/jpeg", PHOTO_QUALITY).then(function (blob) {
          if (blob.type !== "image/jpeg") throw new Error("JPEG photo encoding is unavailable.");
          return withinTarget(canvas, blob, "image/jpeg").then(function (best) {
            return { blob: best, name: fileName(file, ".jpg") };
          });
        });
      }
      return canvasBlob(canvas, "image/webp", PHOTO_QUALITY).then(function (blob) {
        if (blob.type !== "image/webp") return encodeJpeg();
        return withinTarget(canvas, blob, "image/webp").then(function (best) {
          return { blob: best, name: fileName(file, ".webp") };
        });
      }, function () {
        return encodeJpeg();
      }).then(function (prepared) {
        cleanCanvas();
        release();
        return prepared;
      }, function () {
        cleanCanvas();
        release();
        throw new Error("This photo could not be compressed. Retake it or choose a JPEG, PNG, or WebP photo and retry.");
      });
    }).catch(function (error) {
      if (error && /could not be compressed|could not be decoded|invalid dimensions|could not prepare|Choose a JPEG/.test(error.message || "")) {
        throw error;
      }
      throw new Error("This photo could not be decoded or compressed. Retake it or choose it again.");
    });
  }

  function emitProgress(onProgress, progress) {
    if (typeof onProgress === "function") onProgress(progress);
  }

  // How many photos are being compressed or sent right now. Nothing may reload the page over
  // them: a site engineer on a weak site connection can wait a long time for one photo, and a
  // reload at that moment throws away work they believe is already on its way.
  var inFlight = 0;

  function upload(options) {
    options = options || {};
    inFlight += 1;
    return prepare(options.files, options.onProgress).then(function (files) {
      emitProgress(options.onProgress, {
        stage: "uploading",
        completed: files.length,
        total: files.length,
        message: "Uploading prepared evidence…"
      });
      var body = new FormData();
      body.append("plant_id", options.plantId);
      body.append("category", options.category);
      body.append("link_type", options.linkType);
      body.append("link_id", options.linkId);
      body.append("submission_id", options.submissionId || submissionId());
      if (options.uploadSource) body.append("upload_source", options.uploadSource);
      if (options.checklistItemId) body.append("checklist_item_id", options.checklistItemId);
      if (options.replacePhotoId) body.append("replace_photo_id", options.replacePhotoId);
      if (options.phase) body.append("phase", options.phase);
      if (options.slot !== undefined && options.slot !== null) body.append("slot", String(options.slot));
      files.forEach(function (file) { body.append("files", file.blob, file.name); });
      return global.Solar91PortalAPI.request("/api/photos", { method: "POST", body: body });
    }).then(function (result) {
      emitProgress(options.onProgress, {
        stage: "complete",
        completed: (options.files || []).length,
        total: (options.files || []).length,
        message: "Photos uploaded."
      });
      return result;
    }).then(function (result) {
      inFlight = Math.max(0, inFlight - 1);
      return result;
    }, function (error) {
      inFlight = Math.max(0, inFlight - 1);
      throw error;
    });
  }

  /** True while any photo is still being compressed or sent. */
  function busy() { return inFlight > 0; }

  function fetchBlob(url) {
    if (typeof global.s91AuthToken !== "function") {
      return Promise.reject(new Error("Solar91 sign-in is not ready. Reload the page."));
    }
    return global.s91AuthToken().then(function (token) {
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

  /**
   * Thumbnails load in one request, not one request each, and their bytes never come through the
   * application.
   *
   * A reviewer opening a day's work sees eight photos. One request per photo meant eight browser
   * round trips, each waiting on its own Storage download before any picture appeared. The images
   * that come into view together are collected over one frame and asked for together; that one
   * authenticated call answers with a short-lived signed URL per photo, and the browser then reads
   * the objects straight from Storage, in parallel, and caches them.
   *
   * Anything the batch cannot serve falls back to the single-photo route, so a failure costs a
   * slower load, never a missing photo. A URL that has expired fails at the <img>; that batch is
   * asked for once more, and only once, before the photo shows its error state.
   */
  var THUMBNAIL_URL = /^\/api\/photos\/([0-9a-fA-F-]{36})\/image\?size=thumb$/;
  var THUMBNAIL_BATCH_LIMIT = 16;
  var THUMBNAIL_BATCH_MS = 30;
  var pendingThumbnails = [];
  var thumbnailTimer = null;

  function fetchJSON(url) {
    if (typeof global.s91AuthToken !== "function") {
      return Promise.reject(new Error("Solar91 sign-in is not ready. Reload the page."));
    }
    return global.s91AuthToken().then(function (token) {
      var headers = {};
      if (token) headers.Authorization = "Bearer " + token;
      return fetch(url, { headers: headers });
    }).then(function (response) {
      if (!response.ok) throw new Error("Photos could not be loaded.");
      return response.json();
    });
  }

  function showThumbnail(group, entry, url) {
    var image = entry.image;
    if (!image.isConnected) return;
    image.addEventListener("load", function () { entry.loaded = true; }, { once: true });
    image.addEventListener("error", function () { thumbnailFailed(group, entry); }, { once: true });
    image.src = url;
    image.dataset.photoLoaded = "true";
  }

  /**
   * A signed URL can expire while a reviewer reads, or be refused by Storage. The URLs of one
   * batch are issued together and expire together, so the first image to fail asks for the whole
   * batch again -- once, for every photo in it that is not already showing. Each image accepts
   * one fresh URL and no more: a photo Storage will not serve ends in the error state, never in
   * a loop of requests.
   */
  function thumbnailFailed(group, entry) {
    if (entry.retried) {
      entry.image.alt = "Photo preview unavailable";
      delete entry.image.dataset.photoLoaded;
      return;
    }
    entry.retried = true;
    if (group.retried) return;  // the re-request already on its way carries this photo too
    group.retried = true;
    requestThumbnailBatch(group);
  }

  function requestThumbnailBatch(group) {
    var entries = group.entries.filter(function (entry) { return !entry.loaded; });
    if (!entries.length) return;
    fetchJSON("/api/photos/thumbnails?ids=" + entries.map(function (item) {
      return encodeURIComponent(item.id);
    }).join(",")).then(function (result) {
      var byId = {};
      (result && result.items || []).forEach(function (item) { byId[String(item.id)] = item; });
      entries.forEach(function (entry) {
        if (entry.loaded) return;  // it arrived while this answer was in flight; leave it alone
        var item = byId[entry.id];
        if (item && item.url) showThumbnail(group, entry, item.url);
        else loadThumbnailAlone(entry.image);
      });
    }).catch(function () {
      entries.forEach(function (entry) {
        if (!entry.loaded) loadThumbnailAlone(entry.image);
      });
    });
  }

  function flushThumbnails() {
    if (thumbnailTimer) {
      global.clearTimeout(thumbnailTimer);
      thumbnailTimer = null;
    }
    var batch = pendingThumbnails.splice(0, THUMBNAIL_BATCH_LIMIT);
    if (!batch.length) return;
    if (pendingThumbnails.length) thumbnailTimer = global.setTimeout(flushThumbnails, 0);
    if (batch.length === 1) {
      loadThumbnailAlone(batch[0].image);
      return;
    }
    requestThumbnailBatch({ entries: batch, retried: false });
  }

  function loadThumbnailAlone(image) {
    fetchBlob(image.dataset.photoSrc).then(function (blob) {
      if (!image.isConnected) return;
      var url=global.URL.createObjectURL(blob);
      var release=function(){global.URL.revokeObjectURL(url);};
      image.addEventListener("load",release,{once:true});
      image.addEventListener("error",release,{once:true});
      image.src = url;
      image.dataset.photoLoaded = "true";
    }).catch(function () {
      image.alt = "Photo preview unavailable";
    });
  }

  function loadThumbnail(image) {
    image.dataset.photoLoading = "true";
    var match = THUMBNAIL_URL.exec(image.dataset.photoSrc || "");
    if (!match) {
      loadThumbnailAlone(image);
      return;
    }
    pendingThumbnails.push({ image: image, id: match[1] });
    if (pendingThumbnails.length >= THUMBNAIL_BATCH_LIMIT) {
      flushThumbnails();
      return;
    }
    if (!thumbnailTimer) thumbnailTimer = global.setTimeout(flushThumbnails, THUMBNAIL_BATCH_MS);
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
        '<p class="ep-photo-viewer__caption" data-photo-caption hidden></p>' +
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
    var caption = overlay.querySelector("[data-photo-caption]");
    var captionParts = [];
    // The cleaning staff's attendance photographs carry their own phase and are never a site
    // Before or After, so the viewer names them as what they are.
    var PHASE_CAPTIONS = { before: "Before", after: "After",
                           entry: "Staff Entry", exit: "Staff Exit" };
    if (PHASE_CAPTIONS[photo.phase]) {
      captionParts.push(PHASE_CAPTIONS[photo.phase]);
    } else if (photo.linkType === "pm") {
      captionParts.push("General evidence");
    } else if (photo.linkType === "washing") {
      captionParts.push("Module Cleaning");
    }
    if (photo.linkType === "pm" || photo.pmEquipment || photo.pmDate) {
      var equipment = [photo.pmEquipment, photo.pmEquipmentId].filter(Boolean).join(" · ") ||
        photo.recordRef || "Unavailable";
      captionParts.push("Equipment: " + equipment);
      captionParts.push("Checkpoint: " + (photo.checkpoint || "Not linked"));
      var pmDate = photo.pmDate || photo.reportDate;
      if (pmDate) {
        captionParts.push((photo.pmDateLabel || "PM date") + ": " +
          (photoDateLabel(pmDate) || pmDate));
      }
    } else if (photo.checkpoint) {
      captionParts.push(photo.checkpoint);
    }
    if (photo.linkType === "washing" && photo.reportDate) {
      captionParts.push("Cleaning date: " + photoDateLabel(photo.reportDate));
    }
    if (captionParts.length) {
      caption.textContent = captionParts.join(" · ");
      caption.hidden = false;
    }
    var objectUrl = "";
    var closed = false;
    function close() {
      closed = true;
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
    fetchBlob(photo.originalPurgedAt ? photo.thumbnailUrl : photo.originalUrl).then(function (blob) {
      if (closed) return;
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

  function prepare(files, onProgress) {
    var source = Array.prototype.slice.call(files || []);
    return source.reduce(function (pending, file, index) {
      return pending.then(function (prepared) {
        emitProgress(onProgress, {
          stage: "compressing",
          completed: index,
          current: index + 1,
          total: source.length,
          message: "Compressing photo " + (index + 1) + " of " + source.length + "…"
        });
        return compressPhoto(file).then(function (item) {
          prepared.push(item);
          emitProgress(onProgress, {
            stage: "compressing",
            completed: index + 1,
            current: index + 1,
            total: source.length,
            message: "Prepared " + (index + 1) + " of " + source.length + " photos."
          });
          return prepared;
        });
      });
    }, Promise.resolve([]));
  }

  var SOURCE_IMAGE_TYPES = "image/jpeg,image/png,image/webp";
  var sourceInputId = 0;
  var cameraState = null;
  var cameraDialog = null;
  var pendingFilesByKey = new Map();

  function stopCamera() {
    if (!cameraState || !cameraState.stream) return;
    cameraState.stream.getTracks().forEach(function (track) { track.stop(); });
    cameraState.stream = null;
    if (cameraState.video) cameraState.video.srcObject = null;
  }

  function releaseCameraState(confirmed) {
    if (!cameraState) return;
    var state = cameraState;
    revokeCameraPreviews();
    stopCamera();
    cameraState = null;
    if (cameraDialog.open) cameraDialog.close();
    state.resolve({ confirmed: !!confirmed, files: state.files.slice() });
  }

  function renderPendingControl(input) {
    if (!input) return;
    var pending = input.__s91PendingFiles ||
      pendingFilesByKey.get(input.dataset.photoKey) || [];
    input.__s91PendingFiles = pending.slice();
    var root = input.closest(".ep-photo-source");
    var list = root && root.querySelector("[data-photo-pending]");
    if (!list) return;
    (input.__s91PreviewUrls || []).forEach(function (url) { global.URL.revokeObjectURL(url); });
    input.__s91PreviewUrls = [];
    list.innerHTML = pending.map(function (file, index) {
      var url = global.URL.createObjectURL(file);
      input.__s91PreviewUrls.push(url);
      return '<figure class="ep-photo-source__pending-photo"><img src="' + url +
        '" alt="Pending evidence photo ' + (index + 1) + '" /><div><button type="button" data-pending-retake="' +
        index + '" aria-label="Retake pending photo ' + (index + 1) + '">Retake</button><button type="button" data-pending-remove="' +
        index + '" aria-label="Remove pending photo ' + (index + 1) + '">Remove</button></div></figure>';
    }).join("");
    list.hidden = pending.length === 0;
  }

  function syncPendingFiles(state) {
    if (!state.input) return;
    state.input.__s91PendingFiles = state.files.slice();
    if (state.pendingKey) pendingFilesByKey.set(state.pendingKey, state.files.slice());
    renderPendingControl(state.input);
  }

  function restorePending(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll(".ep-photo-source__input[data-photo-key]").forEach(renderPendingControl);
  }

  function setPending(input, files) {
    if (!input) return;
    input.__s91PendingFiles = Array.prototype.slice.call(files || []);
    if (input.dataset.photoKey) pendingFilesByKey.set(input.dataset.photoKey, input.__s91PendingFiles.slice());
    renderPendingControl(input);
  }

  function clearPending(input) {
    if (typeof input === "string") {
      pendingFilesByKey.delete(input);
      return;
    }
    if (!input) return;
    input.__s91PendingFiles = [];
    if (input.dataset.photoKey) pendingFilesByKey.delete(input.dataset.photoKey);
    renderPendingControl(input);
  }

  function drawCameraPhotos() {
    revokeCameraPreviews();
    var list = cameraDialog.querySelector("[data-camera-photos]");
    list.innerHTML = cameraState.files.map(function (file, index) {
      var url = global.URL.createObjectURL(file);
      cameraState.urls.push(url);
      return '<figure class="ep-camera-capture__photo"><img src="' + url +
        '" alt="Accepted evidence photo ' + (index + 1) + '" /><div>' +
        '<button type="button" data-camera-retake-index="' + index +
        '" aria-label="Retake photo ' + (index + 1) + '">Retake</button>' +
        '<button type="button" data-camera-remove-index="' + index +
        '" aria-label="Remove photo ' + (index + 1) + '">Remove</button></div></figure>';
    }).join("");
    cameraDialog.querySelector("[data-camera-count]").textContent =
      cameraState.files.length + (cameraState.files.length === 1 ? " accepted photo" : " accepted photos") +
      (cameraState.minFiles > 1 ? " · minimum " + cameraState.minFiles : "");
    cameraDialog.querySelector("[data-camera-review]").hidden = cameraState.files.length === 0;
    var preview = cameraDialog.querySelector("[data-camera-current]");
    if (cameraState.currentFile) {
      var previewUrl = global.URL.createObjectURL(cameraState.currentFile);
      cameraState.urls.push(previewUrl);
      preview.src = previewUrl;
    } else {
      preview.removeAttribute("src");
    }
    updateCameraView();
  }

  function revokeCameraPreviews() {
    if (!cameraState) return;
    cameraState.urls.forEach(function (url) { global.URL.revokeObjectURL(url); });
    cameraState.urls = [];
  }

  function updateCameraView() {
    if (!cameraState) return;
    var hasCurrent = !!cameraState.currentFile;
    var atLimit = cameraState.files.length >= cameraState.maxFiles &&
      cameraState.retakeIndex === null;
    var video = cameraDialog.querySelector("[data-camera-video]");
    var capture = cameraDialog.querySelector("[data-camera-capture]");
    var confirm = cameraDialog.querySelector("[data-camera-confirm]");
    video.hidden = hasCurrent || !cameraState.stream;
    cameraDialog.querySelector("[data-camera-current]").hidden = !hasCurrent;
    cameraDialog.querySelector("[data-camera-retake-current]").hidden = !hasCurrent;
    cameraDialog.querySelector("[data-camera-use]").hidden = !hasCurrent;
    capture.hidden = hasCurrent || atLimit;
    capture.disabled = !cameraState.stream || cameraState.starting || atLimit;
    // The camera is not running and nothing is waiting to be dealt with: the engineer needs a
    // way to ask for it again, not just a sentence telling them it did not open.
    cameraDialog.querySelector("[data-camera-allow]").hidden =
      hasCurrent || atLimit || !!cameraState.stream || cameraState.starting;
    confirm.hidden = hasCurrent || cameraState.files.length === 0;
    confirm.disabled = hasCurrent || cameraState.confirming ||
      cameraState.files.length < cameraState.minFiles;
  }

  function startLiveCamera() {
    if (!cameraState) return;
    stopCamera();
    cameraState.starting = true;
    cameraDialog.querySelector("[data-camera-current]").hidden = true;
    cameraDialog.querySelector("[data-camera-video]").hidden = false;
    cameraDialog.querySelector("[data-camera-status]").textContent = "Opening the rear camera…";
    updateCameraView();
    if (!global.isSecureContext || !global.navigator.mediaDevices ||
        typeof global.navigator.mediaDevices.getUserMedia !== "function") {
      cameraState.starting = false;
      cameraError({ name: "NotSupportedError" });
      updateCameraView();
      return;
    }
    global.navigator.mediaDevices.getUserMedia({
      audio: false,
      video: { facingMode: { ideal: "environment" }, width: { ideal: 1600 }, height: { ideal: 1200 } }
    }).then(function (stream) {
      if (!cameraState) {
        stream.getTracks().forEach(function (track) { track.stop(); });
        return;
      }
      cameraState.starting = false;
      cameraState.stream = stream;
      cameraState.video.srcObject = stream;
      cameraDialog.querySelector("[data-camera-status]").textContent = "";
      updateCameraView();
      return cameraState.video.play();
    }).catch(function (error) {
      if (!cameraState) return;
      cameraState.starting = false;
      cameraError(error);
      updateCameraView();
    });
  }

  function useCurrentPhoto() {
    if (!cameraState || !cameraState.currentFile) return;
    if (cameraState.retakeIndex === null) {
      cameraState.files.push(cameraState.currentFile);
    } else {
      cameraState.files[cameraState.retakeIndex] = cameraState.currentFile;
    }
    cameraState.currentFile = null;
    cameraState.retakeIndex = null;
    syncPendingFiles(cameraState);
    drawCameraPhotos();
    if (cameraState.files.length >= cameraState.maxFiles) {
      stopCamera();
      cameraDialog.querySelector("[data-camera-video]").hidden = true;
      cameraDialog.querySelector("[data-camera-status]").textContent =
        (cameraState.maxFiles === 1
          ? "Photo captured. Confirm to save it to this slot."
          : "Photo limit reached. Confirm and upload, or cancel to keep these photos pending.");
      updateCameraView();
      return;
    }
    startLiveCamera();
  }

  function ensureCameraDialog() {
    if (cameraDialog && cameraDialog.isConnected) return cameraDialog;
    cameraDialog = global.document.createElement("dialog");
    cameraDialog.className = "ep-camera-capture";
    cameraDialog.setAttribute("aria-labelledby", "ep-camera-capture-title");
    cameraDialog.innerHTML =
      '<header class="ep-camera-capture__head"><div><h2 id="ep-camera-capture-title">Capture evidence</h2>' +
      '<p data-camera-description></p></div><button type="button" data-camera-close aria-label="Close camera">×</button></header>' +
      '<p class="ep-camera-capture__status" data-camera-status role="status" aria-live="polite"></p>' +
      '<video class="ep-camera-capture__video" data-camera-video autoplay playsinline muted></video>' +
      '<img class="ep-camera-capture__current" data-camera-current alt="Captured photo preview" hidden />' +
      '<div class="ep-camera-capture__photos" data-camera-photos></div>' +
      '<p class="ep-camera-capture__count" data-camera-count>0 accepted photos</p>' +
      '<p class="ep-camera-capture__review-hint" data-camera-review hidden>Review each capture. Tap Remove to discard it before upload.</p>' +
      '<footer class="ep-camera-capture__actions">' +
      '<button type="button" data-camera-capture>Capture Photo</button>' +
      '<button type="button" data-camera-allow hidden>Allow camera &amp; retry</button>' +
      '<button type="button" data-camera-retake-current hidden>RETAKE PHOTO</button>' +
      '<button type="button" data-camera-use hidden>USE PHOTO</button>' +
      '<button type="button" data-camera-cancel>CANCEL</button>' +
      '<button type="button" data-camera-confirm hidden disabled>Confirm and Upload</button></footer>';
    global.document.body.appendChild(cameraDialog);
    cameraDialog.addEventListener("click", function (event) {
      var button = event.target.closest("button");
      if (!button || !cameraState) return;
      if (button.matches("[data-camera-close], [data-camera-cancel]")) {
        releaseCameraState(false);
      } else if (button.matches("[data-camera-capture]")) {
        captureCameraPhoto();
      } else if (button.matches("[data-camera-allow]")) {
        // Asking again is the only thing that can raise the permission prompt a second time.
        startLiveCamera();
      } else if (button.matches("[data-camera-retake-current]")) {
        cameraState.currentFile = null;
        revokeCameraPreviews();
        drawCameraPhotos();
        startLiveCamera();
      } else if (button.matches("[data-camera-use]")) {
        useCurrentPhoto();
      } else if (button.matches("[data-camera-retake-index]")) {
        cameraState.retakeIndex = Number(button.dataset.cameraRetakeIndex);
        cameraState.currentFile = null;
        revokeCameraPreviews();
        drawCameraPhotos();
        cameraDialog.querySelector("[data-camera-status]").textContent =
          "Capture a replacement. The accepted photo stays unless you use the replacement.";
        startLiveCamera();
      } else if (button.matches("[data-camera-remove-index]")) {
        var removedIndex = Number(button.dataset.cameraRemoveIndex);
        cameraState.files.splice(removedIndex, 1);
        if (cameraState.retakeIndex === removedIndex) cameraState.retakeIndex = null;
        else if (cameraState.retakeIndex !== null && cameraState.retakeIndex > removedIndex) {
          cameraState.retakeIndex -= 1;
        }
        syncPendingFiles(cameraState);
        drawCameraPhotos();
        if (cameraState.files.length < cameraState.maxFiles && !cameraState.stream) startLiveCamera();
      } else if (button.matches("[data-camera-confirm]") && cameraState.files.length &&
          !cameraState.currentFile && !cameraState.confirming) {
        cameraState.confirming = true;
        button.disabled = true;
        releaseCameraState(true);
      }
    });
    cameraDialog.addEventListener("cancel", function (event) {
      event.preventDefault();
      releaseCameraState(false);
    });
    cameraDialog.addEventListener("close", function () {
      if (cameraState) releaseCameraState(false);
    });
    return cameraDialog;
  }

  function cameraError(error) {
    if (!cameraState) return;
    var status = cameraDialog.querySelector("[data-camera-status]");
    var detail = error && error.name === "NotAllowedError"
      ? "Tap “Allow camera & retry” and choose Allow when your device asks."
      : error && error.name === "NotFoundError"
        ? "No camera was found on this device."
        : "Camera access requires a supported browser and a secure HTTPS connection (localhost is also supported).";
    status.textContent = "Camera unavailable. " + detail + " Photo gallery selection is not offered.";
    if (!error || error.name !== "NotAllowedError") return;
    // A refusal the device has remembered cannot be prompted for again: asking leads straight
    // back here. Say where to turn it on instead of repeating "try again", which cannot work.
    var permissions = global.navigator && global.navigator.permissions;
    if (!permissions || typeof permissions.query !== "function") return;
    var asked = cameraState;
    try {
      permissions.query({ name: "camera" }).then(function (result) {
        if (cameraState !== asked || !result || result.state !== "denied") return;
        status.textContent = "Camera blocked for this app. Open your device's app settings " +
          "(or the site settings beside the address bar), turn Camera on for Solar91, then " +
          "tap “Allow camera & retry”. Photo gallery selection is not offered.";
      }).catch(function () { /* the browser does not report this permission */ });
    } catch (ignored) { /* Firefox has no "camera" permission name */ }
  }

  function captureCameraPhoto() {
    if (!cameraState || !cameraState.stream || cameraState.currentFile) return;
    if (cameraState.files.length >= cameraState.maxFiles && cameraState.retakeIndex === null) {
      cameraDialog.querySelector("[data-camera-status]").textContent =
        "You have reached the limit of " + cameraState.maxFiles + " photos.";
      return;
    }
    var video = cameraState.video;
    if (!video.videoWidth || !video.videoHeight) {
      cameraDialog.querySelector("[data-camera-status]").textContent = "Wait for the camera preview, then capture.";
      return;
    }
    var scale = Math.min(1, MAX_IMAGE_SIDE / Math.max(video.videoWidth, video.videoHeight));
    var canvas = global.document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
    canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
    var context = canvas.getContext("2d");
    if (!context) {
      cameraDialog.querySelector("[data-camera-status]").textContent = "This device could not prepare the photo. Close the camera and try again.";
      return;
    }
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    canvas.toBlob(function (blob) {
      if (!cameraState) return;
      if (!blob) {
        cameraDialog.querySelector("[data-camera-status]").textContent = "The camera did not produce a photo. Please try again.";
        return;
      }
      var fileName = "solar91-evidence-" + Date.now() + ".jpg";
      cameraState.currentFile = new File([blob], fileName, { type: "image/jpeg", lastModified: Date.now() });
      stopCamera();
      cameraDialog.querySelector("[data-camera-status]").textContent = "";
      drawCameraPhotos();
    }, "image/jpeg", 0.96);
  }

  function openCamera(options) {
    if (cameraState) return Promise.reject(new Error("The camera is already open."));
    var config = options || {};
    var dialog = ensureCameraDialog();
    var video = dialog.querySelector("[data-camera-video]");
    var pendingKey = config.pendingKey || (config.input && config.input.dataset.photoKey);
    dialog.querySelector("[data-camera-description]").textContent =
      "Capture a new photograph, review it, then use or discard it before uploading.";
    dialog.querySelector("[data-camera-photos]").innerHTML = "";
    cameraState = {
      input: config.input || null,
      pendingKey: pendingKey || "",
      video: video,
      files: config.input && config.input.__s91PendingFiles
        ? config.input.__s91PendingFiles.slice()
        : pendingKey && pendingFilesByKey.has(pendingKey)
          ? pendingFilesByKey.get(pendingKey).slice()
        : Array.isArray(config.pendingFiles) ? config.pendingFiles.slice() : [],
      urls: [],
      maxFiles: Math.max(1, Number(config.maxFiles) || (config.multiple ? 10 : 1)),
      minFiles: Math.max(1, Number(config.minFiles) || 1),
      currentFile: null,
      retakeIndex: Number.isInteger(config.retakeIndex) && config.retakeIndex >= 0 &&
        config.retakeIndex < (config.input && config.input.__s91PendingFiles
          ? config.input.__s91PendingFiles.length
          : pendingKey && pendingFilesByKey.has(pendingKey) ? pendingFilesByKey.get(pendingKey).length
          : Array.isArray(config.pendingFiles) ? config.pendingFiles.length : 0)
        ? config.retakeIndex : null,
      starting: false,
      confirming: false,
      resolve: function () {}
    };
    if (cameraState.input) {
      cameraState.input.__s91PendingFiles = cameraState.files.slice();
      renderPendingControl(cameraState.input);
    }
    var promise = new Promise(function (resolve) { cameraState.resolve = resolve; });
    dialog.showModal();
    drawCameraPhotos();
    if (cameraState.files.length >= cameraState.maxFiles && cameraState.retakeIndex === null) {
      dialog.querySelector("[data-camera-video]").hidden = true;
      dialog.querySelector("[data-camera-status]").textContent =
        (cameraState.maxFiles === 1
        ? "Photo captured. Confirm to save it, or remove it to retake."
        : "Photo limit reached. Confirm and upload, or remove a photo to capture another.");
      updateCameraView();
    } else {
      startLiveCamera();
    }
    return promise;
  }

  function setInputFiles(input, files) {
    if (!files.length) return;
    try {
      var transfer = new DataTransfer();
      files.forEach(function (file) { transfer.items.add(file); });
      input.files = transfer.files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
      input.__s91PendingFiles = [];
      if (input.dataset.photoKey) pendingFilesByKey.delete(input.dataset.photoKey);
      renderPendingControl(input);
    } catch (error) {
      global.console.error("Solar91 could not pass captured photos to the existing upload workflow.", error);
      global.Solar91PortalToast && global.Solar91PortalToast.error(
        "Photo not saved", "This browser cannot pass the captured photo to the upload form. Update the browser and retry."
      );
    }
  }

  function sourceControl(options) {
    var config = options || {};
    var attrs = config.attrs || "";
    var label = config.label || "Add photo";
    var describe = config.describe || label;
    var id = "s91-photo-input-" + (++sourceInputId);
    var pendingKey = config.pendingKey
      ? String(config.pendingKey).replace(/[^a-z0-9_-]/gi, "_") : id;
    var many = config.multiple ? " multiple" : "";
    var fileTypes = config.accept || SOURCE_IMAGE_TYPES;
    var documentOnly = /application\/pdf|\.pdf/i.test(fileTypes);
    return '<span class="ep-photo-source">' +
      '<button type="button" class="ep-photo-source__toggle ep-photo-source__item--solo" data-photo-capture ' +
      'data-photo-input="' + id + '" data-photo-max="' +
      Math.max(1, Number(config.maxFiles) || (config.multiple ? 10 : 1)) +
      '" data-photo-min="' + Math.max(1, Number(config.minFiles) || 1) +
      '" data-photo-key="' + pendingKey +
      '" aria-label="Take ' + describe + ' with the camera">' + label + '</button>' +
      '<input class="ep-photo-source__input" hidden type="file" accept="' + SOURCE_IMAGE_TYPES + '"' + many +
      ' data-photo-key="' + pendingKey + '"' +
      ' id="' + id + '" ' + attrs + ' />' +
      '<span class="ep-photo-source__pending" data-photo-pending hidden></span>' +
      (documentOnly
        ? '<label class="ep-photo-source__item ep-photo-source__document">Choose document' +
          '<input type="file" accept="application/pdf,.pdf"' + many + ' aria-label="Choose a PDF document" ' +
          attrs + ' /></label>'
        : "") +
      '</span>';
  }

  function capture(options) {
    return openCamera(options);
  }

  /**
   * The gallery / file-picker alternative to capture(): the native OS picker instead of the
   * live camera, for callers an authorised role has opened this to (Assignees recording a PM,
   * as of this writing -- Site Engineers keep camera-only). Resolves the same shape capture()
   * does ({confirmed, files}), with plain File objects, so a caller can treat the two
   * interchangeably and the existing compress-then-upload pipeline in upload() needs no
   * change: it never knew or cared how a File reached it.
   */
  function pickFiles(options) {
    var config = options || {};
    var input = global.document.createElement("input");
    input.type = "file";
    input.accept = config.accept || SOURCE_IMAGE_TYPES;
    if (config.multiple) input.multiple = true;
    input.style.position = "fixed";
    input.style.left = "-9999px";
    global.document.body.appendChild(input);
    return new Promise(function (resolve) {
      var settled = false;
      function cleanup() {
        input.removeEventListener("change", onChange);
        global.removeEventListener("focus", onFocus);
        if (input.parentNode) input.parentNode.removeChild(input);
      }
      function finish(files) {
        if (settled) return;
        settled = true;
        cleanup();
        resolve({ confirmed: files.length > 0, files: files });
      }
      function onChange() {
        var files = Array.prototype.slice.call(input.files || []);
        var max = Math.max(1, Number(config.maxFiles) || (config.multiple ? 10 : 1));
        finish(files.slice(0, max));
      }
      function onFocus() {
        // The native picker is its own OS-level dialog; a change event fires first when
        // something was chosen, so give that a tick before treating focus return as "cancelled".
        setTimeout(function () { finish([]); }, 300);
      }
      input.addEventListener("change", onChange);
      global.addEventListener("focus", onFocus, { once: true });
      input.click();
    });
  }

  if (!global.__s91PhotoSourceWired) {
    global.__s91PhotoSourceWired = true;
    global.document.addEventListener("click", function (event) {
      var button = event.target.closest && event.target.closest("[data-photo-capture]");
      if (button) {
        var input = global.document.getElementById(button.dataset.photoInput);
        var retakeIndex = button.dataset.photoRetakeIndex;
        delete button.dataset.photoRetakeIndex;
        openCamera({ input: input, multiple: input && input.multiple,
          maxFiles: Number(button.dataset.photoMax) || 1,
          minFiles: Number(button.dataset.photoMin) || 1,
          retakeIndex: retakeIndex === undefined ? null : Number(retakeIndex),
          pendingKey: button.dataset.photoKey })
          .then(function (result) {
            if (input && result.confirmed) setInputFiles(input, result.files);
          }).catch(function (error) {
            if (global.Solar91PortalToast) {
              global.Solar91PortalToast.error("Camera unavailable", error.message || "Close the active camera before opening another.");
            } else {
              global.console.error("Solar91 could not open another camera session.", error);
            }
          });
        return;
      }
      var retakePending = event.target.closest && event.target.closest("[data-pending-retake]");
      if (retakePending) {
        var pendingRoot = retakePending.closest(".ep-photo-source");
        var captureButton = pendingRoot && pendingRoot.querySelector("[data-photo-capture]");
        if (captureButton) {
          captureButton.dataset.photoRetakeIndex = retakePending.dataset.pendingRetake;
          captureButton.click();
        }
        return;
      }
      var removePending = event.target.closest && event.target.closest("[data-pending-remove]");
      if (removePending) {
        var root = removePending.closest(".ep-photo-source");
        var pendingInput = root && root.querySelector(".ep-photo-source__input");
        if (pendingInput) {
          pendingInput.__s91PendingFiles = pendingInput.__s91PendingFiles || [];
          pendingInput.__s91PendingFiles.splice(Number(removePending.dataset.pendingRemove), 1);
          if (pendingInput.dataset.photoKey) {
            pendingFilesByKey.set(pendingInput.dataset.photoKey, pendingInput.__s91PendingFiles.slice());
          }
          renderPendingControl(pendingInput);
          pendingInput.dispatchEvent(new global.CustomEvent("photo-pending-change", {
            bubbles: true, detail: { files: pendingInput.__s91PendingFiles.slice() }
          }));
        }
        return;
      }
      if (cameraState && event.target.closest &&
          event.target.closest("[data-nav], [data-navigation-history], [data-mobile-nav-toggle]")) {
        releaseCameraState(false);
      }
    });
    global.document.addEventListener("visibilitychange", function () {
      if (global.document.hidden && cameraState) releaseCameraState(false);
    });
    if (typeof global.addEventListener === "function") {
      global.addEventListener("pagehide", function () {
        if (cameraState) releaseCameraState(false);
      });
      global.addEventListener("hashchange", function () {
        if (cameraState) releaseCameraState(false);
      });
    }
  }

  global.Solar91PhotoEvidence = {
    submissionId: submissionId,
    busy: busy,
    prepare: prepare,
    upload: upload,
    watch: watch,
    open: open,
    sourceControl: sourceControl,
    capture: capture,
    pickFiles: pickFiles,
    restorePending: restorePending,
    setPending: setPending,
    clearPending: clearPending
  };
}(window));
