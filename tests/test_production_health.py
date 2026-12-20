from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from tools.production_health import Response, Target, check, request, retry_after_seconds


API = Target("Render API", "https://example.invalid/health", True, 210, 70)
FRONTEND = Target("Vercel frontend", "https://example.invalid/", False, 50, 20)
HEALTHY = Response(200, b'{"status":"ok","ffmpeg":true,"ffprobe":true}')


class ProbeTests(unittest.TestCase):
    def probe(self, responses, target=API):
        calls, delays, logs = [], [], []
        elapsed = 0
        replies = iter(responses)

        def fetch(url, timeout):
            calls.append((url, timeout))
            response = next(replies)
            if isinstance(response, Exception):
                raise response
            return response

        def sleep(seconds):
            nonlocal elapsed
            elapsed += seconds
            delays.append(seconds)

        result = check(target, fetch=fetch, sleep=sleep, clock=lambda: elapsed, log=logs.append)
        return result, calls, delays, logs

    def test_warm_api_succeeds_without_retry(self):
        result, calls, delays, _ = self.probe([HEALTHY])
        self.assertTrue(result)
        self.assertEqual(len(calls), 1)
        self.assertEqual(delays, [])

    def test_render_no_deploy_then_hibernate_rate_limit_then_recovery(self):
        result, calls, delays, logs = self.probe([
            Response(502, routing="no-deploy", request_id="first"),
            Response(429, routing="hibernate-rate-limited", retry_after="75"),
            HEALTHY,
        ])
        self.assertTrue(result)
        self.assertEqual(len(calls), 3)
        self.assertEqual(delays, [15, 75])
        self.assertTrue(any("no-deploy" in line for line in logs))
        self.assertTrue(any("hibernate-rate-limited" in line for line in logs))
        self.assertTrue(any("recovered" in line for line in logs))

    def test_persistent_gateway_failure_still_fails(self):
        result, calls, delays, logs = self.probe([Response(502)] * 4)
        self.assertFalse(result)
        self.assertEqual(len(calls), 4)
        self.assertEqual(delays, [15, 30, 60])
        self.assertTrue(any(line.startswith("::error::") for line in logs))

    def test_rate_limit_without_retry_after_backs_off(self):
        result, _, delays, _ = self.probe([Response(429), Response(429), HEALTHY])
        self.assertTrue(result)
        self.assertEqual(delays, [30, 60])

    def test_long_retry_after_is_respected_without_false_success(self):
        result, calls, delays, _ = self.probe([Response(429, retry_after="300")])
        self.assertFalse(result)
        self.assertEqual(len(calls), 1)
        self.assertEqual(delays, [])

    def test_retry_after_http_date(self):
        now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(retry_after_seconds("Sun, 20 Dec 2026 12:01:30 GMT", now), 90)
        self.assertEqual(retry_after_seconds("Sun, 20 Dec 2026 11:59:00 GMT", now), 0)
        self.assertEqual(retry_after_seconds("invalid", now), 0)

    def test_transport_timeout_is_retried(self):
        result, _, delays, _ = self.probe([subprocess.TimeoutExpired("curl", 70), HEALTHY])
        self.assertTrue(result)
        self.assertEqual(delays, [15])

    def test_deadline_bounds_requests_and_delays(self):
        elapsed = 0
        delays, timeouts = [], []

        def fetch(url, timeout):
            nonlocal elapsed
            timeouts.append(timeout)
            elapsed += timeout
            return Response(502)

        def sleep(seconds):
            nonlocal elapsed
            delays.append(seconds)
            elapsed += seconds

        self.assertFalse(check(API, fetch=fetch, sleep=sleep, clock=lambda: elapsed, log=lambda _: None))
        self.assertLessEqual(elapsed, API.budget)
        self.assertEqual(timeouts, [70, 70, 23])
        self.assertEqual(delays, [15, 30])

    def test_loading_page_can_recover_but_is_never_a_pass(self):
        loading = Response(200, b"<html>Starting</html>", content_type="text/html")
        self.assertTrue(self.probe([loading, HEALTHY])[0])
        self.assertFalse(self.probe([loading] * 4)[0])

    def test_broken_ffmpeg_ffprobe_or_malformed_json_fails(self):
        for body in (
            b'{"status":"ok","ffmpeg":false,"ffprobe":true}',
            b'{"status":"ok","ffmpeg":true,"ffprobe":false}',
            b'{"status":"ok","ffmpeg":1,"ffprobe":true}',
            b'{"status":"error","ffmpeg":true,"ffprobe":true}',
            b'{"status":"ok"}', b'[]', b'not JSON',
        ):
            with self.subTest(body=body):
                result, calls, delays, _ = self.probe([Response(200, body)])
                self.assertFalse(result)
                self.assertEqual(len(calls), 1)
                self.assertEqual(delays, [])

    def test_non_transient_http_and_tls_fail_immediately(self):
        for response in (Response(403), Response(404), Response(0, curl_error=60)):
            with self.subTest(response=response):
                result, calls, delays, _ = self.probe([response])
                self.assertFalse(result)
                self.assertEqual(len(calls), 1)
                self.assertEqual(delays, [])

    def test_frontend_requires_real_upload_form(self):
        self.assertTrue(self.probe([Response(200, b'<form id="upload-form">')], FRONTEND)[0])
        self.assertFalse(self.probe([Response(200, b"<html>Wrong page</html>")], FRONTEND)[0])

    def test_main_checks_both_services_even_if_frontend_fails(self):
        from tools import production_health
        with patch.object(production_health, "check", side_effect=[False, True]) as probe:
            with patch.object(sys, "argv", ["production_health"]):
                self.assertEqual(production_health.main(), 1)
        self.assertEqual(probe.call_count, 2)


class LocalHttpTests(unittest.TestCase):
    def test_curl_http_headers_and_cli_exit_codes(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/limited":
                    self.send_response(429)
                    self.send_header("x-render-routing", "hibernate-rate-limited")
                    self.send_header("rndr-id", "sample-request")
                    self.send_header("Retry-After", "120")
                    content = b"limited"
                else:
                    self.send_response(200)
                    if self.path == "/":
                        content = b'<form id="upload-form"></form>'
                    elif self.path == "/health":
                        content = HEALTHY.body
                    else:
                        content = b'{"status":"ok","ffmpeg":false,"ffprobe":true}'
                self.end_headers()
                self.wfile.write(content)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                response = request(base + "/limited", 5)
                self.assertEqual(response.status, 429)
                self.assertEqual(response.routing, "hibernate-rate-limited")
                self.assertEqual(response.request_id, "sample-request")
                self.assertEqual(response.retry_after, "120")
                script = Path(__file__).resolve().parents[1] / "tools/production_health.py"
                for route, expected in (("/health", 0), ("/broken", 1)):
                    completed = subprocess.run(
                        [sys.executable, str(script), "--frontend-url", base + "/",
                         "--api-url", base + route],
                        capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(completed.returncode, expected, completed.stdout + completed.stderr)
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
