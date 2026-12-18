"""Optional staging-only D1 ledger and R2 chunk storage via a private Sites Worker."""
import hashlib
import os
import shutil
import time
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import requests

if __package__:
    from .job_store import JobStoreError
else:
    from job_store import JobStoreError

PART_BYTES = 4 * 1024 * 1024


class StorageError(JobStoreError):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def file_key(kind, path):
    return kind + "_" + hashlib.sha256(Path(path).name.encode()).hexdigest()


class SiteStorage:
    def __init__(self, url, token, secret, *, allow_local=False):
        parsed = urlsplit(url)
        local = allow_local and parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}
        if not (parsed.scheme == "https" or local) or not parsed.hostname or parsed.path not in ("", "/") or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise StorageError("Set a dedicated HTTPS storage origin.")
        if len(secret) < 48 or (not token and not local):
            raise StorageError("Private storage requires server-only credentials.")
        self.url = url.rstrip("/") + "/internal"
        self.headers = {"X-Storage-Secret": secret}
        self._connections = threading.local()
        # Bounded lock striping coalesces concurrent Range/download hydration without
        # retaining an unbounded table of file locks.
        self._restore_locks = [threading.Lock() for _ in range(32)]
        if token:
            self.headers["OAI-Sites-Authorization"] = "Bearer " + token
        self.epoch = uuid.uuid4().hex
        self._request("POST", "/claim", json={"epoch": self.epoch}, retry=False)
        self.headers["X-Processor-Epoch"] = self.epoch

    @classmethod
    def from_env(cls):
        return cls(os.environ["SITE_STORAGE_URL"], os.environ.get("SITE_STORAGE_TOKEN", ""),
                   os.environ.get("SITE_STORAGE_SECRET", ""),
                   allow_local=os.environ.get("SITE_STORAGE_LOCAL_TEST") == "1")

    def _request(self, method, route, *, binary=False, retry=True, **kwargs):
        if not hasattr(self._connections, "session"):
            self._connections.session = requests.Session()
        for attempt in range(2 if retry else 1):
            try:
                with self._connections.session.request(method, self.url + route, headers=self.headers, timeout=(10, 60),
                                      allow_redirects=False, **kwargs) as response:
                    if response.ok and response.status_code < 300:
                        return response.content if binary else response.json()
                    status = response.status_code
                    if status >= 500 and retry and attempt == 0:
                        time.sleep(.25)
                        continue
                    if status == 404:
                        raise StorageError("Private file not found.", 404)
                    if status == 409:
                        raise StorageError("Storage update conflicts with a saved or replaced operation.", 409)
                    if status == 507:
                        raise StorageError("Staging storage is full. Delete old converted videos and try again.", 507)
                    if status == 400:
                        raise StorageError("The private storage rejected the file data.", 400)
                    raise StorageError("Private storage is temporarily unavailable.")
            except (requests.RequestException, ValueError):
                if retry and attempt == 0:
                    time.sleep(.25)
                    continue
                raise StorageError("Private storage is temporarily unavailable.") from None

    def read(self):
        return self._request("GET", "/jobs")["records"]

    def write(self, records=(), *, deleted=()):
        if records or deleted:
            self._request("POST", "/jobs", json={"records": list(records), "deleted": list(deleted)})

    def open_file(self, key, size, metadata=None):
        return self._request("POST", "/files", json={"key": key, "size": size, "metadata": metadata or {}})

    def file_info(self, key):
        try:
            return self._request("GET", "/files", params={"key": key})
        except StorageError as error:
            if error.status == 404:
                return None
            raise

    def ready(self, key):
        info = self.file_info(key)
        return bool(info and info["ready"])

    def put_part(self, key, index, data, sha):
        if len(data) > PART_BYTES or hashlib.sha256(data).hexdigest() != sha:
            raise StorageError("Part checksum mismatch.", 400)
        self._request("PUT", "/part", params={"key": key, "index": index, "sha": sha}, data=data)

    def complete(self, key):
        return self._request("POST", "/complete", params={"key": key})

    def save_file(self, key, path):
        path = Path(path)
        info = self.open_file(key, path.stat().st_size)
        parts = {p["idx"]: p["sha"] for p in info["parts"]}
        with path.open("rb") as stream:
            index = 0
            while data := stream.read(PART_BYTES):
                sha = hashlib.sha256(data).hexdigest()
                if parts.get(index) != sha:
                    self.put_part(key, index, data, sha)
                index += 1
        if not info["ready"]:
            self.complete(key)

    def restore(self, key, destination):
        # Several browser Range requests may arrive together after an instance restart.
        with self._restore_locks[int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % len(self._restore_locks)]:
            return self._restore(key, destination)

    def _restore(self, key, destination):
        destination = Path(destination)
        info = self.file_info(key)
        if not info or not info["ready"]:
            return False
        if destination.is_file() and destination.stat().st_size == info["size"]:
            return True
        if shutil.disk_usage(destination.parent).free < info["size"] + 100 * 1024 * 1024:
            raise StorageError("The conversion server is low on temporary disk space.", 507)
        temporary = destination.with_name(destination.name + "." + uuid.uuid4().hex + ".durable-part")
        try:
            with temporary.open("wb") as stream:
                for index, part in enumerate(info["parts"]):
                    if part["idx"] != index:
                        raise StorageError("Stored file has missing parts.")
                    data = self._request("GET", "/part", params={"key": key, "index": index}, binary=True)
                    if len(data) != part["bytes"] or hashlib.sha256(data).hexdigest() != part["sha"]:
                        raise StorageError("Stored file failed its integrity check.")
                    stream.write(data)
            if temporary.stat().st_size != info["size"]:
                raise StorageError("Stored file is incomplete.")
            os.replace(temporary, destination)
            return True
        finally:
            temporary.unlink(missing_ok=True)

    def delete_file(self, key):
        self._request("DELETE", "/files", params={"key": key})

    def collect(self, protected_keys):
        return self._request("POST", "/collect", json={"protected_keys": sorted(set(protected_keys))})
