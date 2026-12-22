// The workspace: navigation, uploads, conversion queue. Independent of the cinematic
// layers (js/main.js), so it keeps working if WebGL, video or GSAP are unavailable.
import { Sound } from './js/sound.js';
import { refreshProfile } from './js/profile.js';
import { trackUsage } from './js/usage-analytics.js';
import { requestJson } from './js/generated/api-client.js';
import { startConversion } from './js/generated/browser-conversion.js';
import { startResumableUpload } from './js/generated/resumable-upload.js';
import { browserInputLimit, needsServerForEntireSource } from './js/generated/browser-policy.js';

const pages = ["library", "upload", "queue", "presets", "settings", "profile"];
const jobs = new Map();
const browserOutputs = new Map();
const MAX_BROWSER_BYTES = 128 * 1024 * 1024;
const $ = (id) => document.getElementById(id);
const OWNER_KEY_STORAGE = "mediatranscode-owner-key";
const memoryStorage = new Map();
const memoryAdapter = {
  getItem: key => memoryStorage.get(key) ?? null,
  setItem: (key, value) => memoryStorage.set(key, value),
  removeItem: key => memoryStorage.delete(key),
};
function usableStorage(name) {
  try {
    const storage = window[name];
    storage.setItem("mediatranscode-storage-check", "1");
    storage.removeItem("mediatranscode-storage-check");
    return storage;
  } catch { return null; }
}
const session = usableStorage("sessionStorage");
const resumeStorage = window.MEDIATRANSCODE_RESUMABLE === true ? usableStorage("localStorage") || session || memoryAdapter : session || memoryAdapter;
function getOwnerKey() {
  let key = resumeStorage.getItem(OWNER_KEY_STORAGE) || session?.getItem(OWNER_KEY_STORAGE);
  if (!key || !/^[a-f0-9]{64}$/.test(key)) {
    const bytes = new Uint8Array(32);
    crypto.getRandomValues(bytes);
    key = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  }
  try { resumeStorage.setItem(OWNER_KEY_STORAGE, key); } catch {}
  return key;
}
const ownerKey = getOwnerKey();
const deletedJobs = new Set();
let activeUpload = null;
let lastRenderDigest = "";
const ALLOWED_EXTENSIONS = new Set([".mp4", ".mov", ".mkv"]);
const hasAllowedExtension = (filename) => {
  const match = String(filename || "").toLowerCase().match(/\.[^.]+$/);
  return Boolean(match && ALLOWED_EXTENSIONS.has(match[0]));
};
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const icon = (name, cls = "ico") => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;

// Backend address from config.js. "" = same origin (local development).
const API_BASE = String(window.MEDIATRANSCODE_API_BASE || "").replace(/\/+$/, "");
const apiUrl = (path) => `${API_BASE}${path}`;
const browserOnly = window.MEDIATRANSCODE_BROWSER_ONLY === true;

// Every API call goes through here. It always returns parsed JSON or throws an Error with a
// readable message, so an HTML error page can never reach JSON.parse again.
async function uploadJson(form, onProgress) {
  if (window.MEDIATRANSCODE_RESUMABLE === true) {
    const task = startResumableUpload(API_BASE, form, ownerKey, onProgress, resumeStorage);
    activeUpload = {abort: task.abort};
    return task.result;
  }
  const headers = {"X-Owner-Key": ownerKey};
  let cancelled = false;
  activeUpload = {abort: () => { cancelled = true; }};
  const {ticket} = await apiJson("/api/upload-tickets", {method: "POST", headers});
  const cancelServer = () => apiJson("/api/upload-tickets/" + ticket, {method: "DELETE", headers});
  if (cancelled) {
    await cancelServer();
    throw new Error("Upload cancelled.");
  }

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", apiUrl("/api/upload-tickets/" + ticket));
    xhr.setRequestHeader("X-Owner-Key", ownerKey);
    xhr.timeout = 60 * 60 * 1000;
    xhr.upload.addEventListener("progress", event => {
      if (event.lengthComputable) onProgress(event.loaded, event.total);
    });
    xhr.addEventListener("load", () => {
      let data;
      try { data = JSON.parse(xhr.responseText); }
      catch { reject(new Error("The server returned an unreadable response. Please try again.")); return; }
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(new Error(data.error || `Upload failed (HTTP ${xhr.status}).`));
        return;
      }
      resolve(data);
    });
    xhr.addEventListener("error", () => reject(new Error("Upload failed because the connection was interrupted.")));
    xhr.addEventListener("timeout", () => {
      cancelServer().catch(() => {});
      reject(new Error("Upload timed out. Please try again."));
    });

    xhr.send(form);
    activeUpload = {abort: async () => {
      if (cancelled) return;
      cancelled = true;
      xhr.abort();
      try {
        await cancelServer();
        pollJobs();
        reject(new Error("Upload cancelled."));
      } catch {
        pollJobs();
        reject(new Error("Could not confirm cancellation. Check the queue for active jobs."));
      }
    }};
  });
}

