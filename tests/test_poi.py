# -*- coding: utf-8 -*-
"""地圖機能（OSM POI，假資料，不連網）：格網、分類、排程（沒抓過優先、30 天內不重抓、每次上限）、
429 退避後停、403 立刻停、部分失敗保留舊檔、筆數暴跌保留舊檔、field-map 快取轉檔。執行：python -m unittest tests.test_poi -v"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import poi  # noqa: E402
from pipeline.common import TZ  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mock_server  # noqa: E402
from test_pipeline import Base  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=TZ)
SMALL = {"id": "t", "name": "測試區", "bbox": [24.961, 121.211, 25.039, 121.249]}  # 2×2 格


def cfg_with(**kw):
    doc = json.loads((REPO / "config" / "poi.json").read_text(encoding="utf-8"))
    doc["regions"], doc["max_age_days"] = doc["regions"][:1], 30   # 這些測試只看桃園、30 天；設定檔 2026-12-24 起是五地、45 天
    doc.update(kw)
    return poi.load_cfg(doc)


class Grid(unittest.TestCase):
    def test_taoyuan_tiles(self):
        c = cfg_with()
        keys = poi.region_keys(c, c["regions"][0])
        self.assertEqual(len(keys), 15 * 19)  # 與 field-map 的 0.04° 格子一致
        self.assertEqual(keys[0], "75_70")    # field-map 的 0_0（原點 24.40, 120.95）
        self.assertEqual(poi.tile_bbox(c, 75, 70), (24.4, 120.95, 24.44, 120.99))
        self.assertEqual(poi.tile_of(c, 24.4, 120.95), (75, 70))
        self.assertEqual(poi.tile_of(c, 24.43999, 120.98999), (75, 70))
        self.assertEqual(len(poi.region_keys(c, SMALL)), 4)

    def test_cfg_guards(self):
        c = poi.load_cfg({"regions": [{"id": "x", "bbox": [25, 121, 24, 122]}, {"id": "ok", "bbox": [24, 121, 24.1, 121.1]}], "max_tiles_per_run": -3})
        self.assertEqual([r["id"] for r in c["regions"]], ["ok"])
        self.assertEqual(c["max_tiles_per_run"], 1)
        with self.assertRaises(ValueError):
            poi.load_cfg({"grid": {"tile": 2}})


class Classify(unittest.TestCase):
    def test_to_poi(self):
        self.assertEqual(poi.to_poi({"lat": 24.123456, "lon": 121.1, "tags": {"amenity": "cafe", "name": "A", "name:zh": "甲"}}),
                         [24.12346, 121.1, "甲", "food", "cafe", "cafe", "", "coffee", ""])
        self.assertEqual(poi.to_poi({"center": {"lat": 24.1, "lon": 121.1}, "tags": {"shop": "hardware", "brand": "B"}}),
                         [24.1, 121.1, "B", "other", "hardware", "shop", "", "home", "br"])
        self.assertIsNone(poi.to_poi({"lat": 24.1, "lon": 121.1, "tags": {"amenity": "cafe"}}))  # 沒名稱不收
        self.assertIsNone(poi.to_poi({"tags": {"name": "x"}}))
        # 停車場、加油、廁所、ATM 沒名稱也收（名稱留空）
        self.assertEqual(poi.to_poi({"lat": 24.1, "lon": 121.1, "tags": {"amenity": "parking"}}), [24.1, 121.1, "", "transit", "parking", "parking", "", "carpark", ""])
        self.assertEqual(poi.to_poi({"lat": 24.1, "lon": 121.1, "tags": {"amenity": "toilets"}})[5], "toilet")

    def test_subs(self):
        c = lambda **t: poi.classify(t)
        self.assertEqual(c(shop="convenience"), ("daily", "conv", "convenience"))
        self.assertEqual(c(amenity="restaurant", shop="bakery"), ("food", "meal", "restaurant"))   # 依 SUBS 順序：餐廳先於麵包店
        self.assertEqual(c(healthcare="dentist"), ("health", "clinic", "dentist"))
        self.assertEqual(c(office="government", name="戶政事務所"), ("other", "gov", "government"))
        self.assertEqual(c(highway="bus_stop", public_transport="platform"), ("transit", "bus", "bus_stop"))
        self.assertEqual(c(amenity="charging_station"), ("transit", "fuel", "charging_station"))
        self.assertEqual(c(shop="clothes"), ("other", "shop", "clothes"))
        self.assertEqual(c(amenity="xyz"), ("other", "other", "xyz"))
        ids = [x[0] for x in poi.SUBS]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(x[4] in poi.CAT_NAMES for x in poi.SUBS))
        # 舊格式升級（沒有原始標籤）：依類型＋名稱補中類、小類；名稱判斷的標「~」；已是 9 欄且一致的不動
        rows, ch = poi.upgrade_rows([[24.1, 121.1, "某國小", "other", "school"], [24.1, 121.1, "某衣店", "daily", "clothes"],
                                     [24.1, 121.1, "x", "food", "cafe", "drink"], [24.1, 121.1, "阿婆雙胞胎", "food", "restaurant", "food", "fda"],
                                     [24.1, 121.1, "y", "other", "zz", "shop"]])
        self.assertTrue(ch)
        self.assertEqual([r[3:] for r in rows], [["other", "school", "school", "", "primary", "~"], ["other", "clothes", "shop", "", "clothes", ""],
                                                 ["food", "cafe", "cafe", "", "coffee", ""], ["food", "restaurant", "snack", "fda", "oldsnack", "~,tw,c~"],
                                                 ["other", "zz", "shop", "", "shop_other", ""]])
        self.assertFalse(poi.upgrade_rows(rows)[1])
        rows, ch = poi.upgrade_rows([[24.1, 121.1, "某酒吧", "other", "bar", "other"]])   # 規則後來補上的類型：重算
        self.assertEqual((ch, rows[0][3:6]), (True, ["food", "bar", "bar"]))
        q = poi.build_query(24, 121, 24.04, 121.04, 90)
        self.assertIn('["healthcare"]', q)
        self.assertIn('office"~"government', q)
        self.assertNotIn("toilets", poi.AMENITY_EXCLUDE)

    def test_tile_filter_and_dedupe(self):
        c = cfg_with()
        els = mock_server.overpass_elements("(24.40000,120.95000,24.44000,120.99000)")
        pts = poi.tile_pois(c, "75_70", els)
        self.assertEqual(len(pts), 26)  # 25 點＋way 中心；沒名稱、重複、鄰格的都不算
        self.assertIn("測試超市", [p[2] for p in pts])
        self.assertNotIn("鄰格學校", [p[2] for p in pts])

    def test_remark_is_failure(self):
        with self.assertRaises(ValueError):
            poi.parse_response({"elements": [{"id": 1}], "remark": "runtime error: Query timed out"})
        self.assertEqual(poi.parse_response({"elements": []}), [])


class Plan(unittest.TestCase):
    def test_order(self):
        c = cfg_with(regions=[SMALL])
        keys = poi.region_keys(c, SMALL)
        tiles = {keys[0]: {"n": 3, "at": (NOW - timedelta(days=40)).isoformat()},
                 keys[1]: {"n": 3, "at": (NOW - timedelta(days=31)).isoformat()},
                 keys[2]: {"n": 0, "at": (NOW - timedelta(days=29)).isoformat()}}
        self.assertEqual(poi.plan(c, tiles, NOW), [keys[3], keys[0], keys[1], keys[2]])  # 沒寫 q＝舊版查詢：全部要重抓
        for k in keys[:3]:
            tiles[k]["q"] = poi.QUERY_VER
        self.assertEqual(poi.plan(c, tiles, NOW), [keys[3], keys[0], keys[1]])  # 沒抓過的先，再來最舊的；29 天的不抓
        tiles[keys[2]]["q"] = 1   # 舊版查詢抓的：沒過期也要重抓，排在沒抓過之後、過期之前
        self.assertEqual(poi.plan(c, tiles, NOW), [keys[3], keys[2], keys[0], keys[1]])
        s = poi.summary(c, tiles, NOW)
        self.assertEqual((s["tiles"], s["done"], s["pending"], s["expired"], s["with_data"], s["pois"]), (4, 3, 1, 2, 2, 6))


class ImportCache(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "cache").mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_import(self):
        c = cfg_with()
        p = self.tmp / "cache" / "raw_0_0.json"
        p.write_text(json.dumps(mock_server.overpass_elements("(24.40000,120.95000,24.44000,120.99000)")), encoding="utf-8")
        ts = NOW.timestamp() - 86400
        os.utime(p, (ts, ts))
        (self.tmp / "cache" / "raw_1_0.json").write_text("[]", encoding="utf-8")
        (self.tmp / "cache" / "raw_bad.json").write_text("[]", encoding="utf-8")
        site = self.tmp / "site"
        self.assertEqual(poi.import_cache(c, self.tmp / "cache", site, NOW), (2, 0))
        idx = json.loads((site / "poi" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual({k: v for k, v in idx["tiles"]["75_70"].items() if k != "h"}, {"n": 26, "at": "2026-12-15T09:00:00+08:00", "q": 1})
        self.assertEqual(idx["fields"][5:], ["sub", "src", "cls", "attr"])
        self.assertEqual({c["id"] for c in idx["taxonomy"]["cls"]} >= {"tea", "buffet", "oldsnack", "c711"}, True)
        self.assertIn({"id": "conv", "name": "超商", "icon": "🏪", "color": "#e8710a", "cat": "daily", "kinds": ["convenience"]}, idx["subs"])
        rows = json.loads((site / "poi" / "t_75_70.json").read_text(encoding="utf-8"))
        self.assertTrue(all(len(r) == 9 and r[5] in poi.SUB_INFO and poi.poi_tax.CLS_INFO[r[7]][3] == r[5] for r in rows))
        self.assertEqual(idx["tiles"]["76_70"]["n"], 0)
        self.assertFalse((site / "poi" / "t_76_70.json").exists())  # 空格不出檔
        self.assertTrue((site / "poi" / "t_75_70.js").read_text(encoding="utf-8").startswith('window.ECO_JSONP&&window.ECO_JSONP("data/site/poi/t_75_70.json",'))
        self.assertIn("ODbL", (site / "poi" / "LICENSE.md").read_text(encoding="utf-8"))
        self.assertEqual(idx["summary"]["pending"], 285 - 2)
        # 已有較新資料就不覆蓋
        self.assertEqual(poi.import_cache(c, self.tmp / "cache", site, NOW), (0, 2))
        self.assertEqual(poi.import_cache(c, self.tmp / "cache", site, NOW, rebuild=True), (2, 0))   # 同時間的重做
        # 只有處理後資料的舊格（5 欄）：upgrade 補細分類
        (site / "poi" / "t_75_70.json").write_text(json.dumps([[24.41, 120.96, "店", "daily", "convenience"]]), encoding="utf-8")
        self.assertEqual(poi.upgrade(c, site, NOW), 1)
        self.assertEqual(json.loads((site / "poi" / "t_75_70.json").read_text(encoding="utf-8")), [[24.41, 120.96, "店", "daily", "convenience", "conv", "", "conv_other", ""]])
        self.assertEqual(poi.upgrade(c, site, NOW), 0)
        with self.assertRaises(ValueError):
            poi.import_cache(c, self.tmp / "cache", site, NOW, cache_origin=(24.41, 120.95))


class Pipeline(Base):
    """整條日更流程（假 Overpass）：只補過期格、每次上限、失敗保留舊檔、meta 記來源狀態。"""

    def small(self, **kw):
        doc = json.loads((self.tmp / "config" / "poi.json").read_text(encoding="utf-8"))
        doc.update({"regions": [SMALL]}, **kw)
        (self.tmp / "config" / "poi.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def daily(self):
        return self.go("--mode", "daily", "--news", "no", "--funds", "no", "--brokers", "no", "--food", "no")   # 補充來源另外測（test_food）

    def idx(self):
        return json.loads((self.tmp / "data" / "site" / "poi" / "index.json").read_text(encoding="utf-8"))

    def calls(self):
        return getattr(mock_server.H, "overpass_calls", 0)

    def test_daily_limit_and_meta(self):
        total = len(poi.all_keys(poi.load_cfg(json.loads((self.tmp / "config" / "poi.json").read_text(encoding="utf-8")))))
        self.assertGreater(total, 285)           # 五地（2026-12-24 起）
        self.assertEqual(self.daily(), 0)
        idx = self.idx()
        self.assertEqual(len(idx["tiles"]), 20)  # 每次最多 20 格
        self.assertEqual(idx["summary"]["pending"], total - 20)
        self.assertEqual(idx["source"]["license"], "ODbL 1.0")
        m = self.doc("meta")["sources"]["poi"]
        self.assertEqual((m["ok"], m["fetched"], m["failed"], m["due"]), (True, 20, 0, total))
        self.assertEqual(m["summary"]["pois"], 20 * 26)
        self.assertTrue((self.tmp / "data" / "site" / "poi" / "LICENSE.md").exists())

    def test_fresh_not_refetched_and_snapshot_skips(self):
        self.small()
        self.assertEqual(self.daily(), 0)
        first = self.idx()
        n = self.calls()
        self.assertEqual(self.daily(), 0)  # 30 天內不重抓
        self.assertEqual(self.calls(), n)
        self.assertEqual(self.idx()["updated"], first["updated"])
        self.go("--mode", "snapshot", "--news", "no", "--funds", "no", "--brokers", "no")
        self.assertEqual(self.calls(), n)  # 盤中快照不抓
        self.assertEqual(self.doc("meta")["sources"]["poi"]["summary"]["done"], 4)  # meta 仍帶上一份狀態
        self.go("--offline")
        self.assertEqual(self.calls(), n)

    def test_failures_keep_old(self):
        self.small(max_age_days=1)
        self.assertEqual(self.daily(), 0)
        before = self.idx()
        tile = self.tmp / "data" / "site" / "poi" / ("t_%s.json" % sorted(before["tiles"])[0])
        body = tile.read_text(encoding="utf-8")
        # 2 天後全部過期
        old = dict(before)
        for t in old["tiles"].values():
            t["at"] = "2026-01-01T00:00:00+08:00"
        (self.tmp / "data" / "site" / "poi" / "index.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

        os.environ["MOCK_OVERPASS"] = "500"
        n = self.calls()
        self.assertEqual(self.daily(), 2)
        self.assertEqual(self.calls() - n, 3)  # 連續 3 格失敗就停
        m = self.doc("meta")
        self.assertEqual((m["sources"]["poi"]["ok"], m["sources"]["poi"]["stopped"]), (False, "fail"))
        self.assertTrue(any(p.startswith("地圖機能：") for p in m["problems"]))
        self.assertEqual(tile.read_text(encoding="utf-8"), body)
        self.assertEqual(self.idx()["tiles"], old["tiles"])  # 時間沒動，下次再補

        os.environ["MOCK_OVERPASS"] = "403"
        n = self.calls()
        self.assertEqual(self.daily(), 2)
        self.assertEqual(self.calls() - n, 1)  # 403 立刻停
        self.assertEqual(self.doc("meta")["sources"]["poi"]["stopped"], "blocked")

        os.environ["MOCK_OVERPASS"] = "429"
        n = self.calls()
        self.assertEqual(self.daily(), 2)
        self.assertEqual(self.calls() - n, 3)  # 第一次＋退避 2 次，仍 429 就停
        self.assertEqual(self.doc("meta")["sources"]["poi"]["stopped"], "blocked")

        os.environ["MOCK_OVERPASS"] = "remark"
        self.assertEqual(self.daily(), 2)
        self.assertEqual(tile.read_text(encoding="utf-8"), body)

        os.environ["MOCK_OVERPASS"] = "few"  # 26 → 1 筆：視為異常，保留舊資料
        self.assertEqual(self.daily(), 2)
        self.assertEqual(tile.read_text(encoding="utf-8"), body)
        self.assertTrue(any("筆數從 26 掉到 1" in p for p in self.doc("meta")["problems"]))

        os.environ.pop("MOCK_OVERPASS")
        self.assertEqual(self.daily(), 0)
        self.assertTrue(all(t["at"].startswith("20") and not t["at"].startswith("2026-01-01") for t in self.idx()["tiles"].values()))


if __name__ == "__main__":
    unittest.main()
