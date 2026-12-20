import io
import hashlib
import os
import subprocess
import threading
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import patch

from backend.app import (
    app, OWNER_KEY_MIN_LENGTH, jobs, created, lock, owner_key_hash,
    video_info, convert, source_refcounts, release_source_reference, validate_output,
    active_processes, run_ffmpeg, run_job, RetrySource, retry_sources, SERVE_FRONTEND, upload_attempts,
    fit_preset_box, ticket_attempts, upload_tickets,
)


class MediaTranscodeAPITests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.owner_key = "a" * OWNER_KEY_MIN_LENGTH

    def tearDown(self):
        with lock:
            upload_attempts.clear()
            ticket_attempts.clear()
            upload_tickets.clear()

    def test_staging_origin_gate(self):
        headers = {"X-Owner-Key": self.owner_key}
        with patch("backend.app.STAGING_PREVIEW", True), patch(
            "backend.app.origin_allowed", side_effect=lambda origin: origin == "https://preview.example"
        ):
            for origin in (None, "https://mediatranscode.vercel.app"):
                attempt = dict(headers)
                if origin:
                    attempt["Origin"] = origin
                self.assertEqual(self.client.get("/api/jobs", headers=attempt).status_code, 403)
                self.assertEqual(self.client.post("/api/upload", headers=attempt).status_code, 403)
            allowed = dict(headers, Origin="https://preview.example")
            response = self.client.get("/api/jobs", headers=allowed)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Access-Control-Allow-Origin"], allowed["Origin"])
            self.assertEqual(self.client.get("/api/health").status_code, 200)
            self.assertEqual(self.client.get("/api/download/unknown").status_code, 404)

    def test_private_gateway_requires_server_secret_even_with_forged_origin(self):
        headers = {"X-Owner-Key": self.owner_key, "Origin": "https://preview.example"}
        secret = "a" * 64
        with patch("backend.app.STAGING_PREVIEW", True), patch("backend.app.STAGING_GATEWAY_SECRET", secret), patch(
            "backend.app.origin_allowed", side_effect=lambda origin: origin == "https://preview.example"
        ):
            for path in ("/api/jobs", "/api/download/unknown", "/api/preview/unknown"):
                self.assertEqual(self.client.get(path, headers=headers).status_code, 403)
            self.assertEqual(self.client.get("/api/jobs", headers={**headers, "X-Preview-Gateway": "wrong"}).status_code, 403)
            self.assertEqual(self.client.get("/api/jobs", headers={**headers, "X-Preview-Gateway": secret}).status_code, 200)
            self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_invalid_media_token_does_not_raise(self):
        response = self.client.get("/api/download/unknown", query_string={"token": "9999999999.☃"})
        self.assertEqual(response.status_code, 404)

    def test_chunked_cancel_before_late_reservation(self):
        route = "/api/chunked-uploads/" + "7" * 32 + "/mp4"
        headers = {"X-Owner-Key": self.owner_key}
        metadata = {"filename": "file.mp4", "size": 12, "fields": {"preset": "480p"}}
        with patch("backend.app.durable_media") as storage, patch("backend.app.chunk_cancelled", {}):
            self.assertEqual(self.client.delete(route, headers=headers).status_code, 200)
            self.assertEqual(self.client.post(route, headers=headers, json=metadata).status_code, 409)
            self.assertEqual(self.client.post(route + "/finish", headers=headers).status_code, 409)
            storage.open_file.assert_not_called()

    def test_chunked_reservation_rejects_invalid_settings_before_storage(self):
        route = "/api/chunked-uploads/" + "8" * 32 + "/mp4"
        headers = {"X-Owner-Key": self.owner_key}
        metadata = {"filename": "file.mp4", "size": 12, "fields": {"preset": "8k"}}
        with patch("backend.app.durable_media") as storage:
            self.assertEqual(self.client.post(route, headers=headers, json=metadata).status_code, 400)
            storage.open_file.assert_not_called()

    def test_chunk_cache_is_opportunistic_and_cancellation_cleans_it(self):
        route = "/api/chunked-uploads/" + "9" * 32 + "/mp4"
        data = b"verified chunk"
        headers = {"X-Owner-Key": self.owner_key, "X-Part-SHA256": hashlib.sha256(data).hexdigest()}
        with tempfile.TemporaryDirectory() as folder, patch("backend.app.UPLOADS", Path(folder)), \
             patch("backend.app.durable_media") as storage, patch("backend.app.chunk_cancelled", {}):
            self.assertEqual(self.client.put(route+"/0", headers=headers, data=data).status_code, 200)
            cache = next(Path(folder).glob("*.upload-cache"))
            self.assertEqual(cache.read_bytes(), data)
            self.assertEqual(self.client.delete(route, headers=headers).status_code, 200)
            self.assertFalse(cache.exists())
            self.assertEqual(self.client.put(route+"/0", headers=headers, data=data).status_code, 409)
            storage.put_part.assert_called_once()

    def test_late_storage_acknowledgement_cannot_recreate_cancelled_cache(self):
        route = "/api/chunked-uploads/" + "a" * 32 + "/mp4"
        data=b"chunk"
        headers={"X-Owner-Key":self.owner_key,"X-Part-SHA256":hashlib.sha256(data).hexdigest()}
        with tempfile.TemporaryDirectory() as folder, patch("backend.app.UPLOADS",Path(folder)), \
             patch("backend.app.durable_media") as storage, patch("backend.app.chunk_cancelled",{}):
            def cancelled_before_ack(*args):
                with app.test_client() as other:
                    self.assertEqual(other.delete(route,headers=headers).status_code,200)
            storage.put_part.side_effect=cancelled_before_ack
            self.assertEqual(self.client.put(route+"/0",headers=headers,data=data).status_code,200)
            self.assertEqual(list(Path(folder).iterdir()),[])

    def test_resize_falls_back_to_legacy_audio_encoding_if_packet_copy_fails(self):
        job_id="audio-copy-fallback"
        with tempfile.TemporaryDirectory() as folder:
            source,output=Path(folder)/"source.mp4",Path(folder)/"output.mp4"
            source.write_bytes(b"fixture")
            info={"width":960,"height":540,"duration":2,"has_audio":True,"copy_compatible_audio":True}
            def run(command,*args,**kwargs):
                if command[command.index("-c:a")+1]=="copy":
                    return 1,["AAC mux rejected"]
                output.write_bytes(b"output")
                return 0,[]
            with lock:
                jobs[job_id]={"id":job_id,"status":"Processing"}
            try:
                with patch("backend.app.run_ffmpeg",side_effect=run) as encoder, \
                     patch("backend.app.video_info") as probe, \
                     patch("backend.app.validate_output",return_value=None):
                    convert(job_id,source,output,"480p",source_info=info)
                    probe.assert_not_called()
                self.assertEqual(jobs[job_id]["status"],"Done")
                commands=[c.args[0] for c in encoder.call_args_list]
                self.assertEqual(len(commands),2)
                self.assertEqual(encoder.call_args_list[0].kwargs["deadline"], encoder.call_args_list[1].kwargs["deadline"])
                self.assertEqual(commands[0][commands[0].index("-c:a")+1],"copy")
                self.assertEqual(commands[1][commands[1].index("-c:a")+1],"aac")
                self.assertEqual(commands[0][commands[0].index("-crf")+1],commands[1][commands[1].index("-crf")+1])
            finally:
                with lock:
                    jobs.pop(job_id,None)

    def test_oversized_compression_is_rejected_before_queueing(self):
        with patch("backend.app.COMPRESSION_MEMORY_PROFILE", True), patch(
            "backend.app.video_info", return_value={"duration": 10, "width": 3840, "height": 2160}
        ), patch("backend.app.JOB_EXECUTOR.submit") as submit:
            response = self.client.post("/api/upload", data={
                "video": (io.BytesIO(b"fixture"), "sample.mp4"),
                "owner_key": self.owner_key, "operation": "compress", "compression": "balanced",
            })
        self.assertEqual(response.status_code, 422)
        self.assertIn("1080p or lower", response.json["error"])
        submit.assert_not_called()

    def test_target_refuses_a_file_one_byte_over_five_mb_after_retry(self):
        for after_retry, expected in ((5_000_000, "Done"), (5_000_001, "Failed")):
            with self.subTest(after_retry=after_retry), tempfile.TemporaryDirectory() as temp:
                job_id = "target-size-test"
                source = Path(temp) / "in.mp4"
                output = Path(temp) / "out.mp4"
                source.write_bytes(b"fixture")
                sizes = iter((5_000_001, after_retry))
                info = {"duration": 10, "width": 640, "height": 360, "has_audio": False}

                def encode(*_args,**kwargs):
                    with output.open("wb") as stream:
                        stream.truncate(next(sizes))
                    return 0, []

                with lock:
                    jobs[job_id] = {"id": job_id, "status": "Processing"}
                try:
                    with patch("backend.app.video_info", return_value=info), patch(
                        "backend.app.run_ffmpeg", side_effect=encode
                    ) as run, patch("backend.app.validate_output", return_value=None):
                        convert(job_id, source, output, "480p", operation="compress",
                                compression="target", target_size_mb=5)
                    self.assertEqual(run.call_count, 2)
                    for call in run.call_args_list:
                        cmd = call.args[0]
                        self.assertEqual(cmd[cmd.index("-preset") + 1], "superfast")
                        self.assertEqual(cmd[cmd.index("-maxrate") + 1], cmd[cmd.index("-b:v") + 1])
                    self.assertEqual(jobs[job_id]["status"], expected)
                    self.assertEqual(output.is_file(), expected == "Done")
                finally:
                    with lock:
                        jobs.pop(job_id, None)

    def test_retry_reuses_source_once_and_only_for_owner(self):
        job_id = "synthetic-retry-test"
        info = {"width": 640, "height": 360, "duration": 1}
        headers = {"X-Owner-Key": self.owner_key}
        with tempfile.TemporaryDirectory() as dirname:
            source, output = Path(dirname) / "input.mp4", Path(dirname) / "output.mp4"
            source.write_bytes(b"synthetic fixture")
            with lock:
                jobs[job_id] = {"id": job_id, "status": "Queued", "owner_hash": owner_key_hash(self.owner_key)}
                source_refcounts[source.name] = 1

            def encode(*_args,**kwargs):
                output.write_bytes(b"mock output")
                return 0, []

            try:
                with patch("backend.app.video_info", return_value=info), patch(
                    "backend.app.run_ffmpeg", return_value=(1, ["Resource temporarily unavailable"])
                ):
                    run_job(job_id, source, output, "480p")
                self.assertTrue(source.is_file())
                listed = self.client.get("/api/jobs", headers=headers).json
                self.assertGreater(listed[0]["retry_until"], time.time())

                path = f"/api/jobs/{job_id}/retry"
                other = self.client.post(path, headers={"X-Owner-Key": "b" * OWNER_KEY_MIN_LENGTH})
                self.assertEqual(other.status_code, 404)
                with patch("backend.app.MAX_ACTIVE_JOBS", 0):
                    self.assertEqual(self.client.post(path, headers=headers).status_code, 429)
                with patch("backend.app.JOB_EXECUTOR.submit") as submit:
                    queued = self.client.post(path, headers=headers)
                    self.assertEqual(queued.status_code, 202)
                    self.assertEqual(queued.json["id"], job_id)
                    self.assertNotIn("retry_until", queued.json)
                    self.assertEqual(self.client.post(path, headers=headers).status_code, 409)
                    submit.assert_called_once()

                worker, *args = submit.call_args.args
                with patch("backend.app.video_info", return_value=info), patch(
                    "backend.app.run_ffmpeg", side_effect=encode
                ), patch("backend.app.validate_output", return_value=None):
                    worker(*args, **submit.call_args.kwargs)
                self.assertEqual(jobs[job_id]["status"], "Done")
                self.assertFalse(source.exists())
                self.assertNotIn(source.name, source_refcounts)
                self.assertEqual(self.client.post(path, headers=headers).status_code, 409)
            finally:
                with lock:
                    retry_sources.pop(job_id, None)
                    jobs.pop(job_id, None)
                    created.pop(job_id, None)
                    source_refcounts.pop(source.name, None)

    def test_probe_timeout_retains_source_for_retry(self):
        with patch("backend.app.video_info", side_effect=subprocess.TimeoutExpired("ffprobe", 30)):
            self.check_retryable_timeout()

    def test_ticket_limits_are_per_connection_and_separate_from_uploads(self):
        headers = {"X-Owner-Key": self.owner_key}
        with patch("backend.app.MAX_PENDING_TICKETS_PER_IP", 1), patch("backend.app.TICKET_RATE_LIMIT", 2):
            issued = self.client.post("/api/upload-tickets", headers=headers)
            self.assertEqual(issued.status_code, 201)
            other = {"X-Owner-Key": "b" * OWNER_KEY_MIN_LENGTH}
            self.assertEqual(self.client.post("/api/upload-tickets", headers=other).status_code, 429)
            self.client.delete("/api/upload-tickets/" + issued.json["ticket"], headers=headers)
            self.assertEqual(self.client.post("/api/upload-tickets", headers=headers).status_code, 429)
            self.assertEqual(self.client.post("/api/upload-tickets", headers=other,
                             environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code, 201)
            self.assertFalse(upload_attempts)

    def test_ticket_and_chunk_reservations_share_a_rate_clock(self):
        headers = {"X-Owner-Key": self.owner_key}
        route = "/api/chunked-uploads/" + "7" * 32 + "/mp4"
        metadata = {"filename": "file.mp4", "size": 12, "fields": {"preset": "480p"}}
        with patch("backend.app.TICKET_RATE_LIMIT", 2), patch("backend.app.durable_media") as storage:
            storage.open_file.return_value = {"part_bytes": 4, "parts": [], "ready": False}
            self.assertEqual(self.client.post("/api/upload-tickets", headers=headers).status_code, 201)
            self.assertEqual(self.client.post(route, headers=headers, json=metadata).status_code, 200)
            self.assertEqual(self.client.post("/api/upload-tickets", headers=headers).status_code, 429)

    def test_duplicate_ticket_cannot_cancel_inflight_upload(self):
        headers = {"X-Owner-Key": self.owner_key}
        ticket = self.client.post("/api/upload-tickets", headers=headers).json["ticket"]
        url = f"/api/upload-tickets/{ticket}"

        def replay_while_probing(path):
            with app.test_client() as client:
                self.assertEqual(client.post(url, headers=headers).status_code, 409)
            return {"width": 640, "height": 360, "resolution": "640 x 360", "duration": 1}

        with patch("backend.app.video_info", side_effect=replay_while_probing), patch("backend.app.JOB_EXECUTOR.submit") as submit:
            response = self.client.post(url, headers=headers, data={
                "owner_key": self.owner_key, "preset": "720p",
                "video": (io.BytesIO(b"fixture"), "clip.mp4"),
            })
        self.assertEqual(response.status_code, 201)
        job_id = response.json["id"]
        try:
            self.assertEqual(self.client.post(url, headers=headers).status_code, 409)
            self.client.delete(url, headers=headers)
        finally:
            for call in submit.call_args_list:
                worker, *args = call.args
                worker(*args)
            self.client.delete(f"/api/jobs/{job_id}", headers=headers)

    def test_expired_encode_deadline_never_launches_another_process(self):
        job_id = "expired-encode"
        with lock:
            jobs[job_id] = {"id": job_id, "status": "Processing"}
        try:
            with patch("backend.app.subprocess.Popen") as launch:
                code, notes = run_ffmpeg(["ffmpeg"], job_id, 1, deadline=time.monotonic() - 1)
            self.assertNotEqual(code, 0)
            self.assertIn("FFmpeg exceeded its processing time limit.", notes)
            launch.assert_not_called()
        finally:
            with lock:
                jobs.pop(job_id, None)

    def test_restore_os_error_does_not_strand_processing_job(self):
        job_id = "restore-err"
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            output = Path(directory) / "output.mp4"
            with lock:
                jobs[job_id] = {"id": job_id, "status": "Queued"}
                created[job_id] = time.time()
                source_refcounts[source.name] = 1
            try:
                with patch("backend.app.durable_media") as storage, patch("backend.app.state_store", None):
                    storage.restore.side_effect = OSError("simulated disk failure")
                    storage.file_info.return_value = {"ready": True, "size": 12}
                    run_job(job_id, source, output, "720p")
                    self.assertEqual(jobs[job_id]["status"], "Failed")
                    self.assertIn(job_id, retry_sources)
                    self.assertEqual(source_refcounts[source.name], 1)
            finally:
                with lock:
                    jobs.pop(job_id, None)
                    created.pop(job_id, None)
                    retry_sources.pop(job_id, None)
                    source_refcounts.pop(source.name, None)

    def test_cancel_upload_during_probe_prevents_all_sibling_jobs(self):
        headers = {"X-Owner-Key": self.owner_key}
        ticket = self.client.post("/api/upload-tickets", headers=headers).json["ticket"]
        url = f"/api/upload-tickets/{ticket}"

        def cancel_while_probing(path):
            with app.test_client() as client:
                self.assertEqual(client.delete(url, headers=headers).status_code, 200)
            return {"width": 640, "height": 360, "resolution": "640 x 360", "duration": 1}

        with patch("backend.app.video_info", side_effect=cancel_while_probing), patch("backend.app.JOB_EXECUTOR.submit") as submit:
            response = self.client.post(url, headers=headers, data={
                "owner_key": self.owner_key, "presets": "1080p,720p",
                "video": (io.BytesIO(b"fixture"), "clip.mp4"),
            })
        self.assertEqual(response.status_code, 409)
        submit.assert_not_called()

    def test_ticket_cancels_only_owners_siblings_after_admission(self):
        headers = {"X-Owner-Key": self.owner_key}
        ticket = self.client.post("/api/upload-tickets", headers=headers).json["ticket"]
        url = f"/api/upload-tickets/{ticket}"
        info = {"width": 640, "height": 360, "resolution": "640 x 360", "duration": 1}
        with patch("backend.app.video_info", return_value=info), patch("backend.app.JOB_EXECUTOR.submit") as submit:
            response = self.client.post(url, headers=headers, data={
                "owner_key": self.owner_key, "presets": "1080p,720p",
                "video": (io.BytesIO(b"fixture"), "clip.mp4"),
            })
        self.assertEqual(response.status_code, 201)
        ids = [job["id"] for job in response.json["jobs"]]
        try:
            self.client.delete(url, headers={"X-Owner-Key": "b" * OWNER_KEY_MIN_LENGTH})
            self.assertEqual([jobs[i]["status"] for i in ids], ["Queued", "Queued"])
            self.assertEqual(self.client.delete(url, headers=headers).status_code, 200)
            self.assertEqual([jobs[i]["status"] for i in ids], ["Cancelled", "Cancelled"])
        finally:
            for call in submit.call_args_list:
                worker, *args = call.args
                worker(*args)
            for i in ids:
                self.client.delete(f"/api/jobs/{i}", headers=headers)

    def test_timeout_can_retry_without_upload_once(self):
        with patch("backend.app.video_info", return_value={"width": 640, "height": 360, "duration": 1}):
            self.check_retryable_timeout()

    def check_retryable_timeout(self):
        job_id = "synthetic-timeout-test"
        headers = {"X-Owner-Key": self.owner_key}
        with tempfile.TemporaryDirectory() as dirname:
            source, output = Path(dirname) / "input.mp4", Path(dirname) / "output.mp4"
            source.write_bytes(b"synthetic fixture")
            with lock:
                jobs[job_id] = {"id": job_id, "status": "Queued", "owner_hash": owner_key_hash(self.owner_key)}
                source_refcounts[source.name] = 1
            try:
                with patch(
                    "backend.app.run_ffmpeg", return_value=(1, ["FFmpeg exceeded its processing time limit."])
                ):
                    run_job(job_id, source, output, "480p")
                    self.assertGreater(self.client.get("/api/jobs", headers=headers).json[0]["retry_until"], time.time())
                    self.assertTrue(source.is_file())
                    with patch("backend.app.JOB_EXECUTOR.submit") as submit:
                        self.assertEqual(self.client.post(f"/api/jobs/{job_id}/retry", headers=headers).status_code, 202)
                    worker, *args = submit.call_args.args
                    worker(*args, **submit.call_args.kwargs)
                    self.assertEqual(jobs[job_id]["status"], "Failed")
                    self.assertNotIn(job_id, retry_sources)
                    self.assertFalse(source.exists())
            finally:
                with lock:
                    retry_sources.pop(job_id, None)
                    jobs.pop(job_id, None)
                    created.pop(job_id, None)
                    source_refcounts.pop(source.name, None)

    def test_unretryable_error_and_expired_source_do_not_offer_retry(self):
        job_id = "synthetic-retry-expiry"
        headers = {"X-Owner-Key": self.owner_key}
        with tempfile.TemporaryDirectory() as dirname:
            source, output = Path(dirname) / "input.mp4", Path(dirname) / "output.mp4"
            source.write_bytes(b"synthetic fixture")
            with lock:
                jobs[job_id] = {"id": job_id, "status": "Queued", "owner_hash": owner_key_hash(self.owner_key)}
                source_refcounts[source.name] = 1
            try:
                with patch("backend.app.video_info", return_value={"width": 640, "height": 360, "duration": 1}), patch(
                    "backend.app.run_ffmpeg", return_value=(1, ["Invalid input"])
                ):
                    run_job(job_id, source, output, "480p")
                self.assertEqual(jobs[job_id]["status"], "Failed")
                self.assertFalse(source.exists())
                self.assertNotIn(job_id, retry_sources)

                source.write_bytes(b"synthetic expired fixture")
                with lock:
                    source_refcounts[source.name] = 1
                    retry_sources[job_id] = RetrySource(source, output, ("480p",), source.stat().st_size, time.time() - 10)
                resp = self.client.post(f"/api/jobs/{job_id}/retry", headers=headers)
                self.assertEqual(resp.status_code, 409)
                self.assertFalse(source.exists())
                self.assertNotIn(job_id, retry_sources)
            finally:
                with lock:
                    retry_sources.pop(job_id, None)
                    jobs.pop(job_id, None)
                    created.pop(job_id, None)
                    source_refcounts.pop(source.name, None)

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

    def test_health_endpoint(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "ok")

    def test_health_unavailable_when_required_executable_missing(self):
        with patch("backend.app.shutil.which", side_effect=lambda name: None if name == "ffprobe" else "/usr/bin/ffmpeg"):
            response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json["status"], "error")
        self.assertFalse(response.json["ffprobe"])

    def test_probe_ignores_attached_cover_art(self):
        fake = type("Result", (), {"stdout": '{"streams":[{"codec_type":"video","width":300,"height":300,"disposition":{"attached_pic":1}},{"codec_type":"video","width":640,"height":360}],"format":{"duration":"2"}}'})()
        with patch("backend.app.subprocess.run", return_value=fake):
            self.assertEqual(video_info("sample.mp4")["width"], 640)

    @unittest.skipUnless(SERVE_FRONTEND, "Frontend is disabled")
    def test_public_frontend_files_are_served(self):
        for path in (
            "/privacy.html", "/terms.html", "/compress-video-to-size.html", "/robots.txt", "/sitemap.xml",
        ):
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

    def test_output_validation_rejects_short_truncation_and_lost_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output.mp4"
            output.write_bytes(b"fixture")
            source_info = {"duration": 1, "has_audio": True}
            with patch("backend.app.video_info", return_value={"duration": 0.1, "width": 640, "height": 360, "has_audio": True}):
                self.assertEqual(validate_output(output, source_info), "duration mismatch")
            with patch("backend.app.video_info", return_value={"duration": 1, "width": 640, "height": 360, "has_audio": False}):
                self.assertEqual(validate_output(output, source_info), "missing audio")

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

    def test_ffmpeg_watchdog_renews_only_for_advancing_media_time(self):
        from unittest.mock import Mock

        job_id = "watchdog-test"
        for maximum_runtime, expected_timeout in ((3600, 280), (250, 250)):
            with self.subTest(maximum_runtime=maximum_runtime):
                now = 0
                alarms = []

                def create_timer(delay, callback):
                    timer = Mock()
                    timer.start.side_effect = lambda: alarms.append((now + delay, callback))
                    return timer

                def advance(to):
                    nonlocal now
                    while alarms and alarms[0][0] <= to:
                        now, callback = alarms.pop(0)
                        callback()
                    now = to

                def progress_lines():
                    advance(100)
                    yield "out_time_us=600000"
                    advance(180)
                    process.kill.assert_not_called()
                    yield "out_time_ms=600000"
                    advance(expected_timeout - 1)
                    process.kill.assert_not_called()
                    advance(expected_timeout)

                process = Mock(stdout=Mock())
                process.stdout.__iter__ = lambda _: progress_lines()
                process.poll.return_value = None
                process.kill.side_effect = lambda: setattr(process.poll, "return_value", -9)
                process.wait.return_value = -9
                with patch.dict(jobs, {job_id: {"status": "Processing", "progress": 0}}), patch(
                    "backend.app.subprocess.Popen", return_value=process
                ), patch("backend.app.threading.Timer", side_effect=create_timer), patch(
                    "backend.app.time.monotonic", side_effect=lambda: now
                ), patch("backend.app.MAX_JOB_TIMEOUT_SECONDS", maximum_runtime):
                    code, notes = run_ffmpeg(["ffmpeg"], job_id, 1_000_000)
                    self.assertEqual(jobs[job_id]["progress"], 60)
                    self.assertEqual(code, -9)
                    self.assertIn("FFmpeg exceeded its processing time limit.", notes)
                    process.kill.assert_called_once()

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

    def test_review_uses_private_converted_file_and_preserves_download(self):
        job_id = "review-output"
        headers = {"X-Owner-Key": self.owner_key}
        job = {
            "owner_hash": owner_key_hash(self.owner_key),
            "status": "Done",
            "output": "converted.mp4",
        }
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            output = folder / job["output"]
            output.write_bytes(b"converted video")
            with patch("backend.app.CONVERTED", folder), patch.dict(jobs, {job_id: job}):
                with self.client.get(f"/api/preview/{job_id}", headers=headers) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data, b"converted video")
                    self.assertEqual(response.mimetype, "video/mp4")
                    self.assertTrue(response.headers["Content-Disposition"].startswith("inline"))
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                with self.client.get(f"/api/download/{job_id}", headers=headers) as response:
                    self.assertTrue(response.headers["Content-Disposition"].startswith("attachment"))
                wrong_owner = self.client.get(f"/api/preview/{job_id}", headers={"X-Owner-Key": "b" * OWNER_KEY_MIN_LENGTH})
                self.assertEqual(wrong_owner.status_code, 404)
                output.unlink()
                self.assertEqual(self.client.get(f"/api/preview/{job_id}", headers=headers).status_code, 404)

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

    def test_upload_checks_temporary_disk_space_before_saving(self):
        with patch("backend.app.shutil.disk_usage") as disk_usage, patch("backend.app.video_info") as probe:
            disk_usage.return_value.free = 0
            response = self.client.post(
                "/api/upload",
                data={"owner_key": self.owner_key, "video": (io.BytesIO(b"1234"), "clip.mp4")},
            )
        self.assertEqual(response.status_code, 507)
        probe.assert_not_called()

    def test_upload_limit_counts_file_bytes_separately_from_multipart_fields(self):
        with patch("backend.app.MAX_UPLOAD_BYTES", 4), patch(
            "backend.app.video_info", side_effect=ValueError("test fixture")
        ) as probe:
            at_limit = self.client.post(
                "/api/upload",
                data={"owner_key": self.owner_key, "video": (io.BytesIO(b"1234"), "clip.mp4")},
            )
            self.assertEqual(at_limit.status_code, 400)
            self.assertIn("recognized as a valid video", at_limit.json["error"])
            over_limit = self.client.post(
                "/api/upload",
                data={"owner_key": self.owner_key, "video": (io.BytesIO(b"12345"), "clip.mp4")},
            )
            self.assertEqual(over_limit.status_code, 413)
            self.assertEqual(over_limit.json["error"], "File is larger than the 750 MB limit.")
            probe.assert_called_once()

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

    def test_fit_preset_box_is_orientation_aware(self):
        self.assertEqual(fit_preset_box(1080, 1920, "1080p")[:2], (1080, 1920))
        self.assertEqual(fit_preset_box(1080, 1920, "720p")[:2], (720, 1280))
        self.assertEqual(fit_preset_box(1920, 1080, "720p")[:2], (1280, 720))

    def test_convert_rejects_excessive_input_resolution_before_queueing(self):
        with patch("backend.app.CONVERSION_MEMORY_PROFILE", True), patch(
            "backend.app.video_info", return_value={"duration": 5, "width": 7680, "height": 4320}
        ), patch("backend.app.JOB_EXECUTOR.submit") as submit:
            response = self.client.post("/api/upload", data={
                "video": (io.BytesIO(b"fixture"), "8k.mp4"),
                "owner_key": self.owner_key, "operation": "convert", "preset": "1080p",
            })
        self.assertEqual(response.status_code, 422)
        submit.assert_not_called()

    def test_per_owner_active_job_limit(self):
        with patch("backend.app.MAX_OWNER_ACTIVE_JOBS", 1), patch(
            "backend.app.video_info", return_value={"duration": 5, "width": 640, "height": 360, "resolution": "640 × 360"}
        ), patch("backend.app.JOB_EXECUTOR.submit") as submit:
            response = self.client.post("/api/upload", data={
                "video": (io.BytesIO(b"fixture"), "multi.mp4"),
                "owner_key": self.owner_key, "operation": "convert", "presets": "480p,720p",
            })
        self.assertEqual(response.status_code, 429)
        submit.assert_not_called()

    def test_media_token_authorizes_preview_and_download_without_owner_key_in_url(self):
        job_id = "token-test-job"
        headers = {"X-Owner-Key": self.owner_key}
        job = {
            "id": job_id,
            "owner_hash": owner_key_hash(self.owner_key),
            "status": "Done",
            "filename": "demo.mov",
            "operation": "convert",
            "preset": "720p",
            "output": "converted.mp4",
        }
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "converted.mp4").write_bytes(b"mp4-bytes")
            with patch("backend.app.CONVERTED", folder), patch.dict(jobs, {job_id: job}):
                other_resp = self.client.post(
                    f"/api/jobs/{job_id}/media-token",
                    headers={"X-Owner-Key": "b" * OWNER_KEY_MIN_LENGTH},
                )
                self.assertEqual(other_resp.status_code, 404)

                token_resp = self.client.post(f"/api/jobs/{job_id}/media-token", headers=headers)
                self.assertEqual(token_resp.status_code, 200)
                token = token_resp.json["token"]

                with self.client.get(f"/api/preview/{job_id}", query_string={"token": token}) as preview:
                    self.assertEqual(preview.status_code, 200)
                    self.assertEqual(preview.data, b"mp4-bytes")

                with self.client.get(f"/api/download/{job_id}", query_string={"token": token}) as download:
                    self.assertEqual(download.status_code, 200)
                    self.assertIn("demo-720p.mp4", download.headers["Content-Disposition"])

                with self.client.get(f"/api/preview/{job_id}", query_string={"token": "0.bad"}) as bad:
                    self.assertEqual(bad.status_code, 404)

                with self.client.get(f"/api/preview/{job_id}", query_string={"owner_key": self.owner_key}) as owner_url:
                    self.assertEqual(owner_url.status_code, 404)

    def test_video_info_handles_string_level(self):
        fake_result = type("Result", (), {
            "stdout": '{"streams":[{"codec_type":"video","codec_name":"h264","codec_tag_string":"avc1","profile":"High","pix_fmt":"yuv420p","field_order":"progressive","level":"41","width":1280,"height":720}],"format":{"duration":"2"}}'
        })()
        with patch("backend.app.subprocess.run", return_value=fake_result):
            details = video_info("sample.mp4")
        self.assertTrue(details["copy_compatible_video"])


if __name__ == "__main__":
    unittest.main()
