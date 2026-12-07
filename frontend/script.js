// The workspace: navigation, uploads, conversion queue. Independent of the cinematic
// layers (js/main.js), so it keeps working if WebGL, video or GSAP are unavailable.
import { Sound } from './js/sound.js';

const pages = ["library", "upload", "queue", "presets", "settings"];
const jobs = new Map();
const $ = (id) => document.getElementById(id);
const OWNER_KEY_STORAGE = "mediatranscode-owner-key";
function getOwnerKey() {
  let key = sessionStorage.getItem(OWNER_KEY_STORAGE);
  if (!key) {
    const bytes = new Uint8Array(32);
    crypto.getRandomValues(bytes);
    key = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
    sessionStorage.setItem(OWNER_KEY_STORAGE, key);
  }
  return key;
}
const ownerKey = getOwnerKey();
let activeUpload = null;
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const compressionLabel = value => ({light: "Light", balanced: "Balanced", strong: "Strong", target: "Approximate target", strict: "Verified size limit"})[value] || "Balanced";
const icon = (name, cls = "ico") => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;

// Backend address from config.js. "" = same origin (local development).
const API_BASE = String(window.MEDIATRANSCODE_API_BASE || "").replace(/\/+$/, "");
const apiUrl = (path) => `${API_BASE}${path}`;

// Every API call goes through here. It always returns parsed JSON or throws an Error with a
// readable message, so an HTML error page can never reach JSON.parse again.
async function uploadJson(path, form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", apiUrl(path));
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
    xhr.addEventListener("abort", () => reject(new Error("Upload cancelled.")));
    xhr.send(form);
    activeUpload = xhr;
  });
}

