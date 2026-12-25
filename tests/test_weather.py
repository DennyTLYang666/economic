# -*- coding: utf-8 -*-
"""天氣預報（假資料，不連網）：代碼轉中文、上午／下午降雨機率、地點數不符與空設定要報錯。執行：python -m unittest tests.test_weather -v"""
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import weather  # noqa: E402
from pipeline.common import TZ, SourceError  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pipeline import Base  # noqa: E402

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=TZ)
CFG = weather.load_cfg({"locations": [{"id": "中壢區", "lat": 24.9654, "lon": 121.2249}, {"id": "壞的"}], "forecast_days": 2})


def fake(code=61):
    hours = ["2026-12-13T%02d:00" % h for h in range(24)] + ["2026-12-14T%02d:00" % h for h in range(24)]
    pop = [0] * 48
    pop[9], pop[11], pop[15], pop[20] = 30, 70, 40, 90  # 上午最高 70、下午最高 40；20 時不算
    pop[24 + 13] = None                                   # 缺值略過
    return {"daily": {"time": ["2026-12-13", "2026-12-14"], "weather_code": [code, 0], "temperature_2m_max": [19.04, 22.0],
                      "temperature_2m_min": [14.0, None], "precipitation_probability_max": [90, 10], "precipitation_sum": [3.25, 0.0],
                      "wind_speed_10m_max": [18.4, 9.0]},
            "hourly": {"time": hours, "precipitation_probability": pop}}


class Weather(unittest.TestCase):
    def test_cfg_drops_bad_locations(self):
        self.assertEqual([l["id"] for l in CFG["locations"]], ["中壢區"])
        self.assertEqual(weather.load_cfg({"forecast_days": 99})["forecast_days"], 16)

    def test_url(self):
        u = weather.request_url(CFG)
        self.assertIn("latitude=24.9654", u)
        self.assertIn("timezone=Asia%2FTaipei", u)
        self.assertIn("forecast_days=2", u)
        self.assertNotIn("past_days", u)
        self.assertIn("&past_days=1", weather.request_url(dict(CFG, past_days=1)))
        self.assertEqual(weather.load_cfg({"past_days": 30})["past_days"], 7)

    def test_build(self):
        d = weather.build(CFG, [fake()], NOW)
        self.assertEqual(d["updated"], "2026-12-13T09:00:00+08:00")
        self.assertEqual(d["source"]["name"], "Open-Meteo")
        day0, day1 = d["locations"][0]["days"]
        self.assertEqual((day0["text"], day0["tmax"], day0["pop"], day0["rain_mm"]), ("小雨", 19.0, 90, 3.2))
        self.assertEqual((day0["am_pop"], day0["pm_pop"]), (70, 40))
        self.assertEqual((day1["text"], day1["tmin"]), ("晴", None))
        self.assertEqual(day1["pm_pop"], 0)
        self.assertNotIn("past", day0)
        y = weather.build(CFG, [fake()], datetime(2026, 12, 14, 9, 0, tzinfo=TZ))["locations"][0]["days"]
        self.assertEqual([d.get("past") for d in y], [True, None])  # 12-13 已過去
        self.assertEqual(weather.build(CFG, [fake(1234)], NOW)["locations"][0]["days"][0]["text"], "—")

    def test_uv_and_wind(self):
        self.assertEqual([weather.uv_level(v) for v in (0, 2.9, 3, 5.9, 6, 7.9, 8, 10.9, 11, None)],
                         ["低量", "低量", "中量", "中量", "高量", "高量", "過量", "過量", "危險", None])
        self.assertEqual([weather.wind_dir(d) for d in (0, 11, 12, 90, 180, 270, 340, 359, None)], ["北", "北", "北北東", "東", "南", "西", "北北西", "北", None])
        day = weather.build(CFG, [fake()], NOW)["locations"][0]["days"][0]
        self.assertIsNone(day["uv"])  # 來源沒給的欄位是 None，不是 0

    def test_air(self):
        self.assertEqual([weather.pm25_level(v) for v in (0, 12.4, 12.5, 30.4, 30.5, 50.4, 50.5, 125.4, 125.5, 225.4, 225.5, None)],
                         ["良好", "良好", "普通", "普通", "敏感族群不健康", "敏感族群不健康", "不健康", "不健康", "非常不健康", "非常不健康", "危害", None])
        u = weather.air_url(dict(CFG, past_days=1))
        self.assertIn("hourly=pm2_5,pm10", u)
        self.assertIn("&past_days=1", u)
        hours = fake()["hourly"]["time"]
        d = weather.build(CFG, [fake()], NOW)
        weather.add_air(d, [{"hourly": {"time": hours, "pm2_5": [10.0] * 12 + [20.0] * 12 + [40.0] * 17 + [None] * 7, "pm10": [30.0] * 48}}])
        day0, day1 = d["locations"][0]["days"]
        self.assertEqual((day0["pm25"], day0["pm25_level"], day0["pm10"]), (15.0, "普通", 30.0))
        self.assertEqual((day1["pm25"], day1["pm25_level"], day1["pm10"]), (None, None, 30.0))  # 只有 17 小時，不算日平均
        for bad in ([], [{"hourly": {}}]):
            with self.assertRaises(SourceError):
                weather.add_air(d, bad)

    def test_errors(self):
        with self.assertRaises(SourceError):
            weather.build(CFG, [fake(), fake()], NOW)
        with self.assertRaises(SourceError):
            weather.fetch(weather.load_cfg({}))
        bad = fake()
        bad["daily"]["time"] = []
        with self.assertRaises(SourceError):
            weather.build(CFG, [bad], NOW)


