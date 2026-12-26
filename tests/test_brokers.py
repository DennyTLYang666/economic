# -*- coding: utf-8 -*-
"""不動產經紀業名冊（假資料）：品牌、座標、筆數防呆、失敗保留上一版。執行：python -m unittest tests.test_brokers -v"""
import json
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mock_server  # noqa: E402
from pipeline import addrgeo, brokers  # noqa: E402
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

    def test_permitted_only(self):
        d = brokers.build(raw(), NOW)
        self.assertEqual([(x["name"], x["district"], x["ubn"], x["biz_items"], x["same_addr"]) for x in d["permitted"]],
                         [("只有備查廣告有限公司", "中壢區", "33333333", "代銷", []), ("改名後不動產有限公司", "桃園區", "44444444", "仲介", ["測試005不動產有限公司"])])
        self.assertEqual({x["reg_state"] for x in d["permitted"]}, {brokers.PERMIT_ONLY})      # 有許可不等於執業中
        self.assertNotIn("負責人", json.dumps(d["permitted"], ensure_ascii=False))
        self.assertEqual(next(b for b in d["brokers"] if b["name"] == "測試002不動產有限公司")["ubn"], "22222222")
        self.assertEqual({b["name"]: b["moi_address"] for b in d["brokers"] if b["moi_address"]}, {"測試003不動產有限公司": "桃園市桃園區別條路8號"})
        self.assertEqual([brokers.other_addr("桃園市桃園區甲里甲路二段3號1樓", b) for b in ("桃園市桃園區甲路2段3號", "桃園市桃園區甲路二段5號", "某地", None)],
                         [None, "桃園市桃園區甲路二段5號", None, None])
        self.assertEqual((d["branches"][0]["hq_city"], d["branches"][0]["hq_district"]), ("臺北市", "信義區"))
        self.assertEqual([brokers._area(a) for a in ("新竹縣竹北市某路1號", "台北市中正區某路", "某路1號", None)],
                         [("新竹縣", "竹北市"), ("臺北市", "中正區"), (None, None), (None, None)])

    def test_guards(self):
        with self.assertRaises(SourceError):
            brokers.build(raw(50), NOW)
        with self.assertRaises(SourceError):
            brokers.parse_csv("a,b\n1,2\n".encode("utf-8"), "BROKER_TY")

    def test_brand(self):
        self.assertEqual(brokers.brand_of("東森京瑑股份有限公司(原東森房屋股份有限公司)", "")[0], "東森房屋")
        self.assertEqual(brokers.brand_of("二十一世紀不動產股份有限公司", "")[0], "21世紀不動產")
        self.assertEqual(brokers.brand_of("", "某某地產有限公司"), (None, None, None))


    def test_repair(self):
        fix = {"names": {"1": "喆測不動產有限公司", "2": "別的名字有限公司"}, "address": {"甲區?里": "甲區菓里"}}
        b = [{"name": "?測不動產有限公司", "ubn": "1", "address": "甲區?里1號", "phone": "900000001"}, {"name": "?乙有限公司", "ubn": "2", "address": None, "phone": "03-0000000"},
             {"name": "好的有限公司", "ubn": None, "address": "乙", "phone": "30000000"}]
        r = [{"hq": "?測不動產有限公司", "ubn": "1", "store": "?測不動產有限公司-甲分公司", "address": "乙&#33747;", "hq_address": "甲區?里1號"}]
        brokers.repair(b, r, fix)
        self.assertEqual([(x["name"], x["address"], x["phone"]) for x in b],
                         [("喆測不動產有限公司", "甲區菓里1號", "0900000001"), ("?乙有限公司", None, "03-0000000"), ("好的有限公司", "乙", "030000000")])   # 對不上的不亂改
        self.assertEqual((r[0]["hq"], r[0]["store"], r[0]["address"], r[0]["hq_address"]), ("喆測不動產有限公司", "喆測不動產有限公司-甲分公司", "乙菓", "甲區菓里1號"))
        d = json.loads(brokers.NAMES.read_text(encoding="utf-8"))
        self.assertFalse([n for n in d["names"].values() if "?" in n or any(0xE000 <= ord(c) <= 0xF8FF for c in n)])


