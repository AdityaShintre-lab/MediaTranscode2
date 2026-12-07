import io
import os
import threading
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from backend.app import (
    app, OWNER_KEY_MIN_LENGTH, jobs, created, lock, owner_key_hash,
    video_info, convert, source_refcounts, release_source_reference, validate_output,
    active_processes, run_ffmpeg, SERVE_FRONTEND, upload_attempts,
)


class MediaTranscodeAPITests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.owner_key = "a" * OWNER_KEY_MIN_LENGTH

    def tearDown(self):
        with lock:
            upload_attempts.clear()

    def test_private_api_responses_are_not_cacheable(self):
        with self.client.get("/api/jobs", headers={"X-Owner-Key": self.owner_key}) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_rate_limit_rejects_before_parsing_upload_body(self):
        with patch("backend.app.upload_rate_allowed", return_value=False), patch(
            "werkzeug.wrappers.Request._load_form_data", side_effect=AssertionError("Upload body was parsed")
        ) as parse:
            response = self.client.post("/api/upload", data={"video": (io.BytesIO(b"fixture"), "clip.mp4")})
        self.assertEqual(response.status_code, 429)
        parse.assert_not_called()

    def test_full_queue_rejects_before_parsing_upload_body(self):
        with patch("backend.app.MAX_ACTIVE_JOBS", 0), patch(
            "werkzeug.wrappers.Request._load_form_data", side_effect=AssertionError("Upload body was parsed")
        ) as parse:
            response = self.client.post("/api/upload", data={"video": (io.BytesIO(b"fixture"), "clip.mp4")})
        self.assertEqual(response.status_code, 429)
        parse.assert_not_called()

    def test_public_policy_does_not_require_login(self):
        with patch("backend.app.GOOGLE_CLIENT_ID", ""):
            response = self.client.get("/api/upload-policy")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["free_max_file_bytes"], 500 * 1024 * 1024)
        self.assertFalse(response.json["large_uploads_available"])
        self.assertIsNone(response.json["preview_google_client_id"])

    def test_preview_is_disabled_without_client_id(self):
        with patch("backend.app.GOOGLE_CLIENT_ID", ""):
            response = self.client.post("/api/large-uploads/sign-in")
        self.assertEqual(response.status_code, 503)

    def test_preview_rejects_missing_credentials(self):
        with patch("backend.app.GOOGLE_CLIENT_ID", "test-client"), patch(
            "backend.app.id_token.verify_oauth2_token"
        ) as verifier:
            response = self.client.post("/api/large-uploads/sign-in")
        self.assertEqual(response.status_code, 401)
        verifier.assert_not_called()

    def test_preview_rejects_invalid_credentials(self):
        with patch("backend.app.GOOGLE_CLIENT_ID", "test-client"), patch(
            "backend.app.id_token.verify_oauth2_token", side_effect=ValueError("invalid")
        ):
            response = self.client.post("/api/large-uploads/sign-in", headers={"Authorization": "Bearer test-token"})
        self.assertEqual(response.status_code, 401)

    def test_verified_preview_sign_in_does_not_enable_large_uploads(self):
        with patch("backend.app.GOOGLE_CLIENT_ID", "test-client"), patch(
            "backend.app.id_token.verify_oauth2_token", return_value={"sub": "test-subject"}
        ) as verifier:
            response = self.client.post("/api/large-uploads/sign-in", headers={"Authorization": "Bearer test-token"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"signed_in": True, "large_uploads_available": False})
        self.assertEqual(verifier.call_args.args[2], "test-client")

    def test_free_cap_is_applied_to_actual_file_before_processing(self):
        with patch("backend.app.FREE_MAX_FILE_BYTES", 4), patch("backend.app.video_info") as probe:
            response = self.client.post("/api/upload", data={
                "video": (io.BytesIO(b"12345"), "clip.mp4"), "owner_key": self.owner_key,
            })
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json["code"], "file_too_large")
        probe.assert_not_called()

    def test_file_at_free_cap_passes_size_check_without_google(self):
        with patch("backend.app.FREE_MAX_FILE_BYTES", 4), patch(
            "backend.app.video_info", side_effect=ValueError("sample is not a video")
        ) as probe:
            response = self.client.post("/api/upload", data={
                "video": (io.BytesIO(b"1234"), "clip.mp4"), "owner_key": self.owner_key,
            })
        self.assertEqual(response.status_code, 400)
        self.assertIn("recognized", response.json["error"])
        probe.assert_called_once()

    def test_strict_retry_is_bounded_and_never_publishes_an_oversize_file(self):
        cap = 1024 * 1024
        job_id = "strict-test-job"
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "in.mp4"
            output = Path(temp) / "out.mp4"
            source.write_bytes(b"fixture")
            info = {"duration": 10, "duration_exact": 10, "width": 640, "height": 360, "has_audio": False}

            for sizes, expected in [([cap + 1024, cap], "Done"), ([cap + 1024, cap + 1], "Failed")]:
                with self.subTest(expected=expected):
                    with lock:
                        jobs[job_id] = {"id": job_id, "status": "Processing"}
                    attempts = iter(sizes)

                    def encode(*_args):
                        with output.open("wb") as stream:
                            stream.truncate(next(attempts))
                        return 0, []

                    try:
                        with patch("backend.app.video_info", return_value=info), patch(
                            "backend.app.run_ffmpeg", side_effect=encode
                        ) as run, patch("backend.app.validate_output", return_value=None):
                            convert(job_id, source, output, "480p", operation="compress", compression="strict", target_size_mb=1)
                        self.assertEqual(jobs[job_id]["status"], expected)
                        self.assertEqual(run.call_count, 2)
                        self.assertEqual(output.is_file(), expected == "Done")
                    finally:
                        with lock:
                            jobs.pop(job_id, None)

    def test_health_endpoint(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "ok")

    @unittest.skipUnless(SERVE_FRONTEND, "Frontend is disabled")
    def test_public_frontend_files_are_served(self):
        for path in ("/privacy.html", "/terms.html", "/robots.txt", "/sitemap.xml", "/compress-video-to-size.html"):
            with self.subTest(path=path), self.client.get(path) as response:
                self.assertEqual(response.status_code, 200)
                if path.endswith(".html"):
                    self.assertIn(b'href="/"', response.data)

    def test_video_probe_forces_container_and_file_protocol(self):
        fake_result = type("Result", (), {"stdout": '{"streams":[{"codec_type":"video","width":640,"height":360}],"format":{"duration":"2"}}'})()
        with patch("backend.app.subprocess.run", return_value=fake_result) as run:
            details = video_info("sample.mp4")
        self.assertEqual(details["width"], 640)
        command = run.call_args.args[0]
        self.assertIn("-protocol_whitelist", command)
        self.assertIn("file", command)
        self.assertEqual(command[command.index("-f") + 1], "mov")

    def test_cancel_during_probe_is_not_overwritten_by_success(self):
        job_id = "test-cancel-probe"
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as fixture:
            source = fixture.name
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as fixture:
            output = fixture.name
        entered_probe = threading.Event()
        finish_probe = threading.Event()

        with lock:
            jobs[job_id] = {
                "id": job_id, "owner_hash": owner_key_hash(self.owner_key),
                "status": "Processing", "progress": 0, "size": 1,
                "group_id": "test-cancel-group", "source_file": source,
            }
            created[job_id] = 0

        def slow_probe(_path):
            entered_probe.set()
            finish_probe.wait(timeout=5)
            return {"duration": 2, "width": 640, "height": 360, "resolution": "640 × 360"}

        def convert_and_signal():
            convert(job_id, source, output, "480p")
            completed.set()

        completed = threading.Event()
        worker = threading.Thread(target=convert_and_signal)
        try:
            with patch("backend.app.video_info", side_effect=slow_probe):
                worker.start()
                self.assertTrue(entered_probe.wait(timeout=3))
                response = self.client.post(
                    f"/api/jobs/{job_id}/cancel",
                    headers={"X-Owner-Key": self.owner_key},
                )
                self.assertEqual(response.status_code, 200)
                finish_probe.set()
                worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
            self.assertTrue(completed.is_set())
            with lock:
                self.assertEqual(jobs[job_id]["status"], "Cancelled")
            self.assertFalse(os.path.exists(output))
        finally:
            finish_probe.set()
            if worker.is_alive():
                worker.join(timeout=5)
            with lock:
                jobs.pop(job_id, None)
                created.pop(job_id, None)
            for path in (source, output):
                if os.path.exists(path):
                    os.remove(path)

    def test_video_probe_accounts_for_rotation_and_hdr(self):
        fake_result = type("Result", (), {
            "stdout": (
                '{"streams":[{"codec_type":"video","width":1920,"height":1080,'
                '"color_transfer":"smpte2084","side_data_list":[{"rotation":90}]}],'
                '"format":{"duration":"3"}}'
            )
        })()
        with patch("backend.app.subprocess.run", return_value=fake_result):
            details = video_info("rotated.mp4")
        self.assertEqual((details["width"], details["height"]), (1080, 1920))
        self.assertTrue(details["is_hdr"])
        self.assertEqual(details["rotation"], 90)

    def test_source_reference_deletes_only_after_last_worker(self):
        from pathlib import Path
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as fixture:
            source = fixture.name
        path = Path(source)
        try:
            with lock:
                source_refcounts[path.name] = 2
            release_source_reference(path)
            self.assertTrue(path.exists())
            with lock:
                self.assertEqual(source_refcounts[path.name], 1)
            release_source_reference(path)
            self.assertFalse(path.exists())
            with lock:
                self.assertNotIn(path.name, source_refcounts)
        finally:
            with lock:
                source_refcounts.pop(path.name, None)
            if path.exists():
                os.remove(path)

    def test_output_validation_rejects_duration_mismatch(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as fixture:
            fixture.write(b"test-output")
            output = fixture.name
        try:
            with patch("backend.app.video_info", return_value={
                "duration": 10, "width": 640, "height": 360,
            }):
                problem = validate_output(
                    __import__("pathlib").Path(output),
                    {"duration": 20},
                )
            self.assertEqual(problem, "duration mismatch")
        finally:
            os.remove(output)

    def test_output_validation_accepts_valid_even_dimensions(self):
        from pathlib import Path
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as fixture:
            fixture.write(b"test-output")
            output = fixture.name
        try:
            with patch("backend.app.video_info", return_value={
                "duration": 2.0, "width": 640, "height": 360,
            }):
                problem = validate_output(
                    Path(output),
                    {"duration": 2.0},
                )
            self.assertIsNone(problem)
        finally:
            os.remove(output)

    def test_cancel_terminates_registered_ffmpeg_process(self):
        job_id = "test-cancel-ffmpeg"
        process_started = threading.Event()
        allow_process_to_finish = threading.Event()
        process_terminated = threading.Event()
        ffmpeg_result = []
        cancel_status = []

        class BlockingStdout:
            def __iter__(self):
                process_started.set()
                allow_process_to_finish.wait(timeout=5)
                if False:
                    yield ""

            def close(self):
                pass

        class FakeProcess:
            def __init__(self):
                self.returncode = None
                self.stdout = BlockingStdout()

            def poll(self):
                return self.returncode

            def terminate(self):
                self.returncode = -15
                process_terminated.set()

            def kill(self):
                self.returncode = -9

            def wait(self, timeout=None):
                return self.returncode if self.returncode is not None else 0

        fake_process = FakeProcess()
        with lock:
            jobs[job_id] = {
                "id": job_id, "owner_hash": owner_key_hash(self.owner_key),
                "status": "Processing", "progress": 0, "group_id": "test-ffmpeg-group",
            }
            created[job_id] = 0

        def start_process(*_args, **_kwargs):
            self.assertTrue(lock.locked(), "FFmpeg must be started and registered under the job lock")
            return fake_process

        worker = threading.Thread(
            target=lambda: ffmpeg_result.append(
                run_ffmpeg(["ffmpeg", "-version"], job_id, 1_000_000)
            )
        )
        try:
            with patch("backend.app.subprocess.Popen", side_effect=start_process):
                worker.start()
                self.assertTrue(process_started.wait(timeout=3))

                def cancel():
                    client = app.test_client()
                    response = client.post(
                        f"/api/jobs/{job_id}/cancel",
                        headers={"X-Owner-Key": self.owner_key},
                    )
                    cancel_status.append(response.status_code)

                cancel_worker = threading.Thread(target=cancel)
                cancel_worker.start()
                self.assertTrue(process_terminated.wait(timeout=3))
                allow_process_to_finish.set()
                worker.join(timeout=5)
                cancel_worker.join(timeout=5)

            self.assertFalse(worker.is_alive())
            self.assertFalse(cancel_worker.is_alive())
            self.assertEqual(cancel_status, [200])
            self.assertEqual(ffmpeg_result[0][0], -15)
            with lock:
                self.assertEqual(jobs[job_id]["status"], "Cancelled")
                self.assertNotIn(job_id, active_processes)
        finally:
            allow_process_to_finish.set()
            if worker.is_alive():
                worker.join(timeout=5)
            with lock:
                jobs.pop(job_id, None)
                created.pop(job_id, None)
                active_processes.pop(job_id, None)

    def test_jobs_requires_owner_key(self):
        response = self.client.get("/api/jobs")
        self.assertEqual(response.status_code, 401)

    def test_jobs_returns_empty_for_new_owner(self):
        response = self.client.get("/api/jobs", headers={"X-Owner-Key": self.owner_key})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, [])

    def test_jobs_does_not_accept_owner_key_in_url(self):
        response = self.client.get("/api/jobs", query_string={"owner_key": self.owner_key})
        self.assertEqual(response.status_code, 401)

    def test_cors_preflight_allows_owner_header(self):
        response = self.client.options(
            "/api/jobs",
            headers={
                "Origin": "https://mediatranscode.vercel.app",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "x-owner-key",
            },
        )
        self.assertEqual(response.status_code, 204)
        self.assertIn("x-owner-key", response.headers["Access-Control-Allow-Headers"].lower())

    def test_upload_rejects_missing_owner_key(self):
        response = self.client.post("/api/upload", data={"video": (io.BytesIO(b"not video"), "clip.mp4")})
        self.assertEqual(response.status_code, 400)

    def test_upload_rejects_unsupported_extension(self):
        response = self.client.post(
            "/api/upload",
            data={"owner_key": self.owner_key, "video": (io.BytesIO(b"not video"), "payload.exe")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Only MP4", response.json["error"])

    def test_cors_preflight_for_delete(self):
        response = self.client.options(
            "/api/jobs/example",
            headers={
                "Origin": "https://mediatranscode.vercel.app",
                "Access-Control-Request-Method": "DELETE",
                "Access-Control-Request-Headers": "content-type,x-owner-key",
            },
        )
        self.assertEqual(response.status_code, 204)
        self.assertIn("DELETE", response.headers["Access-Control-Allow-Methods"])

    def test_job_isolation_for_other_owner(self):
        fake_id = "test-owner-job"
        with lock:
            jobs[fake_id] = {"id": fake_id, "owner_hash": owner_key_hash(self.owner_key), "status": "Queued"}
            created[fake_id] = 0
        try:
            other = "b" * OWNER_KEY_MIN_LENGTH
            response = self.client.get("/api/jobs", headers={"X-Owner-Key": other})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json, [])
            delete = self.client.delete(f"/api/jobs/{fake_id}", headers={"X-Owner-Key": other})
            self.assertEqual(delete.status_code, 404)
        finally:
            with lock:
                jobs.pop(fake_id, None)
                created.pop(fake_id, None)

    def test_owner_can_cancel_queued_job(self):
        fake_id = "test-cancel-job"
        with lock:
            jobs[fake_id] = {
                "id": fake_id, "group_id": "test-group", "owner_hash": owner_key_hash(self.owner_key),
                "status": "Queued", "progress": 0,
            }
            created[fake_id] = 0
        try:
            response = self.client.post(f"/api/jobs/{fake_id}/cancel", headers={"X-Owner-Key": self.owner_key})
            self.assertEqual(response.status_code, 200)
            with lock:
                self.assertEqual(jobs[fake_id]["status"], "Cancelled")
        finally:
            with lock:
                jobs.pop(fake_id, None)
                created.pop(fake_id, None)

    def test_cors_rejects_unknown_origin(self):
        response = self.client.options(
            "/api/jobs/example",
            headers={
                "Origin": "https://untrusted.example",
                "Access-Control-Request-Method": "DELETE",
            },
        )
        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
