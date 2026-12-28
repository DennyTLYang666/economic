# -*- coding: utf-8 -*-
"""實價登錄（2026-12-25）：讀檔、單價、排除、定位、輸出；地圖上的計算（抽 <lvr-core> 用 node 跑）。資料都是假的。"""
import csv
import io
import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import lvr, poi  # noqa: E402
from pipeline.common import SourceError  # noqa: E402

GRID = {"origin_lat": 21.6, "origin_lon": 117.95, "tile": 0.04}
BT = "<x>資料內容：登記日期 115年12月1日至 115年12月10日之買賣案件</x>"


def raw(i, **k):
    r = {f: "" for f in lvr.FIELDS}
    r.update({"鄉鎮市區": "桃園區", "交易標的": "房地(土地+建物)", "土地位置建物門牌": "桃園市桃園區測試路一段１０號三樓之１", "土地移轉總面積平方公尺": "10", "交易年月日": "1150301",
              "交易筆棟數": "土地1建物1車位0", "移轉層次": "三層", "總樓層數": "十二層", "建物型態": "住宅大樓(11層含以上有電梯)", "建築完成年月": "1000101",
              "建物移轉總面積平方公尺": "99.17355", "建物現況格局-房": "3", "總價元": "9000000", "車位移轉總面積平方公尺": "0", "車位總價元": "0", "編號": "ID%d" % i})
    r.update(k)
    return r


