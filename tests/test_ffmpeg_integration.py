import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from backend.app import run_ffmpeg, saved_parts, video_info, validate_output


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required for integration tests")
class MappedDurationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def test_tag_only_duration_with_nonzero_start(self):
        probe = {
            "format": {"duration": "4.0"},
            "streams": [{"codec_type": "video", "width": 160, "height": 90,
                         "start_time": "2.0", "tags": {"DURATION": "00:00:01.000000000"}}],
        }
        completed = subprocess.CompletedProcess([], 0, stdout=json.dumps(probe), stderr="")
        with patch("backend.app.subprocess.run", return_value=completed):
            info = video_info(self.tmp_path / "tag-only.mkv")
        self.assertEqual(info["mapped_duration_exact"], 1.0)
        self.assertEqual(info["start_time"], "2.0")

    def test_subtitle_tail_does_not_invalidate_video_conversion(self):
        tmp_path = self.tmp_path
        import subprocess
        source_video = tmp_path / "video.mkv"
        subtitle = tmp_path / "subtitle.srt"
        source = tmp_path / "with-subtitle.mkv"
        output = tmp_path / "output.mp4"
        subtitle.write_text("1\n00:00:00,000 --> 00:00:02,000\nhello\n", encoding="utf-8")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25", "-t", "1", "-c:v", "libx264", str(source_video)], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(source_video), "-i", str(subtitle), "-map", "0:v", "-map", "1:s", "-c", "copy", str(source)], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(source), "-map", "0:v:0", "-sn", "-dn", "-c:v", "libx264", str(output)], check=True)
        info = video_info(source)
        assert info["duration_exact"] == 2.0
        assert info["mapped_duration_exact"] == 1.0
        assert validate_output(output, info) is None

        from backend.app import app, OWNER_KEY_MIN_LENGTH
        client = app.test_client()
        owner = "s" * OWNER_KEY_MIN_LENGTH
        response = client.post("/api/upload", data={"video": (io.BytesIO(source.read_bytes()), "subtitle-tail.mkv"), "owner_key": owner, "preset": "480p"})
        assert response.status_code == 201, response.get_data(as_text=True)
        job_id = response.json["id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            job = client.get("/api/jobs", headers={"X-Owner-Key": owner}).json
            status = next(item["status"] for item in job if item["id"] == job_id)
            if status in ("Done", "Failed"):
                break
            time.sleep(0.1)
        assert status == "Done"


    def test_nonzero_start_uses_mapped_timeline(self):
        tmp_path = self.tmp_path
        import subprocess
        video = tmp_path / "video.mkv"
        delayed = tmp_path / "delayed.mkv"
        output = tmp_path / "output.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25", "-t", "1", "-c:v", "libx264", str(video)], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-itsoffset", "1", "-i", str(video), "-c", "copy", str(delayed)], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(delayed), "-map", "0:v:0", "-c:v", "libx264", str(output)], check=True)
        info = video_info(delayed)
        self.assertGreaterEqual(float(info["start_time"]), 1.0)
        # This FFmpeg remux writes a two-second DURATION tag, including the offset.
        # The tag-only fallback must use the tag as reported, without subtracting start_time.
        self.assertEqual(info["mapped_duration_exact"], 2.0)



    def test_mapped_duration_still_rejects_truncated_output(self):
        tmp_path = self.tmp_path
        import subprocess
        source = tmp_path / "source.mkv"
        output = tmp_path / "truncated.mp4"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25", "-t", "3", "-c:v", "libx264", str(source)], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(source), "-t", "1", "-map", "0:v:0", "-c:v", "libx264", str(output)], check=True)
        assert validate_output(output, video_info(source)) == "duration mismatch"


