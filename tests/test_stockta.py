# -*- coding: utf-8 -*-
"""股市技術指標日線（pipeline/stockta.py）：高低價補抓與累積、盤中價超出高低的處理。"""
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import stockta  # noqa: E402
from pipeline.common import TZ  # noqa: E402
from test_pipeline import Base  # noqa: E402

NOW = datetime(2026, 12, 25, 11, 0, tzinfo=TZ)


class TestStockTaUnits(unittest.TestCase):
    CFG = {"groups": [{"id": "us", "name": "美股"}], "symbols": [
        {"id": "spx", "name": "標普", "short": "標普", "group": "us", "dec": 2, "yahoo": ["^GSPC"]},
        {"id": "new", "name": "新", "short": "新", "group": "us", "dec": 2, "yahoo": ["N"]},
        {"id": "gold", "name": "金", "short": "金", "group": "cmd", "dec": 2, "yahoo": ["G"]}]}

    def test_build(self):
        ds = [date(2025, 1, 1) + timedelta(days=i) for i in range(600)]
        daily = {"spx": [(d, 100.0 + i) for i, d in enumerate(ds)], "new": [(ds[0], 1.0)], "gold": [(d, 5.0) for d in ds]}
        hl = {"spx": {ds[-1]: (690.0, 680.0), ds[-2]: (700.0, 690.0)}}
        doc = stockta.build(self.CFG, daily, hl, NOW)
        self.assertEqual([i["id"] for i in doc["items"]], ["spx"])  # 筆數太少的、不是股市的都不列
        x = doc["items"][0]
        self.assertEqual([len(x[k]) for k in ("dates", "c", "h", "l")], [stockta.DAYS] * 4)
        self.assertEqual((x["c"][-1], x["h"][-1], x["l"][-1]), (699.0, 699.0, 680.0))  # 收盤高於存下的最高 → 撐開
        self.assertIsNone(x["h"][0])
        self.assertIsNone(stockta.build(self.CFG, {}, {}, NOW))


class TestStockTaRun(Base):
    def test_first_run_backfills_and_snapshot_keeps(self):
        skip = ("--news", "no", "--funds", "no", "--brokers", "no", "--poi", "no", "--food", "no")
        have = []
        for mode in ("daily", "snapshot"):
            self.go("--mode", mode, *skip)
            x = next(i for i in self.doc("stocks_ta")["items"] if i["id"] == "twii")
            have.append(sum(v is not None for v in x["h"]))
            self.assertTrue(all(h >= c >= lo for h, c, lo in zip(x["h"], x["c"], x["l"]) if h is not None))
        self.assertGreaterEqual(have[0], stockta.HL_MIN)
        self.assertGreaterEqual(have[1], have[0])


if __name__ == "__main__":
    unittest.main()
