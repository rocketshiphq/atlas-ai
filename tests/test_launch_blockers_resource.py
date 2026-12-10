"""Regression tests for Phase 6 launch-blocker fixes (resource safety).

- #16: FileSessionStore serializes concurrent writes (lock) and saves atomically.
- #12: the Google Drive download endpoint streams bytes and closes its client.
"""
import asyncio
import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import routes.google as google
from session_manager import FileSessionStore


class SessionStoreConcurrencyTest(unittest.TestCase):
    def _store(self, directory):
        # cipher=None in a non-production env -> plaintext round-trip; the lock and
        # atomic-write behavior under test are independent of encryption.
        return FileSessionStore(filepath=str(Path(directory) / "sessions.json"))

    def test_set_get_round_trip_persists_to_disk(self):
        with TemporaryDirectory() as d:
            store = self._store(d)
            store.set("sess_1", {"a": 1})
            store.update("sess_1", "b", 2)
            reloaded = self._store(d)
            self.assertEqual(reloaded.get("sess_1"), {"a": 1, "b": 2})

    def test_save_is_atomic_valid_json(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "sessions.json"
            store = FileSessionStore(filepath=str(path))
            store.set("s", {"k": "v"})
            # File is present, complete, and parseable (no truncated/partial write).
            self.assertTrue(path.exists())
            json.loads(path.read_text())
            # No stray temp files left behind.
            leftovers = [p.name for p in Path(d).iterdir() if p.name.startswith(".sessions-")]
            self.assertEqual(leftovers, [])

    def test_concurrent_updates_do_not_lose_keys(self):
        # Without the lock, concurrent update() calls read-modify-write the shared
        # dict and full-file rewrite, silently dropping updates. With the lock all
        # keys survive.
        with TemporaryDirectory() as d:
            store = self._store(d)
            store.set("sess", {})
            n = 40

            def writer(i):
                store.update("sess", f"key_{i}", i)

            threads = [threading.Thread(target=writer, args=(i,)) for i in range(n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            data = store.get("sess")
            self.assertEqual(len(data), n)
            for i in range(n):
                self.assertEqual(data[f"key_{i}"], i)


# ---- Streaming download (#12) ----

class _FakeMetaResponse:
    def __init__(self, meta):
        self._meta = meta
        self.status_code = 200

    def json(self):
        return self._meta


class _FakeStreamResponse:
    def __init__(self, chunks, status_code=200, body=b""):
        self._chunks = chunks
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self._body = body
        self.closed = False

    async def aread(self):
        return self._body

    async def aclose(self):
        self.closed = True

    async def aiter_bytes(self):
        for c in self._chunks:
            yield c


class _FakeStreamClient:
    def __init__(self, meta, content_response):
        self._meta = meta
        self._content = content_response
        self.closed = False

    async def get(self, url, params=None, headers=None):
        return _FakeMetaResponse(self._meta)

    def build_request(self, method, url, params=None, headers=None):
        return {"method": method, "url": url}

    async def send(self, request, stream=False):
        return self._content

    async def aclose(self):
        self.closed = True


def _run(coro):
    return asyncio.run(coro)


class GoogleStreamingDownloadTest(unittest.TestCase):
    async def _no_token(self, *_a, **_k):
        return "tok"

    def test_streams_bytes_and_closes_resources(self):
        content = _FakeStreamResponse([b"chunk-a", b"chunk-b"], status_code=200)
        client = _FakeStreamClient({"name": "movie.mp4", "mimeType": "video/mp4"}, content)
        with patch.object(google.httpx, "AsyncClient", return_value=client), \
             patch.object(google, "get_valid_google_token", new=self._no_token):
            response = _run(google.get_file_content("file_1", request=object()))

        # It is a streaming response, not a buffered one.
        from fastapi.responses import StreamingResponse
        self.assertIsInstance(response, StreamingResponse)
        self.assertEqual(response.media_type, "video/mp4")

        # Draining the body iterator to completion must close both the response
        # and the client via the generator's finally block (no BackgroundTask).
        chunks = _run(self._drain(response.body_iterator))
        self.assertEqual(b"".join(chunks), b"chunk-achunk-b")
        self.assertTrue(content.closed, "stream response not closed")
        self.assertTrue(client.closed, "http client not closed")

    def test_mid_stream_abort_still_closes_resources(self):
        # A client disconnect / error mid-stream raises inside the body generator;
        # the finally block must still close the response and client (no FD leak).
        class _Boom(_FakeStreamResponse):
            async def aiter_bytes(self):
                yield b"partial"
                raise RuntimeError("client disconnected")

        content = _Boom([], status_code=200)
        client = _FakeStreamClient({"name": "movie.mp4", "mimeType": "video/mp4"}, content)
        with patch.object(google.httpx, "AsyncClient", return_value=client), \
             patch.object(google, "get_valid_google_token", new=self._no_token):
            response = _run(google.get_file_content("file_1", request=object()))
        with self.assertRaises(RuntimeError):
            _run(self._drain(response.body_iterator))
        self.assertTrue(content.closed, "stream not closed after mid-stream abort")
        self.assertTrue(client.closed, "client not closed after mid-stream abort")

    def test_metadata_error_closes_client_and_raises(self):
        # A non-200 metadata response must abort before streaming and close the client.
        from fastapi import HTTPException

        class _MetaErrClient(_FakeStreamClient):
            async def get(self, url, params=None, headers=None):
                resp = _FakeMetaResponse({})
                resp.status_code = 404
                return resp

        content = _FakeStreamResponse([], status_code=200)
        client = _MetaErrClient({"name": "x", "mimeType": "image/png"}, content)
        with patch.object(google.httpx, "AsyncClient", return_value=client), \
             patch.object(google, "get_valid_google_token", new=self._no_token):
            with self.assertRaises(HTTPException) as ctx:
                _run(google.get_file_content("file_1", request=object()))
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertTrue(client.closed, "client not closed on metadata error")

    def test_403_closes_client_and_raises(self):
        from fastapi import HTTPException
        body = json.dumps({"error": {"message": "no access"}}).encode()
        content = _FakeStreamResponse([], status_code=403, body=body)
        client = _FakeStreamClient({"name": "x", "mimeType": "image/png"}, content)
        with patch.object(google.httpx, "AsyncClient", return_value=client), \
             patch.object(google, "get_valid_google_token", new=self._no_token):
            with self.assertRaises(HTTPException) as ctx:
                _run(google.get_file_content("file_1", request=object()))
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertTrue(content.closed, "error stream not closed")
        self.assertTrue(client.closed, "client not closed on error path")

    async def _drain(self, iterator):
        out = []
        async for chunk in iterator:
            out.append(chunk if isinstance(chunk, bytes) else chunk.encode())
        return out


if __name__ == "__main__":
    unittest.main()
