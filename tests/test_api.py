import io
import unittest

from backend.app import app, OWNER_KEY_MIN_LENGTH, jobs, created, lock, owner_key_hash


class MediaTranscodeAPITests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.owner_key = "a" * OWNER_KEY_MIN_LENGTH

    def test_health_endpoint(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "ok")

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