class Pipeline(Base):
    """整條更新流程（假伺服器）：每次都抓天氣、寫 .json＋.js、meta 記來源；失敗保留上一版、結束碼 2。"""

    def test_snapshot_writes_weather(self):
        self.go("--mode", "snapshot", "--news", "no", "--funds", "no", "--brokers", "no")
        d = self.doc("weather")
        self.assertEqual(len(d["locations"]), 13)
        self.assertEqual(len(d["locations"][0]["days"]), 7)
        day = d["locations"][0]["days"][0]
        self.assertEqual((day["text"], day["am_pop"], day["pm_pop"]), ("小雨", 33, 51))
        self.assertEqual((day["feel_max"], day["uv"], day["uv_level"], day["rain_h"], day["gust_max"], day["wind_dir"], day["sun_h"], day["rh"]),
                         (21.5, 6.4, "高量", 5, 40, "東北東", 5.0, 85))  # 小時 h 的機率＝h×3：上午到 11 時、下午到 17 時
        self.assertEqual((day["pm25"], day["pm25_level"], day["pm10"]), (35.0, "敏感族群不健康", 60.0))
        self.assertIsNone(d["locations"][0]["days"][-1]["pm25"])  # 預報不到的日子是 None
        js = (self.tmp / "data" / "site" / "weather.js").read_text(encoding="utf-8")
        self.assertTrue(js.startswith('window.ECO_JSONP&&window.ECO_JSONP("data/site/weather.json",'))
        w = self.doc("meta")["sources"]["weather"]
        self.assertEqual((w["ok"], w["locations"], w["days"]), (True, 13, 7))

    def test_air_down_keeps_weather(self):
        """空氣品質抓不到：天氣照常更新，meta 記原因"""
        os.environ["MOCK_AIR_DOWN"] = "1"
        try:
            self.go("--mode", "snapshot", "--news", "no", "--funds", "no", "--brokers", "no")
        finally:
            del os.environ["MOCK_AIR_DOWN"]
        d, meta = self.doc("weather"), self.doc("meta")
        self.assertEqual(d["locations"][0]["days"][0]["text"], "小雨")
        self.assertNotIn("pm25", d["locations"][0]["days"][0])
        self.assertTrue(meta["sources"]["weather"]["ok"])
        self.assertFalse(meta["sources"]["weather"]["air"]["ok"])
        self.assertTrue(any(p.startswith("空氣品質：") for p in meta["problems"]))

    def test_down_keeps_old(self):
        self.go("--mode", "snapshot", "--news", "no", "--funds", "no", "--brokers", "no")
        old = self.doc("weather")["updated"]
        os.environ["MOCK_WEATHER_DOWN"] = "1"
        self.assertEqual(self.go("--mode", "snapshot", "--news", "no", "--funds", "no", "--brokers", "no"), 2)
        self.assertEqual(self.doc("weather")["updated"], old)
        meta = self.doc("meta")
        self.assertFalse(meta["sources"]["weather"]["ok"])
        self.assertEqual(meta["sources"]["weather"]["updated"], old)
        self.assertTrue(any(p.startswith("天氣預報：") for p in meta["problems"]))


if __name__ == "__main__":
    unittest.main()
