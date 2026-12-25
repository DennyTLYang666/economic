# -*- coding: utf-8 -*-
"""地圖機能補充來源（在地美食；假資料，不連網）：觀光餐飲、食藥署餐飲場所（門牌轉座標）、手動補充，
彼此去重、和 OSM 去重（不重覆展示）、來源失敗沿用舊的、只有補充點的格子仍算「沒抓過 OSM」、日更每月一次。
執行：python -m unittest tests.test_food -v"""
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import addrgeo, food, poi  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mock_server  # noqa: E402
from test_pipeline import Base  # noqa: E402
from test_poi import NOW, cfg_with  # noqa: E402

KEY = "80_83"   # 假門牌（中壢區測試路）所在的格子


def fake_get(fail=()):
    def get(u, timeout=0, **kw):
        if "tour" in u:
            if "tour" in fail:
                raise food.SourceError("HTTP 500")
            return mock_server.food_tour_zip()
        if "fda" in u:
            if "fda" in fail:
                raise food.SourceError("HTTP 500")
            return mock_server.food_fda_zip()
        raise AssertionError(u)
    return get


class Parse(unittest.TestCase):
    def test_tour(self):
        rows = food.parse_tour(mock_server.food_tour_zip(), ["桃園市"])
        self.assertEqual([r[2] for r in rows], ["觀光測試餐廳"])   # 台北、沒座標的不收
        self.assertEqual(rows[0][3:], ["food", "restaurant", "meal", "tour", "meal_other", "~"])   # 只有名稱：小類是推測

    def test_fda(self):
        pairs = food.parse_fda(mock_server.food_fda_zip(), ["桃園市"], food.DEFAULT["exclude"])
        self.assertEqual([p[0] for p in pairs], ["測試小吃店", "好喝咖啡有限公司", "觀光測試餐廳股份有限公司", "路段小吃"])  # 同名同址、超商、販售場所、新北不收
        rows, st = food.geocode_fda(pairs, mock_server.addr_csv().encode("utf-8"), ["門牌"])
        self.assertEqual(st, {"total": 4, "kept": 3, "imprecise": 1, "missing": 0, "chain_names": 0})   # 路段才比對得到的不收
        self.assertTrue(all(len(r) == 9 for r in rows))
        rows2, st2 = food.geocode_fda(pairs + [("測試小吃店", "桃園市中壢區測試路2號")], mock_server.addr_csv().encode("utf-8"), ["門牌"], chain_min=2)
        self.assertEqual(sorted(r[9] for r in rows2 if len(r) > 9), [1, 1])            # 同名 2 家（chain_min=2）＝連鎖（第 10 欄）
        by = {r[2]: r for r in rows}
        self.assertEqual(by["好喝咖啡"][5:8], ["cafe", "fda", "coffee"])          # 公司字尾拿掉；名稱有咖啡＝咖啡廳（推測）
        self.assertEqual(by["測試小吃店"][4:8], ["restaurant", "meal", "fda", "casual"])
        self.assertTrue(all("~" in r[8].split(",") for r in rows))

    def test_names_and_dedupe(self):
        self.assertEqual(poi.name_key("觀光測試餐廳股份有限公司"), poi.name_key("觀光測試"))
        a = [24.9, 121.2, "阿明小吃店", "food", "restaurant", "food", "fda"]
        self.assertTrue(poi.same_place(a, [24.9003, 121.2, "阿明", "food", "restaurant", "food"], 80))       # 33 m、名稱相近
        self.assertFalse(poi.same_place(a, [24.9010, 121.2, "阿明", "food", "restaurant", "food"], 80))      # 111 m
        self.assertFalse(poi.same_place(a, [24.9, 121.2, "阿華麵店", "food", "restaurant", "food"], 80))     # 名稱不同
        b = [24.9, 121.2, "航空港旋轉餐廳", "food", "restaurant", "food", "tour"]
        self.assertTrue(poi.same_place(b, [24.9002, 121.2, "航空港360度景觀旋轉餐廳", "food", "restaurant", "food"], 80))   # 開頭 3 字相同
        self.assertFalse(poi.same_place([24.9, 121.2, "老王牛肉麵"], [24.9, 121.2, "老李牛肉麵"], 80))                     # 只有後面相同：不同家
        self.assertTrue(poi.same_place(b, [24.9035, 121.2, "航空港360度景觀旋轉餐廳"], 80))     # 名稱很像（5 字以上依序包含）：390 m 也算
        self.assertFalse(poi.same_place(b, [24.9045, 121.2, "航空港360度景觀旋轉餐廳"], 80))    # 500 m：不算
        self.assertFalse(poi.same_place([24.9, 121.2, "八方雲集"], [24.9020, 121.2, "八方雲集中壢"], 80))   # 短名稱（4 字）只看 80 m：別的分店
        self.assertFalse(poi.same_place(a, [24.9, 121.2, "", "transit", "parking", "parking"], 80))          # 沒名稱不算
        osm = [[24.9, 121.2, "麥當勞", "food", "fast_food", "fastfood", "", "burger", ""]]
        chain = [24.9002, 121.2, "和德昌", "food", "restaurant", "meal", "fda", "meal_other", "~", 1]
        self.assertEqual(poi.dedupe(osm, [chain]), [])                                    # 連鎖：22 m 內 OSM 有餐飲點＝同一家
        self.assertEqual(poi.dedupe(osm, [chain[:9]]), [chain[:9]])                       # 不是連鎖：名稱對不上就留
        far = [24.9010, 121.2] + chain[2:]
        self.assertEqual(poi.dedupe(osm, [far]), [far[:9]])                               # 連鎖但 111 m：留，且不帶第 10 欄
        self.assertEqual(food.clean_name("八方雲集國際股份有限公司"), "八方雲集")
        self.assertEqual([food.sub_of(n) for n in ("吳家飲食店", "清心福全冷飲站", "阿婆豆花", "牛肉麵")], ["meal", "drink", "sweet", "noodle"])   # 中類（名稱推測）
        merged = food.merge_sources([a, [24.9001, 121.2, "阿明", "food", "restaurant", "food", "tour"]], 80)
        self.assertEqual([r[6] for r in merged], ["tour"])   # 觀光署優先於食藥署


