"""Probe production endpoints without mistaking a brief Render cold start for an outage."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
from pathlib import Path
import subprocess
import tempfile
import time


TRANSIENT_HTTP = {408, 429, 500, 502, 503, 504}
TRANSIENT_CURL = {5, 6, 7, 16, 18, 28, 52, 55, 56, 92}


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes = b""
    routing: str = ""
    request_id: str = ""
    retry_after: str = ""
    content_type: str = ""
    curl_error: int = 0


@dataclass(frozen=True)
class Target:
    name: str
    url: str
    api: bool
    budget: int
    request_timeout: int


def request(url, timeout):
    """Use curl's wall-clock timeout, size limit and TLS verification."""
    with tempfile.TemporaryDirectory() as directory:
        body = Path(directory) / "body"
        result = subprocess.run(
            [
                "curl", "--silent", "--show-error", "--max-time", str(timeout),
                "--connect-timeout", str(min(15, timeout)),
                "--max-filesize", "1048576", "--output", str(body),
                "--write-out",
                "%{http_code}\n%header{x-render-routing}\n"
                "%header{rndr-id}\n%header{x-vercel-id}\n"
                "%header{retry-after}\n%{content_type}\n",
                url,
            ],
            capture_output=True, text=True, timeout=timeout + 2, check=False,
        )
        fields = (result.stdout.split("\n") + [""] * 6)[:6]
        status, routing, render_id, vercel_id, retry_after, content_type = fields
        return Response(
            status=int(status) if status.isdecimal() else 0,
            body=body.read_bytes() if body.is_file() else b"",
            routing=routing, request_id=render_id or vercel_id,
            retry_after=retry_after, content_type=content_type,
            curl_error=result.returncode,
        )


def retry_after_seconds(value, now=None):
    """Handle both Retry-After delta-seconds and HTTP-date."""
    value = value.strip()
    if not value:
        return 0
    if value.isascii() and value.isdecimal():
        return int(value)
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(0, (date - (now or datetime.now(timezone.utc))).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return 0


def assess(target, response):
    """Return (healthy, retryable, diagnostic); never accept an unverified 200."""
    if response.curl_error:
        return False, response.curl_error in TRANSIENT_CURL, f"curl error {response.curl_error}"
    if not 200 <= response.status < 300:
        return False, response.status in TRANSIENT_HTTP, f"HTTP {response.status}"
    if not target.api:
        if b'id="upload-form"' in response.body:
            return True, False, "upload form verified"
        return False, False, "upload form missing"
    try:
        health = json.loads(response.body)
    except (ValueError, UnicodeError):
        # Render can respond with a loading page while waking the free instance.
        html = "text/html" in response.content_type.lower() or response.body.lstrip().startswith(b"<")
        return False, html, "HTML/loading page instead of health JSON" if html else "invalid health JSON"
    if (isinstance(health, dict) and health.get("status") == "ok"
            and health.get("ffmpeg") is True and health.get("ffprobe") is True):
        return True, False, "FFmpeg and FFprobe verified"
    return False, False, "health JSON does not confirm healthy FFmpeg and FFprobe"


def check(target, fetch=request, sleep=time.sleep, clock=time.monotonic, log=print):
    """Use a finite retry budget. Rate limits get slower retries, never ignored."""
    deadline = clock() + target.budget
    for attempt in range(1, 5):
        remaining = deadline - clock()
        # Reserve curl's two-second subprocess termination grace.
        if remaining < 3:
            break
        timeout = min(target.request_timeout, int(remaining - 2))
        try:
            response = fetch(target.url, timeout)
        except subprocess.TimeoutExpired:
            response = Response(status=0, curl_error=28)
        healthy, retryable, reason = assess(target, response)
        log(f"{target.name} attempt {attempt}: HTTP {response.status}, {reason}; "
            f"routing={response.routing!r}, request ID={response.request_id!r}")
        if healthy:
            if attempt > 1:
                log(f"{target.name}: recovered after {attempt} attempts.")
            return True
        if not retryable or attempt == 4:
            break
        normal_delay = (30 if response.status == 429 else 15) * 2 ** (attempt - 1)
        # If Retry-After exceeds the remaining budget, stop rather than retry early.
        delay = max(normal_delay, retry_after_seconds(response.retry_after))
        if delay + 3 > deadline - clock():
            log(f"{target.name}: retry delay exceeds the remaining probe budget.")
            break
        log(f"{target.name}: retrying in {delay:g}s.")
        sleep(delay)
    log(f"::error::{target.name} did not pass the production health probe.")
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend-url", default="https://mediatranscode.vercel.app/")
    parser.add_argument("--api-url", default="https://mediatranscode2-api.onrender.com/api/health")
    args = parser.parse_args()
    # Check both independently even if one fails; do not hide real outages.
    frontend = check(Target("Vercel frontend", args.frontend_url, False, 50, 20))
    api = check(Target("Render API", args.api_url, True, 210, 70))
    return 0 if frontend and api else 1


if __name__ == "__main__":
    raise SystemExit(main())
