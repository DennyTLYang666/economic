# -*- coding: utf-8 -*-
"""大／中／小分類與情境（pipeline/poi_tax.py）：OSM 標籤優先、名稱推測標「~」、沒標的屬性＝未知（不寫）、情境定義一致。
執行：python -m unittest tests.test_poi_tax -v"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import poi, poi_tax as T  # noqa: E402


def osm(name="", **tags):
    """OSM 元素 → 9 欄的列（走正式的 to_poi）"""
    t = dict(tags)
    if name:
        t["name"] = name
    return poi.to_poi({"lat": 24.9, "lon": 121.2, "tags": t})


def cls(name="", **tags):
    r = osm(name, **tags)
    return r[7], r[8]


class Food(unittest.TestCase):
    def test_drinks_and_cafes(self):
        # 帶了就走 vs 坐下來喝
        self.assertEqual(cls("清心福全", amenity="cafe"), ("tea", "~"))                  # 台灣常把手搖標成 cafe：依名稱推測
        self.assertEqual(cls("某某", amenity="cafe", cuisine="bubble_tea")[0], "tea")      # cuisine 標註
        self.assertEqual(cls("某某", shop="beverages"), ("tea", ""))
        self.assertEqual(cls("某某果汁", shop="beverages")[0], "juice")
        self.assertEqual(cls("路易莎咖啡", amenity="cafe", takeaway="yes", brand="Louisa"), ("coffee", "ty,br"))
        self.assertEqual(cls("某咖啡", amenity="cafe", takeaway="only")[1], "to")
        self.assertEqual(cls("某茶行", shop="tea")[0], "teahouse")
        self.assertEqual(cls("某某", amenity="cafe"), ("coffee", ""))                       # 沒標外帶、座位＝未知，不寫

    def test_meals(self):
        self.assertEqual(cls("饗食天堂", amenity="restaurant", cuisine="japanese")[0], "buffet")   # 名稱強關鍵字優先於 cuisine
        self.assertEqual(cls("某某", amenity="restaurant", cuisine="buffet")[0], "buffet")
        self.assertEqual(cls("老王牛肉麵", amenity="restaurant"), ("noodle", "~,tw,c~"))
        self.assertEqual(cls("某某", amenity="restaurant", cuisine="beef_noodle"), ("noodle", "tw"))
        self.assertEqual(cls("八方雲集", amenity="fast_food", cuisine="dumplings"), ("dumpling", "cn"))
        self.assertEqual(cls("池上便當", amenity="restaurant")[0], "bento")
        self.assertEqual(cls("阿明滷肉飯", amenity="restaurant")[0], "rice")
        self.assertEqual(cls("美而美", amenity="restaurant")[0], "breakfast")
        self.assertEqual(cls("麥當勞", amenity="fast_food", cuisine="burger", brand="McDonald's"), ("burger", "br,us"))
        self.assertEqual(cls("某日本料理", amenity="restaurant", cuisine="japanese"), ("intl", "jp"))
        self.assertEqual(cls("某泰式料理", amenity="restaurant")[1], "~,sea,c~")
        self.assertEqual(cls("某素食", amenity="restaurant", **{"diet:vegetarian": "only"})[0], "veg")
        self.assertIn("vg", cls("某素食", amenity="restaurant", **{"diet:vegetarian": "only"})[1].split(","))
        self.assertEqual(cls("某某", amenity="restaurant"), ("meal_other", ""))           # 分不出來：其他餐廳，不亂猜料理別
        self.assertEqual(cls("麵包坊", amenity="restaurant")[0], "bakery")                 # 「麵包」不是麵店
        self.assertEqual(cls("悟食水餃專賣店", amenity="restaurant", cuisine="chinese")[0], "dumpling")   # chinese 太籠統：看名稱
        self.assertEqual(cls("某某", amenity="restaurant", cuisine="chinese"), ("stirfry", "cn"))
        self.assertEqual(cls("新旺茶餐廳", amenity="cafe")[0], "stirfry")                  # 茶餐廳不是手搖飲
        self.assertEqual(osm("嘉義檳榔", shop="deli")[5:8], ["shop", "", "shop_other"])   # 檳榔攤不算吃的

    def test_snacks_and_gifts(self):
        self.assertEqual(cls("竹圍雙胞胎", amenity="fast_food")[0], "oldsnack")
        self.assertEqual(cls("師園鹹酥雞", amenity="fast_food")[0], "fried")
        self.assertEqual(cls("阿伯蔥油餅", amenity="fast_food")[0], "savory")
        self.assertEqual(cls("某甜甜圈", shop="pastry")[0], "oldsnack")
        self.assertEqual(cls("大溪名產", shop="confectionery")[0], "gift")
        self.assertEqual(cls("某某鳳梨酥", shop="confectionery")[0], "confectionery")
        self.assertEqual(cls("某某", shop="bakery"), ("bakery", ""))
        self.assertEqual(cls("某豆花", amenity="ice_cream")[0], "icecream")

    def test_attrs_unknown_is_not_no(self):
        self.assertEqual(cls("某", amenity="restaurant", takeaway="no", indoor_seating="yes", outdoor_seating="yes", opening_hours="24/7")[1],
                         "tn,si,so,h24")
        self.assertEqual(cls("某", amenity="restaurant", indoor_seating="no")[1], "sn")
        self.assertEqual(cls("某", amenity="restaurant", outdoor_seating="no")[1], "")    # 沒有戶外座位：不記（只記有）


class NonFood(unittest.TestCase):
    def test_brands_and_kinds(self):
        self.assertEqual(cls("7-ELEVEN 某門市", shop="convenience", brand="7-Eleven"), ("c711", "br"))   # 有品牌標籤＝標註
        self.assertEqual(cls("全家便利商店", shop="convenience"), ("cfamily", "~"))
        self.assertEqual(cls("萊爾富", shop="convenience")[0], "chilife")
        self.assertEqual(cls("家樂福", shop="supermarket")[0], "hyper")
        self.assertEqual(cls("某醫院", amenity="hospital")[0], "hospital")
        self.assertEqual(cls("某牙醫", amenity="dentist"), ("dental", ""))
        self.assertEqual(cls("某牙醫診所", amenity="clinic"), ("dental", "~"))
        self.assertEqual(cls("某中醫", amenity="clinic", **{"healthcare:speciality": "traditional_chinese"}), ("tcm", ""))
        self.assertEqual(cls("屈臣氏", shop="chemist")[0], "drugstore")
        self.assertEqual(cls("某國小", amenity="school"), ("primary", "~"))
        self.assertEqual(cls("某幼兒園", amenity="kindergarten"), ("kinder", ""))
        self.assertEqual(cls("某福德宮", amenity="place_of_worship", religion="taoist")[0], "temple")
        self.assertEqual(cls("某教會", amenity="place_of_worship", religion="christian")[0], "church")
        self.assertEqual(cls("台北車站", railway="station")[0], "train")
        self.assertEqual(cls("桃園高鐵站", railway="station"), ("hsr", "~"))
        self.assertEqual(cls("某轉運站", amenity="bus_station")[:1], ("terminal",))
        self.assertEqual(osm("中壢客運總站", railway="station")[5:9], ["bus", "", "terminal", "~"])   # 客運站標成 station：改轉運站（推測）
        self.assertEqual(cls("中壢火車站", railway="station")[0], "train")
        self.assertEqual(osm("某轉運站", amenity="bus_station")[5], "bus")
        self.assertEqual(cls("", amenity="parking"), ("carpark", ""))
        self.assertEqual(cls("某民宿", tourism="guest_house")[0], "bnb")


class Structure(unittest.TestCase):
    def test_tree(self):
        ids = [c[0] for c in T.CLS]
        self.assertEqual(len(ids), len(set(ids)))
        subs = {s[0] for s in poi.SUBS}
        self.assertTrue(all(c[3] in subs for c in T.CLS))                    # 小類的上層都在中類裡
        self.assertTrue(all(s in T.CLS_OF_SUB for s in subs))               # 每個中類至少一個小類
        self.assertTrue(all(T.DEFAULT_CLS[s] in T.CLS_OF_SUB[s] for s in subs))
        self.assertTrue(all(c in T.CLS_INFO and T.CLS_INFO[c][3] in subs for c in T.KIND_CLS.values()))
        self.assertTrue(all(a in T.ATTRS for a in T.CUISINES))

    def test_scenarios(self):
        sids = [s[0] for s in T.SCENARIOS]
        self.assertEqual(len(sids), len(set(sids)))
        for s in T.SCENARIOS:
            self.assertTrue(s[4], s[0])
            self.assertTrue(all(c in T.CLS_INFO for c in s[4]), s[0])
            self.assertTrue(all(a in T.ATTRS for a in s[5] + s[6]), s[0])
        names = " ".join(s[1] for s in T.SCENARIOS)
        for need in ("帶了就走", "談事情", "吃到飽", "吃飯", "吃麵", "點心", "伴手禮", "經濟實惠"):   # Denny 列的 8 個情境
            self.assertIn(need, names)
        doc = T.taxonomy_doc(poi.CAT_NAMES, poi.SUBS)
        self.assertEqual(len(doc["scenarios"]), len(T.SCENARIOS))
        self.assertEqual(sum(len(s["cls"]) for s in doc["subs"]), len(T.CLS))

    def test_modes_and_brands(self):
        import re
        for m in T.MODES:
            self.assertTrue(all(c in T.CLS_INFO for c in (m[4] or [])), m[0])
            self.assertTrue(all(c in T.CLS_INFO for k in m[5] for c in k[1]), m[0])
        home = next(m for m in T.MODES if m[0] == "home")
        for need in ("primary", "trad", "park", "elec", "home", "hospital", "train"):   # 買房看環境：學校、市場、公園、家電、家具、醫院、交通
            self.assertIn(need, home[4])
        ids = [b[0] for b in T.BRANDS]
        self.assertEqual(len(ids), len(set(ids)))
        def brand(name):
            return next((b[0] for b in T.BRANDS if re.search(b[5], name, re.I)), None)
        self.assertEqual(brand("7-ELEVEN 中壢門市"), "7eleven")
        self.assertEqual(brand("星巴克 中壢站前門市"), "starbucks")
        self.assertEqual(brand("全聯福利中心"), "pxmart")
        self.assertIsNone(brand("阿婆雙胞胎"))
        self.assertTrue(all(len(b[2]) <= 6 for b in T.BRANDS))   # 徽章字：中文最多 4、英文最多 6
        self.assertTrue(all(re.fullmatch(r"#[0-9a-f]{6}", x) for b in T.BRANDS for x in b[3:5]))
        doc = T.taxonomy_doc(poi.CAT_NAMES, poi.SUBS)
        self.assertEqual({c["id"] for c in doc["cats"]}, set(T.CAT_COLORS))

    def test_scenario_matching(self):
        """情境比對規則（地圖端照這個實作）：小類在名單，且 any 有一個、none 都沒有。"""
        def match(sid, row):
            s = next(x for x in T.SCENARIOS if x[0] == sid)
            at = set(row[8].split(",")) - {""}
            return row[7] in s[4] and (not s[5] or bool(at & set(s[5]))) and not (at & set(s[6]))
        self.assertTrue(match("togo", osm("清心福全", amenity="cafe")))
        self.assertTrue(match("sit", osm("某咖啡", amenity="cafe")))             # 沒標座位＝未知：照列（不當成沒有）
        self.assertFalse(match("sit", osm("某咖啡", amenity="cafe", takeaway="only")))
        self.assertTrue(match("c_jp", osm("某拉麵", amenity="restaurant")))
        self.assertFalse(match("c_jp", osm("某某", amenity="restaurant")))       # 料理別未知：不列在料理情境
        self.assertTrue(match("allday", osm("某超商", shop="convenience", opening_hours="24/7")))


if __name__ == "__main__":
    unittest.main()