class Geo(unittest.TestCase):
    def test_parse(self):
        p = addrgeo.parse("桃園市中壢區青溪里永能路四十七號(1樓)")
        self.assertEqual((p["road"], p["no"]), ("永能路", None))  # 門牌號用國字不認，只到路（之後比對成「路段」）
        p = addrgeo.parse("桃園市中壢區青溪里永能路47號(1樓)")
        self.assertEqual((p["d"], p["road"], p["no"]), ("中壢區", "永能路", 47))
        p = addrgeo.parse("桃園縣中壢市中正路一段８巷３之２號５樓")
        self.assertEqual((p["d"], p["road"], p["lane"], p["no"], p["sub"]), ("中壢區", "中正路1段", 8, 3, 2))
        self.assertEqual(addrgeo.cn_num("二十三"), 23)
        self.assertEqual(addrgeo.parse("桃園市大園區&#33747;林村三民路2段518號1樓")["road"], "三民路2段")
        x = addrgeo.parse("桃園市龜山區文化一路與樂善二路口旁")
        self.assertEqual((x["road"], x["road2"], x["no"]), ("文化一路", "樂善二路", None))
        self.assertEqual(addrgeo.parse("桃園市楊梅區瑞溪路一段326巷")["lane"], 326)
        self.assertIsNone(addrgeo.parse("桃園市大園區青山段268地號"))
        self.assertEqual(addrgeo.parse("桃園市新屋區新屋里7鄰中山路218號")["road"], "中山路")
        self.assertEqual(addrgeo.parse("桃園市龍潭區民治18街2號")["road"], "民治18街")
        self.assertEqual(addrgeo.parse("桃園市龜山區文桃路與文南路交叉路口")["road2"], "文南路")

    def test_geocode_levels(self):
        raw = mock_server.addr_csv().encode("utf-8-sig")
        out = addrgeo.geocode(["桃園市中壢區測試路2號", "桃園市中壢區測試路2之1號3樓", "桃園市中壢區測試路12號", "桃園市中壢區測試路20號", "桃園市中壢區測試路8巷5號",
                               "桃園市中壢區測試路8巷99號", "桃園市中壢區測試路500號", "桃園市中壢區沒有路1號"], raw)
        lv = {k: v[2] for k, v in out.items()}
        self.assertEqual(lv["桃園市中壢區測試路2號"], "門牌")
        self.assertEqual(lv["桃園市中壢區測試路2之1號3樓"], "門牌")
        self.assertEqual(lv["桃園市中壢區測試路12號"], "近似門牌")     # 隔壁 10 號
        self.assertEqual(lv.get("桃園市中壢區測試路20號"), "路段")       # 號差太大，不當近似
        self.assertEqual(lv["桃園市中壢區測試路8巷5號"], "近似門牌")
        self.assertEqual(lv["桃園市中壢區測試路8巷99號"], "近似門牌")   # 巷內太遠 → 巷口（主路 10 號附近）
        self.assertEqual(lv["桃園市中壢區測試路500號"], "路段")
        self.assertNotIn("桃園市中壢區沒有路1號", out)
        out2 = addrgeo.geocode(["桃園市中壢區測試路與測試街口", "桃園市桃園區測試路10號", "桃園市中壢區測試路"], raw)
        self.assertEqual({k: v[2] for k, v in out2.items()}, {"桃園市中壢區測試路與測試街口": "路口", "桃園市中壢區測試路": "路段"})
        self.assertNotEqual(out["桃園市中壢區測試路2號"][:2], out["桃園市中壢區測試路2之1號3樓"][:2])

    def test_latest(self):
        meta = json.dumps({"result": {"distribution": [{"resourceDescription": "(115年10月)", "resourceDownloadUrl": "b"},
                                                      {"resourceDescription": "(115年9月)", "resourceDownloadUrl": "a"}]}}).encode()
        self.assertEqual(addrgeo.latest(meta), ("b", "115年10月"))


class Pipeline(Base):
    def test_download_budget(self):
        link = self.env["ECO_URL_ADDR_META"].replace("/addr/meta", "/addr/csv")
        self.assertTrue(addrgeo.download(link).decode("utf-8-sig").startswith("省市縣市代碼"))
        with self.assertRaises(SourceError):
            addrgeo.download(link, budget=-1)

    def test_daily_writes_and_keeps_old_on_failure(self):
        self.go("--mode", "daily", "--news", "no", "--funds", "no")
        d = self.doc("re_brokers")
        self.assertEqual(d["counts"]["brokers"], 320)
        self.assertTrue((self.tmp / "data" / "site" / "re_brokers.js").read_text(encoding="utf-8").startswith('window.ECO_JSONP&&window.ECO_JSONP("data/site/re_brokers.json"'))
        self.assertTrue(self.doc("meta")["sources"]["brokers"]["ok"])
        br = d["branches"][0]
        self.assertEqual((br["geo_level"], d["geo"]["source"]["version"], d["counts"]["branches_with_coords"]), ("門牌", "115年10月", 1))
        # 門牌檔掛了：名冊照樣更新，分處所沒座標、列入問題
        os.environ["MOCK_ADDR_DOWN"] = "1"
        self.go("--mode", "daily", "--news", "no", "--funds", "no", "--brokers", "yes")
        d2 = self.doc("re_brokers")
        self.assertFalse(d2["geo"]["ok"])
        self.assertIsNone(d2["branches"][0]["lat"])
        self.assertTrue(any("門牌座標" in p for p in self.doc("meta")["problems"]))
        os.environ.pop("MOCK_ADDR_DOWN")
        d = d2
        # 一週內再跑：不重抓
        self.go("--mode", "daily", "--news", "no", "--funds", "no")
        self.assertIsNone(self.doc("meta")["sources"]["brokers"]["ok"])
        # 強制重抓但來源掛了：保留上一版、標示失敗
        os.environ["MOCK_BROKER_DOWN"] = "1"
        self.go("--mode", "daily", "--news", "no", "--funds", "no", "--brokers", "yes")
        self.assertEqual(self.doc("re_brokers")["updated"], d["updated"])
        m = self.doc("meta")["sources"]["brokers"]
        self.assertFalse(m["ok"])
        self.assertEqual(m["updated"], d["updated"])


if __name__ == "__main__":
    unittest.main()
