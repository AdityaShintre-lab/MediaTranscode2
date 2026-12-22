import errno
import hashlib
import hmac
import mimetypes
import math
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation, ROUND_DOWN, localcontext
from fractions import Fraction
from collections import deque, defaultdict
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from flask import Flask, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix

if __package__:
    from .auth import register_auth
    from .job_store import JobStore, JobStoreError
    from .durable_storage import SiteStorage, StorageError, file_key, PART_BYTES
else:
    from auth import register_auth
    from job_store import JobStore, JobStoreError
    from durable_storage import SiteStorage, StorageError, file_key, PART_BYTES

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"

# Where uploads and converted files are written. Locally this is the project folder, as before.
# On a host with an attached disk, point DATA_DIR at the mount path.
DATA_DIR = Path(os.environ.get("DATA_DIR") or ROOT)
UPLOADS = DATA_DIR / "uploads"
CONVERTED = DATA_DIR / "converted"
UPLOADS.mkdir(parents=True, exist_ok=True)
CONVERTED.mkdir(parents=True, exist_ok=True)


def env_number(name, default, cast=int):
    try:
        return max(cast(0), cast(os.environ.get(name, default)))
    except ValueError:
        return cast(default)


# ---- Deployment settings (all optional; the defaults match the old local behaviour) ----
# SERVE_FRONTEND=0      API only. Use it when the frontend is hosted elsewhere (Vercel).
# CORS_ORIGINS=...      Comma-separated sites allowed to call this API from a browser.
# MAX_CONCURRENT_JOBS   How many FFmpeg conversions run at once; extra uploads wait as "Queued".
# CLEANUP_AFTER_HOURS   0 = keep files forever (local). >0 = delete finished files and old
#                       jobs after that many hours; retry sources have a separate short TTL.
SERVE_FRONTEND = os.environ.get("SERVE_FRONTEND", "1") != "0"
MAX_CONCURRENT_JOBS = max(1, env_number("MAX_CONCURRENT_JOBS", 2))
MAX_ACTIVE_JOBS = max(MAX_CONCURRENT_JOBS, env_number("MAX_ACTIVE_JOBS", 20))
JOB_EXECUTOR = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_JOBS, thread_name_prefix="transcode")
CLEANUP_AFTER_HOURS = env_number("CLEANUP_AFTER_HOURS", 0, float)

# Windows can map these to the wrong type in its registry, which makes browsers
# refuse JavaScript modules and fonts. Set them explicitly.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("image/svg+xml", ".svg")

app = Flask(__name__)
if os.environ.get("TRUST_PROXY", "0") == "1":
    # Render's proxy sets the forwarded headers; trust one hop only in hosted deployment.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
MAX_UPLOAD_MB = 750
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
MIN_UPLOAD_DISK_HEADROOM = 100 * 1024 * 1024
# Let a file exactly at the limit fit alongside the multipart headers and form fields.
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 64 * 1024
register_auth(app)

jobs = {}
created = {}  # job id -> time the job was created, used only for cleanup
active_processes = {}
source_refcounts = {}  # source filename -> worker reservations plus temporary retry leases
retry_sources = {}  # job ID -> temporary local retry lease; never exposed directly
deferred_finalizers = {}
lock = threading.Lock()
durable_media = SiteStorage.from_env() if os.environ.get("SITE_STORAGE_URL") else None
state_store = durable_media or (JobStore(os.environ["JOB_DATABASE_URL"]) if os.environ.get("JOB_DATABASE_URL") else None)
chunk_finalizing = set()
chunk_cancelled = {}  # (owner hash, upload ID) -> monotonic expiry
MAX_CANCELLED_UPLOADS = 1024
MAX_DURABLE_JOBS = 90


class JobCancelled(Exception):
    """Internal signal: the job was cancelled or removed before it could finish."""


class JobError(Exception):
    """An expected processing error with a safe message for the user."""


class RetryableJobError(JobError):
    """A failed encode that can be attempted once more from the original upload."""


@dataclass(frozen=True)
class RetrySource:
    source: Path
    output: Path
    args: tuple
    size: int
    expires: float
    part_bytes: int = 0


RETRY_TTL_SECONDS = 600
MAX_RETRY_JOBS = 8
MAX_RETRY_BYTES = MAX_UPLOAD_BYTES
TEMPORARY_ERRNOS = {errno.EAGAIN, errno.EBUSY, errno.EINTR, errno.ETIMEDOUT}
RETRY_ERROR = "The video processor was temporarily unavailable."
CANCELLED = -999
upload_tickets = {}  # (owner hash, ticket) -> (monotonic expiry, client IP)
claimed_upload_tickets = set()  # Prevent replays from interfering with an in-flight upload.
upload_attempts = defaultdict(deque)
ticket_attempts = defaultdict(deque)
MAX_PENDING_TICKETS_PER_IP = 8
TICKET_RATE_LIMIT = 16
OWNER_KEY_MIN_LENGTH = 48
UPLOAD_RATE_LIMIT = 4
UPLOAD_RATE_WINDOW_SECONDS = 600
MAX_VIDEO_DURATION_SECONDS = env_number("MAX_VIDEO_DURATION_SECONDS", 60 * 60)
FFMPEG_STALL_TIMEOUT_SECONDS = 180
MAX_JOB_TIMEOUT_SECONDS = max(300, env_number("MAX_JOB_TIMEOUT_SECONDS", 60 * 60))
MAX_OWNER_ACTIVE_JOBS = max(1, env_number("MAX_OWNER_ACTIVE_JOBS", 6))
MEDIA_TOKEN_TTL_SECONDS = 900
_raw_media_secret = os.environ.get("MEDIA_TOKEN_SECRET") or os.environ.get("AUTH_SESSION_SECRET")
MEDIA_TOKEN_SECRET = _raw_media_secret.encode("utf-8") if _raw_media_secret else secrets.token_bytes(32)
slots = threading.BoundedSemaphore(MAX_CONCURRENT_JOBS)
ALLOWED = {".mp4", ".mov", ".mkv"}
PRESETS = {
    "1080p": ["-vf", "scale=-2:1080"],
    "720p": ["-vf", "scale=-2:720"],
    "480p": ["-vf", "scale=-2:480"],
}
# Maximum output canvas for each preset. The source aspect ratio is preserved.
PRESET_BOXES = {
    "1080p": (1920, 1080),
    "720p": (1280, 720),
    "480p": (854, 480),
}

# ---- CORS ----------------------------------------------------------------------------------
# The browser only lets a page on one site (Vercel) read responses from another (Render) when
# the response says so. An entry may use "*" for one hostname label, e.g.
# https://mediatranscode2-*.vercel.app for preview deployments. A bare "*" allows every site.
STAGING_PREVIEW = os.environ.get("STAGING_PREVIEW") == "1"
STAGING_GATEWAY_SECRET = os.environ.get("STAGING_GATEWAY_SECRET", "")
if STAGING_GATEWAY_SECRET and (not STAGING_PREVIEW or not re.fullmatch(r"[a-f0-9]{64}", STAGING_GATEWAY_SECRET)):
    raise ValueError("The staging gateway requires STAGING_PREVIEW and a 64-character hex secret.")
LOCAL_ORIGINS = [
    "https://mediatranscode.vercel.app",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
]
CORS_METHODS = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
_configured = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
if STAGING_PREVIEW and (not _configured or any("*" in origin or not origin.startswith("https://") for origin in _configured)):
    raise ValueError("Staging requires explicit HTTPS CORS origins.")
ALLOW_ANY_ORIGIN = not STAGING_PREVIEW and "*" in _configured
ALLOWED_ORIGINS = [
    re.compile(re.escape(o.rstrip("/")).replace(r"\*", "[A-Za-z0-9-]+"), re.IGNORECASE)
    for o in ([] if STAGING_PREVIEW else LOCAL_ORIGINS) + [o for o in _configured if o != "*"]
]


def origin_allowed(origin):
    return ALLOW_ANY_ORIGIN or any(p.fullmatch(origin) for p in ALLOWED_ORIGINS)


def owner_key_hash(owner_key):
    return hashlib.sha256(owner_key.encode("utf-8")).hexdigest()


def create_media_token(job_id, ttl=MEDIA_TOKEN_TTL_SECONDS):
    expires = int(time.time()) + ttl
    payload = f"{job_id}:{expires}".encode("utf-8")
    sig = hmac.new(MEDIA_TOKEN_SECRET, payload, hashlib.sha256).hexdigest()
    return f"{expires}.{sig}", expires