async function apiJson(path, options) {
  let response;
  try {
    response = await fetch(apiUrl(path), options);
  } catch (error) {
    throw new Error("Could not reach the conversion server. It may be starting up, so wait a minute and try again.");
  }
  if (!(response.headers.get("content-type") || "").includes("application/json")) {
    if ([502, 503, 504].includes(response.status)) {
      throw new Error(`The conversion server is starting up or busy (HTTP ${response.status}). Wait a minute and try again.`);
    }
    throw new Error(`The server did not answer with JSON (HTTP ${response.status}). ` +
      (API_BASE ? "Check the backend URL in frontend/config.js." : "No backend URL is set in frontend/config.js."));
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed (HTTP ${response.status}).`);
  return data;
}

function showPage(name) {
  pages.forEach(page => {
    $(`${page}-page`).classList.toggle("active-page", page === name);
    const item = document.querySelector(`[data-page="${page}"]`);
    item?.classList.toggle("active", page === name);
    page === name ? item?.setAttribute("aria-current", "page") : item?.removeAttribute("aria-current");
  });
  const titles = {library:"Video Library",upload:"Upload Clip",queue:"Queue Tracker",presets:"Preset Profiles",settings:"Settings"};
  $("page-title").textContent = titles[name];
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

function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.add("show");
  setTimeout(() => $("toast").classList.remove("show"), 2600);
}

function readableSize(mb) {
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb.toFixed(1)} MB`;
}

function renderJobs() {
  const list = [...jobs.values()].reverse();
  $("queue-count").textContent = list.filter(job => job.status === "Queued" || job.status === "Processing").length;
  $("clip-total").textContent = `${list.length} ${list.length === 1 ? "clip" : "clips"}`;
  const filter = $("status-filter").value;
  const search = $("search").value.toLowerCase();
  const visible = list.filter(job =>
    (filter === "All" || job.status === filter) && job.filename.toLowerCase().includes(search)
  );

  $("video-grid").innerHTML = visible.length ? visible.map(job => `
    <article class="video-card">
      <div class="video-thumb">${icon("play")}</div>
      <h4 title="${esc(job.filename)}">${esc(job.filename)}</h4>
      <div class="video-meta">${readableSize(job.size)} · ${esc(job.resolution || "Video")}</div>
      <div class="progress-track"><div class="progress-fill" style="width:${job.progress}%"></div></div>
      <span class="status ${esc(job.status)}">${esc(job.status)}</span>
      <span class="video-meta"> · ${esc(job.operation === "compress" ? "Compression · " + compressionLabel(job.compression) : job.preset)}</span>
      ${job.status === "Done" ? `<p><a class="job-link" href="#" data-download-job="${esc(job.id)}">Download MP4</a></p><p class="video-meta">Output: ${readableSize(job.output_size || 0)} · ${job.size_change_percent >= 0 ? (job.size_change_percent + "% smaller") : (Math.abs(job.size_change_percent) + "% larger")}</p>` : ""}
      ${job.status === "Processing" || job.status === "Queued" ? `<button class="delete-video" type="button" data-cancel-job="${esc(job.id)}">Cancel</button>` : `<button class="delete-video" type="button" data-delete-job="${esc(job.id)}">Delete video</button>`}
      ${job.error ? `<p class="job-error">${esc(job.error)}</p>` : ""}
      ${job.notice ? `<p class="job-notice">${esc(job.notice)}</p>` : ""}
    </article>`).join("") : list.length
    ? `<div class="empty-state">${icon("library", "empty-icon")}<h3>No clips found</h3><p>Try another search or upload a new video.</p><button class="primary" data-go="upload">Upload a clip</button></div>`
    : `<div class="empty-state">${icon("library", "empty-icon")}<h3>Your library is waiting</h3><p>Upload a video to start your first conversion.</p><button class="primary" data-go="upload">Upload a clip</button></div>`;

  $("queue-list").innerHTML = list.length ? list.map(job => `
    <article class="queue-card">
      <div class="queue-icon">${icon("play")}</div><div class="queue-info"><h4>${esc(job.filename)}</h4><p>${esc(job.operation === "compress" ? "Compress · " + compressionLabel(job.compression) : job.preset + " MP4")} · ${readableSize(job.size)}</p><div class="progress-track"><div class="progress-fill" style="width:${job.progress}%"></div></div><span class="status ${esc(job.status)}">${esc(job.status)}</span>${job.error ? `<p class="job-error">${esc(job.error)}</p>` : ""}${job.notice ? `<p class="job-notice">${esc(job.notice)}</p>` : ""}</div>
      <div class="queue-right"><b>${job.progress}%</b><p>${job.status === "Done" ? `<a class="job-link" href="#" data-download-job="${esc(job.id)}">Download</a>` : ""}</p>${job.status === "Processing" || job.status === "Queued" ? `<button class="delete-video" type="button" data-cancel-job="${esc(job.id)}">Cancel</button>` : `<button class="delete-video" type="button" data-delete-job="${esc(job.id)}">Delete</button>`}</div>
    </article>`).join("") : `<div class="empty-state compact">${icon("clock", "empty-icon")}<h3>No active conversions</h3><p>When you upload a clip, its progress will appear here.</p><button class="primary" data-go="upload">Upload a clip</button></div>`;
}

// Delete actions are delegated because library and queue cards are re-rendered.
document.addEventListener("click", async event => {
  const downloadLink = event.target.closest("[data-download-job]");
  if (downloadLink) {
    event.preventDefault();
    const id = downloadLink.dataset.downloadJob;
    downloadLink.textContent = "Preparing download...";
    try {
      const response = await fetch(apiUrl("/api/download/" + encodeURIComponent(id)), {headers: {"X-Owner-Key": ownerKey}});
      if (!response.ok) {
        let message = "Download failed.";
        try { message = (await response.json()).error || message; } catch {}
        throw new Error(message);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      const job = jobs.get(id);
      const baseName = job?.filename?.replace(/\.[^.]+$/, "") || "video";
      const suffix = job?.operation === "compress" ? "compressed" : job?.preset || "converted";
      a.download = baseName + "-" + suffix + ".mp4";
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) { toast(error.message); }
    finally { downloadLink.textContent = "Download MP4"; }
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
    await apiJson(`/api/jobs/${encodeURIComponent(jobId)}`, {method: "DELETE", headers: {"X-Owner-Key": ownerKey}});
    jobs.delete(jobId);
    renderJobs();
    toast("Video and its files were deleted.");
  } catch (error) {
    button.disabled = false;
    button.textContent = "Delete";
    toast(error.message);
  }
});

$("search").addEventListener("input", renderJobs);
$("status-filter").addEventListener("change", renderJobs);

const FREE_MAX_FILE_BYTES = 500 * 1024 * 1024;
let signInButtonReady = false;
let loadingLargeUploadPolicy = false;
function showLargeUploadPanel() {
  const panel = $("large-upload-panel");
  panel.hidden = false;
  if (signInButtonReady || loadingLargeUploadPolicy) return;
  loadingLargeUploadPolicy = true;
  $("large-upload-status").textContent = "Free uploads are limited to 500 MB. Larger uploads aren’t available yet.";
  apiJson("/api/upload-policy").then(async policy => {
    if (!policy.preview_google_client_id) return;
    await new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://accounts.google.com/gsi/client";
      script.onload = resolve;
      script.onerror = reject;
      document.head.append(script);
    });
    window.google.accounts.id.initialize({
      client_id: policy.preview_google_client_id,
      auto_select: false,
      callback: async ({credential}) => {
        try {
          await apiJson("/api/large-uploads/sign-in", {
            method: "POST", headers: {Authorization: `Bearer ${credential}`},
          });
          $("large-upload-status").textContent = "Signed in for the preview. Larger uploads aren’t enabled yet.";
        } catch (error) {
          $("large-upload-status").textContent = error.message;
        }
      },
    });
    window.google.accounts.id.renderButton($("large-upload-sign-in"), {theme: "outline", size: "large"});
    signInButtonReady = true;
  }).catch(() => {
    $("large-upload-status").textContent = "Large-upload sign-in isn’t available right now. You can use a file up to 500 MB without signing in.";
  }).finally(() => { loadingLargeUploadPolicy = false; });
}

