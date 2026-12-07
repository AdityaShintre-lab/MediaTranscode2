import io
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from backend.app import app, CONVERTED, UPLOADS, OWNER_KEY_MIN_LENGTH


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
                if extra.get("compression") == "strict":
                    self.assertLessEqual(output.stat().st_size, int(extra["target_size_mb"]) * 1024 * 1024)
                    probe = subprocess.run(
                        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                         "stream=width,height", "-of", "csv=p=0", str(output)],
                        capture_output=True, text=True, check=True, timeout=30,
                    )
                    self.assertEqual(probe.stdout.strip(), "320,240")
                source_size = len(extra.get("video_bytes", self.video_bytes))
                expected_change = round((1 - output.stat().st_size / source_size) * 100, 1)
                self.assertEqual(latest[job_id]["size_change_percent"], expected_change)
            cleanup_deadline = time.time() + 3
            while (UPLOADS / source_name).exists() and time.time() < cleanup_deadline:
                time.sleep(0.1)
            self.assertFalse((UPLOADS / source_name).exists(), "Shared upload source was not released after all outputs finished")
        finally:
            for job_id in ids:
                self.client.delete(f"/api/jobs/{job_id}", headers={"X-Owner-Key": self.owner})

    def test_multiple_quality_outputs_from_one_upload(self):
        self.run_upload({"operation": "convert", "preset": "480p", "presets": "480p,720p"})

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

    def test_strict_compression_respects_limit_and_preserves_resolution(self):
        self.run_upload({"operation": "compress", "compression": "strict", "target_size_mb": "1"})

    def test_balanced_compression_creates_mp4(self):
        self.run_upload({"operation": "compress", "preset": "480p", "compression": "balanced"})


if __name__ == "__main__":
    unittest.main()
