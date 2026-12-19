"""map.html 單一目的分享網址（?for=）＋停車細節：
- <focus-core> 用 node 抽出來測（解析、跳脫、約略位置、產生連結）
- pipeline.parking 解析市府 CSV、poi.prefer_gov_parking 去重、poi_tax.park_attrs。"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import parking, poi, poi_tax  # noqa: E402
from pipeline.common import SourceError  # noqa: E402

NODE = shutil.which("node")
DEFS = poi_tax.taxonomy_doc(poi.CAT_NAMES, poi.SUBS)["focus"]


def run_js(body):
    s = (ROOT / "map.html").read_text(encoding="utf-8")
    core = s[s.index("/* <focus-core>"):s.index("/* </focus-core> */")]
    js = core + "\nconst DEFS=" + json.dumps(DEFS, ensure_ascii=False) + ";\nprocess.stdout.write(JSON.stringify((()=>{" + body + "})()));"
    out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


def parse(qs):
    return run_js("const F=FocusCore.parse(new URLSearchParams(%s), DEFS); return F && {def: F.def && F.def.id, obj: F.obj, lat: F.lat, lon: F.lon, approx: F.approx, err: F.err};"
                  % json.dumps(qs, ensure_ascii=False))


@unittest.skipUnless(NODE, "沒有 node")
class FocusParams(unittest.TestCase):
    def test_basic_and_chinese_alias(self):
        r = parse("obj=中山路公寓&lat=24.993&lon=121.301&for=車位")
        self.assertEqual((r["def"], r["obj"], r["lat"], r["lon"], r["approx"], r["err"]), ("parking", "中山路公寓", 24.993, 121.301, True, ""))
        self.assertEqual(parse("lat=24.99312&lon=121.30145&for=parking")["approx"], False)       # 小數 5 位＝精確
        self.assertEqual(parse("lat=24.99312&lon=121.30145&for=parking&acc=approx")["approx"], True)
        self.assertEqual(parse("lat=24.993&lon=121.301&for=school")["def"], "school")
        self.assertEqual(parse("lat=24.993&lon=121.301&for=學校")["def"], "school")

    def test_no_for_means_full_map(self):
        self.assertIsNone(parse("obj=x&lat=24.9&lon=121.3"))

    def test_errors(self):
        self.assertIn("不認得", parse("lat=24.9&lon=121.3&for=casino")["err"])
        self.assertIn("座標", parse("for=parking&lat=35.6&lon=139.7")["err"])     # 不在台灣
        self.assertIn("座標", parse("for=parking&lat=abc&lon=121.3")["err"])
        self.assertIn("座標", parse("for=parking")["err"])

    def test_name_is_plain_text(self):
        r = parse("obj=" + "%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E中山路%0A公寓" + "&lat=24.993&lon=121.301&for=parking")
        self.assertNotIn("<", r["obj"])
        self.assertNotIn(">", r["obj"])
        self.assertNotIn("\n", r["obj"])
        self.assertEqual(parse("obj=%3Cb%3E中山路%0A公寓&lat=24.993&lon=121.301&for=parking")["obj"], "b中山路 公寓")
        self.assertLessEqual(len(parse("obj=" + "長" * 80 + "&lat=24.9&lon=121.3&for=parking")["obj"]), 30)
        r = parse("obj=%3Cscript%3E&lat=24.9&lon=121.3&for=%3Cb%3E")
        self.assertNotIn("<", r["err"])

    def test_make_rounds_unless_exact(self):
        u = run_js("return [FocusCore.make('https://x.io/map.html#c=1,2', {obj:'中山路公寓<b>', lat:24.993123, lon:121.301456, forId:'parking'}),"
                   "FocusCore.make('https://x.io/map.html?a=1', {obj:'', lat:24.993123, lon:121.301456, forId:'parking', exact:true})];")
        self.assertEqual(u[0], "https://x.io/map.html?obj=%E4%B8%AD%E5%B1%B1%E8%B7%AF%E5%85%AC%E5%AF%93b&lat=24.993&lon=121.301&for=parking")
        self.assertEqual(u[1], "https://x.io/map.html?lat=24.99312&lon=121.30146&for=parking&acc=exact")
        back = run_js("const u=new URL(FocusCore.make('https://x.io/map.html', {obj:'A', lat:24.99312, lon:121.30146, forId:'parking'})); const F=FocusCore.parse(u.searchParams, DEFS); return [F.approx, F.lat];")
        self.assertEqual(back, [True, 24.993])

    def test_multi_select(self):
        t = {"focus": DEFS, "scens": [{"id": "park_car", "name": "找停車位", "icon": "P", "cls": ["carpark", "roadside", "motopark"], "any": [], "none": []}],
             "cats": {"food": "餐飲", "culture": "文化"},
             "subs": [{"id": "meal", "name": "吃飯", "cat": "food"}, {"id": "fun", "name": "娛樂唱歌", "cat": "culture"}],
             "subCls": {"meal": ["geng", "mutton"], "fun": ["ktv", "fun_other"]},
             "cls": [{"id": "geng", "name": "羹品"}, {"id": "mutton", "name": "羊肉"}, {"id": "ktv", "name": "KTV"}, {"id": "fun_other", "name": "其他娛樂"}]}
        r = run_js("const L=FocusCore.buildDefs(%s); const F=FocusCore.parse(new URLSearchParams('obj=A&lat=24.993&lon=121.301&for=parking,sc.park_car,s.fun,c.ktv,k.food,parking'), L);"
                   "const bad=FocusCore.parse(new URLSearchParams('lat=24.993&lon=121.301&for=parking,nope'), L);"
                   "const u=FocusCore.make('https://x.io/map.html', {obj:'A', lat:24.99312, lon:121.30146, forIds:['parking','s.fun','c.ktv']});"
                   "const back=FocusCore.parse(new URL(u).searchParams, L);"
                   "return {ids: F.defs.map(d=>d.id), err: F.err, kfood: F.defs.find(d=>d.id==='k.food').cls, sfun: F.defs.find(d=>d.id==='s.fun').cls, scen: F.defs[1].kind, bad: bad.err, u, back: back.defs.map(d=>d.id), many: FocusCore.parse(new URLSearchParams('lat=24.9&lon=121.3&for='+Array(12).fill('parking').join(',')), L).defs.length};"
                   % json.dumps(t, ensure_ascii=False))
        self.assertEqual(r["ids"], ["parking", "sc.park_car", "s.fun", "c.ktv", "k.food"])   # 重複的只算一次
        self.assertEqual(r["err"], "")
        self.assertEqual(r["kfood"], ["geng", "mutton"])
        self.assertEqual(r["sfun"], ["ktv", "fun_other"])
        self.assertEqual(r["scen"], "scen")
        self.assertIn("不認得", r["bad"])
        self.assertEqual(r["u"], "https://x.io/map.html?obj=A&lat=24.993&lon=121.301&for=parking%2Cs.fun%2Cc.ktv")
        self.assertEqual(r["back"], ["parking", "s.fun", "c.ktv"])
        self.assertEqual(r["many"], 1)

    def test_risky_names_and_walk(self):
        r = run_js("return [FocusCore.risky('中山路12號5樓'), FocusCore.risky('0912-345-678'), FocusCore.risky('底價1200'), FocusCore.risky('中山路公寓'), FocusCore.walkMin(10), FocusCore.walkMin(800)];")
        self.assertEqual(r, [True, True, True, False, 1, 13])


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
