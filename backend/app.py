import os
import re
import hashlib
import hmac
import time
import uuid
import shutil
import mimetypes
import threading
import subprocess
from concurrent.futures import ThreadPoolExecutor
from collections import deque, defaultdict
from pathlib import Path
from flask import Flask, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from google.auth import exceptions as google_auth_errors
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token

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
#                       jobs after that many hours, and delete each source upload once converted.
SERVE_FRONTEND = os.environ.get("SERVE_FRONTEND", "1") != "0"
MAX_CONCURRENT_JOBS = max(1, env_number("MAX_CONCURRENT_JOBS", 2))
MAX_ACTIVE_JOBS = max(MAX_CONCURRENT_JOBS, env_number("MAX_ACTIVE_JOBS", 20))
JOB_EXECUTOR = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_JOBS, thread_name_prefix="transcode")
CLEANUP_AFTER_HOURS = env_number("CLEANUP_AFTER_HOURS", 0, float)

# Windows can map these to the wrong type in its registry, which makes browsers
# refuse JavaScript modules and fonts. Set them explicitly.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("image/svg+xml", ".svg")

app = Flask(__name__)
if os.environ.get("TRUST_PROXY", "0") == "1":
    # Render's proxy sets the forwarded headers; trust one hop only in hosted deployment.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
FREE_MAX_FILE_BYTES = 500 * 1024 * 1024
# Leave bounded space for multipart metadata; the file has its own exact limit.
app.config["MAX_CONTENT_LENGTH"] = FREE_MAX_FILE_BYTES + 1024 * 1024
GOOGLE_CLIENT_ID = os.environ.get("LARGE_UPLOAD_PREVIEW_GOOGLE_CLIENT_ID", "").strip()

jobs = {}
created = {}  # job id -> time the job was created, used only for cleanup
active_processes = {}
source_refcounts = {}  # source filename -> number of submitted output workers still owning it
lock = threading.Lock()


class JobCancelled(Exception):
    """Internal signal: the job was cancelled or removed before it could finish."""


class JobError(Exception):
    """An expected processing error with a safe message for the user."""


CANCELLED = -999
upload_attempts = defaultdict(deque)
OWNER_KEY_MIN_LENGTH = 48
UPLOAD_RATE_LIMIT = 4
UPLOAD_RATE_WINDOW_SECONDS = 600
STRICT_MAX_DURATION_SECONDS = 300
MAX_VIDEO_DURATION_SECONDS = env_number("MAX_VIDEO_DURATION_SECONDS", 60 * 60)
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
LOCAL_ORIGINS = [
    "https://mediatranscode.vercel.app",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
]
CORS_METHODS = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
_configured = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
ALLOW_ANY_ORIGIN = "*" in _configured
ALLOWED_ORIGINS = [
    re.compile(re.escape(o.rstrip("/")).replace(r"\*", "[A-Za-z0-9-]+"), re.IGNORECASE)
    for o in LOCAL_ORIGINS + [o for o in _configured if o != "*"]
]


def origin_allowed(origin):
    return ALLOW_ANY_ORIGIN or any(p.fullmatch(origin) for p in ALLOWED_ORIGINS)


def owner_key_hash(owner_key):
    return hashlib.sha256(owner_key.encode("utf-8")).hexdigest()


def owned_job(job_id, owner_key):
    if not owner_key or len(owner_key) < OWNER_KEY_MIN_LENGTH:
        return None
    with lock:
        job = jobs.get(job_id)
        if job and hmac.compare_digest(job.get("owner_hash", ""), owner_key_hash(owner_key)):
            return dict(job)
    return None


def upload_rate_allowed(ip):
    now = time.time()
    with lock:
        history = upload_attempts[ip]
        while history and now - history[0] > UPLOAD_RATE_WINDOW_SECONDS:
            history.popleft()
        for stale_ip in [ip_key for ip_key, events in upload_attempts.items() if not events or now - events[-1] > UPLOAD_RATE_WINDOW_SECONDS]:
            if stale_ip != ip:
                upload_attempts.pop(stale_ip, None)
        if len(history) >= UPLOAD_RATE_LIMIT:
            return False
        history.append(now)
        return True