def zipf(path, rows, codes="hafojd"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("build_time.xml", BT)
        for c in codes:
            f = io.StringIO()
            w = csv.DictWriter(f, lvr.FIELDS)
            w.writeheader()
            w.writerow({k: "english" for k in lvr.FIELDS})
            w.writerows(rows if c == "h" else [])
            z.writestr(c + "_lvr_land_a.csv", "\ufeff" + f.getvalue())
            z.writestr(c + "_lvr_land_a_land.csv", "\ufeff" + ",".join(lvr.LAND) + "\nenglish,,,\n" + "".join(
                "%s,道路段,1,09990000\n%s,測試段,20,01230001\n" % (r["編號"], r["編號"]) for r in (rows if c == "h" else [])))
    return str(path)


class Read(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.d = Path(self.t.name)

    def test_numbers(self):
        self.assertEqual([lvr.cn(x) for x in ("三", "十", "十二", "二十", "二十三", "一百零二", "", "見其他")], [3, 10, 12, 20, 23, 102, 0, 0])
        self.assertEqual([lvr.floor_of(x) for x in ("全", "五層", "一層，二層，騎樓", "地下二層", "地下層", "五層，屋頂突出物", "見使用執照", "")], [0, 5, 1, -2, -1, 5, None, None])
        self.assertEqual(lvr.back(11512, 60), 11012)
        self.assertEqual(lvr.back(11502, 12), 11402)
        self.assertEqual(lvr.back(11502, 3), 11411)
        self.assertEqual(lvr.seg("民族路2段"), "民族路二段")
        self.assertEqual(lvr.seg("中山路10段"), "中山路十段")
        self.assertEqual(lvr.ym("1151301"), (0, 0))

    def test_read_filters(self):
        z = zipf(self.d / "a.zip", [raw(1), raw(2, 備註="親友、員工、共有人或其他特殊關係間之交易；"), raw(3, 交易標的="土地"), raw(4, 交易標的="車位"), raw(5, 交易年月日="1200101"),
                                    raw(6, 交易年月日="1000101"), raw(7, 交易年月日="990101", 建築完成年月="1000101"), raw(8, 建築完成年月="1160101")])
        rows, drop = lvr.read([z], "h", 11012, 1151210)
        self.assertEqual([r["id"] for r in rows], ["ID1", "ID8"])
        self.assertEqual((drop["special"], drop["old"]), (1, 3))
        self.assertEqual([r["pre"] for r in rows], [False, True])          # 成交時還沒完工＝預售時買的

    def test_later_file_wins(self):
        a, b = zipf(self.d / "a.zip", [raw(1)]), zipf(self.d / "b.zip", [raw(1, 總價元="8000000")])
        self.assertEqual([r["total"] for r in lvr.read([a, b], "h", 11012, 1151210)[0]], [8000000])

    def test_missing_column(self):
        p = self.d / "x.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("h_lvr_land_a.csv", "編號,總價元\n1,2\n")
        with self.assertRaises(SourceError):
            lvr.read([str(p)], "h", 11012, 1151210)

    def test_unit_price(self):
        ps = str(8.5 * lvr.PING)
        z = zipf(self.d / "a.zip", [raw(1), raw(2, 交易筆棟數="土地1建物1車位1", 車位總價元="1500000", 車位移轉總面積平方公尺=ps), raw(3, 交易筆棟數="土地1建物1車位1"), raw(4, 總價元="100000")])
        rows, odd = lvr.price(lvr.read([z], "h", 11012, 1151210)[0])
        self.assertEqual(odd, 1)                                            # 總價 10 萬不列
        self.assertEqual(round(rows[0]["unit"]), 300000)                    # 900 萬 ÷ 30 坪
        self.assertAlmostEqual(rows[1]["unit"], 7500000 / 21.5, delta=5)    # 扣車位
        self.assertFalse(rows[1]["est"])
        self.assertTrue(rows[2]["est"])                                     # 沒登錄車位價：用推估值（預設 150 萬、8.5 坪）
        self.assertAlmostEqual(rows[2]["unit"], 7500000 / 21.5, delta=5)

    def test_outlier(self):
        rows = lvr.read([zipf(self.d / "a.zip", [raw(i) for i in range(40)] + [raw(99, 總價元="60000000")])], "h", 11012, 1151210)[0]
        keep, odd = lvr.price(rows)
        self.assertEqual((len(keep), odd), (40, 1))

    def test_medians(self):
        rows = lvr.price(lvr.read([zipf(self.d / "a.zip", [raw(i, 總價元=str(9000000 + i * 300000)) for i in range(5)] + [raw(9, 建築完成年月="1160101", 總價元="20000000")])], "h", 11012, 1151210)[0])[0]
        self.assertEqual(lvr.medians(rows, 1151210), {"桃園區": {"0": {"1": [5, 32, 960], "3": [5, 32, 960]}}})      # 預售那筆不算
        self.assertEqual(lvr.medians(rows[:3], 1151210), {})                                                          # 少於 4 筆不給


class Place(unittest.TestCase):
    IDX = {("桃園區", "測試路1段", 0, 0): {(10, 0): (281000, 2765000), (12, 0): (281010, 2765000)}}

    def test_doors_roundtrip(self):
        idx = dict(self.IDX)
        idx[("桃園區", "甲街", 3, 2)] = {(5, 0): (1000, 2000), (5, 11): (990, 2010), (7, 0): (1200, 1900)}
        self.assertEqual(lvr.unpack_doors(lvr.pack_doors(idx)), idx)

    def row(self, **k):
        r = {"area": "桃園區", "addr": "桃園市桃園區測試路一段１０號三樓之１", "day": 1150301, "ym": 11503, "k": 0, "fl": 3, "fls": 12, "built": 10001, "pre": False, "total": 9e6,
             "ping": 30, "land": 3, "room": 3, "np": 0, "est": False, "unit": 3e5}
        return dict(r, **k)

    def test_group(self):
        rows = [self.row(), self.row(addr="桃園市桃園區測試路一段１０號五樓", fl=5, day=1150401, ym=11504), self.row(addr="桃園市桃園區測試路一段１４號"),
                self.row(addr="桃園市桃園區測試路一段９９９號"), self.row(addr="桃園市桃園區沒有路１號")]
        tiles, st = lvr.place(rows, "taoyuan", self.IDX, GRID)
        self.assertEqual(st, {"門牌": 2, "近似門牌": 1, "路段": 1, "": 1})      # 只到路段的不放上地圖
        (key, items), = tiles.items()
        doc = lvr.tile_doc("%d_%d" % key, items)
        self.assertEqual([(doc["roads"][r[2]][1], r[3], r[7], len(r[8])) for r in doc["r"]], [("測試路一段", "10", 0, 2), ("測試路一段", "14", 1, 1)])
        self.assertEqual(doc["r"][0][8][0], [11504, 5, 900, 30, 30, 3, 0])       # 新的在前
        self.assertNotIn("之1", json.dumps(doc, ensure_ascii=False))             # 戶號不輸出

    def test_hsinchu_city(self):
        idx = {("東區", "甲路", 0, 0): {(1, 0): (248000, 2743000)}, ("北區", "乙路", 0, 0): {(1, 0): (247000, 2745000)},
               ("東區", "丙路", 0, 0): {(1, 0): (248000, 2743000)}, ("香山區", "丙路", 0, 0): {(1, 0): (243000, 2743000)}}
        self.assertEqual(lvr.locate(idx, "hsinchu_city", "新竹市新竹市乙路１號")[0]["d"], "北區")
        self.assertIsNone(lvr.locate(idx, "hsinchu_city", "新竹市新竹市丙路１號"))     # 兩區都有、離很遠：分不出來就不放
        rows = [self.row(area="新竹市", addr="新竹市新竹市甲路１號")]
        lvr.place(rows, "hsinchu_city", idx, GRID)
        self.assertEqual(rows[0]["area"], "東區")

    def test_road_with_direction(self):
        idx = {("竹北市", "光明六路", 0, 0): {(1, 0): (1, 1)}, ("竹北市", "光明六路東2段", 0, 0): {(320, 0): (250000, 2746000)}}
        h = lvr.locate(idx, "hsinchu_county", "新竹縣竹北市光明六路東二段３２０號")
        self.assertEqual((h[1], h[2]), ("門牌", (250000, 2746000)))


class Heat(unittest.TestCase):
    def box(self, rows, dx=251, dy=3999):
        return {"dx": dx, "dy": dy, "near": False, "city": "taoyuan", "rows": rows}

    def r(self, ym, unit=3e5, total=9e6, pre=False):
        return {"ym": ym, "unit": unit, "total": total, "pre": pre}

    def test_cells(self):
        tiles = {(83, 84): {("桃園區", "甲路", "1", 0): self.box([self.r(11511), self.r(11501, 3.2e5), self.r(11401, 3.4e5)]),
                            ("桃園區", "甲路", "2", 0): self.box([self.r(11301, 4e5), self.r(11101, 9e5), self.r(11511, 9e6, pre=True)]),
                            ("桃園區", "乙路", "1", 3): self.box([self.r(11511, 1e5, 1.25e7)] * 4, dx=4000, dy=4000),
                            ("桃園區", "乙路", "3", 0): self.box([self.r(11511, pre=True)], dx=0, dy=0)}}
        big, small = lvr.heat(tiles, 1151210)["lv"]
        self.assertEqual((big["s"], small["s"]), (4, 16))
        self.assertEqual(small["r"], [[1329, 1359, 0, 2, 0, 4, 33, 5, 34, 0, 900, 900],          # 最後三欄是另一個中位數（這裡是總價）；同一格不同門牌合起來；預售時買的不算；不到 4 筆中位數寫 0
                                      [1343, 1359, 3, 4, 1250, 4, 1250, 4, 1250, 10, 10, 10]])   # 透天是總價（萬）；剛好在邊上的算在這個格子裡；只有預售的不列
        self.assertEqual([r[:4] for r in big["r"]], [[332, 339, 0, 2], [335, 339, 3, 4]])


class Levels(unittest.TestCase):
    def row(self, i, **k):
        return dict({"area": "桃園區", "sect": "測試段", "lot": "01230001", "k": 0, "built": 10001, "pre": False, "ym": 11503, "unit": 300000, "total": 9e6, "at": (25.0, 121.3), "id": i}, **k)

    def test_communities(self):
        v = [self.row(i) for i in range(4)] + [self.row(9, lot="01230002", built=10005)]                      # 子號不同、完工差幾個月：同一個
        old = [self.row(20 + i, lot="01230003", built=8001) for i in range(4)]                                    # 同母地號、完工年不同：別的社區
        far, few, house = self.row(30, at=(25.02, 121.3)), self.row(31, lot="05000000"), self.row(32, k=3)
        lvr.communities("taoyuan", v + old + [far, few, house])
        self.assertEqual(len({r["cm"] for r in v}), 1)
        self.assertEqual(len({r["cm"] for r in v + old}), 2)
        self.assertFalse([r["id"] for r in (far, few, house) if "cm" in r])                                      # 太遠、不到 4 筆、透天

    def test_levels(self):
        v = [self.row(i, unit=u * 1e4) for i, u in enumerate((28, 30, 32, 34))] + [self.row(5, pre=True, unit=9e5), self.row(6, k=3, ym=11203, unit=2e5, total=2e7)]
        x = lvr.levels(v, 1151210)
        self.assertEqual(x["d"][("桃園區", "桃園區")], [25.0, 121.3, [[0, 4, 31, 900, 4, 31, 900, 4, 31, 900], [3, 0, 0, 0, 0, 0, 0, 1, 0, 0]]])     # 預售不算；不到 4 筆沒有中位數
        self.assertNotIn("v", x)

    def test_villages(self):
        from pipeline import lin
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "data" / "site" / "poi"
            d.mkdir(parents=True)
            b = lin.Builder(GRID)
            b.add("taoyuan", "桃園區", "測試里", 1, 25.0, 121.3)
            (k, doc), = b.tiles().items()
            name = k if isinstance(k, str) else "%d_%d" % k
            (d / ("l_%s.js" % name)).write_text("window.ECO_JSONP&&window.ECO_JSONP(%s,%s);" % (json.dumps(name), json.dumps(doc)), encoding="utf-8")
            v = [self.row(1), self.row(2, at=(25.01, 121.3)), self.row(3, area="中壢區")]
            lvr.villages(t, "taoyuan", v, GRID)
            self.assertEqual([r.get("vill") for r in v], ["測試里", None, None])


class Whole(unittest.TestCase):
    def test_run_and_keep_old(self):
        with tempfile.TemporaryDirectory() as t:
            root, src = Path(t) / "r", Path(t) / "s"
            (root / "config").mkdir(parents=True)
            shutil.copy(ROOT / "config" / "poi.json", root / "config")
            (src / "lvr").mkdir(parents=True)
            (root / "data" / "series" / "doors").mkdir(parents=True)
            for c in lvr.CODE:
                (root / "data" / "series" / "doors" / (c + ".txt")).write_text(lvr.pack_doors(Place.IDX) if c == "taoyuan" else "", encoding="utf-8")
            zipf(src / "lvr" / "u.zip", [raw(i) for i in range(20)])
            (src / "lvr" / "files.json").write_text('["u.zip"]', encoding="utf-8")
            d = root / "data" / "site" / "poi"
            d.mkdir(parents=True)
            with redirect_stdout(io.StringIO()):
                poi.write_index(d, poi.load_cfg(json.loads((ROOT / "config" / "poi.json").read_text(encoding="utf-8"))), {}, datetime.now(lvr.TZ))
                self.assertEqual(lvr.main(["--root", str(root), "--src", str(src), "--workers", "1"]), 0)
            ix = json.loads((d / "index.json").read_text(encoding="utf-8"))
            self.assertEqual((ix["lvr"]["asof"], ix["lvr"]["n"], len(ix["lvr"]["tiles"])), ("2026-12-10", 20, 1))
            self.assertEqual(ix["lvr"]["heat"], 1)
            self.assertIn(b'"lv":[{"s":4,"r":[[', (d / "d_heat.js").read_bytes())
            self.assertIn(b'ECO_JSONP("data/site/poi/d_heat.json"', (d / "d_heat.js").read_bytes())        # 地圖用這個名稱對回傳，改了地圖就讀不到（2026-12-28 出過錯）
            self.assertEqual(ix["lvr"]["levels"], 1)
            a = json.loads((d / "d_area.json").read_text(encoding="utf-8"))
            self.assertEqual((a["a"], a["d"][0][:2], a["s"][0][:2]), ([["taoyuan", "桃園區"]], [0, "桃園區"], [0, "測試段"]))       # 地號取移轉面積最大的，不是道路
            self.assertEqual(a["s"][0][4], [[0, 20, 30, 900, 20, 30, 900, 20, 30, 900]])
            self.assertEqual(json.loads((d / "d_vill.json").read_text(encoding="utf-8"))["v"], [])                   # 沒有里的資料就是空的
            f = d / ("d_%s.js" % ix["lvr"]["tiles"][0])
            before = f.read_bytes()
            self.assertIn(b"window.ECO_JSONP", before)
            zipf(src / "lvr" / "u.zip", [raw(i) for i in range(5)])        # 筆數掉很多：不採用
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(lvr.main(["--root", str(root), "--src", str(src), "--workers", "1"]), 1)
            self.assertIn("沿用上一版", out.getvalue())
            self.assertEqual(f.read_bytes(), before)

    def test_no_doors(self):
        """repo 還沒有門牌索引（GitHub 第一次跑）：抓得到的縣市做，抓不到的跳過並寫在來源說明；全部抓不到才失敗"""
        with tempfile.TemporaryDirectory() as t:
            root, src = Path(t) / "r", Path(t) / "s"
            (root / "config").mkdir(parents=True)
            shutil.copy(ROOT / "config" / "poi.json", root / "config")
            (src / "lvr").mkdir(parents=True)
            zipf(src / "lvr" / "u.zip", [raw(i) for i in range(20)])
            (src / "lvr" / "files.json").write_text('["u.zip"]', encoding="utf-8")
            (root / "data" / "site" / "poi").mkdir(parents=True)
            run = ["--root", str(root), "--src", str(src), "--workers", "1"]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(lvr.main(run), 1)
            asked = []

            def get(cid, d, budget=0):
                asked.append(cid)
                if cid != "taoyuan":
                    raise SourceError("連不上")
                f = lvr.door_file(root, cid)
                f.parent.mkdir(parents=True)
                f.write_text(lvr.pack_doors(Place.IDX), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                bad = lvr.fetch_doors(root, src, get)
                self.assertEqual(lvr.main(run), 0)
                self.assertEqual((len(asked), len(bad)), (6, 5))
                lvr.fetch_doors(root, src, get)
            self.assertEqual(asked[6:].count("taoyuan"), 0)       # 有索引的不再抓
            meta = json.loads((root / "data" / "series" / lvr.META).read_text(encoding="utf-8"))
            self.assertEqual(meta["n"], 20)
            self.assertTrue(meta["source"].endswith("；臺北市、新北市、新竹市、新竹縣、臺南市尚未收錄"), meta["source"])

    def test_fetch(self):
        html = "".join('<option value="%dS%d">' % (y, q) for y in range(110, 116) for q in (1, 2, 3, 4) if (y, q) < (115, 4)) + "downloadLast('20261201') downloadLast('20261211')"
        with tempfile.TemporaryDirectory() as t:
            def get(u, path, jar, seconds=0):
                if "list" in u.lower():
                    Path(path).write_text(html, encoding="utf-8")
                elif "fileName" in u:
                    zipf(path, [])
                else:
                    Path(path).write_text("x")
            names = lvr.fetch(t, get)
            self.assertEqual((names[0], names[-1], len(names)), ("s115S3.zip", "u.zip", 22 + 2 + 1))
            self.assertEqual(sorted(names)[-3:], ["t20261201.zip", "t20261211.zip", "u.zip"])      # 排序＝舊到新

            def bad(u, path, jar, seconds=0):
                get(u, path, jar)
                if "115S1" in u:
                    Path(path).write_text("<html>維護中</html>", encoding="utf-8")
            with self.assertRaises(SourceError):
                lvr.fetch(t, bad)


if __name__ == "__main__":
    unittest.main()