from backend.app import app, CONVERTED, UPLOADS, OWNER_KEY_MIN_LENGTH, lock, upload_attempts


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required for integration tests")
class FFmpegIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as fixture:
            cls.video_path = fixture.name
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24",
                "-f", "lavfi", "-i", "sine=frequency=1000:duration=2",
                "-t", "2", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", cls.video_path,
            ],
            check=True,
            timeout=30,
        )
        with open(cls.video_path, "rb") as handle:
            cls.video_bytes = handle.read()

    @classmethod
    def tearDownClass(cls):
        if os.path.exists(cls.video_path):
            os.remove(cls.video_path)

    def setUp(self):
        self.client = app.test_client()
        self.owner = "c" * OWNER_KEY_MIN_LENGTH
        with lock:
            upload_attempts.clear()

    def run_upload(self, extra):
        data = {
            "owner_key": self.owner,
            "preset": extra.get("preset", "480p"),
            "presets": extra.get("presets", ""),
            "operation": extra.get("operation", "convert"),
            "compression": extra.get("compression", "balanced"),
            "target_size_mb": extra.get("target_size_mb", "0"),
            "video": (io.BytesIO(extra.get("video_bytes", self.video_bytes)), extra.get("filename", "fixture.mp4")),
        }
        response = self.client.post("/api/upload", data=data, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 201, response.json)
        jobs_created = response.json.get("jobs", [response.json])
        ids = [job["id"] for job in jobs_created]
        source_name = jobs_created[0]["source_file"]
        try:
            deadline = time.time() + 60
            latest = {}
            while time.time() < deadline:
                listed = self.client.get("/api/jobs", headers={"X-Owner-Key": self.owner})
                latest = {job["id"]: job for job in listed.json}
                if all(latest.get(job_id, {}).get("status") in ("Done", "Failed", "Cancelled") for job_id in ids):
                    break
                time.sleep(0.3)
            self.assertTrue(all(latest.get(job_id, {}).get("status") == "Done" for job_id in ids), latest)
            for job_id in ids:
                output = CONVERTED / latest[job_id]["output"]
                self.assertTrue(output.exists(), f"Output missing: {output}")
                self.assertGreater(output.stat().st_size, 0)
                source_size = len(extra.get("video_bytes", self.video_bytes))
                expected_change = round((1 - output.stat().st_size / source_size) * 100, 1)
                self.assertEqual(latest[job_id]["size_change_percent"], expected_change)
                if extra.get("verify_streams"):
                    self.assertEqual(latest[job_id]["encoder"], "copy")
                    self.assertEqual(self.stream_hashes(output), extra["verify_streams"])
                if extra.get("verify_audio"):
                    self.assertEqual(self.audio_hash(output), extra["verify_audio"])
                if extra.get("verify_cap_bytes"):
                    self.assertLessEqual(output.stat().st_size, extra["verify_cap_bytes"])
                    streams = json.loads(subprocess.check_output(
                        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name",
                         "-of", "json", output], timeout=30,
                    ))["streams"]
                    self.assertIn({"codec_name": "aac", "codec_type": "audio"}, streams)
            cleanup_deadline = time.time() + 3
            while (UPLOADS / source_name).exists() and time.time() < cleanup_deadline:
                time.sleep(0.1)
            self.assertFalse((UPLOADS / source_name).exists(), "Shared upload source was not released after all outputs finished")
        finally:
            for job_id in ids:
                self.client.delete(f"/api/jobs/{job_id}", headers={"X-Owner-Key": self.owner})

    def test_multiple_quality_outputs_from_one_upload(self):
        self.run_upload({
            "operation": "convert", "presets": "1080p,720p",
            "verify_streams": self.stream_hashes(self.video_path),
        })

    @staticmethod
    def stream_hashes(path):
        return subprocess.check_output(
            ["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-map", "0:a:0",
             "-c", "copy", "-f", "streamhash", "-"],
            timeout=30,
        )

    @staticmethod
    def audio_hash(path):
        return subprocess.check_output(
            ["ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-c", "copy", "-f", "streamhash", "-"],
            timeout=30,
        )

    def test_resize_keeps_original_aac_packets(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = os.path.join(folder, "resize.mp4")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-i", self.video_path, "-vf", "scale=960:540",
                 "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", "-c:a", "copy", fixture],
                check=True, timeout=30,
            )
            with open(fixture, "rb") as video:
                self.run_upload({"filename":"resize.mp4", "video_bytes":video.read(),
                                 "preset":"480p", "verify_audio":self.audio_hash(fixture)})

    def test_matching_resolution_preserves_h264_and_aac_streams(self):
        with tempfile.TemporaryDirectory() as folder:
            fixture = os.path.join(folder, "matching.mov")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-i", self.video_path, "-vf", "scale=640:480",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "copy", fixture],
                check=True,
                timeout=30,
            )
            with open(fixture, "rb") as video:
                self.run_upload({
                    "filename": "matching.mov",
                    "video_bytes": video.read(),
                    "verify_streams": self.stream_hashes(fixture),
                })

    def test_720p_retry_reuses_completed_video_parts(self):
        self.check_checkpoint_retry("720p", False, 160, 90)

    def test_enhanced_1080p_retry_reuses_completed_video_parts(self):
        self.check_checkpoint_retry("1080p", True, 1920, 1080)

    def check_checkpoint_retry(self, preset, enhance, width, height):
        with tempfile.TemporaryDirectory() as directory:
            fixture = os.path.join(directory, "source.mp4")
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=12",
                "-t", "31", "-c:v", "libx264", "-pix_fmt", "yuv444p", fixture,
            ], check=True, timeout=30)
            offsets = []

            def interrupt_once(command, job, duration, **kwargs):
                if "-frames:v" in command:
                    offsets.append(kwargs["offset"])
                    if len(offsets) == 2:
                        return -9, ["Interrupted test encode"]
                return run_ffmpeg(command, job, duration, **kwargs)

            def wait_for(predicate):
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    entries = self.client.get("/api/jobs", headers=headers).json
                    job = next(entry for entry in entries if entry["id"] == job_id)
                    if predicate(job):
                        return job
                    time.sleep(0.05)
                self.fail(f"Unexpected job state: {job}")

            with patch("backend.app.run_ffmpeg", side_effect=interrupt_once):
                with open(fixture, "rb") as source:
                    response = self.client.post("/api/upload", data={
                        "video": (io.BytesIO(source.read()), "checkpoint.mp4"),
                        "owner_key": self.owner, "preset": preset, "enhance": str(enhance).lower(),
                    })
                self.assertEqual(response.status_code, 201)
                job_id = response.json["id"]
                headers = {"X-Owner-Key": self.owner}
                url = f"/api/jobs/{job_id}"

                try:
                    failed = wait_for(lambda job: "retry_until" in job)
                    self.assertEqual(failed["checkpoint_progress"], 48)
                    resumed = self.client.post(url + "/retry", headers=headers)
                    self.assertEqual(resumed.status_code, 202)
                    self.assertEqual(resumed.json["progress"], 48)
                    done = wait_for(lambda job: job["status"] == "Done")
                    output = CONVERTED / done["output"]
                    self.assertEqual(done["enhancement_applied"], enhance)
                    self.assertEqual(offsets, [0, 15_000_000, 15_000_000, 30_000_000])
                    self.assertEqual(subprocess.check_output([
                        "ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height,nb_frames", "-of", "csv=p=0", str(output),
                    ], text=True, timeout=30).strip(), f"{width},{height},372")
                    wait_for(lambda job: not saved_parts(output, job_id))
                finally:
                    self.client.post(url + "/cancel", headers=headers)
                    self.client.delete(url, headers=headers)

    def test_portrait_odd_sized_video_without_audio(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as fixture:
            odd_video = fixture.name
        try:
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=size=241x321:rate=24",
                    "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv444p",
                    odd_video,
                ],
                check=True,
                timeout=30,
            )
            with open(odd_video, "rb") as handle:
                odd_bytes = handle.read()
            self.run_upload({
                "operation": "convert", "preset": "480p",
                "video_bytes": odd_bytes, "filename": "portrait-odd.mp4",
            })
        finally:
            if os.path.exists(odd_video):
                os.remove(odd_video)

    def test_balanced_compression_creates_mp4(self):
        self.run_upload({"operation": "compress", "preset": "480p", "compression": "balanced"})

    def test_target_compression_accepts_fractional_megabytes_and_keeps_audio(self):
        self.run_upload({
            "operation": "compress",
            "compression": "target",
            "target_size_mb": "0.06",
            "verify_cap_bytes": 60_000,
        })


if __name__ == "__main__":
    unittest.main()