@app.before_request
def handle_cors_preflight():
    # Handle browser preflight before any route-level or future auth checks.
    if request.method == "OPTIONS":
        origin = request.headers.get("Origin")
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
        "format=duration:stream=codec_type,width,height,color_transfer:stream_side_data=rotation:stream_tags=rotate", "-of", "json", str(path)
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=True, timeout=30)
    import json
    data = json.loads(result.stdout)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video" and s.get("width")), {})
    duration = float(data.get("format", {}).get("duration", 0))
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
    if not video or duration <= 0 or width < 2 or height < 2:
        raise JobError("The uploaded file does not appear to contain a valid video stream.")
    color_transfer = str(video.get("color_transfer", "")).lower()
    is_hdr = color_transfer in ("smpte2084", "arib-std-b67")
    return {
        "duration": round(duration, 1),
        "duration_exact": duration,
        "has_audio": any(s.get("codec_type") == "audio" for s in data.get("streams", [])),
        "width": width,
        "height": height,
        "rotation": rotation,
        "is_hdr": is_hdr,
        "resolution": f'{width or "?"} × {height or "?"}'
    }


def ffmpeg_has_filters(*filter_names):
    """Return whether this FFmpeg build provides every requested video filter."""
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-filters"],
        capture_output=True, text=True, check=True
    )
    available = set()
    for line in (result.stdout + "\\n" + result.stderr).splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 3:
            available.add(parts[1])
    return all(name in available for name in filter_names)


