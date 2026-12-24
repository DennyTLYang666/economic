# -*- coding: utf-8 -*-
"""國有財產署標售（假資料，不連網）：合併同一標的、坪數換算、只留設定的縣市、停標不列、欄位變了要報錯。
執行：python -m unittest tests.test_fnp"""
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import fnp  # noqa: E402
from pipeline.common import TZ, SourceError  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pipeline import Base  # noqa: E402

NOW = datetime(2026, 12, 24, 9, 0, tzinfo=TZ)
CFG = fnp.load_cfg({"cities": ["桃園市", "新北市"]})


def sale(**kw):
    return dict({"name": "桃園辦事處", "year": "115", "batch-no": "8", "type": "10", "post-date": "2026-12-20", "bid-date": "2027-01-13", "number": "3",
                 "bulletin-url": "https://esvc.fnp.gov.tw/download?filePath=/a.pdf", "mark": "桃園市八德區測試段0001-0000地號", "area": "100", "use": "住宅區",
                 "base-price": "12345678", "earnest": "1240000", "stop": "0", "memo": "1.現狀點交。<br>2.測試"}, **kw)


RAW = {
    "FNP_SALE": [sale(), sale(mark="桃園市八德區測試段0002-0000地號", area="50"), sale(mark="桃園市八德區測試段00010-000建號", area="80", use=""),
                 sale(number="4", stop="1"), sale(number="5", mark="高雄市鹽埕區鹽程段0001-0000地號")],
    "FNP_LEFT": [{"name": "北區分署", "address": "新北市三峽區仁愛段0128-0000地號", "area-own": "200", "area-sub": "10", "purp": "住宅區", "type": "", "rate1": "1.00", "rate2": "20.00",
                  "uprc-date": "", "uprc-total": "11200.0", "pprc-date": "", "pprc-total": "56100.0", "bid-no": "國有非公用不動產115年第074批第33標", "bid-date": "115-12-17"}],
    "FNP_PLAN": [{"name": "桃園辦事處", "mark": "桃園市大溪區介壽路211巷35弄206號", "area": "60.05", "use": "未辦保存登記建物", "memo": "預告日期：111年8月1日。"},
                 {"name": "桃園辦事處", "mark": "桃園市介壽路211巷35弄206號", "area": "1", "use": "", "memo": ""}, {"name": "NoData", "mark": "", "area": "", "use": "", "memo": ""}],
}


class Build(unittest.TestCase):
    def test_build(self):
        d = fnp.build(CFG, RAW, NOW)
        self.assertEqual(d["counts"], {"標售": 1, "預告標售": 1, "未標脫": 1})
        self.assertEqual(d["skipped_no_district"], 1)  # 沒寫行政區的不列
        s = d["items"][0]
        self.assertEqual((s["city"], s["district"], s["addr"]), ("桃園市", "八德區", "測試段"))
        self.assertEqual((s["land_ping"], s["build_ping"], s["price_wan"], s["deposit_wan"]), (45.38, 24.2, 1234.6, 124.0))
        self.assertEqual((s["bid_date"], s["use"], s["note"]), ("2027-01-13", "住宅區", "1.現狀點交。 2.測試"))
        self.assertTrue(s["url"].endswith("#標號3"))
        left = next(x for x in d["items"] if x["kind"] == "未標脫")
        self.assertEqual((left["bid_date"], left["share"], left["value_m2"], left["land_ping"]), ("2026-12-17", "1/20", 56100, 3.02))
        self.assertNotIn("price_wan", left)  # 公告現值不是售價
        plan = next(x for x in d["items"] if x["kind"] == "預告標售")
        self.assertEqual((plan["addr"], plan["build_ping"]), ("介壽路211巷", 18.17))

    def test_ids_stable_and_unique(self):
        a, b = fnp.build(CFG, RAW, NOW)["items"], fnp.build(CFG, RAW, NOW)["items"]
        self.assertEqual([x["id"] for x in a], [x["id"] for x in b])
        self.assertEqual(len({x["id"] for x in a}), len(a))

    def test_columns_changed(self):
        os.environ.update({"ECO_URL_" + k: "http://127.0.0.1:9/x" for k in fnp.SETS})
        real, fnp.http_get = fnp.http_get, lambda *a, **k: b'[{"name":"x","mark":"y"}]'
        try:
            with self.assertRaises(SourceError):
                fnp.fetch()
        finally:
            fnp.http_get = real
            for k in fnp.SETS:
                os.environ.pop("ECO_URL_" + k, None)


class Pipeline(Base):
    """整條流程（假伺服器）：日更抓、寫 .json＋.js；失敗保留上一版、結束碼 2"""

    def test_run(self):
        args = ("--mode", "daily", "--news", "no", "--funds", "no", "--brokers", "no", "--poi", "no", "--food", "no")
        self.go(*args)
        d = self.doc("fnp")
        self.assertEqual(d["counts"]["標售"], 1)
        self.assertTrue((self.tmp / "data" / "site" / "fnp.js").read_text(encoding="utf-8").startswith('window.ECO_JSONP&&window.ECO_JSONP("data/site/fnp.json",'))
        self.assertTrue(self.doc("meta")["sources"]["fnp"]["ok"])
        os.environ["MOCK_FNP_DOWN"] = "1"
        try:
            self.assertEqual(self.go(*args), 2)
        finally:
            os.environ.pop("MOCK_FNP_DOWN", None)
        self.assertEqual(self.doc("fnp")["updated"], d["updated"])
        self.assertFalse(self.doc("meta")["sources"]["fnp"]["ok"])


if __name__ == "__main__":
    unittest.main()
