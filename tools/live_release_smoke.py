"""Manual live deployment smoke test. Secrets are never printed."""

import json
import os
import re
import sys
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


FRONTEND = os.environ["SMOKE_FRONTEND_URL"].rstrip("/")
API = os.environ["SMOKE_API_URL"].rstrip("/")
TIMEOUT = 20


def request(method, path, *, owner=None, body=None, content_type=None, origin=True, extra_headers=None):
    headers = {"Origin": FRONTEND if origin is True else origin} if origin else {}
    gateway = os.environ.get("SMOKE_PREVIEW_GATEWAY", "")
    if gateway:
        headers["X-Preview-Gateway"] = gateway
    if owner:
        headers["X-Owner-Key"] = owner
    if content_type:
        headers["Content-Type"] = content_type
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(API + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.headers, error.read()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def wait_for_live():
    for attempt in range(8):
        try:
            with urllib.request.urlopen(FRONTEND + "/", timeout=TIMEOUT) as response:
                page = response.read()
                frontend_ok = response.status == 200 and b'id="upload-form"' in page
            status, _, data = request("GET", "/api/health")
            health = json.loads(data) if status == 200 else {}
            if frontend_ok and health.get("status") == "ok" and health.get("ffmpeg") and health.get("ffprobe"):
                return
        except (OSError, ValueError):
            pass
        if attempt < 7:
            time.sleep(min(5 * (attempt + 1), 20))
    raise RuntimeError("Frontend or FFmpeg-enabled API did not become healthy")


def main():
    owner = secrets.token_urlsafe(48)
    second_owner = secrets.token_urlsafe(48)
    job_id = None
    ticket = None
    upload_attempted = False
    upload_name = "smoke-" + secrets.token_hex(8) + ".mp4"
    for url in (FRONTEND, API):
        scheme, host, path, query, fragment = urllib.parse.urlsplit(url)
        loopback = (os.environ.get("SMOKE_RUNNER_STAGING") == "1" and scheme == "http"
                    and re.fullmatch(r"127\.0\.0\.1:[0-9]+", host))
        require((scheme == "https" or loopback) and host and "@" not in host and not (path or query or fragment),
                "Deployment origins must use HTTPS or runner-local staging")
    print(f"Checking frontend {FRONTEND} and API {API}; workflow source revision {os.environ.get('SOURCE_REVISION', 'unknown')} (deployment revision must be checked in hosting)")
    try:
        wait_for_live()
        upload_headers = "content-type, x-owner-key"
        if os.environ.get("SMOKE_PREVIEW_GATEWAY"):
            upload_headers += ", x-preview-gateway"
        status, headers, _ = request("OPTIONS", "/api/upload-tickets/preflight", origin=True,
                                      extra_headers={"Access-Control-Request-Method": "POST",
                                                     "Access-Control-Request-Headers": upload_headers})
        require(status in (200, 204) and headers.get("Access-Control-Allow-Origin") == FRONTEND,
                "CORS preflight failed")
        allowed_methods = {part.strip().upper() for part in headers.get("Access-Control-Allow-Methods", "").split(",")}
        allowed_headers = {part.strip().lower() for part in headers.get("Access-Control-Allow-Headers", "").split(",")}
        require("POST" in allowed_methods and set(upload_headers.split(", ")) <= allowed_headers,
                "CORS upload method or headers not allowed")
        status, headers, _ = request("OPTIONS", "/api/jobs", origin="https://untrusted.invalid")
        require(status == 403 and not headers.get("Access-Control-Allow-Origin"), "CORS rejected-origin check failed")
        status, headers, data = request("POST", "/api/upload-tickets", owner=owner)
        require(status == 201 and headers.get("Access-Control-Allow-Origin") == FRONTEND, "Upload ticket failed")
        ticket = json.loads(data)["ticket"]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "smoke.mp4"
            output = Path(directory) / "result.mp4"
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                            "-i", "testsrc2=size=160x90:rate=12", "-t", "1", "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", "-y", str(source)], check=True, timeout=30)
            boundary = "smoke" + secrets.token_hex(12)
            fields = {"owner_key": owner, "operation": "convert", "preset": "480p"}
            body = b"".join(
                ("--" + boundary + "\r\nContent-Disposition: form-data; name=\"" + key +
                 "\"\r\n\r\n" + value + "\r\n").encode()
                for key, value in fields.items()
            )
            body += ("--" + boundary + "\r\nContent-Disposition: form-data; name=\"video\"; "
                     "filename=\"" + upload_name + "\"\r\nContent-Type: video/mp4\r\n\r\n").encode()
            body += source.read_bytes() + ("\r\n--" + boundary + "--\r\n").encode()
            upload_attempted = True
            status, headers, data = request("POST", "/api/upload-tickets/" + ticket, owner=owner, body=body,
                                      content_type="multipart/form-data; boundary=" + boundary)
            ticket = None  # The ticket endpoint consumes it even when upload fails.
            require(status == 201 and headers.get("Access-Control-Allow-Origin") == FRONTEND, "Upload or response CORS failed")
            job_id = json.loads(data)["id"]
            for _ in range(36):
                status, _, data = request("GET", "/api/jobs", owner=owner)
                require(status == 200, "Job polling failed")
                jobs = json.loads(data)
                job = next((item for item in jobs if item["id"] == job_id), None)
                require(job is not None, "Uploaded job missing")
                if job["status"] in ("Done", "Failed", "Cancelled"):
                    break
                time.sleep(5)
            require(job["status"] == "Done", "Conversion did not finish")
            status, _, _ = request("POST", f"/api/jobs/{job_id}/media-token", owner=second_owner)
            require(status == 404, "Second guest obtained a media token")
            status, _, data = request("POST", f"/api/jobs/{job_id}/media-token", owner=owner)
            require(status == 200, "Signed media token failed")
            token = json.loads(data)["token"]
            status, _, media = request("GET", f"/api/download/{job_id}?token=" +
                                       urllib.parse.quote(token), origin=False)
            require(status == 200 and media, "Signed download failed")
            output.write_bytes(media)
            probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                    "-show_entries", "stream=codec_name", "-of", "json", str(output)],
                                   capture_output=True, text=True, check=True, timeout=20)
            require(json.loads(probe.stdout)["streams"][0]["codec_name"] == "h264", "Output is not H.264 MP4")
        print("Live upload, conversion, isolation, signed download and ffprobe passed")
    finally:
        cleanup_error = None
        if upload_attempted and not job_id:
            try:
                status, _, data = request("GET", "/api/jobs", owner=owner)
                if status == 200:
                    for item in json.loads(data):
                        if item.get("filename") == upload_name:
                            job_id = item["id"]
                            break
            except (OSError, ValueError, KeyError):
                pass
        if ticket:
            try:
                status, _, _ = request("DELETE", f"/api/upload-tickets/{ticket}", owner=owner)
                require(status == 200, "Unused ticket cleanup failed")
            except Exception as error:
                cleanup_error = error
        if job_id:
            try:
                status, _, _ = request("DELETE", f"/api/jobs/{job_id}", owner=owner)
                require(status == 200, "Test job cleanup failed")
            except Exception as error:
                cleanup_error = error
        if cleanup_error:
            if sys.exc_info()[0] is None:
                raise RuntimeError("Test resource cleanup failed") from cleanup_error
            print("Test resource cleanup also failed:", type(cleanup_error).__name__)


if __name__ == "__main__":
    main()
