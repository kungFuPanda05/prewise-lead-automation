import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from leadflow.blob_store import BlobStore
from leadflow.preview import take_public_run


class SimulatedBlob:
    def __init__(self):
        self.snapshot = None
        self.revision = None
        self.lock = threading.Lock()

    def open(self, request, timeout):
        with self.lock:
            if request.get_method() == "GET":
                if self.snapshot is not None:
                    return BlobResponse(self.snapshot, ETag=self.revision)
                raise HTTPError(request.full_url, 404, "missing", {}, None)
            headers = {name.lower(): value for name, value in request.header_items()}
            matches = (headers.get("x-if-match") == self.revision and headers["x-allow-overwrite"] == "1"
                       if self.revision else headers["x-allow-overwrite"] == "0")
            if not matches:
                raise HTTPError(request.full_url, 412, "precondition failed", {}, None)
            self.snapshot = request.data
            self.revision = '"' + str(int(self.revision.strip('"')) + 1 if self.revision else 1) + '"'
            return BlobResponse(b"")


class BlobResponse(SimpleNamespace):
    def __init__(self, body, **headers):
        super().__init__(body=body, headers=headers)

    def read(self, size):
        return self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class BlobStoreTests(unittest.TestCase):
    def setUp(self):
        simulated = SimulatedBlob()
        self.patch = patch("leadflow.blob_store.urlopen", side_effect=simulated.open)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    @staticmethod
    def store():
        return BlobStore("vercel_blob_rw_Test_only_for_unit_tests", pause=lambda _: None)

    def test_concurrent_instances_retry_and_keep_both_changes(self):
        barrier = threading.Barrier(2, timeout=2)

        def insert(day):
            first_try = True

            def transaction(conn):
                nonlocal first_try
                conn.execute("INSERT INTO hosted_demo_budget VALUES (?, 1)", (day,))
                if first_try:
                    first_try = False
                    barrier.wait()

            self.store().run(transaction, write=True)

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(insert, ["2026-12-18", "2026-12-19"]))

        count = self.store().run(lambda conn: conn.execute("SELECT count(*) FROM hosted_demo_budget").fetchone()[0])
        self.assertEqual(count, 2)

    def test_daily_allowance_is_shared_across_instances(self):
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(take_public_run, self.store(), 1) for _ in range(2)]
            self.assertCountEqual([future.result() for future in futures], [True, False])
        self.assertFalse(take_public_run(self.store(), 1))