def enhanced_output_size(width, height, preset):
    """Fit the source inside the preset canvas without stretching portrait footage."""
    max_width, max_height = PRESET_BOXES[preset]
    factor = min(max_width / width, max_height / height)
    out_width = max(2, int(width * factor) // 2 * 2)
    out_height = max(2, int(height * factor) // 2 * 2)
    return out_width, out_height, factor


def is_cancelled(job_id):
    with lock:
        job = jobs.get(job_id)
        return not job or job.get("status") != "Processing"


def release_source_reference(source):
    """Release one worker's ownership; only the last worker removes the shared upload."""
    should_delete = False
    with lock:
        remaining = source_refcounts.get(source.name, 0)
        if remaining <= 1:
            source_refcounts.pop(source.name, None)
            should_delete = True
        else:
            source_refcounts[source.name] = remaining - 1
    if should_delete:
        source.unlink(missing_ok=True)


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
    allowed_difference = max(2, 0.05 * source_info["duration"])
    if abs(result["duration"] - source_info["duration"]) > allowed_difference:
        return "duration mismatch"
    return None


def run_ffmpeg(command, job_id, total_duration):
    """Run FFmpeg while forwarding progress into the in-memory job record."""
    notes = deque(maxlen=8)
    # Starting and registering the process under the same lock closes the gap where
    # cancellation could happen after the check but before active_processes is updated.
    with lock:
        job = jobs.get(job_id)
        if not job or job.get("status") != "Processing":
            return CANCELLED, notes
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1
        )
        active_processes[job_id] = process
    timeout_seconds = max(180, total_duration / 1_000_000 * 2 + 120)
    timed_out = threading.Event()
    def kill_if_timed_out():
        if process.poll() is None:
            timed_out.set()
            process.kill()
    timer = threading.Timer(timeout_seconds, kill_if_timed_out)
    timer.daemon = True
    timer.start()
    try:
        for line in process.stdout:
            if line.startswith("out_time_ms="):
                try:
                    current = int(line.split("=", 1)[1])
                    progress = min(99, int(current / max(total_duration, 1) * 100))
                    with lock:
                        if job_id in jobs:
                            jobs[job_id]["progress"] = max(jobs[job_id]["progress"], progress)
                except ValueError:
                    pass
            elif line.strip() and not re.match(r"^[a-z_0-9]+=", line):
                notes.append(line.strip())
        code = process.wait()
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdout:
            process.stdout.close()
        with lock:
            active_processes.pop(job_id, None)
    if timed_out.is_set():
        notes.append("FFmpeg exceeded its processing time limit.")
    return code, notes


def strict_video_bitrate(cap_bytes, duration, has_audio):
    # Reserve space for the MP4 container and encoder variability before picking a rate.
    usable_bytes = int(cap_bytes * 0.97) - 24_576
    if duration <= 0:
        raise JobError("Could not determine the video's duration.")
    bitrate = int(usable_bytes * 8 / duration) - (128_000 if has_audio else 0)
    if bitrate < 102_000:
        raise JobError("That size is too small for this video's duration. Choose a larger limit.")
    return bitrate


def convert(job_id, source, output, preset, enhance=False, operation="convert", compression="balanced", target_size_mb=0):
    source, output = Path(source), Path(output)
    try:
        if is_cancelled(job_id):
            raise JobCancelled()
        source_size_bytes = source.stat().st_size
        info = video_info(source)
        if is_cancelled(job_id):
            raise JobCancelled()
        video_filters = PRESETS[preset][1] if operation == "convert" else None
        enhancement_applied = False
        compression_settings = {"light": ("24", "veryfast"), "balanced": ("28", "veryfast"), "strong": ("32", "veryfast")}
        target_video_bitrate = None
        strict_cap_bytes = None
        if operation == "compress":
            if compression in compression_settings:
                crf, encode_preset = compression_settings[compression]
            elif compression == "strict":
                if not (1 <= target_size_mb <= 500):
                    raise JobError("Choose a strict limit between 1 MB and 500 MB.")
                duration = info["duration_exact"]
                if duration > STRICT_MAX_DURATION_SECONDS:
                    raise JobError("The strict-size preview supports videos up to 5 minutes.")
                strict_cap_bytes = int(target_size_mb * 1024 * 1024)
                target_video_bitrate = strict_video_bitrate(strict_cap_bytes, duration, info["has_audio"])
                crf, encode_preset = None, "medium"
            elif compression == "target":
                if not target_size_mb or target_size_mb <= 0:
                    raise JobError("Enter a target file size greater than zero.")
                if info["duration"] <= 0:
                    raise JobError("Could not read video duration to calculate target-size compression.")
                total_bitrate = int(target_size_mb * 1024 * 1024 * 8 / info["duration"])
                if total_bitrate < 230_000:
                    raise JobError("The target size is too small for this video duration. Choose a larger target size.")
                target_video_bitrate = total_bitrate - 128_000
                crf, encode_preset = None, "veryfast"
            else:
                raise JobError("Choose a valid compression mode.")
        else:
            crf, encode_preset = "18", "veryfast"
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
            "-protocol_whitelist", "file", "-f", input_demuxer(source), "-i", str(source)
        ]
        if operation == "compress":
            video_filters = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        if video_filters:
            command_prefix += ["-vf", video_filters]
        command_prefix += ["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
        command_prefix += ["-c:a", "aac", "-b:a", "128k" if operation == "compress" else "192k"]
        command_suffix = [
            "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", str(output)
        ]
        total = info["duration"] * 1_000_000

        # Native Windows builds may have Intel Quick Sync. Try it first, but always
        # retry with the portable CPU encoder if the driver/device is unavailable.
        encoder_attempts = []
        if operation == "compress":
            if target_video_bitrate:
                def capped_rate_args(rate):
                    return ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", encode_preset,
                            "-b:v", str(rate), "-maxrate", str(int(rate * 1.25)), "-bufsize", str(rate * 2)]
                encoder_args = capped_rate_args(target_video_bitrate)
                if strict_cap_bytes is not None:
                    encoder_args += ["-threads", "2"]
            else:
                encoder_args = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", encode_preset, "-crf", crf]
            encoder_attempts.append(("libx264", encoder_args))
        else:
            if os.name == "nt":
                encoder_attempts.append(("h264_qsv", ["-c:v", "h264_qsv", "-global_quality", "20"]))
            encoder_attempts.append(("libx264", ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "18"]))

        last_notes = deque(maxlen=8)
        for index, (encoder_name, encoder_args) in enumerate(encoder_attempts):
            if is_cancelled(job_id):
                raise JobCancelled()
            output.unlink(missing_ok=True)
            command = command_prefix + encoder_args + command_suffix
            # Keep progress arguments after the encoder options and before the output path.
            code, notes = run_ffmpeg(command, job_id, total)
            last_notes = notes
            if is_cancelled(job_id) or code == CANCELLED:
                raise JobCancelled()
            if code == 0:
                with lock:
                    jobs[job_id]["encoder"] = encoder_name
                break
            if "FFmpeg exceeded its processing time limit." in notes:
                raise JobError("Video processing took too long and was stopped. Try a shorter video or lower output quality.")
            app.logger.warning(
                "FFmpeg %s attempt failed for job %s (exit %s): %s",
                encoder_name, job_id, code, " | ".join(notes)
            )
            if index == len(encoder_attempts) - 1:
                raise JobError("FFmpeg could not convert this video. Please try a different file or output quality.")
            with lock:
                jobs[job_id]["progress"] = 0
                jobs[job_id]["encoder_fallback"] = True

        if strict_cap_bytes is not None and output.is_file() and output.stat().st_size > strict_cap_bytes:
            # Only one retry. Prefer a clear failure over returning an oversized "success".
            video_bitrate = min(
                int(target_video_bitrate * 0.92),
                int(target_video_bitrate * strict_cap_bytes * 0.94 / output.stat().st_size),
            )
            if video_bitrate < 102_000:
                raise JobError("Could not fit this video under the limit. Choose a larger limit.")
            if is_cancelled(job_id):
                raise JobCancelled()
            output.unlink(missing_ok=True)
            code, _ = run_ffmpeg(command_prefix + capped_rate_args(video_bitrate)
                                 + ["-threads", "2"] + command_suffix, job_id, total)
            if code == CANCELLED or is_cancelled(job_id):
                raise JobCancelled()
            if code != 0 or not output.is_file() or output.stat().st_size > strict_cap_bytes:
                raise JobError("Could not fit this video under the limit. Choose a larger limit.")

        validation_error = validate_output(output, info)
        if validation_error:
            app.logger.warning("Output validation failed for job %s: %s", job_id, validation_error)
            raise JobError("The converted file was incomplete. Please try again.")
        output_size_bytes = output.stat().st_size
        if strict_cap_bytes is not None and output_size_bytes > strict_cap_bytes:
            raise JobError("Could not fit this video under the limit. Choose a larger limit.")
        output_size_mb = round(output_size_bytes / (1024 * 1024), 2)
        with lock:
            job = jobs.get(job_id)
            if not job or job.get("status") != "Processing":
                raise JobCancelled()
            size_change_percent = round((1 - output_size_bytes / source_size_bytes) * 100, 1)
            job.update(status="Done", progress=100, output=output.name,
                       output_size=output_size_mb, size_change_percent=size_change_percent)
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
    except Exception:
        app.logger.exception("Video processing failed for job %s", job_id)
        output.unlink(missing_ok=True)
        with lock:
            if job_id in jobs and jobs[job_id].get("status") == "Processing":
                jobs[job_id].update(status="Failed", error="Conversion failed. Please try a different file.")


