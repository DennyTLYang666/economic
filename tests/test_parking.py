"""停車細節：pipeline.parking 解析市府 CSV、poi.prefer_gov_parking 去重、poi_tax.park_attrs；分享目的（taxonomy.focus）的定義。
分享網址（?for=）的解析在 map repo 測。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import parking, poi, poi_tax  # noqa: E402
from pipeline.common import SourceError  # noqa: E402

DEFS = poi_tax.taxonomy_doc(poi.CAT_NAMES, poi.SUBS)["focus"]


class ParkingAttrs(unittest.TestCase):
    def fine(self, **tags):
        return poi_tax.fine("parking", "parking", "", tags)

    def test_osm_tags(self):
        self.assertEqual(self.fine(parking="underground", fee="yes", capacity="300", access="customers"), ("carpark", "pu,fee,acus,n300"))
        self.assertEqual(self.fine(parking="surface", fee="no"), ("carpark", "ps,free"))
        self.assertEqual(self.fine(parking="street_side"), ("roadside", "pr"))
        self.assertEqual(self.fine(capacity="很多"), ("carpark", ""))           # 沒標或看不懂＝未知，不寫
        self.assertEqual(self.fine(motorcycle="designated", motorcar="no"), ("motopark", ""))

    def test_focus_defs(self):
        ids = [f["id"] for f in DEFS]
        self.assertIn("parking", ids)
        park = DEFS[ids.index("parking")]
        self.assertIn("車位", park["alias"])
        self.assertEqual(set(park["cls"]), {"carpark", "roadside", "motopark"})
        for f in DEFS:
            for c in f["cls"]:
                self.assertIn(c, poi_tax.CLS_INFO)


CSV = """類別,地區,場域名稱,經度,緯度,總車位數,剩餘車位數
路外停車,桃園區,中山公有停車場(桃交),121.3010,24.9930,120,30
路外停車,桃園區,中山公有停車場(桃交),121.3010,24.9930,120,25
路邊停車,桃園區,中山路,121.3020,24.9940,40,3
路邊停車,桃園區,成功路前(機車),121.3030,24.9950,60,9
路外停車,桃園區,<script>x,121.3040,24.9960,10,1
路外停車,台北,台北停車場,121.5170,25.0478,99,9
"""


class ParkingSource(unittest.TestCase):
    def test_parse(self):
        rows = parking.parse(CSV.encode("utf-8"), parking.DEFAULT["bbox"])
        names = {r[2]: r for r in rows}
        self.assertEqual(len(rows), 4)                                      # 快照重複只留一筆；台北不在範圍
        self.assertEqual(names["中山公有停車場"][7:], ["carpark", "gov,n120"])
        self.assertEqual(names["中山路路邊停車格"][7:], ["roadside", "gov,pr,n40"])
        self.assertEqual(names["成功路前路邊機車格"][5:], ["moto", "tyc", "motopark", "gov,pr,n60"])
        self.assertIn("scriptx", names)                                     # 角括號拿掉
        for r in rows:
            self.assertEqual(len(r), 9)
            self.assertNotIn("剩餘", json.dumps(r, ensure_ascii=False))

    def test_bad_columns(self):
        with self.assertRaises(SourceError):
            parking.parse("a,b\n1,2\n".encode(), parking.DEFAULT["bbox"])

    def test_prefer_gov_over_osm(self):
        gov = [24.9930, 121.3010, "中山公有停車場", "transit", "parking", "parking", "tyc", "carpark", "gov,n120"]
        road = [24.9940, 121.3020, "中山路路邊停車格", "transit", "street_parking", "parking", "tyc", "roadside", "gov,pr,n40"]
        osm_same = [24.99302, 121.30101, "中山公有停車場", "transit", "parking", "parking", "", "carpark", "pm,fee,n100"]
        osm_unnamed = [24.99305, 121.30105, "", "transit", "parking", "parking", "", "carpark", "ps"]
        osm_far = [24.9990, 121.3100, "", "transit", "parking", "parking", "", "carpark", "ps"]
        shop = [24.99401, 121.30201, "中山路麵店", "food", "restaurant", "noodle", "", "noodle", ""]
        keep, ex = poi.prefer_gov_parking([osm_same, osm_unnamed, osm_far, shop], [gov, road])
        self.assertEqual(keep, [osm_far, shop])
        g = [r for r in ex if r[2].startswith("中山公有")][0]
        self.assertEqual(g[8], "gov,n120,pm,fee,ps")                         # OSM 的型式、收費併進來；車位數用市府的
        add = poi.dedupe(keep, ex)
        self.assertEqual(len(add), 2)                                        # 「中山路路邊停車格」不可因為「中山路麵店」被當重複


if __name__ == "__main__":
    unittest.main()
