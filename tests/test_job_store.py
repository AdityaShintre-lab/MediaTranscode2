import os
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from backend.job_store import JobStore, JobStoreError

ROOT = Path(__file__).resolve().parents[1]


class JobStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.url = "sqlite:///" + str(Path(self.temp.name) / "jobs.sqlite3")

    def urls(self):
        yield self.url
        if os.environ.get("TEST_POSTGRES_URL"):
            yield os.environ["TEST_POSTGRES_URL"]

    def test_atomic_updates_reopen_and_exclusive_processor(self):
        for url in self.urls():
            with self.subTest(url=url.split(":", 1)[0]):
                record = {"job": {"id": "test-record", "status": "Queued"}, "created_at": 100.0, "retry": None}
                store = JobStore(url)
                try:
                    store.write(deleted=[record["job"]["id"]])
                    store.write([record])
                    with self.assertRaises(JobStoreError):
                        JobStore(url)
                    updated = {**record, "job": {**record["job"], "status": "Done"}}
                    with self.assertRaises(JobStoreError):
                        store.write([updated, updated])
                    self.assertIn(record, store.read())
                    store.write([updated])
                finally:
                    store.close()
                reopened = JobStore(url)
                try:
                    self.assertIn(updated, reopened.read())
                    reopened.write(deleted=[record["job"]["id"]])
                    self.assertNotIn(updated, reopened.read())
                finally:
                    reopened.close()

    def test_restart_restores_multiresolution_jobs_then_preserves_completed_output(self):
        for url in self.urls():
            with self.subTest(url=url.split(":", 1)[0]), tempfile.TemporaryDirectory() as folder:
                data = Path(folder)
                env = {**os.environ, "DATA_DIR": str(data), "JOB_DATABASE_URL": url, "CLEANUP_AFTER_HOURS": "0", "MAX_CONCURRENT_JOBS": "1"}
                env.pop("FLASK_DEBUG", None)
                store = JobStore(url)
                try:
                    store.write(deleted=[entry["job"]["id"] for entry in store.read()])
                finally:
                    store.close()
                fixture = data / "input.mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24", "-t", "1", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", str(fixture)], check=True, timeout=30)
                self.child(env, '''
from unittest.mock import patch
from pathlib import Path
from backend.app import app
import os
client = app.test_client()
with patch("backend.app.JOB_EXECUTOR.submit"):
    with (Path(os.environ["DATA_DIR"]) / "input.mp4").open("rb") as video:
        response = client.post("/api/upload", data={"video": (video, "sample.mp4"), "owner_key": "a" * 64, "presets": "480p,720p"})
        assert response.status_code == 201, response.json
        assert len(response.json["jobs"]) == 2
''')
                store = JobStore(url)
                try:
                    rows = store.read()
                    self.assertEqual(len(rows), 2)
                    rows[0]["job"]["status"] = "Processing"
                    store.write(rows)
                    source = data / "uploads" / rows[0]["job"]["source_file"]
                    self.assertTrue(source.is_file())
                finally:
                    store.close()
                self.child(env, '''
from backend.app import app
import time
client = app.test_client()
headers = {"X-Owner-Key": "a" * 64}
for _ in range(200):
    jobs = client.get("/api/jobs", headers=headers).json
    if all(job["status"] == "Done" for job in jobs):
        break
    time.sleep(.1)
assert len(jobs) == 2 and all(job["status"] == "Done" for job in jobs), jobs
assert client.get("/api/jobs", headers={"X-Owner-Key": "b" * 64}).json == []
for job in jobs:
    assert client.get("/api/download/" + job["id"], headers=headers).status_code == 200
''')
                self.assertFalse(source.exists())
                self.child(env, '''
from backend.app import app
client = app.test_client()
headers = {"X-Owner-Key": "a" * 64}
jobs = client.get("/api/jobs", headers=headers).json
assert len(jobs) == 2 and all(job["status"] == "Done" for job in jobs), jobs
assert client.get("/api/download/" + jobs[0]["id"], headers={"X-Owner-Key": "b" * 64}).status_code == 404
assert client.delete("/api/jobs/" + jobs[0]["id"], headers=headers).status_code == 200
''')
                self.child(env, '''
from backend.app import app
client = app.test_client()
headers = {"X-Owner-Key": "a" * 64}
jobs = client.get("/api/jobs", headers=headers).json
assert len(jobs) == 1 and jobs[0]["status"] == "Done", jobs
assert client.get("/api/download/" + jobs[0]["id"], headers=headers).status_code == 200
''')
                store = JobStore(url)
                try:
                    store.write(deleted=[entry["job"]["id"] for entry in store.read()])
                finally:
                    store.close()

    def test_recovery_keeps_cancellation_and_handles_missing_media(self):
        data = Path(self.temp.name)
        base = {"filename": "sample.mp4", "source_file": "source_sample.mp4", "preset": "720p", "operation": "convert", "compression": "", "progress": 15, "owner_hash": "0" * 64}
        ids = ["a" * 10, "b" * 10, "c" * 10]
        store = JobStore(self.url)
        try:
            store.write([{"job": {**base, "id": job_id, "status": status, "output": f"{job_id}_sample_720p.mp4"}, "created_at": time.time()} for job_id, status in zip(ids, ["Processing", "Done", "Cancelled"])])
        finally:
            store.close()
        self.child({**os.environ, "DATA_DIR": str(data), "JOB_DATABASE_URL": self.url, "CLEANUP_AFTER_HOURS": "0"}, '''
from backend.app import jobs
assert jobs["a" * 10]["status"] == "Failed"
assert jobs["b" * 10]["status"] == "Failed"
assert jobs["c" * 10]["status"] == "Cancelled"
''')

    def test_persistence_failure_does_not_acknowledge_upload_or_cancellation(self):
        env = {**os.environ, "DATA_DIR": self.temp.name, "JOB_DATABASE_URL": self.url, "CLEANUP_AFTER_HOURS": "0"}
        self.child(env, '''
from unittest.mock import patch
import io
from backend.app import app, jobs, state_store, UPLOADS
from backend.job_store import JobStoreError
client = app.test_client()
headers = {"X-Owner-Key": "a" * 64}
def data():
    return {"video": (io.BytesIO(b"fixture"), "sample.mp4"), "owner_key": "a" * 64}
info = {"duration": 1, "width": 640, "height": 360, "resolution": "640 x 360"}
with patch("backend.app.video_info", return_value=info), patch("backend.app.JOB_EXECUTOR.submit") as submit:
    with patch.object(state_store, "write", side_effect=JobStoreError("unavailable")):
        assert client.post("/api/upload", data=data()).status_code == 503
    assert not jobs and not list(UPLOADS.iterdir()) and not submit.called
    result = client.post("/api/upload", data=data())
    assert result.status_code == 201, result.json
    job_id = result.json["id"]
    with patch.object(state_store, "write", side_effect=JobStoreError("unavailable")):
        assert client.post(f"/api/jobs/{job_id}/cancel", headers=headers).status_code == 503
    assert jobs[job_id]["status"] == "Queued"
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=headers).status_code == 200
    assert jobs[job_id]["status"] == "Cancelled"
''')
        self.child(env, '''
from backend.app import jobs, UPLOADS
assert len(jobs) == 1 and list(jobs.values())[0]["status"] == "Cancelled"
assert not list(UPLOADS.iterdir())
''')

    def test_retry_lease_recovery_and_expiry(self):
        from hashlib import sha256
        data = Path(self.temp.name)
        uploads = data / "uploads"
        uploads.mkdir()
        now = time.time()
        base = {"filename": "sample.mp4", "preset": "720p", "operation": "convert", "compression": "", "progress": 15, "status": "Failed", "owner_hash": sha256(("a" * 64).encode()).hexdigest(), "output": ""}
        records = []
        for job_id, expires in (("a" * 10, now + 500), ("b" * 10, now - 1)):
            source_name = f"{job_id}_sample.mp4"
            (uploads / source_name).write_bytes(b"fixture")
            records.append({"job": {**base, "id": job_id, "source_file": source_name}, "created_at": now, "retry": {"expires": expires, "size": 7, "part_bytes": 0}})
        store = JobStore(self.url)
        try:
            store.write(records)
        finally:
            store.close()
        self.child({**os.environ, "DATA_DIR": self.temp.name, "JOB_DATABASE_URL": self.url, "CLEANUP_AFTER_HOURS": "0"}, '''
from unittest.mock import patch
from backend.app import app, UPLOADS
client = app.test_client()
headers = {"X-Owner-Key": "a" * 64}
listed = {job["id"]: job for job in client.get("/api/jobs", headers=headers).json}
assert "retry_until" in listed["a" * 10]
assert "retry_until" not in listed["b" * 10]
assert (UPLOADS / (("a" * 10) + "_sample.mp4")).is_file()
assert not (UPLOADS / (("b" * 10) + "_sample.mp4")).exists()
with patch("backend.app.JOB_EXECUTOR.submit"):
    assert client.post("/api/jobs/" + "a" * 10 + "/retry", headers={"X-Owner-Key": "b" * 64}).status_code == 404
    assert client.post("/api/jobs/" + "a" * 10 + "/retry", headers=headers).status_code == 202
    assert client.post("/api/jobs/" + "a" * 10 + "/retry", headers=headers).status_code == 409
''')
        store = JobStore(self.url)
        try:
            record = next(entry for entry in store.read() if entry["job"]["id"] == "a" * 10)
            self.assertEqual(record["job"]["status"], "Queued")
            self.assertTrue(record["job"]["retry_used"])
            self.assertIsNone(record["retry"])
        finally:
            store.close()

    def test_invalid_nonfinite_media_duration_is_rejected(self):
        from backend.app import JobError, video_info
        for value in ("NaN", "Infinity", "-Infinity"):
            response = {"format": {"duration": value}, "streams": [{"codec_type": "video", "width": 640, "height": 360}]}
            with patch("backend.app.subprocess.run", return_value=subprocess.CompletedProcess([], 0, json.dumps(response), "")):
                with self.assertRaises(JobError):
                    video_info(Path("sample.mp4"))

    def child(self, env, code):
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
