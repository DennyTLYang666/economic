"""和 map（獨立 repo，地圖頁）的約定：map 的測試用一份由這裡產生的固定資料 tests/fixtures/eco.json
（品牌、分享目的、格網、學區範例與 lin.near 的答案）。這裡的分類或演算法改了，那份就要跟著更新。
- 檢查：兩個 repo 放在同一層（../map）才檢查，沒有就略過（GitHub Actions 上沒有）。
- 更新：python -m tests.test_map_contract --write，再到 map 跑它的測試。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from pipeline import lin, poi, poi_tax  # noqa: E402
from test_map5 import GRID, SCH, grid_doc  # noqa: E402

FIXTURE = ROOT.parent / "map" / "tests" / "fixtures" / "eco.json"
PTS = [[24.9901, 121.3101], [24.9901, 121.3103], [24.9912, 121.3129], [24.9901, 121.3200]]


def build():
    tax, doc = poi_tax.taxonomy_doc(poi.CAT_NAMES, poi.SUBS), grid_doc()
    data = {"grid": GRID, "brands": tax["brands"], "focus": tax["focus"],
            "school": {"doc": doc, "sch": SCH, "pts": PTS, "near": [[x[1:] for x in lin.near(doc, GRID, *q)] for q in PTS]}}
    return json.loads(json.dumps(data, ensure_ascii=False))


class Contract(unittest.TestCase):
    @unittest.skipUnless(FIXTURE.is_file(), "旁邊沒有 map repo")
    def test_fixture_is_current(self):
        self.assertEqual(json.loads(FIXTURE.read_text(encoding="utf-8")), build(),
                         "map 的測試資料過期了：python -m tests.test_map_contract --write，再到 map 跑測試")


if __name__ == "__main__":
    if "--write" in sys.argv:
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(json.dumps(build(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        print("已寫", FIXTURE)
    else:
        unittest.main()