def verify_media_token(job_id, token):
    if not re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{64}", token or ""):
        return False
    exp_str, sig = token.split(".", 1)
    try:
        expires = int(exp_str)
    except ValueError:
        return False
    if expires < int(time.time()):
        return False
    expected = hmac.new(MEDIA_TOKEN_SECRET, f"{job_id}:{expires}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def owned_job(job_id, owner_key):
    if not owner_key or len(owner_key) < OWNER_KEY_MIN_LENGTH:
        return None
    with lock:
        job = jobs.get(job_id)
        if job and hmac.compare_digest(job.get("owner_hash", ""), owner_key_hash(owner_key)):
            return dict(job)
    return None


def upload_rate_allowed(ip):
    with lock:
        return rate_allowed_locked(ip, time.monotonic())


def rate_allowed_locked(ip, now, *, attempts=upload_attempts, limit=None):
    """Uploads and manual retries both consume the same admission allowance."""
    history = attempts[ip]
    while history and now - history[0] > UPLOAD_RATE_WINDOW_SECONDS:
        history.popleft()
    for stale_ip in [ip_key for ip_key, events in attempts.items() if not events or now - events[-1] > UPLOAD_RATE_WINDOW_SECONDS]:
        if stale_ip != ip:
            attempts.pop(stale_ip, None)
    if len(history) >= (UPLOAD_RATE_LIMIT if limit is None else limit):
        return False
    history.append(now)
    return True


@app.before_request
def handle_cors_preflight():
    # Handle browser preflight before any route-level or future auth checks.
    origin = request.headers.get("Origin")
    if STAGING_PREVIEW and request.path.startswith("/api/") and request.path != "/api/health":
        if STAGING_GATEWAY_SECRET and not hmac.compare_digest(
            request.headers.get("X-Preview-Gateway", "").encode("utf-8"), STAGING_GATEWAY_SECRET.encode("ascii")
        ):
            return jsonify(error="Use the private preview to access this service."), 403
        media_navigation = request.method == "GET" and request.path.startswith(("/api/preview/", "/api/download/"))
        if (origin and not origin_allowed(origin)) or (not origin and not media_navigation):
            return jsonify(error="This staging API is restricted to its preview origin."), 403
    if request.method == "OPTIONS":
        if origin and origin_allowed(origin):
            response = app.response_class("", status=204)
            response.headers["Access-Control-Allow-Origin"] = origin
            response.vary.add("Origin")
            response.headers["Access-Control-Allow-Methods"] = CORS_METHODS
            response.headers["Access-Control-Allow-Headers"] = request.headers.get(
                "Access-Control-Request-Headers", "Content-Type, Authorization"
            )
            response.headers["Access-Control-Max-Age"] = "600"
            return response
        if origin:
            return "", 403
    return None


@app.after_request
def add_response_headers(response):
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
    # Runs for every response, including JSON error responses, so the browser can read them.
    origin = request.headers.get("Origin")
    if origin and origin_allowed(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.vary.add("Origin")
        response.headers["Access-Control-Allow-Methods"] = CORS_METHODS
        response.headers["Access-Control-Allow-Headers"] = request.headers.get(
            "Access-Control-Request-Headers", "Content-Type, Authorization"
        )
        response.headers["Access-Control-Max-Age"] = "600"
        response.headers["Access-Control-Expose-Headers"] = "Retry-After"
    return response


def input_demuxer(path):
    """Force an expected container format; never let FFmpeg auto-select playlist demuxers."""
    extension = Path(path).suffix.lower()
    if extension in (".mp4", ".mov"):
        return "mov"
    if extension == ".mkv":
        return "matroska"
    raise JobError("Only MP4, MOV and MKV files are supported.")


def video_info(path):
    command = [
        "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-f", input_demuxer(path), "-show_entries",
        "format=duration:stream=codec_type,codec_name,codec_tag_string,profile,pix_fmt,level,field_order,width,height,color_transfer,avg_frame_rate,r_frame_rate,nb_frames,start_time,duration"
        ":stream_disposition=attached_pic:stream_side_data=side_data_type,rotation:stream_tags=rotate,DURATION", "-of", "json", str(path)
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=True, timeout=30)
    import json
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and s.get("width") and not s.get("disposition", {}).get("attached_pic")), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float(data.get("format", {}).get("duration", 0))
    mapped_intervals = []
    for stream in (video, audio):
        if stream:
            try:
                stream_start = float(stream.get("start_time", 0))
                stream_duration = stream.get("duration")
                if stream_duration is None:
                    tagged = stream.get("tags", {}).get("DURATION", "")
                    parts = tagged.split(":")
                    tagged_end = (float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])) if len(parts) == 3 else 0
                    stream_duration = tagged_end - stream_start
                stream_duration = float(stream_duration)
                if math.isfinite(stream_duration) and stream_duration > 0 and math.isfinite(stream_start):
                    mapped_intervals.append((stream_start, stream_start + stream_duration))
            except (TypeError, ValueError):
                pass
    mapped_duration = (max(end for _, end in mapped_intervals) - min(start for start, _ in mapped_intervals)) if mapped_intervals else duration
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    rotation = 0
    for side_data in video.get("side_data_list", []):
        if "rotation" in side_data:
            rotation = int(round(float(side_data["rotation"]))) % 360
            break
    if not rotation:
        try:
            rotation = int(round(float(video.get("tags", {}).get("rotate", 0)))) % 360
        except (TypeError, ValueError):
            rotation = 0
    if rotation in (90, 270):
        width, height = height, width
    if not video or not math.isfinite(duration) or duration <= 0 or width < 2 or height < 2:
        raise JobError("The uploaded file does not appear to contain a valid video stream.")
    color_transfer = str(video.get("color_transfer", "")).lower()
    is_hdr = color_transfer in ("smpte2084", "arib-std-b67")
    return {
        "duration": round(duration, 1),
        "duration_exact": duration,
        "mapped_duration_exact": mapped_duration,
        "frame_rate": video.get("avg_frame_rate", ""),
        "nominal_rate": video.get("r_frame_rate", ""),
        "frame_count": _safe_int(video.get("nb_frames")),
        "start_time": video.get("start_time"),
        "has_audio": audio is not None,
        "copy_compatible_audio": audio is None or (audio.get("codec_name") == "aac" and audio.get("profile") == "LC"),
        "copy_compatible_video": (
            video.get("codec_name") == "h264"
            and video.get("codec_tag_string") == "avc1"
            and video.get("profile") in {"Constrained Baseline", "Baseline", "Main", "High"}
            and video.get("pix_fmt") == "yuv420p"
            and video.get("field_order") == "progressive"
            and 0 < _safe_int(video.get("level")) <= 42
            and not is_hdr and not rotation
            and not any(side.get("side_data_type") == "Display Matrix" for side in video.get("side_data_list", []))
        ),
        "width": width,
        "height": height,
        "rotation": rotation,
        "is_hdr": is_hdr,
        "resolution": f'{width or "?"} × {height or "?"}'
    }


COMPRESSION_MEMORY_PROFILE = os.environ.get("COMPRESSION_MEMORY_PROFILE", "1") != "0"
CONVERSION_MEMORY_PROFILE = os.environ.get("CONVERSION_MEMORY_PROFILE", "1") != "0"


def require_supported_compression_size(info):
    if COMPRESSION_MEMORY_PROFILE and (max(info["width"], info["height"]) > 1920
                                       or min(info["width"], info["height"]) > 1080):
        raise JobError("Preserving this video's resolution needs more memory. "
                       "Choose Convert video and select 1080p or lower, then compress that copy.")


def require_supported_conversion_size(info):
    width, height = info.get("width", 0), info.get("height", 0)
    if CONVERSION_MEMORY_PROFILE and (max(width, height) > 4096 or width * height > 4096 * 2160):
        raise JobError("This video exceeds the server's 4K input limit. Reduce the source resolution and try again.")


def target_limit_bytes(size_mb):
    with localcontext(rounding=ROUND_DOWN):
        return int(Decimal(str(size_mb)) * 1_000_000)


