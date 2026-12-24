"""五地地圖（2026-12-24）：門牌解析、學區表解析、里鄰小格、官方名冊併入、OSM 整包篩選、地圖上的學區判斷（抽 <school-core> 用 node 跑）。"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import doors, gov_poi, lin, mapbuild, osm_pbf, poi, poi_tax, school  # noqa: E402

NODE = shutil.which("node")
GRID = {"origin_lat": 21.6, "origin_lon": 117.95, "tile": 0.04}


class Doors(unittest.TestCase):
    def test_parse(self):
        c, p = doors.parse("臺北市大安區辛亥路３段１５號")
        self.assertEqual((c, p["d"], p["road"], p["no"]), ("taipei", "大安區", "辛亥路3段", 15))
        c, p = doors.parse("臺南市永康區東橋里東橋１０街１７２號１樓")
        self.assertEqual((c, p["road"], p["no"]), ("tainan", "東橋十街", 172))
        c, p = doors.parse("新竹縣竹北市光明１路３９２之１號")
        self.assertEqual((c, p["road"], p["no"], p["sub"]), ("hsinchu_county", "光明一路", 392, 1))
        c, p = doors.parse("桃園市中壢區中美路13.15.17號1-6樓")
        self.assertEqual((c, p["road"], p["no"]), ("taoyuan", "中美路", 13))
        self.assertIsNone(doors.parse("高雄市三民區建國路1號"))

    def test_roadkey(self):
        self.assertEqual(doors.roadkey("同德11街"), "同德十一街")
        self.assertEqual(doors.roadkey("經國20路"), "經國二十路")
        self.assertEqual(doors.roadkey("中華路2段"), "中華路2段")      # 段維持數字（門牌檔也是）
        self.assertEqual(doors.vkey("鷄林里"), doors.vkey("雞林里"))


V = {"中壢區": dict.fromkeys(["龍德里", "龍慈里", "後寮里", "五權里", "仁德里"], 9), "平鎮區": dict.fromkeys(["中正里", "新榮里"], 9)}


def rules(text, dist="中壢區", kind=0, v=V, **attr):
    s = school.Scanner(v)
    for k, x in attr.items():
        setattr(s, k, x)
    return s.scan(text, dist, kind)


class School(unittest.TestCase):
    def test_taoyuan(self):
        r, un = rules("龍德（1-3、5-20），◎後寮（1、19-\n20），龍慈")
        self.assertEqual(r, [("中壢區", "龍德里", [[1, 3], [5, 20]], 0, ""), ("中壢區", "後寮里", [[1, 1], [19, 20]], 1, ""), ("中壢區", "龍慈里", 0, 0, "")])
        self.assertEqual(un, [])

    def test_partial_door_numbers(self):
        r, un = rules("龍德（6-15、17【日光路121號-169號(單號)除外】）")
        self.assertEqual(r[0][2], [[6, 15]])
        self.assertEqual((r[1][2], r[1][4]), ([[17, 17]], "日光路121號-169號(單號)除外"))   # 只有部分門牌：原文照放
        r, _ = rules("五權（14-16、19鄰，以中正東路為分界，中正東路左側）")
        self.assertEqual(r[0][2], [[14, 16], [19, 19]])
        self.assertIn("分界", r[0][4])

    def test_newtaipei(self):
        v = {"板橋區": dict.fromkeys(["光華里", "港德里", "新生里"], 1), "土城區": dict.fromkeys(["瑞興里"], 1)}
        r, un = rules("光華(除1-11鄰)、新生等里", "板橋區", v=v)
        self.assertEqual(r[0][2], ("x", [[1, 11]]))
        r, un = rules("一、 港德(7、10鄰)、新生等里(板橋國\n中、新埔國中自由學區)\n二、土城區瑞興里", "板橋區", 1, v=v)
        self.assertEqual([x[:4] for x in r], [("板橋區", "港德里", [[7, 7], [10, 10]], 1), ("板橋區", "新生里", 0, 1), ("土城區", "瑞興里", 0, 1)])
        self.assertEqual(un, [])

    def test_hsinchu_county(self):
        v = {"湖口鄉": dict.fromkeys(["長嶺村", "湖南村", "鳳山村"], 1)}
        r, un = rules("長嶺村1至10鄰、21鄰。湖南村【7至10鄰為湖口國小、中興國小共同學區】。鳳山村1至11鄰【2鄰、4至5鄰為華興國小及山崎國小共同學區】。", "湖口鄉", v=v, _whole_minus=True)
        self.assertEqual(un, [])
        self.assertEqual(r[0][2], [[1, 10], [21, 21]])
        self.assertEqual([(x[2], x[3]) for x in r[1:3]], [(("x", [[7, 10]]), 0), ([[7, 10]], 1)])
        self.assertEqual([(x[2], x[3]) for x in r[3:]], [([[1, 1], [3, 3], [6, 11]], 0), ([[2, 2], [4, 5]], 1)])

    def test_tainan_prefix(self):
        v = {"東區": dict.fromkeys(["東門里", "大同里", "衛國里"], 1), "北區": dict.fromkeys(["東興里"], 1)}
        r, un = rules("東區：東門里7-12 鄰，大同里5-8、12-13鄰，衛國\n北區：東興", None, v=v, _sticky=True)
        self.assertEqual([x[:3] for x in r], [("東區", "東門里", [[7, 12]]), ("東區", "大同里", [[5, 8], [12, 13]]), ("東區", "衛國里", 0), ("北區", "東興里", 0)])
        self.assertEqual(un, [])

    def test_unknown_is_reported(self):   # 字典沒有的里不可默默吃掉
        _, un = rules("龍德，不存在")
        self.assertEqual(un, ["不存在"])

    def test_match_and_whole_district(self):
        self.assertTrue(school.match(0, 5))
        self.assertFalse(school.match(["x", [1, 11]], 5))
        self.assertTrue(school.match([[1, 3], [5, 9]], 5))
        doc = school.finish([["甲國中", "j", "平鎮區", ""]], [("平鎮區", "*", 0, 0, 0, ""), ("平鎮區", "新榮里", [[2, 3]], 0, 1, "")], V, [])
        self.assertEqual(doc["v"]["平鎮區"]["中正里"], [[0, 0, 0, ""]])
        self.assertEqual(doc["v"]["平鎮區"]["新榮里"], [[["x", [2, 3]], 0, 0, ""], [[[2, 3]], 0, 1, ""]])


def grid_doc():
    b = lin.Builder(GRID)
    la, lo = 24.99, 121.31
    for i in range(12):      # 西邊 1 鄰、東邊 2 鄰，相鄰
        b.add("taoyuan", "桃園區", "中正里", 1, la + i * 0.0002, lo)
        b.add("taoyuan", "桃園區", "中正里", 2, la + i * 0.0002, lo + 0.0002)
        b.add("taoyuan", "桃園區", "中山里", 7, la + i * 0.0002, lo + 0.0030)
    k = "%d_%d" % poi.tile_of(poi.load_cfg({"grid": GRID, "regions": []}), la, lo)
    return b.tiles()[k]


SCH = {"schools": [["甲國小", "p", "", ""], ["乙國小", "p", "", ""], ["丙國中", "j", "", ""]],
       "v": {"桃園區": {"中正里": [[[[1, 1]], 0, 0, ""], [[[2, 2]], 1, 0, ""], [0, 2, 0, ""]], "中山里": [[["x", [1, 3]], 1, 1, ""], [0, 2, 0, ""]]}}}


class Lin(unittest.TestCase):
    def test_near(self):
        doc = grid_doc()
        r = lin.near(doc, GRID, 24.9901, 121.3101)
        self.assertEqual(r[0][1:], ("taoyuan", "桃園區", "中正里", 1))
        self.assertEqual(lin.near(doc, GRID, 24.9901, 121.3200), [])   # 附近沒有門牌＝查不到，不拿遠處的代替

    def test_edge_tile_has_margin(self):
        b = lin.Builder(GRID)
        lon = GRID["origin_lon"] + 84 * 0.04 + 0.0001                 # 緊貼格子西邊界
        b.add("taoyuan", "桃園區", "中正里", 1, 24.99, lon)
        b.add("taoyuan", "桃園區", "中正里", 2, 24.99, lon - 0.0004)
        t = b.tiles()
        self.assertEqual({len(x["g"]) for x in t.values()}, {2})      # 兩邊的格子都查得到對方

    @unittest.skipUnless(NODE, "沒有 node")
    def test_js_same_as_python(self):
        s = (ROOT / "map.html").read_text(encoding="utf-8")
        core = s[s.index("/* <school-core>"):s.index("/* </school-core> */")]
        doc, pts = grid_doc(), [[24.9901, 121.3101], [24.9901, 121.3103], [24.9912, 121.3129], [24.9901, 121.3200]]
        js = core + "\nconst doc=%s,g=%s,sch=%s,pts=%s;" % tuple(json.dumps(x, ensure_ascii=False) for x in (doc, GRID, SCH, pts)) + """
        const out=pts.map(p=>{const c=SchoolCore.near(doc,g,p[0],p[1],3),r=SchoolCore.decide(c,{taoyuan:sch});
          return {c:c.map(x=>[x.c,x.d,x.v,x.nb]),m:r&&r.main.list.map(x=>[x.name,x.common]),o:r&&r.others.map(x=>x.list.map(y=>y.name))};});
        const s=SchoolCore.same;
        process.stdout.write(JSON.stringify({out,same:[s('桃園市立中正國民小學','中正國小'),s('桃園市桃園區中正國民小學','中正國小'),s('中正國小','中山國小'),s('大中正國小','中正國小'),s('臺北市立大安國民中學','大安國中')]}));"""
        p = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)
        for q, o in zip(pts, r["out"]):
            self.assertEqual([tuple(x) for x in o["c"]], [x[1:] for x in lin.near(doc, GRID, *q)])
        self.assertEqual(r["out"][0]["m"], [["甲國小", False], ["丙國中", False]])
        self.assertEqual(r["out"][0]["o"], [["乙國小", "丙國中"]])     # 隔壁鄰學校不同＝標學區交界
        self.assertEqual(r["out"][2]["m"], [["乙國小", True], ["丙國中", False]])
        self.assertIsNone(r["out"][3]["m"])
        self.assertEqual(r["same"], [True, True, False, False, True])


class Gov(unittest.TestCase):
    H = "、".join("星期%s%s%s" % (d, p, "休診" if d == "日" or p == "晚上" else "看診") for p in ("上午", "下午", "晚上") for d in "一二三四五六日")

    def test_hours(self):
        self.assertEqual(gov_poi.hours(self.H), "110" * 6 + "000")
        self.assertEqual(gov_poi.hours("星期一上午看診"), "")           # 不完整＝未知
        self.assertEqual(gov_poi.hours(""), "")

    def row(self, lat, name, sub, cls, src="", ex=None):
        r = [lat, 121.31, name, "health", "clinic", sub, src, cls, ""]
        return r + [ex] if ex else r

    def test_official_replaces_osm(self):
        osm = [self.row(24.99, "陳小兒科", "clinic", "general", ex={"w": "https://a.example/"}), self.row(24.9901, "林牙醫診所", "clinic", "dental"),
               self.row(24.995, "陳小兒科診所", "clinic", "general"), self.row(24.99, "陳記小吃", "meal", "casual")]
        gov = [self.row(24.9903, "陳小兒科診所", "clinic", "general", "nhi", {"d": "兒科", "h": "1" * 21})]
        keep, ex = poi.prefer_gov_list(osm, gov)
        self.assertEqual([r[2] for r in keep], ["林牙醫診所", "陳小兒科診所", "陳記小吃"])    # 500 公尺外同名不併
        self.assertEqual(ex[0][9], {"d": "兒科", "h": "1" * 21, "w": "https://a.example/"})
        self.assertEqual(len(gov[0][9]), 2)                                                  # 原資料不被改到
        out = poi.dedupe(keep, ex)
        self.assertEqual(out[0][9]["d"], "兒科")                                             # 第 10 欄要留著
        self.assertEqual(poi.norm_extra(ex[0]), ex[0])


    def test_reapply_keeps_osm_link(self):   # 只重做補充點（日更）時，官網與品牌不可掉
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        ex = {"84_84": [self.row(24.9903, "丁丁藥局", "pharmacy", "pharmacy", "nhi", {"h": "1" * 21})]}
        osm = [self.row(24.99, "丁丁", "pharmacy", "drugstore", ex={"w": "https://a.example/", "q": "Q1"})]
        first = poi.put_tile(d, "84_84", osm, ex)
        a = json.loads((d / "t_84_84.json").read_text(encoding="utf-8"))
        self.assertEqual((len(a), a[0][7], a[0][9]["q"]), (1, "drugstore", "Q1"))
        self.assertEqual(poi.put_tile(d, "84_84", a, ex), first)
        self.assertEqual(json.loads((d / "t_84_84.json").read_text(encoding="utf-8")), a)
        self.assertEqual(ex["84_84"][0][9], {"h": "1" * 21})


class Osm(unittest.TestCase):
    def test_same_filters_as_overpass(self):
        q = poi.build_query(24, 121, 25, 122, 90)
        for t, ok in (({"amenity": "cafe"}, True), ({"amenity": "bench"}, False), ({"amenity": "bicycle_parking"}, False), ({"highway": "motorway_junction"}, True),
                      ({"highway": "bus_stop"}, True), ({"highway": "residential"}, False), ({"leisure": "park"}, True), ({"leisure": "pitch"}, False), ({"tourism": "information"}, False),
                      ({"railway": "station"}, True), ({"railway": "rail"}, False), ({"public_transport": "platform"}, False), ({"office": "lawyer"}, False), ({"shop": "yes"}, True)):
            self.assertEqual(osm_pbf.wanted(t), ok, t)
        for k in set(re.findall(r'\["(\w+)"', q)):
            self.assertIn(k, osm_pbf.KEYS)

    def test_rail_and_junction(self):
        def cls(tags):
            return poi.to_poi({"lat": 25.0, "lon": 121.5, "tags": tags})[7]
        self.assertEqual(cls({"railway": "station", "station": "subway", "name": "北投"}), "mrt")
        self.assertEqual(cls({"railway": "station", "station": "train", "network": "臺鐵", "name": "汐止"}), "train")
        self.assertEqual(cls({"railway": "subway_entrance", "name": "出口 4"}), "exit")
        rows = [poi.to_poi({"lat": la, "lon": 121.3, "tags": {"highway": "motorway_junction", "name": n}}) for la, n in ((25.03, "桃園交流道"), (25.04, "桃園交流道"), (25.2, "桃園交流道"), (25.0, "五股轉接道"))]
        self.assertEqual([(r[0], r[2], r[7]) for r in poi.merge_junctions(rows)], [(25.035, "桃園交流道", "ic"), (25.2, "桃園交流道", "ic")])
        self.assertIn("ic", poi_tax.CLS_INFO)


class Outage(unittest.TestCase):
    """GitHub 上有的政府主機連不上（2026-12-24 新竹市逾時）：那一項沿用上一版，其他照做。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root, self.src = self.tmp / "root", self.tmp / "src"
        shutil.copytree(ROOT / "config", self.root / "config")
        (self.root / "data" / "series").mkdir(parents=True)
        self.d = self.root / "data" / "site" / "poi"
        self.d.mkdir(parents=True)

    @staticmethod
    def work(city, dist, v, lat, lon, sch):
        b = lin.Builder(GRID)
        b.add(city, dist, v, 1, lat, lon)
        return {"city": city, "lin": b.tiles(), "vil": {dist: {v: 9}}, "geo": {}, "centers": [[dist, lat, lon, 9]],
                "school": {"schools": [["甲國小", "p", dist, ""], ["乙國中", "j", dist, ""]], "v": {dist: {v: [[0, 0, 0, ""], [0, 1, 0, ""]]}}, "unread": [], "cross": []} if sch else None}

    def seed(self):
        now = datetime(2026, 12, 1, tzinfo=poi.TZ)
        ws = [self.work("taoyuan", "桃園區", "中正里", 24.99, 121.31, True), self.work("hsinchu_city", "東區", "育賢里", 24.80, 120.97, True)]
        return mapbuild.write_cities(self.root, ws, {}, now)

    def test_missing_city_is_kept(self):
        old = self.seed()
        files = {p.name: p.read_text(encoding="utf-8") for p in self.d.glob("*.js")}
        new = mapbuild.write_cities(self.root, [self.work("taoyuan", "桃園區", "中山里", 24.99, 121.31, False)], {}, datetime(2027, 1, 5, tzinfo=poi.TZ))
        self.assertEqual(new["cities"], old["cities"])                       # 學區清單不變
        self.assertEqual(sorted(new["tiles"].items()), sorted(old["tiles"].items()))
        self.assertEqual(sorted(x[0] for x in new["districts"]), ["新竹市 東區", "桃園區"])
        now = {p.name: p.read_text(encoding="utf-8") for p in self.d.glob("*.js")}
        self.assertEqual(set(now), set(files))
        same = {f for f in files if files[f] == now[f]}
        self.assertIn("sch_hsinchu_city.js", same)
        self.assertEqual(len([f for f in files if f.startswith("l_")]) - len([f for f in same if f.startswith("l_")]), 1)   # 只有桃園那格換新
        self.assertTrue(any("中山里" in t for t in now.values()))

    def test_one_source_down_does_not_stop_others(self):
        got = []

        def door(cid, dst, budget=0):
            got.append(cid)
            if cid == "hsinchu_city":
                raise mapbuild.SourceError("門牌檔下載失敗：timed out")
        with mock.patch.object(doors, "fetch", door), mock.patch.object(mapbuild.addrgeo, "download", lambda u, b: b"x" * (2 << 20)), \
                mock.patch.object(mapbuild.addrgeo, "download_file", mock.Mock(side_effect=mapbuild.SourceError("下載失敗：timed out"))), redirect_stdout(StringIO()):
            bad = mapbuild.fetch(self.src)
        self.assertEqual(set(got), set(doors.CITIES))
        self.assertEqual(got.count("hsinchu_city"), 2)                       # 連不上會再試一次
        self.assertEqual([b.split("：")[0] for b in bad], ["OSM 整包檔", "門牌 新竹市"])
        self.assertTrue((self.src / "gov" / "clinic.csv").exists())

    def test_everything_down_changes_nothing(self):
        self.seed()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        out = StringIO()
        with mock.patch.object(mapbuild, "fetch", lambda s: ["全部連不上"]), redirect_stdout(out):
            self.assertEqual(mapbuild.main(["--root", str(self.root), "--src", str(self.src), "--fetch"]), 1)
        self.assertIn("::warning::全部連不上", out.getvalue())
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)

    def test_first_run_needs_data(self):      # repo 沒有上一版學區資料就不可做出一份沒有學區的地圖
        with mock.patch.object(mapbuild, "fetch", lambda s: []), redirect_stdout(StringIO()), self.assertRaises(mapbuild.SourceError):
            mapbuild.main(["--root", str(self.root), "--src", str(self.src), "--fetch"])


if __name__ == "__main__":
    unittest.main()
