"""http_get：下載到一半斷線（IncompleteRead）要重試，最後仍失敗就轉成 SourceError，不可讓整次更新中止。"""
import http.client
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline import common  # noqa: E402


class Resp:
    def __init__(self, body=None, err=None):
        self.body, self.err = body, err

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        if self.err:
            raise self.err
        return self.body


class HttpGetTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"ECO_BACKOFF": "0"})
        p.start()
        self.addCleanup(p.stop)

    def test_incomplete_read_then_ok(self):
        seq = [Resp(err=http.client.IncompleteRead(b"x" * 10, 5)), Resp(b"ok")]
        with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: seq.pop(0)):
            self.assertEqual(common.http_get("https://example.test/a", retries=1), b"ok")

    def test_incomplete_read_always_becomes_source_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: Resp(err=http.client.IncompleteRead(b"", 5))):
            with self.assertRaises(common.SourceError) as cm:
                common.http_get("https://example.test/a?x=1", retries=1)
        self.assertIn("IncompleteRead", str(cm.exception))
        self.assertNotIn("x=1", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
