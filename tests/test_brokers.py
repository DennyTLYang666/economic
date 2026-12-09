# -*- coding: utf-8 -*-
"""不動產經紀業名冊（假資料）：品牌、座標、筆數防呆、失敗保留上一版。執行：python -m unittest tests.test_brokers -v"""
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mock_server  # noqa: E402
from pipeline import brokers  # noqa: E402
from pipeline.common import TZ, SourceError  # noqa: E402
from test_pipeline import Base  # noqa: E402

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=TZ)


def raw(n=320):
    return {k: brokers.parse_csv(mock_server.broker_csv(p, n).encode("utf-8-sig"), k)
            for k, p in (("BROKER_TY", "ty"), ("BROKER_MOI", "moi"), ("BROKER_BRANCH", "branch"))}


class Unit(unittest.TestCase):
    def test_build(self):
        d = brokers.build(raw(), NOW)
        self.assertEqual((d["counts"]["brokers"], d["counts"]["branches"]), (320, 1))  # 台北的分處所不收
        b0 = next(b for b in d["brokers"] if b["name"] == "測試000不動產有限公司")
        self.assertEqual((b0["brand"], b0["kind"], b0["ubn"], b0["phone"]), ("住商不動產", "加盟", "00000000", "03-0000000"))
        self.assertAlmostEqual(b0["lat"], 24.999571, 4)
        self.assertAlmostEqual(b0["lng"], 121.317135, 4)
        self.assertIsNone(next(b for b in d["brokers"] if b["name"] == "測試001不動產有限公司")["lat"])  # 壞座標不輸出
        br = d["branches"][0]
        self.assertEqual((br["brand"], br["kind"], br["hq_address"]), ("信義房屋", "直營", "臺北市信義區測試路1號"))
        self.assertTrue(all("負責人" not in json.dumps(x, ensure_ascii=False) for x in d["brokers"]))
        self.assertEqual([s["id"] for s in d["sources"]], ["26477", "25114", "127644"])

    def test_guards(self):
        with self.assertRaises(SourceError):
            brokers.build(raw(50), NOW)
        with self.assertRaises(SourceError):
            brokers.parse_csv("a,b\n1,2\n".encode("utf-8"), "BROKER_TY")

    def test_brand(self):
        self.assertEqual(brokers.brand_of("東森京瑑股份有限公司(原東森房屋股份有限公司)", "")[0], "東森房屋")
        self.assertEqual(brokers.brand_of("二十一世紀不動產股份有限公司", "")[0], "21世紀不動產")
        self.assertEqual(brokers.brand_of("", "某某地產有限公司"), (None, None, None))


class Pipeline(Base):
    def test_daily_writes_and_keeps_old_on_failure(self):
        self.go("--mode", "daily", "--news", "no", "--funds", "no")
        d = self.doc("re_brokers")
        self.assertEqual(d["counts"]["brokers"], 320)
        self.assertTrue((self.tmp / "data" / "site" / "re_brokers.js").read_text(encoding="utf-8").startswith('window.ECO_JSONP&&window.ECO_JSONP("data/site/re_brokers.json"'))
        self.assertTrue(self.doc("meta")["sources"]["brokers"]["ok"])
        # 一週內再跑：不重抓
        self.go("--mode", "daily", "--news", "no", "--funds", "no")
        self.assertIsNone(self.doc("meta")["sources"]["brokers"]["ok"])
        # 強制重抓但來源掛了：保留上一版、標示失敗
        import os
        os.environ["MOCK_BROKER_DOWN"] = "1"
        self.go("--mode", "daily", "--news", "no", "--funds", "no", "--brokers", "yes")
        self.assertEqual(self.doc("re_brokers")["updated"], d["updated"])
        m = self.doc("meta")["sources"]["brokers"]
        self.assertFalse(m["ok"])
        self.assertEqual(m["updated"], d["updated"])


if __name__ == "__main__":
    unittest.main()