def run_job(job_id, source, output, preset, enhance=False, operation="convert", compression="balanced", target_size_mb=0):
    try:
        # Waits for a free slot (the job shows as "Queued" meanwhile), then converts.
        with slots:
            with lock:
                job = jobs.get(job_id)
                if not job or job.get("status") == "Cancelled":
                    return
                job["status"] = "Processing"
            convert(job_id, source, output, preset, enhance, operation, compression, target_size_mb)
    finally:
        with lock:
            current = jobs.get(job_id)
            finished = current and current.get("status") == "Done"
        if not finished:
            output.unlink(missing_ok=True)
        # A deleted queued job still reaches this finally block and releases its reservation.
        release_source_reference(source)


def purge_old_files():
    """Delete finished jobs and files older than CLEANUP_AFTER_HOURS (never running jobs)."""
    cutoff = time.time() - CLEANUP_AFTER_HOURS * 3600
    with lock:
        active = {i for i, j in jobs.items() if j["status"] in ("Queued", "Processing")}
        active_groups = {jobs[i].get("group_id", i) for i in active}
        active_sources = set(source_refcounts)
        for job_id in [i for i in jobs if i not in active and created.get(i, 0) < cutoff]:
            jobs.pop(job_id, None)
            created.pop(job_id, None)
    for folder in (UPLOADS, CONVERTED):
        for path in folder.iterdir():
            try:
                busy = path.name in active_sources or any(path.name.startswith(f"{i}_") for i in active) or any(
                    path.name.startswith(f"{group_id}_") for group_id in active_groups
                )
                if path.is_file() and not busy and path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                pass