const apiJson = (path, options) => requestJson(API_BASE, path, options);

function showPage(name) {
  pages.forEach(page => {
    $(`${page}-page`).classList.toggle("active-page", page === name);
    document.querySelectorAll(`[data-page="${page}"]`).forEach(item => {
      item.classList.toggle("active", page === name);
      if (page === name) item.setAttribute("aria-current", "page");
      else item.removeAttribute("aria-current");
    });
  });
  const titles = {library:"Video Library",upload:"Upload Clip",queue:"Queue Tracker",presets:"Preset Profiles",settings:"Settings",profile:"Profile"};
  $("page-title").textContent = titles[name];
  if (name === "profile") refreshProfile();
}

// Delegated, so buttons that are re-rendered later (empty states) keep working.
document.addEventListener("click", event => {
  const nav = event.target.closest("[data-page], [data-go]");
  if (nav) showPage(nav.dataset.page || nav.dataset.go);
  const hero = event.target.closest("[data-hero-go]");
  if (hero) {
    event.preventDefault();
    showPage(hero.dataset.heroGo);
    $("app").scrollIntoView();
  }
  if (event.target.closest(".nav-item, .primary")) Sound.next();
});

let toastTimer;
function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.remove("show"), 2600);
}

async function checkHealth(attempt = 0) {
  const dot = $("health-dot"), text = $("health-text");
  if (!dot || !text) return;
  if (browserOnly) {
    const ready = window.isSecureContext && typeof VideoEncoder === "function" && typeof VideoDecoder === "function";
    dot.className = ready ? "online-dot" : "online-dot warn";
    text.textContent = ready ? "On-device preview" : "Browser conversion unavailable";
    return;
  }
  try {
    const data = await apiJson("/api/health");
    if (data.ffmpeg && data.ffprobe) {
      dot.className = "online-dot";
      text.textContent = "System ready";
    } else {
      dot.className = "online-dot warn";
      text.textContent = "FFmpeg unavailable";
    }
  } catch {
    dot.className = "online-dot off";
    text.textContent = "Server offline or waking";
    if (attempt < 3 && !document.hidden) setTimeout(() => checkHealth(attempt + 1), 3000 * (attempt + 1));
  }
}
checkHealth();

