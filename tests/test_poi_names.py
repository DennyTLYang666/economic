"""店名搜尋索引 names_<區域>.json 的產生（poi.write_names）。搜尋的排序與比對在 map repo 測。"""
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import poi, poi_tax  # noqa: E402
from pipeline.common import TZ  # noqa: E402


class NamesIndex(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_write_names(self):
        cfg = {"grid": {"origin_lat": 21.6, "origin_lon": 117.95, "tile": 0.04},
               "regions": [{"id": "taoyuan", "name": "桃園市", "bbox": [24.40, 120.95, 25.15, 121.55]}, {"id": "tainan", "name": "臺南市", "bbox": [22.88, 120.02, 23.42, 120.66]}]}
        rows = [[24.99, 121.31, "星巴克 桃園店", "food", "cafe", "coffee", "", "coffee", ""],
                [24.991, 121.311, "", "transit", "parking", "parking", "", "carpark", ""],
                [24.992, 121.312, "桃園站", "transit", "bus_stop", "bus", "", "stop", ""]]
        (self.d / "t_84_84.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        (self.d / "names.json").write_text("{}", encoding="utf-8")   # 舊版單一檔要清掉
        files, scc = poi.write_names(self.d, cfg, {"84_84": {"n": 3}, "84_85": {"n": 0}}, datetime(2026, 12, 19, tzinfo=TZ))
        self.assertEqual([(f["id"], f["n"], f["tiles"]) for f in files], [("taoyuan", 1, ["84_84"]), ("tainan", 0, [])])   # 沒名稱、公車站牌不放
        self.assertFalse((self.d / "names.json").exists())
        doc = json.loads((self.d / "names_taoyuan.json").read_text(encoding="utf-8"))
        self.assertTrue((self.d / "names_taoyuan.js").exists())
        r = doc["tiles"]["84_84"][0]
        self.assertEqual(r[0], "星巴克 桃園店")
        self.assertEqual(doc["cls"][r[3]], "coffee")
        self.assertAlmostEqual(21.6 + 84 * 0.04 + r[1] / 1e4, 24.99, places=3)
        self.assertEqual(len(doc["districts"]), 13)
        self.assertGreaterEqual(scc["cafe_talk"] if "cafe_talk" in scc else max(scc.values()), 1)
        self.assertEqual(set(scc), {s[0] for s in poi_tax.SCENARIOS})


if __name__ == "__main__":
    unittest.main()
