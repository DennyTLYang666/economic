# -*- coding: utf-8 -*-
"""南山、台壽歷史淨值（pipeline/navhist.py）：解析、接續與斷檔、配息判斷、失敗沿用。"""
import json
import os
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import navhist  # noqa: E402
from pipeline.common import SourceError, TZ  # noqa: E402
from test_pipeline import Base  # noqa: E402

T = date(2026, 12, 24)
NOW = datetime(2026, 12, 24, 15, 0, tzinfo=TZ)


def row(k="AAA1-01", nav="12.00", diff="0.10", dt="2026/12/24", ty="B", ytd="20"):
    return {"V40": k, "V3": "測試", "V18": nav, "V19": diff, "V1": dt, "V41": ty, "V17": ytd}


def hist(n=100, end=date(2026, 12, 23), last=11.90):
    return {end - timedelta(days=i): round(last - i * 0.01, 4) for i in range(n)}


class TestNavUnits(unittest.TestCase):
    def upd(self, old, rows, got=None, today=T, co="nanshan"):
        with mock.patch.object(navhist, "fetch", side_effect=got if callable(got) else lambda *a: list((got or {}).items())) as m:
            return navhist.update(old, rows, today, NOW, pause=0, co=co) + (m.call_count,)

    def test_parse(self):
        self.assertEqual(navhist.parse(b"20251224,20251226 28.2500,28.1900 <!--2026/12/24 19:02:10-->"),
                         [(date(2025, 12, 24), 28.25), (date(2025, 12, 26), 28.19)])
        self.assertEqual(navhist.parse(b"\x00"), [])
        self.assertEqual(navhist.parse(b"<!DOCTYPE html> <html>"), [])
        with self.assertRaises(SourceError):
            navhist.parse(b"20251224,20251226 28.25 x")

    def test_first_run_fetches_then_appends_without_refetch(self):
        doc, _, _, n = self.upd(None, [row()], hist())
        self.assertEqual(n, 1)
        self.assertEqual((doc["dates"][-1], doc["nav"]["AAA1"][-1]), ("2026-12-24", 12.0))
        doc2, _, _, n = self.upd(doc, [row(nav="12.05", diff="0.05", dt="2026/12/25")], today=date(2026, 12, 25))
        self.assertEqual((n, doc2["nav"]["AAA1"][-2:]), (0, [12.0, 12.05]))

    def test_gap_and_monthly_resync_refetch(self):
        doc = self.upd(None, [row()], hist())[0]
        self.assertEqual(self.upd(doc, [row(nav="13.00", diff="0.05", dt="2026/12/28")], today=date(2026, 12, 28))[3], 1)
        self.assertEqual(self.upd(doc, [row()], today=T + timedelta(days=30))[3], 1)

    def test_no_history_fund_is_not_refetched_daily(self):
        doc = self.upd(None, [row(k="WBO", ty="D"), row()], lambda b, *a: [] if b == "WBO" else list(hist().items()))[0]
        self.assertEqual(sum(v is not None for v in doc["nav"]["WBO"]), 1)
        self.assertEqual(self.upd(doc, [row(k="WBO", ty="D", nav="15", diff="9", dt="2026/12/25")], today=date(2026, 12, 25))[3], 0)

    def test_share_classes_fetched_once_and_dropped_removed(self):
        doc, _, _, n = self.upd(None, [row("AAA1-01"), row("AAA1-02"), row("BBB1-01")], hist())
        self.assertEqual((n, sorted(doc["nav"])), (2, ["AAA1", "BBB1"]))
        self.assertEqual(sorted(self.upd(doc, [row("AAA1-01")])[0]["nav"]), ["AAA1"])

    def test_dividend_flag(self):
        h = {date(2025, 12, 31): 10.0, date(2026, 12, 23): 10.5, date(2026, 12, 24): 10.6}
        self.assertAlmostEqual(navhist.div_gap(h, 5.0), 0)
        self.assertAlmostEqual(navhist.div_gap(h, 9.0), 3.0)
        self.assertIsNone(navhist.div_gap(h, None))
        doc = self.upd(None, [row(nav="10.6", ytd="9")], h)[0]
        self.assertIn("AAA1", doc["div"])
        jan = date(2027, 1, 5)  # 新年度差距還是 0，標記要留著
        self.assertIn("AAA1", self.upd(doc, [row(nav="10.6", diff="0", dt="2027/01/04", ytd="0")], h, today=jan)[0]["div"])
        self.assertNotIn("AAA1", self.upd(doc, [row(nav="10.6", ytd="0", dt="2028/06/01")], {}, today=date(2028, 6, 2))[0]["div"])

    def test_stops_after_consecutive_failures(self):
        def boom(*a):
            raise SourceError("HTTP 403")
        old = {"dates": ["2026-12-23"], "nav": {"F00": [9.9]}}
        doc, _, warn, n = self.upd(old, [row("F%02d-1" % i) for i in range(20)], boom)
        self.assertEqual((n, len(warn)), (navhist.MAX_FAILS, 1))
        self.assertEqual(doc["nav"]["F00"], [9.9, 12.0])  # 舊資料與清單的最新一筆都還在
        self.assertEqual(doc["sync"], {})

    def test_cap_fetches_missing_then_gap_then_oldest(self):
        ds, nav = navhist.pack({b: hist() for b in ("OLD1", "OLD2", "GAP1")})
        old = {"dates": ds, "nav": nav, "sync": {"OLD1": "2026-11-01", "OLD2": "2026-10-01", "GAP1": "2026-12-20"}}
        got = []
        with mock.patch.object(navhist, "MAX_FETCH", 3):
            doc, note, _, _ = self.upd(old, [row("OLD1-1"), row("OLD2-1"), row("GAP1-1", nav="20"), row("NEW1-1")], lambda b, *a: got.append(b) or [])
        self.assertEqual(got, ["NEW1", "GAP1", "OLD2"])
        self.assertIn("還沒補 1", note)
        self.assertEqual(doc["nav"]["NEW1"][-1], 12.0)  # 還沒補歷史的，最新一筆照樣記

    def test_tlife_own_nav_and_types_without_history(self):
        rows = [row("ACJF76-CFG018", nav="69.51", ty="A"), row("ACJF76-CF159", ty="A"), row("SPY~E072", nav="45.55", ty="C")]
        doc, _, _, n = self.upd(None, rows, hist(), co="tlife")
        self.assertEqual((n, sorted(doc["nav"])), (1, ["ACJF76", "ACJF76-CFG018", "SPY~E072"]))
        self.assertEqual([doc["nav"][k][-1] for k in sorted(doc["nav"])], [12.0, 69.51, 45.55])
        self.assertIsNone(doc["nav"]["ACJF76-CFG018"][-2])  # 不沿用同代碼其他檔的歷史

    def test_rounded_list_nav_keeps_precision(self):
        a, b = date(2026, 12, 22), date(2026, 12, 23)
        self.assertEqual(navhist.latest({a: 0.4931, b: 0.4934}, b, 0.49, 0.0003), 0.4934)   # 已有精確值
        self.assertEqual(navhist.latest({a: 0.4931}, b, 0.49, 0.0003), 0.4934)              # 前一筆＋漲跌
        self.assertEqual(navhist.latest({b: 11.0}, b, 12.0, None), 12.0)                    # 差太多＝官網更正，用清單
        self.assertEqual(navhist.latest({a: 28.25}, b, 28.1934, -0.06), 28.1934)            # 清單本來就夠精確

    def test_old_and_future_list_dates_ignored(self):
        doc = self.upd(None, [row("OLD1-1", dt="2022/02/28"), row("FUT1-1", dt="2027/02/28"), row()], lambda b, *a: list(hist().items()) if b == "AAA1" else [])[0]
        self.assertEqual(sorted(doc["nav"]), ["AAA1"])