class Refresh(Base):
    def setUp(self):
        super().setUp()
        self.site = self.tmp / "data" / "site"
        self.pcfg = cfg_with()
        p = mock.patch.object(addrgeo, "fetch", return_value=(mock_server.addr_csv().encode("utf-8"), "115年11月"))
        p.start()
        self.addCleanup(p.stop)

    def extra(self):
        return json.loads((self.tmp / "data" / "series" / "poi_extra.json").read_text(encoding="utf-8"))

    def tile(self, key=KEY):
        return json.loads((self.site / "poi" / ("t_%s.json" % key)).read_text(encoding="utf-8"))

    def idx(self):
        return json.loads((self.site / "poi" / "index.json").read_text(encoding="utf-8"))

    def test_build_and_osm_dedupe(self):
        # OSM 已有「測試小吃」（同一家）→ 食藥署那筆不放
        d = poi.out_dir(self.site)
        d.mkdir(parents=True)
        osm = [[24.94795, 121.17925, "測試小吃", "food", "restaurant", "food"], [24.95, 121.18, "", "transit", "parking", "parking"]]
        poi.write_tile(d, KEY, osm)
        poi.write_index(d, self.pcfg, {KEY: {"n": 2, "at": NOW.isoformat(), "q": poi.QUERY_VER}}, NOW)
        st = food.refresh(food.load_cfg({}), self.pcfg, self.tmp, NOW, get=fake_get())
        self.assertTrue(st["ok"], st["errors"])
        ex = self.extra()
        self.assertEqual(ex["count"], 3)   # 觀光測試餐廳（觀光署，食藥署同一家去掉）、測試小吃店、好喝咖啡
        self.assertEqual(sorted(r[6] for r in ex["tiles"][KEY]), ["fda", "fda", "tour"])
        rows = self.tile()
        self.assertEqual(sorted(r[2] for r in rows), ["", "好喝咖啡", "測試小吃", "觀光測試餐廳"])   # OSM 2 筆＋補充 2 筆，沒有重覆
        self.assertEqual(sum(1 for r in rows if len(r) > 6 and r[6]), 2)
        t = self.idx()["tiles"][KEY]
        self.assertEqual((t["n"], t["x"], t["q"]), (4, 2, poi.QUERY_VER))
        self.assertEqual(self.idx()["summary"]["extra"], 2)
        self.assertEqual(st["merged"], 2)
        # OSM 重抓這格：補充點跟著併回去（不會消失、也不會重覆）
        tiles = self.idx()["tiles"]
        put = poi.put_tile(d, KEY, osm, poi.load_extras(self.site))
        self.assertEqual(put, {"n": 4, "x": 2})
        self.assertEqual(len(tiles), 1)

    def test_extra_only_tile_is_still_pending(self):
        st = food.refresh(food.load_cfg({}), self.pcfg, self.tmp, NOW, get=fake_get())
        self.assertTrue(st["ok"])
        idx = self.idx()
        self.assertEqual(idx["tiles"][KEY], {"n": 3, "x": 3, "h": poi.tile_hash(self.tile())})   # 沒有 at：OSM 還沒抓過
        self.assertIn(KEY, poi.plan(self.pcfg, idx["tiles"], NOW)[:285])
        self.assertEqual(idx["summary"]["done"], 0)
        self.assertEqual(idx["summary"]["pois"], 3)
        self.assertEqual(len(self.tile()), 3)

    def test_hash_changes_when_count_same(self):
        # 補充點一增一減、筆數相同：at、n、x 都不變，只有 h 看得出來
        d = poi.out_dir(self.site)
        d.mkdir(parents=True)
        poi.write_tile(d, KEY, [[24.95, 121.18, "公園", "other", "park", "park"]])
        poi.write_index(d, self.pcfg, {KEY: {"n": 1, "at": NOW.isoformat()}}, NOW)

        def put(name):
            poi.apply_extras(self.pcfg, self.site, NOW, extras={KEY: [[24.94, 121.17, name, "transit", "parking", "parking", "tyc", "park_lot", ""]]})
            return self.idx()["tiles"][KEY]
        a, b, again = put("甲停車場"), put("乙停車場"), put("乙停車場")
        self.assertEqual({k: v for k, v in a.items() if k != "h"}, {k: v for k, v in b.items() if k != "h"})
        self.assertNotEqual(a["h"], b["h"])
        self.assertEqual(b, again)   # 內容沒變：識別碼不變，讀的人不用重抓
        gone = poi.with_hash(d, {KEY: {"n": 0, "at": "x", "h": "old"}, "1_1": {"n": 2}})
        self.assertEqual(gone, {KEY: {"n": 0, "at": "x"}, "1_1": {"n": 2}})   # 變成沒資料、讀不到檔：不留舊識別碼

    def test_source_failure_keeps_old(self):
        food.refresh(food.load_cfg({}), self.pcfg, self.tmp, NOW, get=fake_get())
        st = food.refresh(food.load_cfg({}), self.pcfg, self.tmp, NOW + timedelta(days=31), get=fake_get(fail=("fda",)))
        self.assertFalse(st["ok"])
        self.assertEqual(st["sources"]["fda"]["kept_old"], 2)
        self.assertEqual(self.extra()["count"], 3)   # 食藥署那 2 筆沿用
        st = food.refresh(food.load_cfg({}), self.pcfg, self.tmp, NOW + timedelta(days=62), get=fake_get(fail=("fda", "tour")))
        self.assertEqual(self.extra()["count"], 3)   # 全部失敗：用舊的

    def test_manual(self):
        cfg = food.load_cfg({"manual": [{"name": "竹圍雙胞胎", "address": "桃園市中壢區測試路8巷3號"},
                                        {"name": "自量座標冰店", "lat": 24.9490, "lon": 121.1795, "sub": "drink"},
                                        {"name": "找不到的店", "address": "桃園市中壢區沒這條路1號"}]})
        st = food.refresh(cfg, self.pcfg, self.tmp, NOW, get=fake_get())
        self.assertEqual(st["sources"]["manual"]["missing"], ["找不到的店"])
        rows = {r[2]: r for r in self.extra()["tiles"][KEY]}
        self.assertEqual(rows["竹圍雙胞胎"][5:8], ["snack", "manual", "oldsnack"])   # 名稱有雙胞胎＝古早味點心
        self.assertEqual(rows["自量座標冰店"][5:8], ["sweet", "manual", "icecream"])
        self.assertTrue(any("找不到的店" in e for e in st["errors"]))


