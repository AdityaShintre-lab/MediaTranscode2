"""Run the release smoke client against a frontend and API over HTTP."""

import os
import re
import runpy
import shutil
import threading
import unittest
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import WSGIRequestHandler, make_server

from backend import app as backend


ROOT = Path(__file__).resolve().parents[1]


class SmokeRequestHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        # Download URLs contain short-lived guest tokens.
        pass


@contextmanager
def serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
class LiveReleaseSmokeTests(unittest.TestCase):
    def test_guest_release_flow_over_http(self):
        handler = partial(SimpleHTTPRequestHandler, directory=ROOT / "frontend")
        with serving(ThreadingHTTPServer(("127.0.0.1", 0), handler)) as frontend:
            with serving(make_server("127.0.0.1", 0, backend.app, threaded=True,
                                     request_handler=SmokeRequestHandler)) as api:
                with patch.multiple(backend, ALLOWED_ORIGINS=[re.compile(re.escape(frontend))],
                                    ALLOW_ANY_ORIGIN=False, STAGING_PREVIEW=False):
                    with patch.dict(os.environ, {
                        "SMOKE_FRONTEND_URL": frontend,
                        "SMOKE_API_URL": api,
                        "SMOKE_RUNNER_STAGING": "1",
                        "SMOKE_PREVIEW_GATEWAY": "",
                    }):
                        runpy.run_path(str(ROOT / "tools" / "live_release_smoke.py"), run_name="__main__")