def cleanup_loop():
    while True:
        time.sleep(600)
        try:
            purge_old_files()
        except Exception:
            app.logger.exception("Cleanup failed")


if CLEANUP_AFTER_HOURS:
    threading.Thread(target=cleanup_loop, daemon=True).start()


if SERVE_FRONTEND:
    @app.get("/")
    def home():
        return send_from_directory(FRONTEND, "index.html")


    @app.get("/assets/<path:name>")
    def assets(name):
        return send_from_directory(FRONTEND, name)


    @app.get("/compress-video-to-size.html")
    def compression_guide():
        return send_from_directory(FRONTEND, "compress-video-to-size.html")

    @app.get("/privacy.html")
    @app.get("/terms.html")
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
    return jsonify({
        "status": "ok", "message": "MediaTranscode is running",
        "ffmpeg": shutil.which("ffmpeg") is not None, "ffprobe": shutil.which("ffprobe") is not None,
    })


@app.get("/api/upload-policy")
def upload_policy():
    return jsonify(
        free_max_file_bytes=FREE_MAX_FILE_BYTES,
        large_uploads_available=False,
        preview_google_client_id=GOOGLE_CLIENT_ID or None,
    )


def google_transport(url, method="GET", body=None, headers=None, **_kwargs):
    return GoogleRequest()(url, method=method, body=body, headers=headers, timeout=5)


@app.post("/api/large-uploads/sign-in")
def large_upload_sign_in():
    # This preview verifies identity only. It grants no entitlement and accepts no file.
    if not GOOGLE_CLIENT_ID:
        return jsonify(error="Large-upload sign-in is not available."), 503
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 8192 or any(c.isspace() for c in token):
        return jsonify(error="Sign in to continue."), 401
    if not upload_rate_allowed(request.remote_addr or "unknown"):
        return jsonify(error="Too many attempts. Try again in a few minutes."), 429
    try:
        claims = id_token.verify_oauth2_token(token, google_transport, GOOGLE_CLIENT_ID)
        if not claims.get("sub"):
            return jsonify(error="Could not verify sign-in. Try again."), 401
    except google_auth_errors.TransportError:
        return jsonify(error="Google sign-in is temporarily unavailable."), 503
    except (ValueError, google_auth_errors.GoogleAuthError):
        return jsonify(error="Could not verify sign-in. Try again."), 401
    return jsonify(signed_in=True, large_uploads_available=False)