def target_bitrates(limit, info):
    duration = info.get("duration_exact", info["duration"])
    if duration <= 0:
        raise JobError("Could not read video duration to calculate target-size compression.")
    # Leave room for MP4 metadata and reserve only a share of tight budgets for audio.
    total_rate = int((limit * 97 // 100 - 24_576) * 8 / duration)
    audio_rate = min(128_000, max(16_000, total_rate // 5)) if info.get("has_audio", True) else 0
    video_rate = total_rate - audio_rate
    if video_rate < 10_000:
        raise JobError("The target size is too small for this video duration. Choose a larger target size.")
    return video_rate, audio_rate


def target_media_args(video_rate, audio_rate, info, filter_args):
    args = ["-c:a", "aac", "-b:a", str(audio_rate)] if audio_rate else []
    if 0 < audio_rate < 48_000:
        # A lower sample rate and mono keep dialogue audible with a small audio budget.
        args += ["-ac", "1", "-ar", "16000" if audio_rate < 24_000 else "24000"]

    for threshold, width, height, fps in (
        (30_000, 256, 144, 8),
        (65_000, 426, 240, 12),
        (150_000, 640, 360, 15),
        (300_000, 854, 480, 24),
    ):
        if video_rate < threshold:
            if info["height"] > info["width"]:
                width, height = height, width
            scale = (
                f"scale='min(iw,{width})':'min(ih,{height})'"
                ":force_original_aspect_ratio=decrease:force_divisible_by=2"
            )
            return args + ["-vf", scale, "-fpsmax", str(fps)]
    return args + filter_args


def target_encoder_args(rate, preset):
    return [
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", preset,
        # Allow a 1-second VBV buffer while capping peak rate for better visual quality.
        "-b:v", str(rate), "-maxrate", str(rate), "-bufsize", str(rate),
    ]


@lru_cache(maxsize=1)
def available_ffmpeg_filters():
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-filters"],
        capture_output=True, text=True, check=True
    )
    available = set()
    for line in (result.stdout + "\n" + result.stderr).splitlines():
        parts = line.split()
        if len(parts) >= 3 and re.fullmatch(r"[TSC.]{2,3}", parts[0]):
            available.add(parts[1])
    return frozenset(available)


def ffmpeg_has_filters(*filter_names):
    return available_ffmpeg_filters().issuperset(filter_names)


def fit_preset_box(width, height, preset):
    """Fit the source inside an orientation-aware preset box without stretching."""
    long_side, short_side = PRESET_BOXES[preset]
    max_width, max_height = (short_side, long_side) if height > width else (long_side, short_side)
    factor = min(max_width / width, max_height / height)
    out_width = max(2, int(width * factor) // 2 * 2)
    out_height = max(2, int(height * factor) // 2 * 2)
    return out_width, out_height, factor


def enhanced_output_size(width, height, preset):
    """Fit the source inside the preset canvas without stretching portrait footage."""
    return fit_preset_box(width, height, preset)


def is_cancelled(job_id):
    with lock:
        job = jobs.get(job_id)
        return not job or job.get("status") != "Processing"


def durable_delete(kind, path):
    if durable_media:
        try:
            durable_media.delete_file(file_key(kind, path))
        except JobStoreError:
            app.logger.warning("Deferred private file cleanup")


def source_available(source):
    return source.is_file() or bool(durable_media and durable_media.ready(file_key("src", source)))


def output_available(output):
    return (output.is_file() and output.stat().st_size > 0) or bool(
        durable_media and durable_media.ready(file_key("out", output)))


def release_source_reference_locked(source):
    remaining = source_refcounts.get(source.name, 0)
    if remaining > 1:
        source_refcounts[source.name] = remaining - 1
        return
    source_refcounts.pop(source.name, None)
    source.unlink(missing_ok=True)
    durable_delete("src", source)


def release_source_reference(source):
    """Release one reservation; delete only after the final worker or lease."""
    with lock:
        release_source_reference_locked(source)


def saved_parts(output, job_id):
    return sorted(output.parent.glob(f"checkpoint-{job_id}-[0-9][0-9][0-9].mp4"))


def remove_parts(output, job_id):
    for part in saved_parts(output, job_id):
        part.unlink(missing_ok=True)


def persist_jobs_locked(job_ids=(), *, deleted=()):
    if not state_store:
        return
    records = []
    for job_id in job_ids:
        job = jobs.get(job_id)
        if not job:
            continue
        retry = retry_sources.get(job_id)
        records.append({
            "job": dict(job), "created_at": created[job_id],
            "retry": {"expires": retry.expires, "size": retry.size, "part_bytes": retry.part_bytes} if retry else None,
        })
    state_store.write(records, deleted=deleted)


def drop_retry_source_locked(job_id, *, persist=True):
    retry = retry_sources.pop(job_id, None)
    if retry:
        if persist:
            try:
                persist_jobs_locked([job_id])
            except JobStoreError:
                retry_sources[job_id] = retry
                raise
        remove_parts(retry.output, job_id)
        release_source_reference_locked(retry.source)


def expire_retry_sources_locked(now):
    for job_id, retry in list(retry_sources.items()):
        if retry.expires <= now:
            drop_retry_source_locked(job_id)


def retain_retry_source_locked(job_id, source, output, args):
    """Keep the already-on-disk source, without copying it or scheduling work."""
    now = time.time()
    try:
        expire_retry_sources_locked(now)
    except JobStoreError:
        app.logger.exception("Could not expire old retry leases")
    if len(retry_sources) >= MAX_RETRY_JOBS:
        return
    try:
        size = source.stat().st_size
        part_bytes = sum(part.stat().st_size for part in saved_parts(output, job_id))
    except OSError:
        if not durable_media:
            return
        try:
            info = durable_media.file_info(file_key("src", source))
            if not info or not info["ready"]:
                return
            size, part_bytes = info["size"], 0
        except JobStoreError:
            size, part_bytes = int(jobs.get(job_id, {}).get("size", 0) * 1024 * 1024), 0
            if size <= 0:
                return
    retained = {retry.source.name: retry.size for retry in retry_sources.values()}
    retained_part_bytes = sum(retry.part_bytes for retry in retry_sources.values())
    retained[source.name] = size
    if sum(retained.values()) + retained_part_bytes + part_bytes > MAX_RETRY_BYTES:
        return
    retry_sources[job_id] = RetrySource(source, output, args, size, now + RETRY_TTL_SECONDS, part_bytes)
    source_refcounts[source.name] = source_refcounts.get(source.name, 0) + 1


def job_snapshot_locked(job):
    snapshot = dict(job)
    for field in ("owner_hash", "target_size_value", "retry_used", "recoveries"):
        snapshot.pop(field, None)
    retry = retry_sources.get(job["id"])
    if retry and job["id"] not in deferred_finalizers:
        snapshot["retry_until"] = retry.expires
    return snapshot


def validate_output(output, source_info):
    """Reject empty, unreadable, or obviously incomplete MP4 output files."""
    try:
        if not output.is_file() or output.stat().st_size == 0:
            return "empty or missing"
        result = video_info(output)
    except Exception:
        return "ffprobe failed"
    if result["width"] < 2 or result["height"] < 2 or result["width"] % 2 or result["height"] % 2:
        return "bad dimensions"
    source_duration = source_info.get("mapped_duration_exact", source_info.get("duration_exact", source_info["duration"]))
    result_duration = result.get("duration_exact", result["duration"])
    allowed_difference = max(0.1, min(2, 0.2 * source_duration), 0.05 * source_duration)
    if abs(result_duration - source_duration) > allowed_difference:
        return "duration mismatch"
    if source_info.get("has_audio") and not result.get("has_audio"):
        return "missing audio"
    return None


def run_ffmpeg(command, job_id, total_duration, *, offset=0, deadline=None):
    """Run FFmpeg while forwarding progress into the in-memory job record."""
    notes = deque(maxlen=8)
    # Starting and registering the process under the same lock closes the gap where
    # cancellation could happen after the check but before active_processes is updated.
    with lock:
        job = jobs.get(job_id)
        if not job or job.get("status") != "Processing":
            return CANCELLED, notes
        if deadline is not None and time.monotonic() >= deadline:
            notes.append("FFmpeg exceeded its processing time limit.")
            return 1, notes
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1
        )
        active_processes[job_id] = process
    started = time.monotonic()
    deadline = started + MAX_JOB_TIMEOUT_SECONDS if deadline is None else deadline
    last_progress_at = started
    latest_media_time = 0
    watchdog_lock = threading.Lock()
    finished = False
    timeout_reason = None

    def schedule_watchdog(delay):
        watchdog = threading.Timer(delay, check_progress)
        watchdog.daemon = True
        watchdog.start()
        return watchdog

    def check_progress():
        nonlocal timer, timeout_reason
        with watchdog_lock:
            if finished or process.poll() is not None:
                return
            now = time.monotonic()
            runtime_remaining = deadline - now
            stall_remaining = last_progress_at + FFMPEG_STALL_TIMEOUT_SECONDS - now
            next_check = min(runtime_remaining, stall_remaining)
            if next_check > 0:
                timer = schedule_watchdog(next_check)
                return
            timeout_reason = "runtime limit" if runtime_remaining <= 0 else "no progress"
            with suppress(ProcessLookupError):
                process.kill()

    with watchdog_lock:
        timer = schedule_watchdog(max(0, min(deadline - started, FFMPEG_STALL_TIMEOUT_SECONDS)))
    try:
        for line in process.stdout:
            if line.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    current = int(line.split("=", 1)[1])
                    # FFmpeg reports microseconds in both fields. Repeated timestamps
                    # from a stalled encoder must not renew its deadline.
                    with watchdog_lock:
                        if current > latest_media_time:
                            latest_media_time = current
                            last_progress_at = time.monotonic()
                    progress = min(99, int((offset + current) / max(total_duration, 1) * 100))
                    with lock:
                        if job_id in jobs and jobs[job_id].get("status") == "Processing":
                            jobs[job_id]["progress"] = max(jobs[job_id]["progress"], progress)
                except ValueError:
                    pass
            elif line.strip() and not re.match(r"^[a-z_0-9]+=", line):
                notes.append(line.strip())
        code = process.wait()
    finally:
        with watchdog_lock:
            finished = True
            timer.cancel()
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdout:
            process.stdout.close()
        with lock:
            active_processes.pop(job_id, None)
    if timeout_reason:
        notes.append("FFmpeg exceeded its processing time limit.")
        with lock:
            job = jobs.get(job_id, {})
            progress = job.get("progress", 0)
            operation = job.get("operation", "convert")
            preset = job.get("preset")
            enhanced = job.get("enhancement_applied", False)
        app.logger.warning(
            "FFmpeg timed out for job %s (%s, preset %s, enhanced %s) after %.0fs (%s), clip %.1fs, last progress %s%%",
            job_id, operation, preset, enhanced, time.monotonic() - started, timeout_reason,
            total_duration / 1_000_000, progress,
        )
    return code, notes


def checkpoint_shape(info):
    """Use frame-accurate checkpoints for video with a known regular frame timeline."""
    count = info.get("frame_count", 0)
    try:
        rate = Fraction(info.get("frame_rate", ""))
        if not 1 <= rate <= 120 or rate != Fraction(info.get("nominal_rate", "")):
            return None
        if float(info.get("start_time") or 0) != 0:
            return None
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    duration = info["duration"]
    if duration < 30 or count <= 0 or abs(count / float(rate) - duration) > 0.12:
        return None
    return count, rate


def encode_checkpoints(job_id, source, output, command_prefix, filters, video_args, audio_args, total, shape,
                       *, audio_fallback=None, deadline=None):
    frame_count, rate = shape
    chunk_frames = int(15 * rate)
    # Use fixed track timescales and assemble audio from the original once, so no
    # per-part AAC priming or audio timestamp resets enter the final MP4.
    deadline = time.monotonic() + MAX_JOB_TIMEOUT_SECONDS if deadline is None else deadline
    progress_args = ["-progress", "pipe:1", "-nostats"]
    input_at = command_prefix.index("-i")
    pending = output.with_suffix(".part.mp4")
    manifest = output.with_suffix(".ffconcat")

    def run(command, offset):
        if is_cancelled(job_id):
            raise JobCancelled()
        if time.monotonic() >= deadline:
            raise RetryableJobError("Video processing took too long. Retry from the last saved part.")
        code, _ = run_ffmpeg(command, job_id, total, offset=offset, deadline=deadline)
        if code == CANCELLED or is_cancelled(job_id):
            raise JobCancelled()
        if code != 0:
            raise RetryableJobError("Video processing stopped. Retry if available.")

    try:
        parts = []
        for index, first in enumerate(range(0, frame_count, chunk_frames)):
            part = output.parent / f"checkpoint-{job_id}-{index:03d}.mp4"
            parts.append(part)
            if part.is_file():
                continue
            if shutil.disk_usage(output.parent).free < MIN_UPLOAD_DISK_HEADROOM:
                raise RetryableJobError("Temporary storage is low. Retry if available.")
            # Seek just before the next frame. Accurate input seeking discards frames
            # before this timestamp, while avoiding rounding past the boundary frame.
            seek = max(0, (first - Fraction(1, 4)) / rate)
            frames = min(chunk_frames, frame_count - first)
            args = list(command_prefix[:input_at]) + ["-ss", f"{float(seek):.6f}"] + command_prefix[input_at:input_at + 2]
            args += ["-map", "0:V:0", "-an"] + filters + video_args + [
                "-frames:v", str(frames), "-video_track_timescale", "120000",
            ]
            run(args + progress_args + [str(pending)], int(first / rate * 1_000_000))
            details = video_info(pending)
            if details["frame_count"] != frames:
                raise RetryableJobError("The encoder could not save a complete video part. Retry if available.")
            pending.replace(part)
            with lock:
                jobs[job_id]["checkpoint_progress"] = min(99, (first + frames) * 100 // frame_count)
        manifest.write_text("ffconcat version 1.0\n" + "".join(f"file '{part.name}'\n" for part in parts), encoding="ascii")
        mux_prefix = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-protocol_whitelist", "file", "-f", "concat", "-safe", "1", "-i", str(manifest),
            "-protocol_whitelist", "file", "-f", input_demuxer(source), "-i", str(source),
            "-map", "0:V:0", "-map", "1:a:0?", "-c:v", "copy",
        ]
        mux_suffix = ["-movflags", "+faststart"] + progress_args + [str(output)]
        try:
            run(mux_prefix + audio_args + mux_suffix, 0)
        except RetryableJobError:
            if not audio_fallback or time.monotonic() >= deadline:
                raise
            # A nominally compatible AAC stream may have unusual packet metadata.
            # Only retry the final mux; already encoded video parts remain intact.
            output.unlink(missing_ok=True)
            run(mux_prefix + audio_fallback + mux_suffix, 0)
    finally:
        pending.unlink(missing_ok=True)
        manifest.unlink(missing_ok=True)


def convert(job_id, source, output, preset, enhance=False, operation="convert", compression="balanced", target_size_mb=0,
            *, source_info=None):
    source, output = Path(source), Path(output)
    try:
        if is_cancelled(job_id):
            raise JobCancelled()
        source_size_bytes = source.stat().st_size
        try:
            # Admission already probed the immutable source. Reuse those trusted
            # details for newly queued siblings; recovered/retried jobs still probe.
            info = source_info if source_info is not None else video_info(source)
        except subprocess.TimeoutExpired as error:
            raise RetryableJobError("Video analysis timed out. Retry if available.") from error
        if is_cancelled(job_id):
            raise JobCancelled()
        video_filters = None
        if operation == "convert":
            require_supported_conversion_size(info)
            if info["width"] and info["height"]:
                fit_w, fit_h, fit_factor = fit_preset_box(info["width"], info["height"], preset)
                if fit_factor < 0.9999:
                    video_filters = f"scale={fit_w}:{fit_h}"
                elif info["width"] % 2 or info["height"] % 2:
                    video_filters = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
            else:
                video_filters = PRESETS[preset][1]
        enhancement_applied = False
        compression_settings = {"light": ("24", "veryfast"), "balanced": ("28", "veryfast"), "strong": ("32", "veryfast")}
        target_video_bitrate = None
        target_cap = None
        if operation == "compress":
            require_supported_compression_size(info)
            if compression in compression_settings:
                crf, encode_preset = compression_settings[compression]
            elif compression == "target":
                if not target_size_mb or target_size_mb <= 0:
                    raise JobError("Enter a target file size greater than zero.")
                target_cap = target_limit_bytes(target_size_mb)
                target_video_bitrate, target_audio_bitrate = target_bitrates(target_cap, info)
                crf, encode_preset = None, "superfast"
            else:
                raise JobError("Choose a valid compression mode.")
        if operation == "convert" and enhance and info["width"] and info["height"]:
            target_width, target_height, scale_factor = enhanced_output_size(
                info["width"], info["height"], preset
            )
            if scale_factor > 1.0001:
                required_filters = ("scale", "hqdn3d", "unsharp", "eq")
                if not ffmpeg_has_filters(*required_filters):
                    raise JobError(
                        "Enhanced upscaling is unavailable because this FFmpeg build "
                        "is missing one or more required filters (scale, hqdn3d, "
                        "unsharp, eq). Turn off enhancement and try again."
                    )
                # Requested order: Lanczos scale -> temporal denoise -> edge sharpening -> tone recovery.
                video_filters = (
                    f"scale={target_width}:{target_height}:flags=lanczos,"
                    "hqdn3d=1.5:1.5:6:6,"
                    "unsharp=5:5:0.8:3:3:0.4,"
                    "eq=contrast=1.08:brightness=0.02:saturation=1.12"
                )
                enhancement_applied = True

        with lock:
            if job_id not in jobs or jobs[job_id].get("status") != "Processing":
                raise JobCancelled()
            jobs[job_id]["enhancement_applied"] = enhancement_applied
            if info.get("is_hdr"):
                jobs[job_id]["notice"] = "HDR source detected. HDR tone mapping is not applied; colours may look different in the MP4 output."

        command_prefix = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-protocol_whitelist", "file", "-f", input_demuxer(source),
        ]
        limit_memory = COMPRESSION_MEMORY_PROFILE if operation == "compress" else CONVERSION_MEMORY_PROFILE
        if limit_memory:
            command_prefix += ["-threads", "1", "-filter_threads", "1"]
        command_prefix += ["-i", str(source)]
        if operation == "compress" and (
            not COMPRESSION_MEMORY_PROFILE or info["width"] % 2 or info["height"] % 2
        ):
            video_filters = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        command_prefix += ["-map", "0:V:0", "-map", "0:a:0?", "-sn", "-dn"]
        filter_args = ["-vf", video_filters] if video_filters else []
        # Conversion changes resolution/format, not audio quality. Keep compatible
        # AAC packets intact instead of needlessly encoding them a second time.
        # Compression (including target-size) must retain its original audio budget.
        encode_audio_args = ["-c:a", "aac", "-b:a", "128k" if operation == "compress" else "192k"]
        audio_args = (
            ["-c:a", "copy"] if operation == "convert" and info.get("copy_compatible_audio")
            else encode_audio_args
        )
        audio_fallback = encode_audio_args if audio_args != encode_audio_args and info.get("has_audio") else None
        command_suffix = [
            "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", str(output)
        ]
        total = info.get("duration_exact", info["duration"]) * 1_000_000

        # Native Windows builds may have Intel Quick Sync. Try it first, but always
        # retry with the portable CPU encoder if the driver/device is unavailable.
        encoder_attempts = []
        memory_args = (
            ["-threads", "1", "-x264-params", "rc-lookahead=4:sync-lookahead=0:ref=1"]
            if limit_memory else []
        )
        if operation == "compress":
            if target_video_bitrate is not None:
                encoder_args = target_encoder_args(target_video_bitrate, encode_preset)
                media_args = target_media_args(target_video_bitrate, target_audio_bitrate, info, filter_args)
            else:
                encoder_args = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", encode_preset, "-crf", crf]
                media_args = filter_args + audio_args
            encoder_attempts.append(("libx264", media_args + encoder_args + memory_args))
        else:
            # When the source already fits the requested preset, copying compatible video
            # avoids both encoder work and another lossy compression pass.
            if video_filters is None and info.get("copy_compatible_video"):
                copy_audio_args = ["-c:a", "copy"] if info.get("copy_compatible_audio") else audio_args
                encoder_attempts.append(("copy", copy_audio_args + ["-c:v", "copy"]))
            if os.name == "nt":
                encoder_attempts.append(("h264_qsv", filter_args + audio_args + [
                    "-c:v", "h264_qsv", "-pix_fmt", "nv12", "-global_quality", "20",
                ]))
            cpu_video_args = [
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "18",
            ] + memory_args
            encoder_attempts.append(("libx264", filter_args + audio_args + cpu_video_args))
            if audio_fallback:
                encoder_attempts.append(("libx264", filter_args + audio_fallback + cpu_video_args))

        checkpoint_preset = (preset == "720p" and not enhance) or (preset == "1080p" and enhancement_applied)
        shape = checkpoint_shape(info) if (
            operation == "convert" and checkpoint_preset and not info.get("is_hdr")
            and encoder_attempts[0][0] != "copy"
        ) else None
        deadline = time.monotonic() + MAX_JOB_TIMEOUT_SECONDS
        if shape:
            encoder_name = "libx264"
            encode_checkpoints(job_id, source, output, command_prefix, filter_args, cpu_video_args, audio_args,
                               total, shape, audio_fallback=audio_fallback, deadline=deadline)
            with lock:
                jobs[job_id]["encoder"] = encoder_name
        else:
            last_notes = deque(maxlen=8)
            for index, (encoder_name, encoder_args) in enumerate(encoder_attempts):
                if is_cancelled(job_id):
                    raise JobCancelled()
                output.unlink(missing_ok=True)
                command = command_prefix + encoder_args + command_suffix
                # Keep progress arguments after the encoder options and before the output path.
                code, notes = run_ffmpeg(command, job_id, total, deadline=deadline)
                last_notes = notes
                if is_cancelled(job_id) or code == CANCELLED:
                    raise JobCancelled()
                if code == 0 and encoder_name == "copy":
                    copy_error = validate_output(output, info)
                    if copy_error:
                        notes.append(copy_error)
                        code = 1
                if code == 0:
                    with lock:
                        jobs[job_id]["encoder"] = encoder_name
                    break
                if "FFmpeg exceeded its processing time limit." in notes:
                    raise RetryableJobError("Video processing took too long. Retry if available, or use a shorter video or lower output quality.")
                app.logger.warning(
                    "FFmpeg %s attempt failed for job %s (exit %s): %s",
                    encoder_name, job_id, code, " | ".join(notes)
                )
                if index == len(encoder_attempts) - 1:
                    if any(line.endswith("Resource temporarily unavailable") for line in notes):
                        raise RetryableJobError(RETRY_ERROR)
                    raise JobError("FFmpeg could not convert this video. Please try a different file or output quality.")
                with lock:
                    jobs[job_id]["progress"] = 0
                    jobs[job_id]["encoder_fallback"] = True

        if target_cap is not None and output.is_file() and output.stat().st_size > target_cap:
            retry_budget = target_cap * target_cap * 92 // (output.stat().st_size * 100)
            retry_video_rate, retry_audio_rate = target_bitrates(retry_budget, info)
            with lock:
                job = jobs.get(job_id)
                if not job or job["status"] != "Processing":
                    raise JobCancelled()
                job["progress"] = 0
            output.unlink(missing_ok=True)
            code, notes = run_ffmpeg(
                command_prefix + target_media_args(retry_video_rate, retry_audio_rate, info, filter_args)
                + target_encoder_args(retry_video_rate, encode_preset) + memory_args + command_suffix,
                job_id, total, deadline=deadline,
            )
            if code == CANCELLED or is_cancelled(job_id):
                raise JobCancelled()
            if "FFmpeg exceeded its processing time limit." in notes:
                raise RetryableJobError("The server ran out of time fitting this file size. Retry if available, or try a larger target.")
            if code != 0 and any(
                line.endswith("Resource temporarily unavailable") for line in notes
            ):
                raise RetryableJobError(RETRY_ERROR)
            if code != 0 or not output.is_file() or output.stat().st_size > target_cap:
                raise JobError("Could not fit this video under the target. Choose a larger size.")

        validation_error = None if encoder_name == "copy" else validate_output(output, info)
        if validation_error:
            app.logger.warning("Output validation failed for job %s: %s", job_id, validation_error)
            raise RetryableJobError("The converted file was incomplete. Retry if available.")
        output_size_bytes = output.stat().st_size
        if target_cap is not None and output_size_bytes > target_cap:
            raise JobError("Could not fit this video under the target. Choose a larger size.")
        output_size_mb = round(output_size_bytes / (1_000_000 if target_cap is not None else 1024 * 1024), 2)
        if durable_media:
            try:
                durable_media.delete_file(file_key("out", output))
                durable_media.save_file(file_key("out", output), output)
            except StorageError as error:
                raise RetryableJobError(str(error)) from error
        with lock:
            job = jobs.get(job_id)
            if not job or job.get("status") != "Processing":
                raise JobCancelled()
            size_change_percent = round((1 - output_size_bytes / source_size_bytes) * 100, 1)
            job.update(status="Done", progress=100, output=output.name,
                       output_size=output_size_mb, size_change_percent=size_change_percent)
            if durable_media:
                try:
                    persist_jobs_locked([job_id])
                except JobStoreError as error:
                    job.update(status="Processing", output="", progress=99)
                    raise RetryableJobError("Private storage could not confirm completion. Retry if available.") from error
    except JobCancelled:
        output.unlink(missing_ok=True)
        return
    except FileNotFoundError:
        output.unlink(missing_ok=True)
        with lock:
            if job_id in jobs and jobs[job_id].get("status") == "Processing":
                jobs[job_id].update(status="Failed", error="FFmpeg/FFprobe not found. Install FFmpeg and add it to PATH.")
    except JobError as error:
        output.unlink(missing_ok=True)
        with lock:
            if job_id in jobs and jobs[job_id].get("status") == "Processing":
                jobs[job_id].update(status="Failed", error=str(error))
        return isinstance(error, RetryableJobError)
    except OSError as error:
        output.unlink(missing_ok=True)
        app.logger.warning("Video processing OS error for job %s: %s", job_id, error, exc_info=True)
        temporary = error.errno in TEMPORARY_ERRNOS
        with lock:
            if job_id in jobs and jobs[job_id].get("status") == "Processing":
                jobs[job_id].update(
                    status="Failed",
                    error=RETRY_ERROR if temporary else "Conversion failed. Please try a different file.",
                )
        return temporary
    except Exception:
        app.logger.exception("Video processing failed for job %s", job_id)
        output.unlink(missing_ok=True)
        with lock:
            if job_id in jobs and jobs[job_id].get("status") == "Processing":
                jobs[job_id].update(status="Failed", error="Conversion failed. Please try a different file.")


def finalize_job_locked(job_id, source, output):
    if job_id in jobs:
        persist_jobs_locked([job_id])
    else:
        persist_jobs_locked(deleted=[job_id])
    try:
        if job_id not in retry_sources:
            remove_parts(Path(output), job_id)
    finally:
        release_source_reference_locked(source)


def flush_deferred_locked():
    for job_id, (source, output) in list(deferred_finalizers.items()):
        finalize_job_locked(job_id, source, output)
        deferred_finalizers.pop(job_id, None)


def run_job(job_id, source, output, preset, enhance=False, operation="convert", compression="balanced", target_size_mb=0,
            *, allow_retry=True, source_info=None):
    can_retry = False
    try:
        with slots:
            with lock:
                job = jobs.get(job_id)
                if not job or job.get("status") != "Queued":
                    return
                job["status"] = "Processing"
                try:
                    persist_jobs_locked([job_id])
                except JobStoreError:
                    job.update(status="Failed", error="Job storage is temporarily unavailable. Retry if available.")
                    can_retry = True
                    app.logger.exception("Could not persist job start")
                    return
            if durable_media and not source.is_file():
                source_info = None
                try:
                    if not durable_media.restore(file_key("src", source), source):
                        raise StorageError("The original video is no longer available.", 404)
                except (StorageError, OSError) as error:
                    message = str(error) if isinstance(error, StorageError) else "Temporary video storage is unavailable. Retry if available."
                    if isinstance(error, OSError):
                        app.logger.exception("Could not restore original video")
                    with lock:
                        if job_id in jobs and jobs[job_id]["status"] == "Processing":
                            jobs[job_id].update(status="Failed", error=message)
                    can_retry = True
                    return
            can_retry = convert(job_id, source, output, preset, enhance, operation, compression, target_size_mb,
                                source_info=source_info)
    except Exception:
        app.logger.exception("Unexpected job worker failure for %s", job_id)
        with lock:
            if job_id in jobs and jobs[job_id].get("status") in ("Queued", "Processing"):
                jobs[job_id].update(status="Failed", error="Conversion failed unexpectedly. Please try again.")
    finally:
        with lock:
            current = jobs.get(job_id)
            if not current or current.get("status") != "Done":
                try:
                    output.unlink(missing_ok=True)
                    durable_delete("out", output)
                except OSError:
                    app.logger.exception("Could not remove incomplete output")
            if allow_retry and can_retry and current and current.get("status") == "Failed":
                try:
                    retain_retry_source_locked(job_id, source, output,
                                               (preset, enhance, operation, compression, target_size_mb))
                except Exception:
                    app.logger.exception("Could not retain the original video for retry")
            try:
                finalize_job_locked(job_id, source, output)
            except JobStoreError:
                deferred_finalizers[job_id] = (source, output)
                app.logger.exception("Deferring file cleanup until job state can be saved")
            except OSError:
                app.logger.exception("Could not remove temporary job files")


def stored_job_paths(job):
    filename = job["filename"]
    source_name = job["source_file"]
    job_id = job["id"]
    if not re.fullmatch(r"[0-9a-f]{10}", job_id) or any(
        not name or name in {".", ".."} or "/" in name or "\\" in name for name in (filename, source_name)
    ):
        raise JobStoreError("Invalid stored job paths.")
    label = job["compression"] if job["operation"] == "compress" else job["preset"]
    if label not in {*PRESETS, "light", "balanced", "strong", "target"}:
        raise JobStoreError("Invalid stored output preset.")
    return UPLOADS / source_name, CONVERTED / f"{job_id}_{Path(filename).stem}_{label}.mp4"


def stored_job_args(job):
    return (
        job["preset"], job.get("enhance_requested", False), job["operation"],
        job.get("compression") or "balanced", Decimal(str(job.get("target_size_value", job.get("target_size_mb", 0)))),
    )


def recover_jobs():
    if not state_store:
        return
    pending = []
    deleted = []
    stale_sources = set()
    stale_outputs = []
    now = time.time()
    for record in state_store.read():
        job = record["job"]
        job_id = job["id"]
        status = job["status"]
        source, output = stored_job_paths(job)
        if status not in ("Queued", "Processing") and CLEANUP_AFTER_HOURS and record["created_at"] < now - CLEANUP_AFTER_HOURS * 3600:
            deleted.append(job_id)
            stale_sources.add(source)
            stale_outputs.append((job_id, output, False))
            continue
        if status in ("Queued", "Processing"):
            if source_available(source) and job.get("recoveries", 0) < 2:
                job.update(status="Queued", progress=0, output="", error="")
                if status == "Processing":
                    job["recoveries"] = job.get("recoveries", 0) + 1
                output.unlink(missing_ok=True)
                output.with_suffix(".part.mp4").unlink(missing_ok=True)
                output.with_suffix(".ffconcat").unlink(missing_ok=True)
                source_refcounts[source.name] = source_refcounts.get(source.name, 0) + 1
                pending.append((job_id, source, output, stored_job_args(job), not job.get("retry_used", False)))
            else:
                job.update(status="Failed", progress=0, output="", error="The interrupted conversion could not be recovered. Please upload the video again.")
                stale_sources.add(source)
                stale_outputs.append((job_id, output, False))
        elif status == "Failed" and record.get("retry") and record["retry"]["expires"] > now and source_available(source):
            lease = record["retry"]
            retry_sources[job_id] = RetrySource(source, output, stored_job_args(job), source.stat().st_size if source.is_file() else lease["size"], lease["expires"], lease.get("part_bytes", 0) if source.is_file() else 0)
            source_refcounts[source.name] = source_refcounts.get(source.name, 0) + 1
        else:
            if status == "Done" and (job.get("output") != output.name or not output_available(output)):
                job.update(status="Failed", progress=0, output="", error="This converted video is no longer on the server. Please convert it again.")
            stale_sources.add(source)
            stale_outputs.append((job_id, output, job["status"] == "Done"))
        jobs[job_id] = job
        created[job_id] = record["created_at"]
    persist_jobs_locked(list(jobs), deleted=deleted)
    for source in stale_sources:
        if source.name not in source_refcounts:
            source.unlink(missing_ok=True)
            durable_delete("src", source)
    for job_id, output, keep_output in stale_outputs:
        remove_parts(output, job_id)
        output.with_suffix(".part.mp4").unlink(missing_ok=True)
        output.with_suffix(".ffconcat").unlink(missing_ok=True)
        if not keep_output:
            output.unlink(missing_ok=True)
            durable_delete("out", output)
    for job_id, source, output, args, allow_retry in pending:
        JOB_EXECUTOR.submit(run_job, job_id, source, output, *args, allow_retry=allow_retry)


def purge_old_files():
    """Delete finished jobs and files older than CLEANUP_AFTER_HOURS (never running jobs)."""
    cutoff = time.time() - CLEANUP_AFTER_HOURS * 3600
    with lock:
        active = {i for i, j in jobs.items() if j["status"] in ("Queued", "Processing") or i in deferred_finalizers}
        protected_parts = active | set(retry_sources) | set(deferred_finalizers)
        active_groups = {jobs[i].get("group_id", i) for i in active}
        active_sources = set(source_refcounts)
        expired = [i for i in jobs if i not in active and i not in deferred_finalizers and created.get(i, 0) < cutoff]
        persist_jobs_locked(deleted=expired)
        for job_id in expired:
            expired_job = jobs.get(job_id)
            if durable_media and expired_job and expired_job.get("output"):
                durable_delete("out", CONVERTED / Path(expired_job["output"]).name)
            jobs.pop(job_id, None)
            created.pop(job_id, None)
            drop_retry_source_locked(job_id, persist=False)
    for folder in (UPLOADS, CONVERTED):
        for path in folder.iterdir():
            try:
                busy = any(path.name.startswith(f"checkpoint-{i}-") for i in protected_parts) or path.name in active_sources or any(path.name.startswith(f"{i}_") for i in active) or any(
                    path.name.startswith(f"{group_id}_") for group_id in active_groups
                )
                if path.is_file() and not busy and path.stat().st_mtime < cutoff:
                    with lock:
                        if path.name not in source_refcounts:
                            path.unlink(missing_ok=True)
            except OSError:
                pass


def cleanup_loop():
    next_file_cleanup = time.monotonic() + 600
    while True:
        time.sleep(60)
        try:
            with lock:
                flush_deferred_locked()
                expire_retry_sources_locked(time.time())
            if CLEANUP_AFTER_HOURS and time.monotonic() >= next_file_cleanup:
                purge_old_files()
                if durable_media:
                    with lock:
                        retained = {file_key("src", name) for name in source_refcounts}
                        retained.update(file_key("out", job["output"]) for job in jobs.values() if job.get("output"))
                        durable_media.collect(retained)
                next_file_cleanup = time.monotonic() + 600
        except Exception:
            app.logger.exception("Cleanup failed")


if SERVE_FRONTEND:
    @app.get("/")
    def home():
        return send_from_directory(FRONTEND, "index.html")


    @app.get("/assets/<path:name>")
    def assets(name):
        return send_from_directory(FRONTEND, name)


    @app.get("/privacy.html")
    @app.get("/terms.html")
    @app.get("/compress-video-to-size.html")
    @app.get("/robots.txt")
    @app.get("/sitemap.xml")
    def public_file():
        return send_from_directory(FRONTEND, request.path[1:])
else:
    @app.get("/")
    def home():
        return jsonify({"service": "MediaTranscode API", "status": "ok", "health": "/api/health"})


@app.get("/api/health")
def health():
    ffmpeg = shutil.which("ffmpeg") is not None
    ffprobe = shutil.which("ffprobe") is not None
    ready = ffmpeg and ffprobe
    return jsonify({
        "status": "ok" if ready else "error",
        "message": "MediaTranscode is running" if ready else "Required video processing tools are unavailable.",
        "ffmpeg": ffmpeg, "ffprobe": ffprobe,
        "resumable_uploads": durable_media is not None,
    }), 200 if ready else 503


@app.post("/api/upload-tickets")
def create_upload_ticket():
    owner = request.headers.get("X-Owner-Key", "")
    if len(owner) < OWNER_KEY_MIN_LENGTH:
        return jsonify(error="Missing browser session key."), 400
    owner_hash = owner_key_hash(owner)
    now = time.monotonic()
    with lock:
        ip = request.remote_addr or "unknown"
        if not rate_allowed_locked(ip, now, attempts=ticket_attempts, limit=TICKET_RATE_LIMIT):
            return jsonify(error="Too many upload requests. Try again later."), 429
        for key in [key for key, (expiry, _) in upload_tickets.items() if expiry <= now]:
            del upload_tickets[key]
        pending_from_ip = sum(address == ip for _, address in upload_tickets.values())
        if pending_from_ip >= MAX_PENDING_TICKETS_PER_IP or len(upload_tickets) >= 1024 or sum(key[0] == owner_hash for key in upload_tickets) >= 16:
            return jsonify(error="Too many pending uploads. Try again later."), 429
        ticket = uuid.uuid4().hex
        upload_tickets[owner_hash, ticket] = (now + 3600, ip)
    return jsonify(ticket=ticket), 201


@app.delete("/api/upload-tickets/<ticket>")
def cancel_upload_ticket(ticket):
    owner = request.headers.get("X-Owner-Key", "")
    if len(owner) < OWNER_KEY_MIN_LENGTH:
        return jsonify(error="Missing browser session key."), 400
    owner_hash = owner_key_hash(owner)
    with lock:
        upload_tickets.pop((owner_hash, ticket), None)
        siblings = [job["id"] for job in jobs.values()
                    if job.get("group_id") == ticket and job.get("owner_hash") == owner_hash
                    and job["status"] in ("Queued", "Processing")]
    for job_id in siblings:
        cancel_job(job_id)
    return jsonify(message="Cancellation processed.")


@app.post("/api/upload-tickets/<ticket>")
def upload_with_ticket(ticket):
    owner = request.headers.get("X-Owner-Key", "")
    key = (owner_key_hash(owner), ticket)
    with lock:
        if upload_tickets.get(key, (0, None))[0] <= time.monotonic():
            return jsonify(error="Upload cancelled or expired."), 409
        if key in claimed_upload_tickets:
            return jsonify(error="Upload already in progress."), 409
        claimed_upload_tickets.add(key)
    try:
        return upload(ticket=ticket)
    finally:
        with lock:
            upload_tickets.pop(key, None)
            claimed_upload_tickets.discard(key)


def conversion_settings(form):
    preset = form.get("preset", "720p")
    selected_presets = [p for p in form.get("presets", "").split(",") if p]
    if not selected_presets:
        selected_presets = [preset]
    enhance = form.get("enhance", "false").lower() in ("1", "true", "yes", "on")
    operation = form.get("operation", "convert")
    compression = form.get("compression", "balanced")
    try:
        target_value = form.get("target_size_mb", "0") or "0"
        target_size_mb = Decimal(target_value)
        if not target_size_mb.is_finite():
            raise ValueError("Non-finite size")
    except (InvalidOperation, ValueError):
        raise JobError("Target size must be a valid number of megabytes.") from None
    if preset not in PRESETS or any(p not in PRESETS for p in selected_presets):
        raise JobError("Choose valid output quality presets.")
    if len(set(selected_presets)) != len(selected_presets):
        raise JobError("Duplicate output quality selections are not allowed.")
    if operation == "compress":
        selected_presets = [preset]
    if operation not in ("convert", "compress"):
        raise JobError("Choose a valid operation.")
    if operation == "compress" and compression not in ("light", "balanced", "strong", "target"):
        raise JobError("Choose a valid compression profile.")
    if operation == "compress" and compression == "target" and not (Decimal("0.03") <= target_size_mb <= MAX_UPLOAD_MB):
        raise JobError(f"Target size must be between 0.03 MB and {MAX_UPLOAD_MB} MB.")
    if operation != "compress" or compression != "target":
        target_size_mb = Decimal(0)
    return preset, selected_presets, enhance, operation, compression, target_size_mb


@app.post("/api/upload")
def upload(ticket=None, *, prepared_source=None, prepared_form=None, group_id=None):
    # Apply admission limits before Flask reads the multipart body.
    if not upload_rate_allowed(request.remote_addr or "unknown"):
        return jsonify(error="Too many uploads from this connection. Please wait 10 minutes before trying again."), 429
    with lock:
        active_count = sum(1 for job in jobs.values() if job["status"] in ("Queued", "Processing"))
    if active_count >= MAX_ACTIVE_JOBS:
        return jsonify(error="The conversion queue is full right now. Please wait for a job to finish and try again."), 429
    body_bytes = request.content_length if prepared_source is None else None
    if body_bytes is not None:
        if body_bytes > app.config["MAX_CONTENT_LENGTH"]:
            raise RequestEntityTooLarge()
        # Reserve room for both the multipart spool and the saved upload.
        with suppress(OSError):
            if shutil.disk_usage(UPLOADS).free < 2 * body_bytes + MIN_UPLOAD_DISK_HEADROOM:
                return jsonify(error="The server is low on temporary space. Please try again shortly."), 507
    form = prepared_form if prepared_form is not None else request.form
    video = request.files.get("video") if prepared_source is None else None
    filename = form.get("filename", "") if prepared_source is not None else (video.filename if video else "")
    owner_key = form.get("owner_key", "")
    if len(owner_key) < OWNER_KEY_MIN_LENGTH:
        return jsonify(error="Your browser session key is missing. Refresh the page and try again."), 400
    if not filename:
        return jsonify(error="Choose a video first."), 400
    try:
        preset, selected_presets, enhance, operation, compression, target_size_mb = conversion_settings(form)
    except JobError as error:
        return jsonify(error=str(error)), 400
    extension = Path(filename).suffix.lower()
    if extension not in ALLOWED:
        return jsonify(error="Only MP4, MOV and MKV files are supported."), 400
    if prepared_source is None:
        if video.stream.seek(0, os.SEEK_END) > MAX_UPLOAD_BYTES:
            raise RequestEntityTooLarge()
        video.stream.seek(0)
    elif prepared_source.stat().st_size > MAX_UPLOAD_BYTES:
        raise RequestEntityTooLarge()

    owner_hash = owner_key_hash(owner_key)
    if ticket and owner_key != request.headers.get("X-Owner-Key"):
        return jsonify(error="Browser session key mismatch."), 403
    upload_id = group_id or ticket or uuid.uuid4().hex[:10]
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)
    if len(safe_name) > 160:
        safe_name = Path(safe_name).stem[:150] + extension
    original_source = prepared_source if prepared_source is not None else UPLOADS / f"{uuid.uuid4().hex[:10]}_{safe_name}"
    if prepared_source is None:
        try:
            video.save(original_source)
        except OSError:
            original_source.unlink(missing_ok=True)
            return jsonify(error="The server could not store this upload (it may be out of disk space). Please try again later."), 507

    try:
        details = video_info(original_source)
    except FileNotFoundError:
        original_source.unlink(missing_ok=True)
        return jsonify(error="FFprobe not found. Install FFmpeg and add it to PATH."), 500
    except subprocess.TimeoutExpired:
        original_source.unlink(missing_ok=True)
        return jsonify(error="Video analysis timed out. Try a shorter or simpler video."), 400
    except Exception:
        app.logger.exception("Uploaded video failed FFprobe validation")
        original_source.unlink(missing_ok=True)
        return jsonify(error="The file could not be recognized as a valid video."), 400

    if details.get("duration_exact", details["duration"]) > MAX_VIDEO_DURATION_SECONDS:
        original_source.unlink(missing_ok=True)
        return jsonify(error=f"Videos longer than {MAX_VIDEO_DURATION_SECONDS // 60} minutes are not currently supported."), 400

    if operation == "compress":
        try:
            require_supported_compression_size(details)
        except JobError as error:
            original_source.unlink(missing_ok=True)
            return jsonify(error=str(error)), 422
    else:
        try:
            require_supported_conversion_size(details)
        except JobError as error:
            original_source.unlink(missing_ok=True)
            return jsonify(error=str(error)), 422

    if operation == "compress" and compression == "target":
        try:
            target_bitrates(target_limit_bytes(target_size_mb), details)
        except JobError as error:
            original_source.unlink(missing_ok=True)
            return jsonify(error=str(error)), 400

    if durable_media and prepared_source is None:
        try:
            durable_media.save_file(file_key("src", original_source), original_source)
        except JobStoreError:
            original_source.unlink(missing_ok=True)
            durable_delete("src", original_source)
            raise

    job_snapshots = []
    jobs_to_submit = []
    presets_to_process = selected_presets if operation == "convert" else [preset]
    source_size = round(original_source.stat().st_size / (1024 * 1024), 2)

    # Reserve capacity and create every sibling job in one critical section. This prevents
    # simultaneous uploads (or a multi-quality upload near the limit) from overfilling the queue.
    with lock:
        if group_id is not None and upload_cancelled_locked((owner_hash, group_id)):
            original_source.unlink(missing_ok=True)
            durable_delete("src", original_source)
            return jsonify(error="Upload cancelled."), 409
        if durable_media and len(jobs) + len(presets_to_process) > MAX_DURABLE_JOBS:
            original_source.unlink(missing_ok=True)
            if prepared_source is None:
                durable_delete("src", original_source)
            return jsonify(error="The staging library is full. Delete older jobs and try again."), 429
        if ticket is not None and upload_tickets.pop((owner_hash, ticket), (0, None))[0] <= time.monotonic():
            original_source.unlink(missing_ok=True)
            if prepared_source is None:
                durable_delete("src", original_source)
            return jsonify(error="Upload cancelled or expired."), 409
        active_jobs = [job for job in jobs.values() if job["status"] in ("Queued", "Processing")]
        if len(active_jobs) + len(presets_to_process) > MAX_ACTIVE_JOBS:
            original_source.unlink(missing_ok=True)
            if prepared_source is None:
                durable_delete("src", original_source)
            return jsonify(error="The conversion queue does not have enough room for all selected outputs. Wait for jobs to finish or select fewer qualities."), 429
        owner_active = sum(1 for job in active_jobs if hmac.compare_digest(job.get("owner_hash", ""), owner_hash))
        if owner_active + len(presets_to_process) > MAX_OWNER_ACTIVE_JOBS:
            original_source.unlink(missing_ok=True)
            if prepared_source is None:
                durable_delete("src", original_source)
            return jsonify(error=f"You can have at most {MAX_OWNER_ACTIVE_JOBS} active jobs at once. Wait for current jobs to finish or cancel one."), 429

        for selected_preset in presets_to_process:
            job_id = hashlib.sha256(f"{owner_hash}:{group_id}:{selected_preset}".encode()).hexdigest()[:10] if group_id else uuid.uuid4().hex[:10]
            source = original_source
            output_label = compression if operation == "compress" else selected_preset
            output = CONVERTED / f"{job_id}_{Path(safe_name).stem}_{output_label}.mp4"
            jobs[job_id] = {
                "id": job_id, "group_id": upload_id, "source_file": source.name,
                "filename": safe_name, "size": source_size,
                "preset": selected_preset, "operation": operation, "compression": compression if operation == "compress" else "",
                "target_size_mb": float(target_size_mb) if compression == "target" else 0,
                "status": "Queued", "progress": 0,
                "duration": details["duration"], "resolution": details["resolution"],
                "input_width": details.get("width", 0), "input_height": details.get("height", 0),
                "source_hdr": details.get("is_hdr", False),
                "enhance_requested": enhance, "enhancement_applied": False,
                "error": "", "output": "", "owner_hash": owner_hash
            }
            created[job_id] = time.time()
            jobs[job_id]["target_size_value"] = str(target_size_mb) if compression == "target" else "0"
            job_snapshots.append(job_snapshot_locked(jobs[job_id]))
            jobs_to_submit.append((job_id, source, output, selected_preset))
        source_refcounts[original_source.name] = len(jobs_to_submit)
        try:
            persist_jobs_locked([entry[0] for entry in jobs_to_submit])
        except JobStoreError:
            for job_id, *_ in jobs_to_submit:
                jobs.pop(job_id, None)
                created.pop(job_id, None)
            source_refcounts.pop(original_source.name, None)
            original_source.unlink(missing_ok=True)
            raise

    submitted = 0
    try:
        for job_id, source, output, selected_preset in jobs_to_submit:
            JOB_EXECUTOR.submit(run_job, job_id, source, output, selected_preset, enhance, operation,
                                compression, target_size_mb, source_info=details)
            submitted += 1
    except RuntimeError:
        # Workers already accepted by the executor release their own references.
        with lock:
            persist_jobs_locked(deleted=[snapshot["id"] for snapshot in job_snapshots])
            for snapshot in job_snapshots:
                jobs.pop(snapshot["id"], None)
                created.pop(snapshot["id"], None)
        for _ in range(len(jobs_to_submit) - submitted):
            release_source_reference(original_source)
        return jsonify(error="The processing service is restarting. Please try the upload again."), 503

    return jsonify({**job_snapshots[0], "jobs": job_snapshots}), 201



def chunk_identity(upload_id, extension):
    if not durable_media:
        return None, (jsonify(error="Resumable uploads are unavailable on this server."), 404)
    owner = request.headers.get("X-Owner-Key", "")
    if len(owner) < OWNER_KEY_MIN_LENGTH:
        return None, (jsonify(error="Missing browser session key."), 400)
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or "." + extension not in ALLOWED:
        return None, (jsonify(error="Invalid upload ID or format."), 400)
    owner_hash = owner_key_hash(owner)
    source = UPLOADS / f"chunk_{owner_hash}_{upload_id}.{extension}"
    return (owner, owner_hash, source, file_key("src", source)), None


def chunk_cache_path(source):
    return source.with_name(source.name + ".upload-cache")


def cache_uploaded_part(source, index, data):
    """Best-effort cache of Worker-acknowledged chunks, never the source of truth.

    Caller holds the job lock to exclude finalization/cancellation. A sparse
    local file permits out-of-order writes and can become the admitted source
    only after every part is verified against the durable manifest.
    """
    cache = chunk_cache_path(source)
    try:
        if shutil.disk_usage(cache.parent).free < MIN_UPLOAD_DISK_HEADROOM + len(data):
            return
        descriptor = os.open(cache, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, "r+b") as stream:
            stream.seek(index * PART_BYTES)
            stream.write(data)
    except OSError:
        # Durable storage has already acknowledged this exact checksum. A disk
        # shortage/cache failure must not turn a successful upload into a failure.
        app.logger.debug("Skipping optional upload cache write")


def discard_chunk_cache(source):
    with suppress(OSError):
        chunk_cache_path(source).unlink(missing_ok=True)


def upload_cancelled_locked(group):
    now = time.monotonic()
    for key, expiry in list(chunk_cancelled.items()):
        if expiry <= now:
            chunk_cancelled.pop(key, None)
    return group in chunk_cancelled


def mark_upload_cancelled_locked(group):
    upload_cancelled_locked(group)
    chunk_cancelled.pop(group, None)
    if len(chunk_cancelled) >= MAX_CANCELLED_UPLOADS:
        chunk_cancelled.pop(next(iter(chunk_cancelled)))
    chunk_cancelled[group] = time.monotonic() + UPLOAD_RATE_WINDOW_SECONDS


def chunk_jobs_locked(owner_hash, upload_id):
    return [job_snapshot_locked(job) for job in jobs.values()
            if job.get("group_id") == upload_id and hmac.compare_digest(job.get("owner_hash", ""), owner_hash)]


@app.post("/api/chunked-uploads/<upload_id>/<extension>")
def begin_chunked_upload(upload_id, extension):
    identity, error = chunk_identity(upload_id, extension)
    if error:
        return error
    owner, owner_hash, source, key = identity
    group = (owner_hash, upload_id)
    with lock:
        if upload_cancelled_locked(group):
            return jsonify(error="Upload cancelled. Start a new upload."), 409
        already = chunk_jobs_locked(owner_hash, upload_id)
        if already:
            return jsonify(jobs=already, admitted=True)
        if not rate_allowed_locked(request.remote_addr or "unknown", time.monotonic(), attempts=ticket_attempts, limit=TICKET_RATE_LIMIT):
            return jsonify(error="Too many upload requests. Try again later."), 429
    request.max_content_length = 16384
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Invalid upload metadata."), 400
    size = data.get("size")
    name = data.get("filename")
    fields = data.get("fields")
    if (type(size) is not int or not 0 < size <= MAX_UPLOAD_BYTES or
            not isinstance(name, str) or not 0 < len(name) <= 512 or Path(name).suffix.lower() != "." + extension or
            not isinstance(fields, dict)):
        return jsonify(error="Invalid upload size, filename or format."), 400
    accepted_fields = {"preset", "presets", "operation", "compression", "target_size_mb", "enhance"}
    if any(field not in accepted_fields or not isinstance(value, str) or len(value) > 80 for field, value in fields.items()):
        return jsonify(error="Invalid conversion settings."), 400
    try:
        conversion_settings(fields)
    except JobError as error:
        return jsonify(error=str(error)), 400
    metadata = {"owner_hash": owner_hash, "filename": name, "fields": dict(sorted(fields.items()))}
    info = durable_media.open_file(key, size, metadata)
    with lock:
        if upload_cancelled_locked(group):
            durable_media.delete_file(key)
            return jsonify(error="Upload cancelled. Start a new upload."), 409
    return jsonify(part_bytes=info["part_bytes"], parts=info["parts"], ready=info["ready"])


@app.put("/api/chunked-uploads/<upload_id>/<extension>/<int:index>")
def receive_chunk(upload_id, extension, index):
    identity, error = chunk_identity(upload_id, extension)
    if error:
        return error
    _, owner_hash, source, key = identity
    with lock:
        if upload_cancelled_locked((owner_hash, upload_id)):
            return jsonify(error="Upload cancelled. Start a new upload."), 409
    # The private Worker uses the owner-derived key and independently verifies
    # the exact part length against its reservation. Avoid another storage
    # round trip for every chunk.
    size = request.content_length
    sha = request.headers.get("X-Part-SHA256", "")
    if size is None or not 0 < size <= PART_BYTES or index >= (MAX_UPLOAD_BYTES + PART_BYTES - 1) // PART_BYTES or not re.fullmatch(r"[0-9a-f]{64}", sha):
        return jsonify(error="Invalid part length or checksum."), 400
    data = request.stream.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
        return jsonify(error="Part checksum mismatch."), 400
    durable_media.put_part(key, index, data, sha)
    with lock:
        group = (owner_hash, upload_id)
        if (not upload_cancelled_locked(group) and group not in chunk_finalizing
                and source.name not in source_refcounts and not chunk_jobs_locked(owner_hash, upload_id)):
            cache_uploaded_part(source, index, data)
    return jsonify(ok=True)


@app.post("/api/chunked-uploads/<upload_id>/<extension>/finish")
def finish_chunked_upload(upload_id, extension):
    identity, error = chunk_identity(upload_id, extension)
    if error:
        return error
    owner, owner_hash, source, key = identity
    group = (owner_hash, upload_id)
    with lock:
        if upload_cancelled_locked(group):
            return jsonify(error="Upload cancelled. Start a new upload."), 409
        already = chunk_jobs_locked(owner_hash, upload_id)
        if already:
            return jsonify({**already[0], "jobs": already}), 200
        if group in chunk_finalizing:
            return jsonify(error="The server is already admitting this upload. Try again shortly."), 409
        if len(chunk_finalizing) >= MAX_ACTIVE_JOBS:
            return jsonify(error="The staging server is busy. Try again shortly."), 429
        chunk_finalizing.add(group)
    try:
        info = durable_media.file_info(key)
        if not info or info["metadata"].get("owner_hash") != owner_hash:
            return jsonify(error="Upload not found."), 404
        if not info["ready"]:
            info = durable_media.complete(key)
        if not durable_media.restore(key, source, info=info, cache_path=chunk_cache_path(source)):
            return jsonify(error="The upload could not be restored."), 503
        metadata = info["metadata"]
        fields = {**metadata["fields"], "filename": metadata["filename"], "owner_key": owner}
        response = app.make_response(upload(prepared_source=source, prepared_form=fields, group_id=upload_id))
        # Terminal validation errors do not need to reserve storage until expiry.
        if response.status_code in (400, 413, 422):
            durable_delete("src", source)
        return response
    finally:
        with lock:
            discard_chunk_cache(source)
            chunk_finalizing.discard(group)
            if source.name not in source_refcounts:
                source.unlink(missing_ok=True)


@app.delete("/api/chunked-uploads/<upload_id>/<extension>")
def cancel_chunked_upload(upload_id, extension):
    identity, error = chunk_identity(upload_id, extension)
    if error:
        return error
    _, owner_hash, source, key = identity
    group = (owner_hash, upload_id)
    with lock:
        mark_upload_cancelled_locked(group)
        siblings = [job["id"] for job in chunk_jobs_locked(owner_hash, upload_id)
                    if job["status"] in ("Queued", "Processing")]
        if group not in chunk_finalizing:
            discard_chunk_cache(source)
        if source.name not in source_refcounts:
            durable_media.delete_file(key)
    for job_id in siblings:
        cancel_job(job_id)
    return jsonify(message="Cancellation processed.")


@app.get("/api/jobs")
def get_jobs():
    owner_key = request.headers.get("X-Owner-Key", "")
    if len(owner_key) < OWNER_KEY_MIN_LENGTH:
        return jsonify(error="A valid browser session key is required."), 401
    key_hash = owner_key_hash(owner_key)
    with lock:
        expire_retry_sources_locked(time.time())
        owned = [job_snapshot_locked(job) for job in jobs.values() if hmac.compare_digest(job.get("owner_hash", ""), key_hash)]
    return jsonify(owned)


@app.post("/api/jobs/<job_id>/retry")
def retry_job(job_id):
    owner_key = request.headers.get("X-Owner-Key", "")
    with lock:
        job = jobs.get(job_id)
        if not job or len(owner_key) < OWNER_KEY_MIN_LENGTH or not hmac.compare_digest(job.get("owner_hash", ""), owner_key_hash(owner_key)):
            return jsonify(error="This video was not found or you do not have permission to retry it."), 404
        now = time.time()
        expire_retry_sources_locked(now)
        retry = retry_sources.get(job_id)
        if job["status"] != "Failed" or not retry or job_id in deferred_finalizers:
            return jsonify(error="Retry is no longer available for this job. If needed, upload the original again."), 409
        if not source_available(retry.source):
            drop_retry_source_locked(job_id)
            return jsonify(error="The original upload is no longer available. Upload it again to retry."), 409
        if sum(job["status"] in ("Queued", "Processing") for job in jobs.values()) >= MAX_ACTIVE_JOBS:
            return jsonify(error="The conversion queue is full. Wait for a job to finish and retry again."), 429
        owner_hash = owner_key_hash(owner_key)
        if sum(1 for j in jobs.values() if j["status"] in ("Queued", "Processing") and hmac.compare_digest(j.get("owner_hash", ""), owner_hash)) >= MAX_OWNER_ACTIVE_JOBS:
            return jsonify(error="You have reached your active job limit. Wait for current jobs to finish before retrying."), 429
        if not rate_allowed_locked(request.remote_addr or "unknown", time.monotonic()):
            return jsonify(error="Too many requests from this connection. Please wait before retrying."), 429

        previous = dict(job)
        previous_created = created.get(job_id, now)
        retry_sources.pop(job_id)
        job.update(status="Queued", progress=job.get("checkpoint_progress", 0), error="", output="", enhancement_applied=False, retry_used=True)
        for field in ("encoder", "encoder_fallback", "notice", "output_size", "size_change_percent"):
            job.pop(field, None)
        created[job_id] = now
        try:
            persist_jobs_locked([job_id])
            JOB_EXECUTOR.submit(run_job, job_id, retry.source, retry.output, *retry.args, allow_retry=False)
        except (JobStoreError, RuntimeError) as error:
            job.clear()
            job.update(previous)
            created[job_id] = previous_created
            retry_sources[job_id] = retry
            if not isinstance(error, JobStoreError):
                persist_jobs_locked([job_id])
            return jsonify(error="The video processor is restarting. Try again shortly."), 503
        snapshot = job_snapshot_locked(job)
    return jsonify(snapshot), 202


@app.post("/api/jobs/<job_id>/cancel")
def cancel_job(job_id):
    owner_key = request.headers.get("X-Owner-Key", "")
    with lock:
        job = jobs.get(job_id)
        if not job or len(owner_key) < OWNER_KEY_MIN_LENGTH or not hmac.compare_digest(job.get("owner_hash", ""), owner_key_hash(owner_key)):
            return jsonify(error="This video was not found or you do not have permission to cancel it."), 404
        if job["status"] not in ("Queued", "Processing"):
            return jsonify(error="This job is no longer active."), 409
        process = active_processes.get(job_id)
        previous_status, previous_progress = job["status"], job.get("progress", 0)
        job["status"] = "Cancelled"
        job["progress"] = 0
        try:
            persist_jobs_locked([job_id])
        except JobStoreError:
            job.update(status=previous_status, progress=previous_progress)
            raise
    if process:
        if process.poll() is None:
            with suppress(OSError):
                process.terminate()

            def force_stop():
                if process.poll() is None:
                    with suppress(OSError):
                        process.kill()

            timer = threading.Timer(5.0, force_stop)
            timer.daemon = True
            timer.start()
    else:
        for path in CONVERTED.glob(f"{job_id}_*"):
            path.unlink(missing_ok=True)
    return jsonify(message="Job cancelled.", id=job_id)


@app.delete("/api/jobs/<job_id>")
def delete_job(job_id):
    """Delete a queued or finished job and its source/output files."""
    with lock:
        job = jobs.get(job_id)
        owner_key = request.headers.get("X-Owner-Key", "")
        if not job or len(owner_key) < OWNER_KEY_MIN_LENGTH or not hmac.compare_digest(job.get("owner_hash", ""), owner_key_hash(owner_key)):
            return jsonify(error="This video was not found or you do not have permission to delete it."), 404
        if job["status"] == "Processing":
            return jsonify(error="This video is currently processing. Wait until it finishes before deleting it."), 409

        # A queued worker checks this record after acquiring its semaphore slot.
        persist_jobs_locked(deleted=[job_id])
        jobs.pop(job_id, None)
        created.pop(job_id, None)
        drop_retry_source_locked(job_id, persist=False)
        output_name = job.get("output", "")
        worker_has_output = job_id in active_processes

    # The worker owns the source reference until it exits, even if this record is deleted.
    if output_name:
        output_path = CONVERTED / Path(output_name).name
        output_path.unlink(missing_ok=True)
        durable_delete("out", output_path)
    if not worker_has_output:
        for path in CONVERTED.glob(f"{job_id}_*"):
            if path.is_file():
                path.unlink(missing_ok=True)

    return jsonify(message="Video deleted successfully.", id=job_id)


@app.post("/api/jobs/<job_id>/media-token")
def issue_media_token(job_id):
    job = owned_job(job_id, request.headers.get("X-Owner-Key", ""))
    if not job or job["status"] != "Done":
        return jsonify(error="This converted video is not ready."), 404
    token, expires = create_media_token(job_id)
    return jsonify(token=token, expires=expires)


@app.get("/api/preview/<job_id>")
def preview(job_id):
    return download(job_id, as_attachment=False)


@app.get("/api/download/<job_id>")
def download(job_id, as_attachment=True):
    owner_key = request.headers.get("X-Owner-Key", "")
    token = request.args.get("token", "")
    job = owned_job(job_id, owner_key)
    if not job and token and verify_media_token(job_id, token):
        with lock:
            record = jobs.get(job_id)
            job = dict(record) if record else None
    if not job or job["status"] != "Done":
        return jsonify(error="This converted video is not ready."), 404
    path = CONVERTED / job["output"]
    if not path.exists():
        if not durable_media or not durable_media.restore(file_key("out", path), path):
            return jsonify(error="This converted video is no longer on the server. Please convert it again."), 404
        with lock:
            if job_id not in jobs or jobs[job_id]["status"] != "Done":
                path.unlink(missing_ok=True)
                return jsonify(error="This converted video is not ready."), 404
    base_name = Path(job.get("filename") or "video").stem or "video"
    suffix = "compressed" if job.get("operation") == "compress" else (job.get("preset") or "converted")
    return send_file(
        path,
        as_attachment=as_attachment,
        download_name=f"{base_name}-{suffix}.mp4",
        conditional=True,
    )


@app.errorhandler(413)
def too_large(_error):
    return jsonify(error=f"File is larger than the {MAX_UPLOAD_MB} MB limit."), 413


# Every error leaves the API as JSON, never as an HTML page, so the frontend can always read it.
ERROR_TEXT = {
    404: "This endpoint was not found.",
    405: "This method is not allowed for this endpoint.",
}


@app.errorhandler(StorageError)
def private_storage_error(error):
    status = error.status if error.status in (400, 404, 409, 507) else 503
    return jsonify(error=str(error)), status


@app.errorhandler(JobStoreError)
def job_storage_error(error):
    app.logger.error("Job storage unavailable", exc_info=error)
    return jsonify(error="Job storage is temporarily unavailable. Please try again shortly."), 503


@app.errorhandler(HTTPException)
def http_error(error):
    return jsonify(error=ERROR_TEXT.get(error.code) or error.description or error.name), error.code


@app.errorhandler(Exception)
def unexpected_error(error):
    app.logger.exception("Unhandled error")
    return jsonify(error="Something went wrong on the server. Please try again."), 500


recover_jobs()
threading.Thread(target=cleanup_loop, daemon=True).start()

if __name__ == "__main__":
    debug = os.environ.get("FLASK_DEBUG") == "1"
    app.run(host="127.0.0.1", port=8000, debug=debug, use_reloader=debug and state_store is None)