class TestNavRun(Base):
    def setUp(self):
        super().setUp()
        os.environ.pop("MOCK_NAV_FAIL", None)

    def test_daily_writes_and_failure_keeps_old(self):
        self.go("--mode", "daily", "--news", "no", "--brokers", "no", "--poi", "no", "--food", "no")
        doc = self.doc("funds_nanshan_nav")
        self.assertGreater(len(doc["nav"]), 20)
        self.assertTrue(all(len(v) == len(doc["dates"]) for v in doc["nav"].values()))
        tl = self.doc("funds_tlife_nav")
        self.assertGreater(len(tl["nav"]), 20)
        self.assertIn("台灣人壽", tl["source"])
        self.assertTrue(self.doc("meta")["sources"]["navhist"]["ok"])
        os.environ["MOCK_NAV_FAIL"] = "1"
        p = self.tmp / "data" / "site" / "funds_nanshan_nav.json"
        doc["sync"] = {}
        p.write_text(json.dumps(doc), encoding="utf-8")
        self.assertEqual(self.go("--mode", "daily", "--news", "no", "--brokers", "no", "--poi", "no", "--food", "no"), 2)
        self.assertEqual(self.doc("funds_nanshan_nav")["nav"], doc["nav"])
        self.assertFalse(self.doc("meta")["sources"]["navhist"]["ok"])


if __name__ == "__main__":
    unittest.main()
