"""名稱／品牌蓋過錯的類型標註、台式小吃小分類、分類存疑、官網與品牌 Wikidata（2026-12-19 Denny 回饋）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline import poi, poi_tax as T   # noqa: E402


def cls_of(sub, kind, name, tags=None):
    return T.fine(sub, kind, name, tags or {})


class Reclass(unittest.TestCase):
    def test_taiwan_snack_classes(self):
        for name, want in [("阿明豬血湯", "soup"), ("老店酸辣湯", "soup"), ("台南土魠魚羹", "geng"), ("北門肉羹", "geng"),
                           ("老張羊肉爐", "mutton"), ("溫體羊肉湯", "mutton"), ("北港肉粽", "zongzi"), ("萬巒豬腳", "trotter"),
                           ("麻油雞專賣", "ginger"), ("霸味薑母鴨", "ginger")]:
            c, attr = cls_of("meal", "restaurant", name)
            self.assertEqual(c, want, name)
            self.assertEqual(T.CLS_INFO[c][3], "meal")
            self.assertIn("tw", attr.split(","), name)   # 台式小吃

    def test_name_beats_wrong_amenity(self):
        # 標成餐廳的 KTV、補習班、肉鬆行：名稱為準，並標分類存疑
        for name, want in [("好樂迪 中壢店", "ktv"), ("錢櫃KTV", "ktv"), ("星聚點", "ktv"), ("吉得堡美語", "lang"), ("Kid Castle", "lang")]:
            c, attr = cls_of("meal", "restaurant", name)
            self.assertEqual(c, want, name)
            self.assertIn("x?", attr.split(","), name)
        c, attr = cls_of("meal", "restaurant", "美華肉鬆專賣店")
        self.assertEqual(c, "gift")
        self.assertEqual(T.CLS_INFO[c][3], "gift")
        self.assertNotIn("x?", attr.split(","))   # 伴手禮仍在餐飲大類：不算存疑

    def test_brand_tag_beats_name(self):
        c, attr = cls_of("meal", "restaurant", "某某店", {"brand": "錢櫃KTV"})
        self.assertEqual(c, "ktv")
        self.assertIn("x?", attr.split(","))

    def test_consistent_tags_no_doubt(self):
        for sub, kind, name, want in [("fun", "karaoke_box", "好樂迪", "ktv"), ("tutor", "language_school", "吉得堡", "lang"),
                                      ("gift", "confectionery", "肉鬆行", "gift")]:
            c, attr = cls_of(sub, kind, name)
            self.assertEqual(c, want, name)
            self.assertNotIn("x?", attr.split(","), name)

    def test_hotpot_still_hotpot(self):
        self.assertEqual(cls_of("meal", "restaurant", "石二鍋")[0], "hotpot")
        self.assertEqual(cls_of("meal", "restaurant", "某某牛肉麵")[0], "noodle")

    def test_osm_kind_for_fun(self):
        self.assertEqual(poi.classify({"amenity": "karaoke_box", "name": "x"})[1], "fun")

    def test_link_info(self):
        self.assertEqual(poi.link_info({"website": "https://a.com.tw/x", "brand:wikidata": "Q259340"}), {"w": "https://a.com.tw/x", "q": "Q259340"})
        self.assertEqual(poi.link_info({"contact:website": "www.b.tw"}), {"w": "https://www.b.tw"})
        self.assertEqual(poi.link_info({"website": "javascript:alert(1)", "brand:wikidata": "x1"}), {})
        self.assertEqual(poi.link_info({"website": "https://a.tw/<script>"}), {})
        row = poi.to_poi({"type": "node", "id": 1, "lat": 25.0, "lon": 121.3,
                          "tags": {"shop": "convenience", "name": "7-ELEVEN 某門市", "brand:wikidata": "Q259340"}})
        self.assertEqual(row[9], {"q": "Q259340"})
        row = poi.to_poi({"type": "node", "id": 2, "lat": 25.0, "lon": 121.3, "tags": {"amenity": "restaurant", "name": "某餐廳"}})
        self.assertEqual(len(row), 9)   # 沒有連結就不加欄

    def test_brand_meta(self):
        ids = {b[0] for b in T.BRANDS}
        self.assertTrue(set(T.BRAND_META) <= ids)
        for bid, (qid, site) in T.BRAND_META.items():
            self.assertRegex(qid, r"^Q\d+(\|Q\d+)*$", bid)
            if site:
                self.assertRegex(site, r"^https://", bid)
        tax = T.taxonomy_doc({}, [])
        b711 = next(b for b in tax["brands"] if b["id"] == "7eleven")
        self.assertEqual(b711["qid"], "Q259340")
        self.assertIn("brand_official_note", tax)
        self.assertNotIn("site", next(b for b in tax["brands"] if b["id"] == "mos"))   # 只有日本站：不放

    def test_extras_reclassified(self):
        r = poi.norm_extra([25.0, 121.3, "阿婆豬血湯", "food", "restaurant", "meal", "fda", "meal_other", "~"])
        self.assertEqual(r[7], "soup")
        r = poi.norm_extra([25.0, 121.3, "好樂迪", "food", "restaurant", "meal", "fda", "meal_other", "~"])
        self.assertEqual(r[7], "ktv")


if __name__ == "__main__":
    unittest.main()
