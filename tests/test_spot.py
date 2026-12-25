# -*- coding: utf-8 -*-
"""貴金屬現貨：交易日換日、備援來源、異常值與過期報價不寫入。只打假伺服器。"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mock_server  # noqa: E402
from pipeline import spot  # noqa: E402
from pipeline.common import TZ, SourceError  # noqa: E402

CFG = [{"id": "xau_spot", "short": "黃金", "spot": "XAU", "fut": "xauusd"}]
KEYS = ("MOCK_SPOT_DOWN", "MOCK_SPOT_ODD")


class TestSpot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = mock_server.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self._saved = dict(os.environ)
        os.environ.update(mock_server.env_for(self.srv), ECO_BACKOFF="0")
        for k in KEYS:
            os.environ.pop(k, None)
        self.now = datetime.now(timezone.utc)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved)

    def test_trade_day(self):
        at = lambda *a: datetime(*a, tzinfo=timezone.utc)
        self.assertEqual(spot.trade_day(at(2026, 12, 23, 21, 0)), date(2026, 12, 23))
        self.assertEqual(spot.trade_day(at(2026, 12, 23, 22, 30)), date(2026, 12, 24))  # 紐約收盤後算下一個交易日
        self.assertEqual(spot.trade_day(at(2026, 12, 26, 12, 0)), date(2026, 12, 25))   # 週六算週五
        self.assertEqual(spot.trade_day(at(2026, 12, 27, 21, 0)), date(2026, 12, 25))   # 週日開盤前也算週五
        self.assertEqual(spot.trade_day(at(2026, 12, 27, 23, 0)), date(2026, 12, 28))   # 週日開盤後算週一

    def test_update_keeps_history_and_same_day_overwrites(self):
        old = date(2026, 1, 5)
        daily, st = {"xauusd": [(old, 4100.0)], "xau_spot": [(old, 4000.0)]}, {}
        self.assertEqual(spot.update(CFG, daily, st, self.now, TZ), [])
        spot.update(CFG, daily, st, self.now, TZ)
        self.assertEqual([v for _, v in daily["xau_spot"]], [4000.0, 4090.0])
        self.assertTrue(st["xau_spot"]["ok"])

    def test_fallback_source(self):
        os.environ["MOCK_SPOT_DOWN"] = "1"
        _, px, name, _ = spot.fetch("XAU", self.now, 4100.0)
        self.assertEqual((px, name), (4090.0, "Swissquote"))

    def test_both_down_or_odd_is_soft(self):
        for k, v in (("MOCK_SPOT_DOWN", "2"), ("MOCK_SPOT_ODD", "1")):
            os.environ[k] = v
            daily, st = {"xauusd": [(date(2026, 1, 5), 4100.0)]}, {}
            self.assertEqual(len(spot.update(CFG, daily, st, self.now, TZ)), 1)
            self.assertNotIn("xau_spot", daily)
            self.assertFalse(st["xau_spot"]["ok"])
            del os.environ[k]

    def test_old_quote_rejected(self):
        with self.assertRaises(SourceError):
            spot.fetch("XAU", self.now + timedelta(days=5))


if __name__ == "__main__":
    unittest.main()