@app.post("/api/upload")
def upload():
    # Apply admission limits before Flask reads the multipart body.
    if not upload_rate_allowed(request.remote_addr or "unknown"):
        return jsonify(error="Too many uploads from this connection. Please wait 10 minutes before trying again."), 429
    with lock:
        active_count = sum(1 for job in jobs.values() if job["status"] in ("Queued", "Processing"))
    if active_count >= MAX_ACTIVE_JOBS:
        return jsonify(error="The conversion queue is full right now. Please wait for a job to finish and try again."), 429
    video = request.files.get("video")
    preset = request.form.get("preset", "720p")
    selected_presets = [p for p in request.form.get("presets", "").split(",") if p]
    if not selected_presets:
        selected_presets = [preset]
    enhance = request.form.get("enhance", "false").lower() in ("1", "true", "yes", "on")
    operation = request.form.get("operation", "convert")
    compression = request.form.get("compression", "balanced")
    try:
        target_size_mb = float(request.form.get("target_size_mb", "0") or 0)
    except ValueError:
        return jsonify(error="Target size must be a valid number of megabytes."), 400
    owner_key = request.form.get("owner_key", "")
    if len(owner_key) < OWNER_KEY_MIN_LENGTH:
        return jsonify(error="Your browser session key is missing. Refresh the page and try again."), 400
    if not video or not video.filename:
        return jsonify(error="Choose a video first."), 400
    video.stream.seek(0, os.SEEK_END)
    file_bytes = video.stream.tell()
    video.stream.seek(0)
    if file_bytes > FREE_MAX_FILE_BYTES:
        return too_large(None)
    if preset not in PRESETS or any(p not in PRESETS for p in selected_presets):
        return jsonify(error="Choose valid output quality presets."), 400
    if len(set(selected_presets)) != len(selected_presets):
        return jsonify(error="Duplicate output quality selections are not allowed."), 400
    if operation == "compress":
        selected_presets = [preset]
    if operation not in ("convert", "compress"):
        return jsonify(error="Choose a valid operation."), 400
    if operation == "compress" and compression not in ("light", "balanced", "strong", "target", "strict"):
        return jsonify(error="Choose a valid compression profile."), 400
    if operation == "compress" and compression in ("target", "strict") and not (1 <= target_size_mb <= 500):
        return jsonify(error="Target size must be between 1 MB and 500 MB."), 400
    extension = Path(video.filename).suffix.lower()
    if extension not in ALLOWED:
        return jsonify(error="Only MP4, MOV and MKV files are supported."), 400

    upload_id = uuid.uuid4().hex[:10]
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(video.filename).name)
    original_source = UPLOADS / f"{upload_id}_{safe_name}"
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

    if details["duration"] > MAX_VIDEO_DURATION_SECONDS:
        original_source.unlink(missing_ok=True)
        return jsonify(error=f"Videos longer than {MAX_VIDEO_DURATION_SECONDS // 3600} hours are not currently supported."), 400

    if operation == "compress" and compression == "target" and details.get("duration", 0) > 0:
        estimated_total_bitrate = int(target_size_mb * 1024 * 1024 * 8 / details["duration"])
        if estimated_total_bitrate < 230_000:
            original_source.unlink(missing_ok=True)
            return jsonify(error="That target size is too small for this video's duration. Choose a larger target size."), 400

    if operation == "compress" and compression == "strict":
        try:
            if details["duration_exact"] > STRICT_MAX_DURATION_SECONDS:
                raise JobError("The strict-size preview supports videos up to 5 minutes.")
            strict_video_bitrate(int(target_size_mb * 1024 * 1024), details["duration_exact"], details["has_audio"])
        except JobError as error:
            original_source.unlink(missing_ok=True)
            return jsonify(error=str(error)), 400

    job_snapshots = []
    jobs_to_submit = []
    presets_to_process = selected_presets if operation == "convert" else [preset]
    source_size = round(original_source.stat().st_size / (1024 * 1024), 2)

    # Reserve capacity and create every sibling job in one critical section. This prevents
    # simultaneous uploads (or a multi-quality upload near the limit) from overfilling the queue.
    with lock:
        active_count = sum(1 for job in jobs.values() if job["status"] in ("Queued", "Processing"))
        if active_count + len(presets_to_process) > MAX_ACTIVE_JOBS:
            original_source.unlink(missing_ok=True)
            return jsonify(error="The conversion queue does not have enough room for all selected outputs. Wait for jobs to finish or select fewer qualities."), 429

        for selected_preset in presets_to_process:
            job_id = uuid.uuid4().hex[:10]
            source = original_source
            output_label = compression if operation == "compress" else selected_preset
            output = CONVERTED / f"{job_id}_{Path(safe_name).stem}_{output_label}.mp4"
            jobs[job_id] = {
                "id": job_id, "group_id": upload_id, "source_file": source.name,
                "filename": safe_name, "size": source_size,
                "preset": selected_preset, "operation": operation, "compression": compression if operation == "compress" else "",
                "target_size_mb": target_size_mb if compression in ("target", "strict") else 0,
                "status": "Queued", "progress": 0,
                "duration": details["duration"], "resolution": details["resolution"],
                "input_width": details.get("width", 0), "input_height": details.get("height", 0),
                "source_hdr": details.get("is_hdr", False),
                "enhance_requested": enhance, "enhancement_applied": False,
                "error": "", "output": "", "owner_hash": owner_key_hash(owner_key)
            }
            created[job_id] = time.time()
            snapshot = dict(jobs[job_id])
            snapshot.pop("owner_hash", None)
            job_snapshots.append(snapshot)
            jobs_to_submit.append((job_id, source, output, selected_preset))
        source_refcounts[original_source.name] = len(jobs_to_submit)

    submitted = 0
    try:
        for job_id, source, output, selected_preset in jobs_to_submit:
            JOB_EXECUTOR.submit(run_job, job_id, source, output, selected_preset, enhance, operation, compression, target_size_mb)
            submitted += 1
    except RuntimeError:
        # Workers already accepted by the executor release their own references.
        with lock:
            for snapshot in job_snapshots:
                jobs.pop(snapshot["id"], None)
                created.pop(snapshot["id"], None)
        for _ in range(len(jobs_to_submit) - submitted):
            release_source_reference(original_source)
        return jsonify(error="The processing service is restarting. Please try the upload again."), 503

    return jsonify({**job_snapshots[0], "jobs": job_snapshots}), 201