class Daily(Base):
    """日更：第一次做補充點，30 天內不重做；--food no 不做；meta 記來源狀態。"""

    def daily(self, *extra):
        return self.go("--mode", "daily", "--news", "no", "--funds", "no", "--brokers", "no", "--poi", "no", *extra)

    def test_monthly(self):
        self.assertEqual(self.daily(), 0)
        m = self.doc("meta")["sources"]["poi_extra"]
        self.assertTrue(m["ok"], m)
        self.assertEqual(m["count"], 3)
        self.assertEqual(m["sources"]["fda"]["rows"], 3)   # 去重前；和觀光署同一家的那筆在合併時去掉
        first = json.loads((self.tmp / "data" / "series" / "poi_extra.json").read_text(encoding="utf-8"))["updated"]
        self.assertEqual(self.daily(), 0)   # 30 天內不重做
        again = json.loads((self.tmp / "data" / "series" / "poi_extra.json").read_text(encoding="utf-8"))["updated"]
        self.assertEqual(first, again)
        self.assertTrue((self.tmp / "data" / "site" / "poi" / ("t_%s.json" % KEY)).exists())

    def test_off_and_failure(self):
        self.assertEqual(self.daily("--food", "no"), 0)
        self.assertFalse((self.tmp / "data" / "series" / "poi_extra.json").exists())
        import os
        os.environ["MOCK_FOOD_DOWN"] = "all"
        self.assertEqual(self.daily(), 2)   # 來源都掛了：整體照常完成（2＝有問題但有產出）
        m = self.doc("meta")["sources"]["poi_extra"]
        self.assertFalse(m["ok"])


if __name__ == "__main__":
    unittest.main()