const fileInput = $("video-file");
const dropZone = $("drop-zone");
fileInput.addEventListener("change", () => {
  const file = fileInput.files[0];
  $("file-picked").textContent = file ? `${file.name} · ${readableSize(file.size / 1024 / 1024)}` : "";
  if (file && file.size > FREE_MAX_FILE_BYTES) showLargeUploadPanel();
  else $("large-upload-panel").hidden = true;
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
  $("target-size-field").hidden = !["target", "strict"].includes(compressionSelect.value);
  $("upload-button").textContent = isCompress ? "Start compression" : "Start conversion";
}
operationSelect.addEventListener("change", updateOperationControls);
compressionSelect.addEventListener("change", updateOperationControls);
updateOperationControls();

$("upload-form").addEventListener("submit", async event => {
  event.preventDefault();
  const file = fileInput.files[0];
  if (!file) return $("form-message").textContent = "Please choose a video file.";
  if (file.size > FREE_MAX_FILE_BYTES) {
    showLargeUploadPanel();
    return $("form-message").textContent = "Choose a file up to 500 MB for a free upload.";
  }
  const operation = $("operation").value;
  const qualities = selectedQuality();
  if (operation === "convert" && qualities.length === 0) {
    $("form-message").textContent = "Select at least one output quality.";
    return;
  }
  $("upload-button").disabled = true;
  $("upload-button").textContent = "Uploading...";
  $("cancel-upload").hidden = false;
  $("upload-progress").hidden = false;
  $("upload-progress").value = 0;
  $("form-message").textContent = "Uploading your video...";

  const form = new FormData();
  form.append("video", file);
  form.append("owner_key", ownerKey);
  form.append("preset", qualities[0] || "720p");
  form.append("presets", qualities.join(","));
  form.append("operation", $("operation").value);
  form.append("compression", $("compression").value);
  form.append("target_size_mb", $("target-size-mb").value);
  form.append("enhance", $("enhance-sharpness").checked ? "true" : "false");
  try {
    const result = await uploadJson("/api/upload", form, (loaded, total) => {
      const percent = Math.round(loaded / total * 100);
      $("upload-progress").value = percent;
      $("form-message").textContent = `Uploading ${percent}% · ${readableSize(loaded / 1024 / 1024)} of ${readableSize(total / 1024 / 1024)}`;
    });
    const createdJobs = result.jobs || [result];
    createdJobs.forEach(job => {
      job.localAdded = Date.now();
      jobs.set(job.id, job);
    });
    renderJobs();
    $("upload-form").reset();
    updateOperationControls();
    $("file-picked").textContent = "";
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
const hasActiveJobs = () => [...jobs.values()].some(job => job.status === "Queued" || job.status === "Processing");
async function pollJobs() {
  if (polling) return;
  polling = true;
  try {
    const started = Date.now();
    const latest = await apiJson("/api/jobs", {headers: {"X-Owner-Key": ownerKey}});
    // A restarted server forgets its queue; don't leave those jobs spinning forever.
    // (Only judge jobs that existed before this poll began; a poll that started earlier can't list them.)
    const known = new Set(latest.map(job => job.id));
    jobs.forEach(job => {
      if (!known.has(job.id) && (job.localAdded ?? 0) < started && (job.status === "Queued" || job.status === "Processing")) {
        job.status = "Failed";
        job.error = "The server restarted and lost this job. Please upload the file again.";
      }
    });
    latest.forEach(job => jobs.set(job.id, job));
    renderJobs();
    if (hasActiveJobs()) {
      setTimeout(() => { polling = false; pollJobs(); }, 1200);
      return;
    }
  } catch (error) {
    console.error(error);
    // Server asleep or briefly unreachable: keep trying while something is still converting.
    if (hasActiveJobs()) {
      setTimeout(() => { polling = false; pollJobs(); }, 4000);
      return;
    }
  }
  polling = false;
}
pollJobs();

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