@app.get("/api/jobs")
def get_jobs():
    owner_key = request.headers.get("X-Owner-Key", "")
    if len(owner_key) < OWNER_KEY_MIN_LENGTH:
        return jsonify(error="A valid browser session key is required."), 401
    key_hash = owner_key_hash(owner_key)
    with lock:
        owned = [dict(job) for job in jobs.values() if hmac.compare_digest(job.get("owner_hash", ""), key_hash)]
    for job in owned:
        job.pop("owner_hash", None)
    return jsonify(owned)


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
        job["status"] = "Cancelled"
        job["progress"] = 0
    if process and process.poll() is None:
        process.terminate()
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
        jobs.pop(job_id, None)
        created.pop(job_id, None)
        output_name = job.get("output", "")

    # The worker owns the source reference until it exits, even if this record is deleted.
    if output_name:
        (CONVERTED / Path(output_name).name).unlink(missing_ok=True)
    for path in CONVERTED.glob(f"{job_id}_*"):
        if path.is_file():
            path.unlink(missing_ok=True)

    return jsonify(message="Video deleted successfully.", id=job_id)


@app.get("/api/download/<job_id>")
def download(job_id):
    job = owned_job(job_id, request.headers.get("X-Owner-Key", ""))
    if not job or job["status"] != "Done":
        return jsonify(error="This converted video is not ready."), 404
    path = CONVERTED / job["output"]
    if not path.exists():
        return jsonify(error="This converted video is no longer on the server. Please convert it again."), 404
    return send_file(path, as_attachment=True)


@app.errorhandler(413)
def too_large(_error):
    return jsonify(
        error="Free uploads are limited to 500 MB. Larger uploads are not available yet.",
        code="file_too_large",
    ), 413


# Every error leaves the API as JSON, never as an HTML page, so the frontend can always read it.
ERROR_TEXT = {
    404: "This endpoint was not found.",
    405: "This method is not allowed for this endpoint.",
}


@app.errorhandler(HTTPException)
def http_error(error):
    return jsonify(error=ERROR_TEXT.get(error.code) or error.description or error.name), error.code


@app.errorhandler(Exception)
def unexpected_error(error):
    app.logger.exception("Unhandled error")
    return jsonify(error="Something went wrong on the server. Please try again."), 500


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, debug=True)
