import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
STORAGE = ROOT / "storage"
PART_BYTES = 4 * 1024 * 1024
TEST_SECRET = "storage-test-secret-" * 4


@unittest.skipUnless(shutil.which("node") and (STORAGE / "node_modules/miniflare").is_dir(),
                     "Install storage test dependencies with npm ci in storage/")
class DurablePreviewTests(unittest.TestCase):
    def test_resume_and_recover_after_all_local_files_are_lost(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            fixture = root / "fixture.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=960x540:rate=24", "-t", "1", "-c:v", "libx264",
                            "-threads", "1", "-pix_fmt", "yuv420p", str(fixture)], check=True, timeout=30)
            # A valid MP4 free box makes a real video span more than one storage part.
            padding = PART_BYTES + 65536 - fixture.stat().st_size
            with fixture.open("ab") as stream:
                stream.write(struct.pack(">I4s", padding, b"free"))
                stream.write(b"\0" * (padding - 8))
            process = subprocess.Popen(["node", str(STORAGE / "test/local-service.mjs")], stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, cwd=STORAGE)
            try:
                line = process.stdout.readline()
                if not line:
                    self.fail("Storage emulator did not start: " + process.stderr.read()[-2000:])
                url = json.loads(line)["url"]
                common = {**os.environ, "SITE_STORAGE_URL": url, "SITE_STORAGE_LOCAL_TEST": "1",
                          "SITE_STORAGE_SECRET": TEST_SECRET, "SITE_STORAGE_TOKEN": "",
                          "CLEANUP_AFTER_HOURS": "0", "MAX_CONCURRENT_JOBS": "1", "FIXTURE": str(fixture)}
                common.pop("JOB_DATABASE_URL", None)
                common.pop("FLASK_DEBUG", None)
                common.pop("STAGING_PREVIEW", None)
                def child(step, code):
                    directory = root / f"process-{step}"
                    directory.mkdir()
                    result = subprocess.run([sys.executable, "-c", code],
                                            env={**common, "DATA_DIR": str(directory)}, cwd=ROOT,
                                            capture_output=True, text=True, timeout=120)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    shutil.rmtree(directory)
                child(1, '''
import hashlib, os
from pathlib import Path
from backend.app import app
client=app.test_client()
headers={"X-Owner-Key":"a"*64}
route="/api/chunked-uploads/"+"1"*32+"/mp4"
data=Path(os.environ["FIXTURE"]).read_bytes()
details={"size":len(data),"filename":"fixture.mp4","fields":{"preset":"480p","presets":"480p","trim_start":"0.2","trim_end":"0.7"}}
r=client.post(route,json=details,headers=headers)
assert r.status_code==200 and r.json["parts"]==[],r.json
chunk=data[:r.json["part_bytes"]]
payload={**headers,"X-Part-SHA256":hashlib.sha256(chunk).hexdigest()}
bad=client.put(route+"/0",data=chunk,headers={**payload,"X-Part-SHA256":"0"*64})
assert bad.status_code==400,bad.json
assert client.put(route+"/0",data=chunk,headers={**payload,"X-Owner-Key":"b"*64}).status_code==404
assert client.put(route+"/0",data=chunk,headers=payload).status_code==200
assert client.post(route+"/finish",headers=headers).status_code==409
''')
                child(2, '''
import hashlib,os
from pathlib import Path
from unittest.mock import patch
from backend.app import app, jobs, durable_media, UPLOADS
client=app.test_client()
headers={"X-Owner-Key":"a"*64}
route="/api/chunked-uploads/"+"1"*32+"/mp4"
data=Path(os.environ["FIXTURE"]).read_bytes()
details={"size":len(data),"filename":"fixture.mp4","fields":{"preset":"480p","presets":"480p","trim_start":"0.2","trim_end":"0.7"}}
r=client.post(route,json=details,headers=headers)
assert r.status_code==200 and len(r.json["parts"])==1,r.json
chunk=data[r.json["part_bytes"]:]
assert client.put(route+"/1",data=chunk,headers={**headers,"X-Part-SHA256":hashlib.sha256(chunk).hexdigest()}).status_code==200
with patch("backend.app.JOB_EXECUTOR.submit") as submit:
    # Part zero was stored by the old processor whose local disk was lost;
    # the current processor cached only part one. Fetch exactly the missing
    # range and verify the admitted result, rather than downloading both.
    with patch.object(durable_media,"_request",wraps=durable_media._request) as storage_requests:
        r=client.post(route+"/finish",headers=headers)
    reads=[call.kwargs["params"]["index"] for call in storage_requests.call_args_list
           if call.args==("GET","/part")]
    assert reads==[0],reads
    assert not list(UPLOADS.glob("*.upload-cache"))
    assert r.status_code==201 and len(r.json["jobs"])==1,r.json
    assert r.json["jobs"][0]["trim_start"]==0.2 and r.json["jobs"][0]["trim_end"]==0.7,r.json
    again=client.post(route+"/finish",headers=headers)
    assert again.status_code==200 and again.json["id"]==r.json["id"],again.json
    assert submit.call_count==1
    assert len(jobs)==1
''')
                child(3, '''
import time,subprocess,os,json
from pathlib import Path
from backend.app import app, jobs, UPLOADS, CONVERTED, durable_media
from backend.durable_storage import file_key
client=app.test_client()
headers={"X-Owner-Key":"a"*64}
for _ in range(240):
    found=client.get("/api/jobs",headers=headers).json
    if found and found[0]["status"] in ("Done","Failed"): break
    time.sleep(.25)
assert len(found)==1 and found[0]["status"]=="Done",found
job=found[0]
file=Path(os.environ["DATA_DIR"])/"download.mp4"
r=client.get("/api/download/"+job["id"],headers=headers)
assert r.status_code==200
file.write_bytes(r.data)
probe=json.loads(subprocess.check_output(["ffprobe","-v","error","-show_streams","-show_format","-of","json",str(file)]))
v=next(s for s in probe["streams"] if s["codec_type"]=="video")
assert v["height"]==480 and v["codec_name"]=="h264",v
assert abs(float(probe["format"]["duration"])-0.5)<0.2,probe["format"]
assert client.get("/api/jobs",headers={"X-Owner-Key":"b"*64}).json==[]
# Wait for final cleanup before removing the temporary processor filesystem.
for _ in range(60):
    if not durable_media.file_info(file_key("src",job["source_file"])): break
    time.sleep(.1)
assert not durable_media.file_info(file_key("src",job["source_file"]))
''')
                child(4, '''
from backend.app import app, CONVERTED, durable_media
from backend.durable_storage import file_key
client=app.test_client()
headers={"X-Owner-Key":"a"*64}
jobs=client.get("/api/jobs",headers=headers).json
assert len(jobs)==1 and jobs[0]["status"]=="Done",jobs
job=jobs[0]
path=CONVERTED/job["output"]
assert not path.exists()
assert client.get("/api/download/"+job["id"],headers={"X-Owner-Key":"b"*64}).status_code==404
token=client.post("/api/jobs/"+job["id"]+"/media-token",headers=headers).json["token"]
r=client.get("/api/download/"+job["id"]+"?token="+token)
assert r.status_code==200 and path.is_file()
r.close()
assert client.delete("/api/jobs/"+job["id"],headers=headers).status_code==200
assert not durable_media.file_info(file_key("out",path))
assert not durable_media.read()
''')
            finally:
                process.terminate()
                try:
                    process.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
