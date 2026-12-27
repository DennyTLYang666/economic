# -*- coding: utf-8 -*-
"""重大事件影響與夏令時間日期修正（不連外網）。"""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import fetch, impact  # noqa: E402
from pipeline.common import TZ  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
HZ = [1, 5, 20, 60, 120]


def bdays(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def series(start, pre, post):
    """事件前 pre 天在 100 上下小幅波動，之後照 post 給的值。回傳 (rows, 事件前最後一天)。"""
    ds = bdays(start, pre + len(post))
    vals = [100 + (0.5 if i % 2 else 0) for i in range(pre - 1)] + [100.0] + list(post)
    return list(zip(ds, vals)), ds[pre - 1]


class TestDst(unittest.TestCase):
    def test_bar_date(self):
        ts = lambda *a: int(datetime(*a, tzinfo=fetch.timezone.utc).timestamp())
        self.assertEqual(fetch.bar_date(ts(2025, 6, 13, 4), -5 * 3600), date(2025, 6, 13))   # 夏天的期貨日線、冬天抓：23:00 → 往後推
        self.assertEqual(fetch.bar_date(ts(2025, 1, 13, 5), -5 * 3600), date(2025, 1, 13))
        self.assertEqual(fetch.bar_date(ts(2025, 1, 13, 5), -4 * 3600), date(2025, 1, 13))
        self.assertEqual(fetch.bar_date(ts(2025, 6, 12, 23), 0), date(2025, 6, 13))          # 匯率（倫敦）
        self.assertEqual(fetch.bar_date(ts(2025, 6, 13, 13, 30), -5 * 3600), date(2025, 6, 13))  # 股票開盤時間不受影響

    def test_fix_dst_once(self):
        good = [(d, float(i)) for i, d in enumerate(bdays(date(2025, 1, 2), 250))]
        for sym, a, b in (("BZ=F", date(2025, 3, 9), date(2025, 11, 2)), ("TWD=X", date(2025, 3, 30), date(2025, 10, 26))):
            bad = [((d - timedelta(days=1)) if a <= d < b else d, v) for d, v in good]
            self.assertNotEqual(bad, good)
            self.assertEqual(fetch.fix_dst(bad, sym), good)
            self.assertEqual(fetch.fix_dst(good, sym), good)  # 正確的不會再動
            self.assertEqual(fetch.fix_dst(bad, "^GSPC"), bad)  # 股票不處理


class TestMeasure(unittest.TestCase):
    def test_changes_peak_and_recovery(self):
        rows, b = series(date(2025, 1, 6), 61, [90, 85, 80, 95, 101] + [102] * 20)
        r = impact.measure(rows, b, "price", HZ)
        self.assertEqual(r["base"], [b.isoformat(), 100.0])
        self.assertEqual(r["h"], [-10.0, 1.0, 2.0, None, None])
        self.assertEqual(r["big"][:2], [True, False])
        self.assertEqual((r["ext"], r["exti"], r["back"]), (-20.0, 3, 5))
        self.assertEqual(r["last"][1], 2.0)

    def test_not_recovered_and_rate_uses_points(self):
        rows, b = series(date(2025, 1, 6), 61, [4.5] * 3)
        rows = [(d, 4.0 if d <= b else v) for d, v in rows]
        r = impact.measure(rows, b, "rate", HZ)
        self.assertEqual((r["h"][0], r["ext"], r["back"]), (0.5, 0.5, None))

    def test_no_data(self):
        rows, b = series(date(2025, 1, 6), 40, [100])
        self.assertIsNone(impact.measure(rows, date(2024, 1, 1), "price", HZ))
        self.assertIsNone(impact.measure(rows, date(2026, 1, 1), "price", HZ))  # 最後一筆離事件太遠，不能拿來當基準
        self.assertIsNone(impact.measure([], b, "price", HZ))


class TestDoc(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2025, 12, 1, 12, tzinfo=TZ)
        self.sc = {"symbols": [{"id": "twii", "name": "台股", "kind": "price"}, {"id": "spx", "name": "標普", "kind": "price"}]}
        ev = lambda i, d, **k: dict({"id": i, "date": d, "title": i, "type": "war", "dir": "shock", "src": [{"n": "s", "u": "https://a.test/"}]}, **k)
        self.cfg = impact.load_cfg({"symbols": ["twii", "spx"], "types": [{"id": "war", "name": "戰爭"}],
                                    "events": [ev("a", "2025-04-01"), ev("b", "2025-05-01", match="伊朗"), ev("c", "2025-06-02"), ev("p", "2025-06-10", dir="relief"), ev("future", "2026-01-05")]})
        rows = [(d, 100.0 + i * 0.1) for i, d in enumerate(bdays(date(2024, 12, 2), 240))]
        self.daily = {"twii": rows, "spx": rows}

    def build(self, items=(), old=None):
        return impact.build(self.cfg, self.sc, self.daily, {}, list(items), old, self.now)

    def test_events_groups_overlap(self):
        d = self.build()
        self.assertEqual([e["id"] for e in d["events"]], ["p", "c", "b", "a"])  # 新的在前；未來的事件不列
        g = d["groups"][0]
        self.assertEqual((g["type"], g["n"], sorted(g["events"])), ("war", 3, ["a", "b", "c"]))  # 緩和事件不混進統計
        self.assertEqual(g["rows"][0]["h"][0]["up"], 3)
        self.assertEqual(d["events"][-1]["overlap"], ["b", "c", "p"])
        self.assertTrue(d["events"][0]["text"])
        json.dumps(d)

    def test_base_us(self):
        e = {"date": "2024-12-03", "base": "2024-12-03", "base_us": "2024-12-02"}
        self.assertEqual((impact.base_day(e, "twii"), impact.base_day(e, "spx")), (date(2024, 12, 3), date(2024, 12, 2)))
        self.assertEqual(impact.base_day({"date": "2024-12-03"}, "spx"), date(2024, 12, 2))

    def test_news_kept_after_feed_drops_it(self):
        it = lambda i, t, **k: dict({"id": i, "t": t, "u": "https://n.test/" + i, "s": "x", "d": "2025-11-30T10:00+08:00", "tg": ["world"], "n": 2, "imp": 3}, **k)
        d = self.build([it("1", "伊朗油輪遇襲"), it("2", "某國強震"), it("3", "伊朗足球", tg=["sports"])])
        b = next(e for e in d["events"] if e["id"] == "b")
        self.assertEqual([n["id"] for n in b["news"]], ["1"])
        self.assertEqual([n["id"] for n in d["recent"]], ["2"])
        b2 = next(e for e in self.build([], d)["events"] if e["id"] == "b")
        self.assertEqual([n["id"] for n in b2["news"]], ["1"])

    def test_px_kept_before_trim(self):
        px = impact.keep_px(self.cfg, {"twii": [r for r in self.daily["twii"]], "spx": []}, {})
        self.assertIn("a", px)      # 事件的起點快到日線檔的最舊一筆：先另存
        self.assertNotIn("c", px)
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "px.json"
            self.assertTrue(impact.save_px(p, px))
            self.assertFalse(impact.save_px(p, px))
            self.assertEqual(impact.load_px(p), px)
            self.assertEqual(impact.load_px(Path(t) / "none.json"), {})


class TestConfig(unittest.TestCase):
    def test_repo_config_and_px(self):
        cfg = impact.load_cfg(json.loads((REPO / "config" / "impact.json").read_text(encoding="utf-8")))
        self.assertEqual(impact.check(cfg), [])
        ids = {s["id"] for s in json.loads((REPO / "config" / "symbols.json").read_text(encoding="utf-8"))["symbols"]}
        self.assertLessEqual(set(cfg["symbols"]), ids)
        self.assertLessEqual(set(impact.load_px(REPO / "data" / "series" / impact.PX_FILE)), {e["id"] for e in cfg["events"]})

    def test_add_cli(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "config").mkdir()
            p = Path(t) / "config" / "impact.json"
            p.write_text((REPO / "config" / "impact.json").read_text(encoding="utf-8"), encoding="utf-8")
            args = ["--root", t, "--add", "--date", "2026-12-20", "--title", "測試", "--type", "war"]
            with self.assertRaises(SystemExit):
                impact.main(args)  # 沒有來源不收
            impact.main(args + ["--src", "來源|https://a.test/x"])
            self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["events"][-1]["title"], "測試")


if __name__ == "__main__":
    unittest.main()
