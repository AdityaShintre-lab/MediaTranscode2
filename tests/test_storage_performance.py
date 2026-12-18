import hashlib
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from backend.durable_storage import PART_BYTES, SiteStorage, StorageError


class StoragePerformanceTests(unittest.TestCase):
    def setUp(self):
        with patch.object(SiteStorage, "_request", return_value={}):
            self.storage = SiteStorage("http://127.0.0.1", "", "s"*64, allow_local=True)
        self.addCleanup(self.storage._part_pool.shutdown)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.chunks = [b"a"*PART_BYTES, b"b"*PART_BYTES, b"tail"]
        self.info = {"ready":True, "size":sum(map(len,self.chunks)), "parts":[
            {"idx":index, "bytes":len(data), "sha":hashlib.sha256(data).hexdigest()}
            for index,data in enumerate(self.chunks)
        ]}

    def test_complete_cache_promotes_exact_bytes_without_remote_reads(self):
        path = self.root/"cache"
        output = self.root/"source.mp4"
        path.write_bytes(b"".join(self.chunks))
        with patch.object(self.storage,"file_info") as metadata, patch.object(self.storage,"_request") as request:
            self.assertTrue(self.storage.restore("file",output,info=self.info,cache_path=path))
            metadata.assert_not_called()
            request.assert_not_called()
        self.assertEqual(output.read_bytes(),b"".join(self.chunks))
        self.assertFalse(path.exists())

    def test_corrupt_or_missing_cache_range_is_repaired_from_durable_manifest(self):
        path = self.root/"cache"
        output = self.root/"source.mp4"
        with path.open("wb") as stream:
            stream.write(self.chunks[0])
            stream.seek(2*PART_BYTES)
            stream.write(self.chunks[2])
        def remote(_method,_route,*,params,binary):
            self.assertTrue(binary)
            return self.chunks[params["index"]]
        with patch.object(self.storage,"_request",side_effect=remote) as request:
            self.assertTrue(self.storage.restore("file",output,info=self.info,cache_path=path))
            self.assertEqual([call.kwargs["params"]["index"] for call in request.call_args_list],[1])
        self.assertEqual(output.read_bytes(),b"".join(self.chunks))

    def test_cold_restore_overlaps_two_reads_and_preserves_order(self):
        output=self.root/"source.mp4"
        barrier=threading.Barrier(2,timeout=3)
        finished=[]
        def remote(_method,_route,*,params,binary):
            index=params["index"]
            if index<2:
                barrier.wait()
                if index==0: time.sleep(.02)
            finished.append(index)
            return self.chunks[index]
        with patch.object(self.storage,"_request",side_effect=remote):
            self.assertTrue(self.storage.restore("file",output,info=self.info))
        self.assertEqual(finished[0],1)
        self.assertEqual(output.read_bytes(),b"".join(self.chunks))

    def test_failed_remote_integrity_never_promotes_partial_source(self):
        output=self.root/"source.mp4"
        with patch.object(self.storage,"_request",return_value=b"corrupt"):
            with self.assertRaisesRegex(StorageError,"integrity"):
                self.storage.restore("file",output,info=self.info)
        self.assertFalse(output.exists())
        self.assertEqual(list(self.root.iterdir()),[])

    def test_parallel_save_waits_before_completing(self):
        source=self.root/"source.mp4"
        source.write_bytes(b"".join(self.chunks))
        barrier=threading.Barrier(2,timeout=3)
        uploaded={}
        def put(key,index,data,sha):
            if index<2: barrier.wait()
            self.assertEqual(hashlib.sha256(data).hexdigest(),sha)
            uploaded[index]=data
        def complete(key):
            self.assertEqual(uploaded,dict(enumerate(self.chunks)))
        with patch.object(self.storage,"open_file",return_value={"ready":False,"parts":[]}), \
             patch.object(self.storage,"put_part",side_effect=put), \
             patch.object(self.storage,"complete",side_effect=complete) as finish:
            self.storage.save_file("file",source)
            finish.assert_called_once_with("file")

    def test_failed_part_waits_for_other_lane_and_never_completes(self):
        source=self.root/"source.mp4"
        source.write_bytes(b"".join(self.chunks))
        barrier=threading.Barrier(2,timeout=3)
        completed=threading.Event()
        def put(key,index,data,sha):
            barrier.wait()
            if index==0: raise StorageError("Failed write")
            time.sleep(.02)
            completed.set()
        with patch.object(self.storage,"open_file",return_value={"ready":False,"parts":[]}), \
             patch.object(self.storage,"put_part",side_effect=put), \
             patch.object(self.storage,"complete") as finish:
            with self.assertRaisesRegex(StorageError,"Failed write"):
                self.storage.save_file("file",source)
            self.assertTrue(completed.is_set())
            finish.assert_not_called()
