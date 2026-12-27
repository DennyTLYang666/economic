# -*- coding: utf-8 -*-
"""重大新聞：每類都有最新的、同一件事合併、月份檔、回測起點不偷看未來（不連外網）。"""
import csv
import io
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import majornews as M  # noqa: E402
from pipeline.common import TZ, SourceError  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
RAW = json.loads((REPO / "config" / "major_news.json").read_text(encoding="utf-8"))
SC = {"symbols": [{"id": "twii", "name": "台股", "kind": "price"}, {"id": "spx", "name": "標普", "kind": "price"}]}
NOW = datetime(2026, 12, 27, 22, 0, tzinfo=TZ)


def it(t, d, s="甲報", u=None):
    return {"t": t, "d": d, "s": s, "u": u or "https://n.test/%s/%s" % (s, abs(hash(t)))}


def rows(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append((d, 100.0 + len(out)))
        d += timedelta(days=1)
    return out


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.out = Path(t.name)
        self.cfg = M.load_cfg(dict(RAW, backtest_symbols=["twii", "spx"], trusted="甲報|乙報|丙報|丁報"))
        self.daily = {"twii": rows(date(2026, 1, 1), 257), "spx": rows(date(2026, 1, 1), 257)}  # 到 2026-12-25


class TestCollect(Base):
    def test_cluster_counts_outlets_and_keeps_types_apart(self):
        raw = [(it("以色列空襲貝魯特 真主黨參謀長身亡", "2026-12-27T10:00+08:00"), "war"), (it("以色列空襲貝魯特真主黨參謀長喪生", "2026-12-27T11:00+08:00", "乙報"), "war"),
               (it("以色列空襲貝魯特真主黨參謀長喪生！", "2026-12-27T12:00+08:00", "乙報"), "war"), (it("聯準會升息一碼", "2026-12-10T03:00+08:00"), "policy")]
        got = M.cluster([], raw, {"乙報": 5})
        war = [x for x in got if x["ty"] == "war"]
        self.assertEqual((len(got), len(war), war[0]["n"], war[0]["s"], war[0]["d"]), (2, 1, 2, "乙報", "2026-12-27T10:00+08:00"))
        again = M.cluster(got, raw, {"乙報": 5})
        self.assertEqual([(x["id"], x["n"]) for x in again], [(x["id"], x["n"]) for x in got])  # 重抓同一批不會多算

    def test_same_headline_from_different_outlets_counts(self):
        raw = [(it("以色列空襲貝魯特真主黨參謀長喪生", "2026-12-27T10:00+08:00", s), "war") for s in ("甲報", "乙報", "丙報", "丙報")]
        self.assertEqual([x["n"] for x in M.cluster([], raw, {})], [3])

    def test_filter(self):
        ok = lambda t, ty: M.wanted({"t": t, "s": ""}, ty, self.cfg)
        self.assertTrue(ok("以色列空襲貝魯特真主黨證實參謀長身亡", "war"))
        self.assertFalse(ok("駭客利用AI工具入侵美國政府網站", "war"))
        self.assertFalse(ok("北市府小內閣總辭 蔣萬安談人事", "politics"))
        self.assertFalse(ok("今天天氣很好適合出門走走", "war"))

    def test_fresh_news_listed_without_market_data(self):
        """這次要修的問題：剛發生、還沒有收盤價的新聞也要列出來，而且不能因為報導家數少被舊新聞擠掉。"""
        old = [(it("%s關稅爭議升溫第%d輪談判破局" % (c, i), "2026-12-%02dT10:00+08:00" % (1 + i % 20), s), "trade") for i, c in enumerate("美中歐日韓印越泰墨加" * 9) for s in ("甲報", "乙報")]
        M.merge_in(self.out, old + [(it("美國宣布對晶片加徵新關稅", "2026-12-27T21:00+08:00"), "trade")], self.cfg, {})
        d = M.build(self.out, self.cfg, SC, self.daily, NOW)
        top = d["items"][0]
        self.assertEqual((top["t"], "mv" in top), ("美國宣布對晶片加徵新關稅", False))
        self.assertEqual({t["id"]: t["newest"] for t in d["types"]}["trade"], "2026-12-27T21:00+08:00")
        self.assertTrue(any("mv" in x for x in d["items"]))
        self.assertTrue(all("ss" not in x for x in d["items"]))

    def test_refresh_partial_and_total_failure(self):
        good = lambda q: [it("俄羅斯飛彈空襲基輔釀一死", "2026-12-27T09:00+08:00", u="https://n.test/a")] if "空襲" in q else []
        def flaky(q):
            if "關稅" in q:
                raise SourceError("503")
            return good(q)
        with mock.patch.object(M, "feed", flaky):
            M.save_month(self.out, "2026-11", [], {"war": {"2026-11-01": 1}})
            doc, errs = M.refresh(self.out, self.cfg, SC, self.daily, {}, NOW, pause=0)
        self.assertEqual((len(doc["items"]), len(errs)), (1, 1))
        before = M.month_path(self.out, "2026-12").read_text(encoding="utf-8")
        with mock.patch.object(M, "feed", side_effect=SourceError("503")), self.assertRaises(SourceError):
            M.refresh(self.out, self.cfg, SC, self.daily, {}, NOW, pause=0)
        self.assertEqual(M.month_path(self.out, "2026-12").read_text(encoding="utf-8"), before)  # 全部失敗：已存的不動

    def test_backfill_skips_done_and_does_not_save_partial(self):
        calls = []
        def feed(q):
            calls.append(q)
            if "after:2025-02" in q and "關稅" in q:
                raise SourceError("503")
            return [it("俄羅斯飛彈空襲基輔", d + "T16:00+08:00") for d in (q.split("after:")[1][:10], "2025-01-05")] if "空襲" in q else []
        with mock.patch.object(M, "feed", feed), mock.patch("builtins.print"):
            errs = M.backfill(self.out, self.cfg, {}, "2025-01", "2025-02", pause=0)
            self.assertEqual((M.months(self.out), len(errs)), (["2025-01"], 3))
            n = len(calls)
            M.backfill(self.out, self.cfg, {}, "2025-01", "2025-01", pause=0)
        self.assertEqual(len(calls), n)


class TestBacktest(Base):
    def test_eff_day(self):
        e = lambda t, s: M.eff_day("2026-06-10T%s+08:00" % t, s)
        self.assertEqual((e("13:29", "twii"), e("13:30", "twii")), (date(2026, 6, 10), date(2026, 6, 11)))
        self.assertEqual((e("03:30", "spx"), e("09:00", "spx")), (date(2026, 6, 9), date(2026, 6, 10)))

    def test_forward_returns_start_after_news(self):
        ds = [r[0] for r in self.daily["twii"]]
        r0, fw = M.after(self.daily["twii"], ds, date(2026, 6, 13), "price")  # 週六 → 週一
        i = ds.index(date(2026, 6, 15))
        self.assertEqual(r0, round(((101 + i - 1) / (100 + i - 1) - 1) * 100, 2))
        self.assertEqual(fw[0], round(((101 + i) / (100 + i) - 1) * 100, 2))
        self.assertEqual(M.after(self.daily["twii"], ds, date(2026, 12, 28), "price"), (None, [None] * 5))
        self.assertEqual(M.after(self.daily["twii"], ds, date(2026, 12, 25), "price")[1], [None] * 5)

    def test_big_days_and_csv(self):
        src = ["甲報", "乙報", "丙報", "丁報"]
        raw = [(it("以色列空襲伊朗核設施", "2026-06-10T09:00+08:00", s), "war") for s in src] + [(it("=北韓試射飛彈落入日本海", "2026-06-20T09:00+08:00", s), "war") for s in src[:2]] + [(it("邊境小規模停火談判", "2026-07-01T09:00+08:00"), "war")]
        raw = [(dict(x, u=x["u"] + str(i), t=x["t"] + "！" * i), ty) for i, (x, ty) in enumerate(raw)]
        M.merge_in(self.out, raw, self.cfg, {})
        doc = M.write_extra(self.out, self.cfg, SC, self.daily, NOW)
        self.assertEqual((doc["items"], [(g["type"], g["days"]) for g in doc["groups"]]), (3, [("war", 1)]))
        self.assertEqual(doc["groups"][0]["rows"][0]["h"][1]["n"], 1)
        t = list(csv.reader(io.StringIO((self.out / "major" / "backtest.csv").read_text(encoding="utf-8-sig"))))
        self.assertEqual(len(t), 3)  # 標題列＋2 家以上的 2 件
        self.assertTrue(t[2][2].startswith("'="))
        self.assertEqual({len(r) for r in t}, {7 + 2 * 6})
        self.assertEqual(json.loads((self.out / "major" / "index.json").read_text(encoding="utf-8"))["months"][0]["ty"]["war"], 1)

    def test_auto_events(self):
        src = ["甲報", "乙報", "丙報", "丁報"]
        raw = [(dict(it("以色列空襲伊朗核設施" + "！" * i, "2026-11-10T09:00+08:00", s)), "war") for i, s in enumerate(src)] + [(it("零星交火後宣布停火", "2026-10-01T09:00+08:00"), "war")]
        M.merge_in(self.out, raw, self.cfg, {})
        got = M.auto_events(self.out, self.cfg, [], NOW)
        self.assertEqual([(e["date"], e["type"], e["dir"], e["auto"]) for e in got], [("2026-11-10", "war", "news", True)])
        self.assertEqual(M.auto_events(self.out, self.cfg, [{"type": "war", "date": "2026-11-08"}], NOW), [])  # 已有人工建檔的不重複


    def test_finished_month_uses_volume(self):
        """過完的月份看當天新聞量：平常每天 1 則，6/10 有 9 則 → 只有 6/10 是大新聞日，代表報導是和其他則最像的那一則。"""
        day = lambda i: "2026-06-%02dT16:00+08:00" % i
        raw = [(it("第%d週邊境零星交火" % i, day(i)), "war") for i in range(1, 25) if i != 10]
        raw += [(it("以色列空襲伊朗核設施", day(10), "甲報"), "war")] + [(it("以色列空襲伊朗核設施後續第%s波影響" % c, day(10), "丁報"), "war") for c in "一二三四五六七"] + [(it("北韓試射飛彈落海", day(10), "乙報"), "war")]
        M.merge_in(self.out, raw, self.cfg, {}, whole=True)
        doc = M.month_doc(self.out, "2026-06")
        self.assertEqual(doc["vol"]["war"]["2026-06-10"], 9)
        self.assertEqual({x["d"][:10] for x in doc["items"] if M.is_big(x, doc["vol"], self.cfg)}, {"2026-06-10"})
        e = M.auto_events(self.out, self.cfg, [], NOW)
        self.assertEqual([x["date"] for x in e], ["2026-06-10"])
        self.assertIn("空襲伊朗核設施", e[0]["title"])

    def test_clean_title(self):
        for a, b in (("川普表態將簽署晶片出口管制法案- 國際", "川普表態將簽署晶片出口管制法案"), ("全國今默哀1分鐘 降半旗1週 | 國際要聞 | 全球", "全國今默哀1分鐘 降半旗1週"),
                     ("中美貿易戰 - 完整回顧與未來展望分析", "中美貿易戰 - 完整回顧與未來展望分析"), ("快訊｜台股大跌", "快訊｜台股大跌"), ("F-16 戰機升空攔截共軍", "F-16 戰機升空攔截共軍")):
            self.assertEqual(M.clean(a), b)

    def test_untrusted_only_counts(self):
        got = M.cluster([], [(it("以色列空襲貝魯特真主黨參謀長喪生", "2026-12-27T10:00+08:00", s), "war") for s in ("八卦站", "甲報")] + [(it("通靈者預言日本將有海嘯", "2026-12-27T10:00+08:00", "八卦站"), "disaster")], {}, self.cfg["_ok"])
        self.assertEqual([(x["s"], x["n"]) for x in got], [("甲報", 2)])


class TestConfig(unittest.TestCase):
    def test_repo_config(self):
        cfg = M.load_cfg(RAW)
        ids = {s["id"] for s in json.loads((REPO / "config" / "symbols.json").read_text(encoding="utf-8"))["symbols"]}
        self.assertLessEqual(set(cfg["backtest_symbols"]), ids)
        self.assertTrue(all(t["live"] and t["history"] and t["must"] for t in cfg["types"]))
        self.assertLessEqual({t["id"] for t in json.loads((REPO / "config" / "impact.json").read_text(encoding="utf-8"))["types"]}, {t["id"] for t in cfg["types"]})


if __name__ == "__main__":
    unittest.main()
