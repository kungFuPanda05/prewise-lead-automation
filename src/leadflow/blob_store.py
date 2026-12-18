from __future__ import annotations

import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from tempfile import gettempdir
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from .store import CRMUnavailable, DDL, Store

PATHNAME = "leadflow-crm.sqlite3"
MAX_BYTES = 4 * 1024 * 1024


class BlobStore(Store):
    """Run the synthetic CRM on a private SQLite snapshot shared by Vercel instances."""

    def __init__(self, token: str, pause=time.sleep):
        match = re.fullmatch(r"vercel_blob_rw_([a-zA-Z0-9]+)_[a-zA-Z0-9_-]+", token)
        if not match:
            raise ValueError("A private Vercel Blob read-write token is required")
        self.token = token
        self.store_id = match[1]
        self.pause = pause
        self.spool_path = Path(gettempdir()) / f"leadflow-{self.store_id}.errors.jsonl"

    def _read_snapshot(self) -> tuple[bytes | None, str | None]:
        # Private Blob supports origin reads with cache=0.
        url = f"https://{self.store_id.lower()}.private.blob.vercel-storage.com/{PATHNAME}?cache=0"
        request = Request(url, headers={"Authorization": f"Bearer {self.token}"})
        try:
            with urlopen(request, timeout=8) as response:
                etag = response.headers.get("ETag")
                snapshot = response.read(MAX_BYTES + 1)
                if not etag or not 0 < len(snapshot) <= MAX_BYTES:
                    raise CRMUnavailable("invalid_blob_snapshot")
                return snapshot, etag
        except HTTPError as error:
            if error.code == 404:
                return None, None
            raise CRMUnavailable(f"blob_read_http_{error.code}") from None
        except (TimeoutError, URLError):
            raise CRMUnavailable("blob_read_unavailable") from None

    def _write_snapshot(self, snapshot: bytes, etag: str | None) -> bool:
        if len(snapshot) > MAX_BYTES:
            raise CRMUnavailable("blob_snapshot_limit")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/octet-stream",
            "x-content-type": "application/octet-stream",
            "x-vercel-blob-access": "private",
            "x-vercel-blob-store-id": self.store_id,
            "x-api-version": "13",
            "x-api-blob-request-id": uuid4().hex,
            "x-add-random-suffix": "0",
            "x-allow-overwrite": "1" if etag else "0",
        }
        if etag:
            headers["x-if-match"] = etag
        request = Request(f"https://blob.vercel-storage.com/?pathname={PATHNAME}", method="PUT",
                          headers=headers, data=snapshot)
        try:
            with urlopen(request, timeout=8):
                return True
        except HTTPError as error:
            if error.code in (409, 412):
                return False
            if not etag and error.code == 400:
                detail = error.read(2048).decode(errors="replace").lower()
                if "already exists" in detail and "overwrite" in detail:
                    return False
            raise CRMUnavailable(f"blob_write_http_{error.code}") from None
        except (TimeoutError, URLError):
            raise CRMUnavailable("blob_write_unavailable") from None

    def run(self, job, *, write=False):
        for attempt in range(4):
            snapshot, etag = self._read_snapshot()
            try:
                with closing(sqlite3.connect(":memory:")) as conn:
                    if snapshot is None:
                        conn.executescript(DDL)
                    else:
                        conn.deserialize(snapshot)
                    conn.row_factory = sqlite3.Row
                    conn.execute("PRAGMA foreign_keys = ON")
                    result = job(conn)
                    if not write or not conn.total_changes:
                        return result
                    conn.commit()
                    updated = conn.serialize()
            except sqlite3.DatabaseError as error:
                raise CRMUnavailable(getattr(error, "sqlite_errorname", "sqlite_unavailable")) from None
            if self._write_snapshot(updated, etag):
                return result
            if attempt < 3:
                self.pause(0.08 * 2 ** attempt)
        raise CRMUnavailable("blob_write_conflict")