function readableSize(mb) {
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb.toFixed(1)} MB`;
}

const retryPending = new Set();
const retryable = job => job?.status === "Failed" && Number(job.retry_until) > Date.now() / 1000;
const retryAction = job => retryable(job)
  ? `<button class="job-link" type="button" data-retry-job="${esc(job.id)}"${retryPending.has(job.id) ? " disabled" : ""}>${job.checkpoint_progress ? "Resume from " + job.checkpoint_progress + "%" : "Retry without upload"}</button>`
  : "";

function outputActions(job, downloadLabel) {
  const id = esc(job.id);
  return '<span class="job-actions">' +
    '<button class="job-link review-action" type="button" data-review-job="' + id + '">Review</button>' +
    '<a class="job-link" href="#" data-download-job="' + id + '">' + downloadLabel + '</a></span>';
}

function renderJobs(force = false) {
  const list = [...jobs.values()].reverse();
  $("queue-count").textContent = list.filter(job => job.status === "Queued" || job.status === "Processing").length;
  $("clip-total").textContent = `${list.length} ${list.length === 1 ? "clip" : "clips"}`;
  const filter = $("status-filter").value;
  const search = $("search").value.toLowerCase();
  const visible = list.filter(job =>
    (filter === "All" || job.status === filter) && job.filename.toLowerCase().includes(search)
  );
  const digest = JSON.stringify({
    filter, search, pending: [...retryPending],
    list: list.map(j => [j.id, j.status, j.progress, j.output_size, j.size_change_percent, j.error, j.notice, j.enhancement_applied, j.retry_until, j.checkpoint_progress]),
  });
  if (!force && digest === lastRenderDigest) return;
  lastRenderDigest = digest;

  const focused = document.activeElement?.dataset;
  const focusSel = focused?.reviewJob ? `[data-review-job="${CSS.escape(focused.reviewJob)}"]`
    : focused?.downloadJob ? `[data-download-job="${CSS.escape(focused.downloadJob)}"]`
    : focused?.cancelJob ? `[data-cancel-job="${CSS.escape(focused.cancelJob)}"]`
    : focused?.deleteJob ? `[data-delete-job="${CSS.escape(focused.deleteJob)}"]`
    : focused?.retryJob ? `[data-retry-job="${CSS.escape(focused.retryJob)}"]`
    : null;
  const focusScope = document.activeElement?.closest("#video-grid, #queue-list")?.id;

  const modeLabel = (job) => {
    if (job.operation === "compress") return "Compression · " + (job.compression || "Balanced");
    return job.preset + (job.enhancement_applied ? " · Enhanced" : "");
  };
  const enhanceNote = (job) => (job.status === "Done" && job.enhance_requested && !job.enhancement_applied)
    ? '<p class="job-notice">Enhancement skipped because the source was not upscaled.</p>'
    : "";

  $("video-grid").innerHTML = visible.length ? visible.map(job => `
    <article class="video-card">
      <div class="video-thumb">${icon("play")}</div>
      <h4 title="${esc(job.filename)}">${esc(job.filename)}</h4>
      <div class="video-meta">${readableSize(job.size)} · ${esc(job.resolution || "Video")}</div>
      <div class="progress-track"><div class="progress-fill" style="width:${job.progress}%"></div></div>
      <span class="status ${esc(job.status)}">${esc(job.status)}</span>
      <span class="video-meta"> · ${esc(modeLabel(job))}</span>
      ${job.status === "Done" ? `<p>${outputActions(job, "Download MP4")}</p><p class="video-meta">Output: ${readableSize(job.output_size || 0)} · ${job.size_change_percent >= 0 ? (job.size_change_percent + "% smaller") : (Math.abs(job.size_change_percent) + "% larger")}</p>` : ""}
      ${job.status === "Processing" || job.status === "Queued" ? `<button class="delete-video" type="button" data-cancel-job="${esc(job.id)}">Cancel</button>` : `<button class="delete-video" type="button" data-delete-job="${esc(job.id)}">Delete video</button>`}
      ${retryAction(job)}
      ${job.error ? `<p class="job-error">${esc(job.error)}</p>` : ""}
      ${job.notice ? `<p class="job-notice">${esc(job.notice)}</p>` : ""}
      ${enhanceNote(job)}
    </article>`).join("") : list.length
    ? `<div class="empty-state">${icon("library", "empty-icon")}<h3>No clips found</h3><p>Try another search or upload a new video.</p><button class="primary" data-go="upload">Upload a clip</button></div>`
    : `<div class="empty-state">${icon("library", "empty-icon")}<h3>Your library is waiting</h3><p>Upload a video to start your first conversion.</p><button class="primary" data-go="upload">Upload a clip</button></div>`;

  $("queue-list").innerHTML = list.length ? list.map(job => `
    <article class="queue-card">
      <div class="queue-icon">${icon("play")}</div><div class="queue-info"><h4>${esc(job.filename)}</h4><p>${esc(job.operation === "compress" ? "Compress · " + (job.compression || "Balanced") : job.preset + " MP4" + (job.enhancement_applied ? " · Enhanced" : ""))} · ${readableSize(job.size)}</p><div class="progress-track"><div class="progress-fill" style="width:${job.progress}%"></div></div><span class="status ${esc(job.status)}">${esc(job.status)}</span>${job.error ? `<p class="job-error">${esc(job.error)}</p>` : ""}${job.notice ? `<p class="job-notice">${esc(job.notice)}</p>` : ""}${enhanceNote(job)}</div>
      <div class="queue-right"><b>${job.progress}%</b>${retryAction(job)}${job.status === "Done" ? outputActions(job, "Download") : ""}${job.status === "Processing" || job.status === "Queued" ? `<button class="delete-video" type="button" data-cancel-job="${esc(job.id)}">Cancel</button>` : `<button class="delete-video" type="button" data-delete-job="${esc(job.id)}">Delete</button>`}</div>
    </article>`).join("") : `<div class="empty-state compact">${icon("clock", "empty-icon")}<h3>No active conversions</h3><p>When you upload a clip, its progress will appear here.</p><button class="primary" data-go="upload">Upload a clip</button></div>`;

  if (focusSel && focusScope) {
    $(focusScope)?.querySelector(focusSel)?.focus({ preventScroll: true });
  }
}

async function getMediaToken(id, signal) {
  const data = await apiJson("/api/jobs/" + encodeURIComponent(id) + "/media-token", {
    method: "POST", headers: {"X-Owner-Key": ownerKey}, signal,
  });
  if (typeof data.token !== "string") throw new Error("Could not authorize video access.");
  return data.token;
}

function outputFilename(job) {
  const baseName = job?.filename?.replace(/\.[^.]+$/, "") || "video";
  const suffix = job?.operation === "compress" ? "compressed" : job?.preset || "converted";
  return baseName + "-" + suffix + ".mp4";
}

function triggerDownloadUrl(url, job) {
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = outputFilename(job);
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  trackUsage("video-download-started");
}

function saveOutput(blob, job) {
  const url = URL.createObjectURL(blob);
  triggerDownloadUrl(url, job);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const reviewDialog = $("review-dialog");
const reviewVideo = $("review-video");
const reviewStatus = $("review-status");
const reviewDownload = $("review-download");
let activeReview;

function clearReview() {
  if (!activeReview) return;
  activeReview.controller.abort();
  reviewVideo.pause();
  reviewVideo.removeAttribute("src");
  reviewVideo.load();
  reviewVideo.hidden = true;
  if (activeReview.url) URL.revokeObjectURL(activeReview.url);
  activeReview = undefined;
}

async function reviewOutput(job) {
  if (job?.status !== "Done" || reviewDialog.open) return;
  clearReview();
  const review = {job, controller: new AbortController()};
  activeReview = review;
  $("review-details").textContent = job.filename;
  reviewStatus.textContent = "Loading the converted video…";
  reviewDownload.disabled = true;
  reviewDialog.showModal();
  try {
    if (browserOutputs.has(job.id)) {
      const blob = browserOutputs.get(job.id);
      if (review !== activeReview || !reviewDialog.open) return;
      review.blob = blob;
      review.url = URL.createObjectURL(blob);
      reviewVideo.src = review.url;
    } else {
      const token = await getMediaToken(job.id, review.controller.signal);
      if (review !== activeReview || !reviewDialog.open) return;
      review.token = token;
      reviewVideo.src = apiUrl("/api/preview/" + encodeURIComponent(job.id) + "?token=" + encodeURIComponent(token));
    }
    reviewVideo.hidden = false;
    reviewDownload.disabled = false;
  } catch (error) {
    if (review === activeReview && reviewDialog.open) reviewStatus.textContent = error.message;
  }
}

reviewVideo.addEventListener("loadedmetadata", () => {
  if (activeReview) reviewStatus.textContent = "";
});
reviewVideo.addEventListener("error", () => {
  if (activeReview) {
    reviewVideo.hidden = true;
    reviewStatus.textContent = "This browser could not play the preview. You can still download the MP4.";
  }
});
reviewDialog.addEventListener("close", () => {
  if (!reviewDialog.open) clearReview();
});
reviewDownload.addEventListener("click", async () => {
  if (!activeReview?.job) return;
  if (activeReview.blob) {
    saveOutput(activeReview.blob, activeReview.job);
    return;
  }
  if (activeReview.token) {
    const review = activeReview;
    reviewDownload.disabled = true;
    try {
      const token = await getMediaToken(review.job.id, review.controller.signal);
      if (activeReview === review) triggerDownloadUrl(apiUrl("/api/download/" + encodeURIComponent(review.job.id) + "?token=" + encodeURIComponent(token)), review.job);
    } catch (error) {
      if (activeReview === review) reviewStatus.textContent = error.message;
    } finally {
      if (activeReview === review) reviewDownload.disabled = false;
    }
  }
});

// Job actions are delegated because library and queue cards are re-rendered.
document.addEventListener("click", async event => {
  const reviewButton = event.target.closest("[data-review-job]");
  if (reviewButton) {
    await reviewOutput(jobs.get(reviewButton.dataset.reviewJob));
    return;
  }
  const downloadLink = event.target.closest("[data-download-job]");
  if (downloadLink) {
    event.preventDefault();
    const label = downloadLink.textContent;
    const id = downloadLink.dataset.downloadJob;
    downloadLink.textContent = "Preparing download...";
    try {
      if (browserOutputs.has(id)) {
        saveOutput(browserOutputs.get(id), jobs.get(id));
      } else {
        const token = await getMediaToken(id);
        triggerDownloadUrl(apiUrl("/api/download/" + encodeURIComponent(id) + "?token=" + encodeURIComponent(token)), jobs.get(id));
      }
    } catch (error) { toast(error.message); }
    finally { downloadLink.textContent = label; }
    return;
  }
  const retryButton = event.target.closest("[data-retry-job]");
  if (retryButton) {
    const id = retryButton.dataset.retryJob;
    if (retryPending.has(id)) return;
    if (!retryable(jobs.get(id))) {
      renderJobs();
      toast("The original upload is no longer available to retry.");
      return;
    }
    retryPending.add(id);
    renderJobs();
    try {
      const job = await apiJson("/api/jobs/" + encodeURIComponent(id) + "/retry", {
        method: "POST", headers: {"X-Owner-Key": ownerKey},
      });
      jobs.set(id, {...job, localAdded: Date.now()});
      toast("Retry queued using the original upload.");
    } catch (error) {
      toast(error.message);
    } finally {
      retryPending.delete(id);
      renderJobs();
      pollJobs();
    }
    return;
  }
  const cancelButton = event.target.closest("[data-cancel-job]");
  if (cancelButton) {
    const id = cancelButton.dataset.cancelJob;
    cancelButton.disabled = true;
    cancelButton.textContent = "Cancelling...";
    try {
      await apiJson("/api/jobs/" + encodeURIComponent(id) + "/cancel", {method:"POST", headers: {"X-Owner-Key": ownerKey}});
      const job = jobs.get(id);
      if (job) { job.status = "Cancelled"; job.progress = 0; }
      renderJobs();
      toast("Conversion cancelled.");
    } catch (error) { cancelButton.disabled = false; cancelButton.textContent = "Cancel"; toast(error.message); }
    return;
  }
  const button = event.target.closest("[data-delete-job]");
  if (!button) return;
  const jobId = button.dataset.deleteJob;
  const job = jobs.get(jobId);
  if (!job || job.status === "Processing") return;
  if (!window.confirm(`Delete "${job.filename}" and its uploaded/converted files? This cannot be undone.`)) return;

  button.disabled = true;
  button.textContent = "Deleting...";
  try {
    if (job.onDevice) {
      browserOutputs.delete(jobId);
    } else {
      deletedJobs.add(jobId);
      await apiJson(`/api/jobs/${encodeURIComponent(jobId)}`, {method: "DELETE", headers: {"X-Owner-Key": ownerKey}});
    }
    jobs.delete(jobId);
    renderJobs(true);
    toast("Video and its files were deleted.");
  } catch (error) {
    deletedJobs.delete(jobId);
    button.disabled = false;
    button.textContent = "Delete";
    toast(error.message);
  }
});

function pickPreset(preset) {
  operationSelect.value = "convert";
  document.querySelectorAll('input[name="quality"]').forEach(input => {
    input.checked = input.value === preset;
  });
  updateOperationControls();
  showPage("upload");
  toast(`${preset} preset selected.`);
}
document.addEventListener("click", event => {
  const card = event.target.closest("[data-pick-preset]");
  if (card) pickPreset(card.dataset.pickPreset);
});
document.addEventListener("keydown", event => {
  if (event.key !== "Enter" && event.key !== " ") return;
  const card = event.target.closest("[data-pick-preset]");
  if (card) { event.preventDefault(); pickPreset(card.dataset.pickPreset); }
});

$("search").addEventListener("input", renderJobs);
$("status-filter").addEventListener("change", renderJobs);

const fileInput = $("video-file");
const dropZone = $("drop-zone");
fileInput.addEventListener("change", () => {
  const file = fileInput.files[0];
  $("file-picked").textContent = file ? `${file.name} · ${readableSize(file.size / 1024 / 1024)}` : "";
  updateProcessingPath();
});
["dragenter","dragover"].forEach(eventName => dropZone.addEventListener(eventName, event => {
  event.preventDefault(); dropZone.classList.add("dragging");
}));
["dragleave","drop"].forEach(eventName => dropZone.addEventListener(eventName, event => {
  event.preventDefault(); dropZone.classList.remove("dragging");
  if (eventName === "drop" && event.dataTransfer.files.length) {
    fileInput.files = event.dataTransfer.files;
    fileInput.dispatchEvent(new Event("change"));
  }
}));

const operationSelect = $("operation");
const selectedQuality = () => [...document.querySelectorAll('input[name="quality"]:checked')].map(input => input.value);
const compressionSelect = $("compression");
function updateOperationControls() {
  const isCompress = operationSelect.value === "compress";
  $("conversion-controls").hidden = isCompress;
  $("compression-controls").hidden = !isCompress;
  $("target-size-field").hidden = compressionSelect.value !== "target";
  $("upload-button").textContent = isCompress ? "Start compression" : "Start conversion";
}
function browserPath(file, encoder, operation, compression, qualities, enhancement) {
  const sizeTarget = operation === "compress" && compression === "target";
  const presetCompression = operation === "compress" && ["light", "balanced", "strong"].includes(compression);
  const shapeOk = presetCompression || sizeTarget || (operation === "convert" && !enhancement &&
    (encoder !== "av1" || qualities.length === 1));
  const sizeOk = file && file.size <= browserInputLimit(encoder, navigator.deviceMemory, navigator.hardwareConcurrency);
  const codecReady = window.isSecureContext && typeof Worker === "function" &&
    typeof VideoEncoder === "function" && typeof VideoDecoder === "function";
  return { shapeOk, sizeOk, codecReady, presetCompression, eligible: Boolean(file && hasAllowedExtension(file.name) && sizeOk && shapeOk && codecReady) };
}
function updateProcessingPath() {
  const file = fileInput.files[0];
  const encoder = $("video-encoder").value;
  const qualities = selectedQuality();
  const operation = operationSelect.value;
  const enhancement = $("enhance-sharpness").checked && operation === "convert";
  const path = browserPath(file, encoder, operation, compressionSelect.value, qualities, enhancement);
  const message = browserOnly
    ? path.eligible
      ? "This preview will try this device only. Server uploads are unavailable."
      : "This preview cannot use the server. Choose a compatible file and browser settings for on-device conversion."
    : encoder === "av1"
    ? "AV1 will try this device only; unsupported files, browsers or mixed outputs cannot use the server."
    : encoder === "server" || (file && !path.eligible)
    ? "This export will upload to the server."
    : "This export will try this device first. File and browser checks may require a server upload.";
  $("form-message").textContent = message;
}
operationSelect.addEventListener("change", () => { updateOperationControls(); updateProcessingPath(); });
compressionSelect.addEventListener("change", () => { updateOperationControls(); updateProcessingPath(); });
$("video-encoder").addEventListener("change", updateProcessingPath);
$("enhance-sharpness").addEventListener("change", updateProcessingPath);
document.querySelectorAll('input[name="quality"]').forEach(input => input.addEventListener("change", updateProcessingPath));
updateOperationControls();
updateProcessingPath();

function encodeInBrowser(file, options, onProgress) {
  const worker = new Worker(new URL("./js/browser-video-worker.js", import.meta.url), {type: "module"});
  const task = startConversion(worker, file, options, onProgress);
  activeUpload = {abort: task.abort};
  return task.result;
}

function resetUploadForm() {
  $("upload-form").reset();
  updateOperationControls();
  $("file-picked").textContent = "";
  updateProcessingPath();
}

$("upload-form").addEventListener("submit", async event => {
  event.preventDefault();
  if ($("upload-button").disabled) return;
  const file = fileInput.files[0];
  if (!file) return $("form-message").textContent = "Please choose a video file.";
  if (!hasAllowedExtension(file.name)) return $("form-message").textContent = "Only MP4, MOV and MKV files are supported.";
  if (file.size > 750 * 1024 * 1024) return $("form-message").textContent = "This file is larger than 750 MB.";
  const operation = $("operation").value;
  const compression = compressionSelect.value;
  const encoder = $("video-encoder").value;
  const enhance = $("enhance-sharpness").checked && operation === "convert";
  const qualities = selectedQuality();
  if (operation === "convert" && qualities.length === 0) {
    $("form-message").textContent = "Select at least one output quality.";
    return;
  }
  const sizeTarget = operation === "compress" && compression === "target";
  const targetMb = Number($("target-size-mb").value);
  if (sizeTarget && (!Number.isFinite(targetMb) || targetMb < 0.03 || targetMb > 750)) {
    $("form-message").textContent = "Enter a target from 0.03 MB to 750 MB.";
    return;
  }
  const path = browserPath(file, encoder, operation, compression, qualities, enhance);
  const browserShapeOk = path.shapeOk;
  const browserSizeOk = path.sizeOk;
  const browserCodecReady = path.codecReady;
  const browserEligible = path.eligible;
  if (encoder === "av1") {
    if (!browserCodecReady || !document.createElement("video").canPlayType('video/mp4; codecs="av01.0.08M.08"')) {
      $("form-message").textContent = "This browser does not support in-browser AV1 encoding and playback. Try H.264 instead.";
      return;
    }
    if (!browserSizeOk) {
      $("form-message").textContent = "Browser AV1 export supports files up to 100 MB. Try H.264 for larger videos.";
      return;
    }
    if (!browserShapeOk) {
      $("form-message").textContent = "Browser AV1 export supports a single output resolution or a target file size. Try H.264 for other modes.";
      return;
    }
  }
  $("upload-button").disabled = true;
  $("cancel-upload").hidden = false;
  $("upload-progress").hidden = false;
  $("upload-progress").value = 0;

  const form = new FormData();
  form.append("video", file);
  form.append("owner_key", ownerKey);
  form.append("operation", $("operation").value);
  form.append("compression", $("compression").value);
  form.append("target_size_mb", $("target-size-mb").value);
  form.append("enhance", $("enhance-sharpness").checked ? "true" : "false");
  try {
    let remaining = MAX_BROWSER_BYTES - [...browserOutputs.values()].reduce((sum, blob) => sum + blob.size, 0);
    let fallbackReason = "Browser conversion could not finish";
    const requested = operation === "compress" ? [qualities[0] || "720p"] : qualities;
    const pending = [];
    if (encoder !== "server" && browserEligible) {
      const codec = encoder === "av1" ? "av1" : "avc";
      const mbUnit = sizeTarget ? 1000000 : 1048576;
      $("upload-button").textContent = "Converting on device...";
      let sourceRequiresServer = false;
      for (const preset of requested) {
        if (remaining <= 0 || sourceRequiresServer) {
          pending.push(preset);
          continue;
        }
        const label = !sizeTarget && requested.length > 1 ? ` ${preset}` : "";
        $("upload-progress").value = 0;
        $("form-message").textContent = `Preparing${label} browser conversion...`;
        try {
          const {buffer, width, height} = await encodeInBrowser(file, {
            preset, codec, compression: path.presetCompression ? compression : null,
            cap: sizeTarget ? Math.floor(targetMb * 1000000) : null,
            maxBytes: remaining,
          }, percent => {
            $("upload-progress").value = percent;
            $("form-message").textContent = `Converting${label} on this device · ${percent}%`;
          });
          const blob = new Blob([buffer], {type: "video/mp4"});
          remaining -= blob.size;
          const id = "browser-" + crypto.randomUUID();
          browserOutputs.set(id, blob);
          jobs.set(id, {
            id, onDevice: true, filename: file.name, operation, compression, preset,
            status: "Done", progress: 100, size: file.size / mbUnit,
            output_size: blob.size / mbUnit, resolution: `${width} × ${height}`,
            size_change_percent: Math.round((1 - blob.size / file.size) * 1000) / 10,
            notice: `${encoder === "av1" ? "AV1" : "H.264"} · Converted on this device. Download before closing or refreshing this tab.`,
          });
          trackUsage("video-processed");
          renderJobs(true);
        } catch (error) {
          if (error.name === "AbortError") throw error;
          console.debug("Browser conversion unavailable:", error.message);
          fallbackReason = error.message || fallbackReason;
          if (encoder === "av1") throw new Error("This browser could not finish this AV1 export. Choose Automatic H.264 to use the server fallback.");
          sourceRequiresServer = needsServerForEntireSource(error.message);
          pending.push(preset);
        }
      }
      if (!pending.length) {
        resetUploadForm();
        $("form-message").textContent = "Conversion complete.";
        toast("Your video is ready to review.");
        showPage("library");
        return;
      }
    } else pending.push(...qualities);
    if (encoder === "av1") throw new Error("Free some browser workspace by downloading and deleting a finished video, or choose H.264.");
    if (browserOnly) throw new Error("This preview supports on-device conversion only. Choose a compatible video or use the main website for server conversion.");
    if (encoder === "auto" && browserEligible && !window.confirm(`${fallbackReason}. Upload this video to the server to finish the remaining outputs?`)) {
      $("form-message").textContent = "Server upload cancelled. Completed on-device outputs remain in your library.";
      return;
    }
    form.append("preset", pending[0] || "720p");
    form.append("presets", pending.join(","));
    $("upload-button").textContent = "Uploading...";
    $("upload-progress").value = 0;
    const uploadLabel = encoder === "auto" && browserEligible
      ? (remaining <= 0 ? "Browser workspace (128 MB) full. Uploading to the server" : "Browser conversion unavailable. Uploading to the server")
      : "Uploading to the server";
    $("form-message").textContent = uploadLabel + "...";
    const result = await uploadJson(form, (loaded, total) => {
      const percent = Math.round(loaded / total * 100);
      $("upload-progress").value = percent;
      $("form-message").textContent = `${uploadLabel} · ${percent}% · ${readableSize(loaded / 1024 / 1024)} of ${readableSize(total / 1024 / 1024)}`;
    });
    const createdJobs = result.jobs || [result];
    createdJobs.forEach(job => {
      job.localAdded = Date.now();
      jobs.set(job.id, job);
    });
    renderJobs();
    resetUploadForm();
    $("form-message").textContent = operation === "compress" ? "Upload complete. Compression has started." : "Upload complete. Conversion has started.";
    toast("Your video has been added to the queue.");
    showPage("queue");
    pollJobs();
  } catch (error) {
    $("form-message").textContent = error.message;
  } finally {
    activeUpload = null;
    $("cancel-upload").hidden = true;
    $("upload-progress").hidden = true;
    $("upload-progress").value = 0;
    $("upload-button").disabled = false;
    updateOperationControls();
  }
});
$("cancel-upload").addEventListener("click", () => activeUpload?.abort());

let polling = false;
let initialPollFailures = 0;
const hasActiveJobs = () => [...jobs.values()].some(job => job.status === "Queued" || job.status === "Processing");
async function pollJobs() {
  if (browserOnly || polling) return;
  polling = true;
  try {
    const started = Date.now();
    const latest = await apiJson("/api/jobs", {headers: {"X-Owner-Key": ownerKey}});
    initialPollFailures = 0;
    // A restarted server forgets its queue; don't leave those jobs spinning forever.
    // (Only judge jobs that existed before this poll began; a poll that started earlier can't list them.)
    const known = new Set(latest.map(job => job.id));
    jobs.forEach(job => {
      if (!known.has(job.id) && (job.localAdded ?? 0) < started && !browserOutputs.has(job.id)) {
        if (job.status === "Queued" || job.status === "Processing") {
          job.status = "Failed";
          job.error = "The server restarted and lost this job. Please upload the file again.";
        } else if (window.MEDIATRANSCODE_RESUMABLE === true) jobs.delete(job.id);
      }
    });
    for (const id of deletedJobs) if (!known.has(id)) deletedJobs.delete(id);
    latest.forEach(job => {
      const previous = jobs.get(job.id);
      if (deletedJobs.has(job.id) || (previous?.localAdded ?? 0) > started) return;
      jobs.set(job.id, job);
      if (job.status === "Done" && (previous?.status === "Queued" || previous?.status === "Processing")) {
        trackUsage("video-processed");
      }
    });
    renderJobs();
    if (hasActiveJobs()) {
      setTimeout(() => { polling = false; pollJobs(); }, document.hidden ? 6000 : 1200);
      return;
    }
  } catch (error) {
    console.error(error);
    // Server asleep or briefly unreachable: keep trying while something is still converting.
    if (hasActiveJobs() || (!document.hidden && initialPollFailures++ < 3)) {
      setTimeout(() => { polling = false; pollJobs(); }, hasActiveJobs() ? 4000 : 4000 * initialPollFailures);
      return;
    }
  }
  polling = false;
}
pollJobs();
window.addEventListener("online", () => { initialPollFailures = 0; checkHealth(); pollJobs(); });
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !browserOnly) { initialPollFailures = 0; checkHealth(); pollJobs(); }
});

// Workspace content presses in as it enters the viewport, one note per element.
(function initContentReveals(){
  const targets = document.querySelectorAll('.sidebar .brand, .sidebar .nav-item, .main .topbar, .main .welcome-row, .main .toolbar, .main .section-heading, .main .video-grid, .main .page-intro, .main #upload-form, .main .queue-list, .main .preset-grid, .main .settings-card, .main footer');
  targets.forEach((element) => element.classList.add('reveal-on-scroll'));
  if (!('IntersectionObserver' in window) || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    targets.forEach((element) => element.classList.add('is-revealed'));
    return;
  }
  const observer = new IntersectionObserver((entries) => {
    entries.filter(entry => entry.isIntersecting).forEach((entry, k) => {
      observer.unobserve(entry.target);
      setTimeout(() => { entry.target.classList.add('is-revealed'); Sound.next(); }, k * 90);
    });
  }, { threshold: 0.12, rootMargin: '0px 0px -35px 0px' });
  targets.forEach((element) => observer.observe(element));
})();

// Cards tilt toward the cursor.
(function initTilt(){
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches || !window.matchMedia('(hover: hover)').matches) return;
  const tiltable = '.video-card, .preset-card, .queue-card, .form-card, .storage-pill, .drop-zone';
  let active = null;
  function release() { if (active) { active.style.transform = ''; active.classList.remove('tilting'); active = null; } }
  $('app').addEventListener('pointermove', event => {
    const el = event.target.closest(tiltable);
    if (active && active !== el) release();
    if (!el) return;
    active = el; el.classList.add('tilting');
    const r = el.getBoundingClientRect(), x = (event.clientX - r.left) / r.width, y = (event.clientY - r.top) / r.height;
    el.style.setProperty('--gx', (x * 100) + '%'); el.style.setProperty('--gy', (y * 100) + '%');
    el.style.transform = `perspective(900px) rotateX(${((.5 - y) * 7).toFixed(2)}deg) rotateY(${((x - .5) * 9).toFixed(2)}deg) scale(1.012)`;
  }, {passive: true});
  $('app').addEventListener('pointerleave', release);
})();
