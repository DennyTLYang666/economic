# -*- coding: utf-8 -*-
"""天氣預報（給 CRM 排拜訪用；2026-12-13 新增）→ data/site/weather.json／.js

來源：Open-Meteo（https://open-meteo.com/，免金鑰、CC BY 4.0，須標示來源）。
  - 是數值模式預報（多個氣象模式整合），**不是中央氣象署的官方預報**；畫面要照實標示。
  - 一次請求帶全部地點（經緯度用逗號串），回傳一個地點一筆。
地點在 config/weather.json（預設桃園市 13 區，座標是區的大約中心；預報網格約數公里，夠用來判斷要不要帶傘、改天去）。

輸出（每個地點、每天）：
  text 天氣（WMO 代碼轉中文）、tmax／tmin 最高／最低溫、pop 最高降雨機率（%）、rain_mm 雨量、wind_max 最大風速（km/h）、
  am_pop／pm_pop 上午（08–12 時）／下午（12–18 時）最高降雨機率 → 排拜訪時看上午還是下午比較好。
空氣品質（2026-12-25 新增）：同一家的 Air Quality API（CAMS 模式，網格約 45 km，相鄰幾區數值會相同），多 1 個請求。
  pm25／pm10 日平均（μg/m³；當天有效小時不到 18 個就是 None，預報約只到第 5 天）、pm25_level 環境部 AQI 分級（114 年起的門檻）。
  抓不到不影響天氣：欄位是 None，原因寫在 air.error。
失敗時呼叫端保留上一版檔案（updated 時間不變，CRM 依時間標示「過期」）。
"""
from datetime import datetime
import json

from .common import SourceError, http_get, url

DEFAULT = {
    "enabled": True,
    "area": "桃園市",
    "forecast_days": 7,
    "past_days": 0,  # 另外帶前幾天（Open-Meteo 的 past_days；是模式回算值，不是測站實測）
    "locations": [],
}

# WMO 天氣代碼 → 中文（Open-Meteo 文件的代碼表）
WMO = {
    0: "晴", 1: "大致晴朗", 2: "多雲", 3: "陰",
    45: "霧", 48: "霧（結霜）",
    51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨（較密）", 56: "凍毛毛雨", 57: "凍毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "凍雨", 67: "凍雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "霰",
    80: "短暫陣雨", 81: "陣雨", 82: "強陣雨", 85: "陣雪", 86: "強陣雪",
    95: "雷雨", 96: "雷雨（冰雹）", 99: "強雷雨（冰雹）",
}
DAILY = ("weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum,wind_speed_10m_max,"
         "apparent_temperature_max,apparent_temperature_min,uv_index_max,precipitation_hours,wind_gusts_10m_max,wind_direction_10m_dominant,"
         "sunshine_duration,relative_humidity_2m_mean")
DIRS = ["北", "北北東", "東北", "東北東", "東", "東南東", "東南", "南南東", "南", "南南西", "西南", "西南西", "西", "西北西", "西北", "北北西"]


def uv_level(v):
    """紫外線等級（WHO／中央氣象署同一套分級）"""
    if not isinstance(v, (int, float)):
        return None
    return "低量" if v < 3 else "中量" if v < 6 else "高量" if v < 8 else "過量" if v < 11 else "危險"


def wind_dir(deg):
    return DIRS[int((deg % 360) / 22.5 + 0.5) % 16] if isinstance(deg, (int, float)) else None


# 環境部 AQI 的 PM2.5 24 小時平均門檻（114 年起；airtw.moenv.gov.tw/cht/Information/Standard/AirQualityIndicatorNew.aspx）
PM25_LEVELS = ((12.4, "良好"), (30.4, "普通"), (50.4, "敏感族群不健康"), (125.4, "不健康"), (225.4, "非常不健康"))
AIR_MIN_HOURS = 18  # 一天至少要有幾個有效小時才算日平均


def pm25_level(v):
    if not isinstance(v, (int, float)):
        return None
    v = round(v, 1)
    return next((name for top, name in PM25_LEVELS if v <= top), "危害")


HOURLY = "precipitation_probability"
SLOTS = {"am_pop": (8, 12), "pm_pop": (12, 18)}  # 上午 08:00–11:59、下午 12:00–17:59


def load_cfg(doc):
    cfg = dict(DEFAULT, **(doc or {}))
    locs = [l for l in cfg.get("locations") or [] if l.get("id") and isinstance(l.get("lat"), (int, float)) and isinstance(l.get("lon"), (int, float))]
    cfg["locations"] = locs
    cfg["forecast_days"] = max(1, min(int(cfg.get("forecast_days") or 7), 16))
    cfg["past_days"] = max(0, min(int(cfg.get("past_days") or 0), 7))
    return cfg


def request_url(cfg):
    lat = ",".join("%.4f" % l["lat"] for l in cfg["locations"])
    lon = ",".join("%.4f" % l["lon"] for l in cfg["locations"])
    return ("%s?latitude=%s&longitude=%s&daily=%s&hourly=%s&timezone=Asia%%2FTaipei&forecast_days=%d%s"
            % (url("WEATHER"), lat, lon, DAILY, HOURLY, cfg["forecast_days"], "&past_days=%d" % cfg["past_days"] if cfg["past_days"] else ""))


def fetch(cfg):
    if not cfg["locations"]:
        raise SourceError("config/weather.json 沒有地點")
    raw = json.loads(http_get(request_url(cfg), timeout=30).decode("utf-8"))
    return raw if isinstance(raw, list) else [raw]  # 只有一個地點時 Open-Meteo 回單一物件


def air_url(cfg):
    lat = ",".join("%.4f" % l["lat"] for l in cfg["locations"])
    lon = ",".join("%.4f" % l["lon"] for l in cfg["locations"])
    return ("%s?latitude=%s&longitude=%s&hourly=pm2_5,pm10&timezone=Asia%%2FTaipei&forecast_days=%d%s"
            % (url("AIR"), lat, lon, min(cfg["forecast_days"], 7), "&past_days=%d" % cfg["past_days"] if cfg["past_days"] else ""))


def fetch_air(cfg):
    raw = json.loads(http_get(air_url(cfg), timeout=30).decode("utf-8"))
    return raw if isinstance(raw, list) else [raw]


def add_air(doc, raw):
    """把每天的 PM2.5／PM10 日平均併進 build() 的結果"""
    if len(raw) != len(doc["locations"]):
        raise SourceError("空氣品質地點數不符：要 %d 個，回 %d 個" % (len(doc["locations"]), len(raw)))
    means = []
    for r in raw:  # 全部先算好再寫入，格式不對時不會只併一半
        h = r.get("hourly") or {}
        one = {}
        for src, dst in (("pm2_5", "pm25"), ("pm10", "pm10")):
            by = {}
            for t, v in zip(h.get("time") or [], h.get(src) or []):
                if isinstance(v, (int, float)):
                    by.setdefault(t[:10], []).append(v)
            one[dst] = {d: round(sum(v) / len(v), 1) for d, v in by.items() if len(v) >= AIR_MIN_HOURS}
        means.append(one)
    if not any(m["pm25"] for m in means):
        raise SourceError("空氣品質沒有 PM2.5 資料")
    for loc, m in zip(doc["locations"], means):
        for day in loc["days"]:
            day["pm25"], day["pm10"] = m["pm25"].get(day["date"]), m["pm10"].get(day["date"])
            day["pm25_level"] = pm25_level(day["pm25"])


def _num(v, nd=1):
    return round(v, nd) if isinstance(v, (int, float)) else None


def _slots(hourly):
    """每天上午／下午的最高降雨機率：{日期: {am_pop, pm_pop}}"""
    out = {}
    for t, p in zip(hourly.get("time") or [], hourly.get(HOURLY) or []):
        if not isinstance(p, (int, float)) or len(t) < 13:
            continue
        d, h = t[:10], int(t[11:13])
        for k, (a, b) in SLOTS.items():
            if a <= h < b:
                cur = out.setdefault(d, {}).get(k)
                out[d][k] = p if cur is None else max(cur, p)
    return out


def build(cfg, raw, now):
    if len(raw) != len(cfg["locations"]):
        raise SourceError("地點數不符：要 %d 個，回 %d 個" % (len(cfg["locations"]), len(raw)))
    locs, today = [], now.date().isoformat()
    for loc, r in zip(cfg["locations"], raw):
        d = r.get("daily") or {}
        times = d.get("time") or []
        if not times:
            raise SourceError("%s 沒有每日預報" % loc["id"])
        slots = _slots(r.get("hourly") or {})
        days = []
        for i, t in enumerate(times):
            g = lambda k: (d.get(k) or [None] * len(times))[i]
            code = g("weather_code")
            day = {"date": t, "code": code, "text": WMO.get(code, "—"), "tmax": _num(g("temperature_2m_max")), "tmin": _num(g("temperature_2m_min")),
                   "pop": _num(g("precipitation_probability_max"), 0), "rain_mm": _num(g("precipitation_sum")), "wind_max": _num(g("wind_speed_10m_max"), 0),
                   "feel_max": _num(g("apparent_temperature_max")), "feel_min": _num(g("apparent_temperature_min")),
                   "uv": _num(g("uv_index_max")), "uv_level": uv_level(g("uv_index_max")), "rain_h": _num(g("precipitation_hours"), 0),
                   "gust_max": _num(g("wind_gusts_10m_max"), 0), "wind_dir": wind_dir(g("wind_direction_10m_dominant")),
                   "sun_h": _num(g("sunshine_duration") / 3600) if isinstance(g("sunshine_duration"), (int, float)) else None,
                   "rh": _num(g("relative_humidity_2m_mean"), 0)}
            day.update({k: _num(v, 0) for k, v in slots.get(t, {}).items()})
            if t < today:
                day["past"] = True  # 已過去的日子（past_days 帶的）：模式回算值，不是實測
            days.append(day)
        locs.append({"id": loc["id"], "lat": loc["lat"], "lon": loc["lon"], "days": days})
    return {
        "updated": now.isoformat(timespec="seconds"),
        "area": cfg["area"],
        "tz": "Asia/Taipei",
        "source": {"name": "Open-Meteo", "url": "https://open-meteo.com/", "license": "CC BY 4.0",
                   "note": "數值模式預報，不是中央氣象署官方預報；颱風、豪雨等請以氣象署為準"},
        "fields": {"pop": "當天最高降雨機率 %", "am_pop": "上午 08–12 時最高降雨機率 %", "pm_pop": "下午 12–18 時最高降雨機率 %",
                   "rain_mm": "當天雨量 mm", "wind_max": "最大風速 km/h", "tmax": "最高溫 °C", "tmin": "最低溫 °C",
                   "feel_max": "體感最高溫 °C", "feel_min": "體感最低溫 °C", "uv": "紫外線指數最大值", "uv_level": "紫外線等級（低量／中量／高量／過量／危險）",
                   "rain_h": "有雨的時數", "gust_max": "最大陣風 km/h", "wind_dir": "盛行風向（16 方位）", "sun_h": "日照時數", "rh": "平均相對濕度 %",
                   "pm25": "PM2.5 日平均 μg/m³（CAMS 模式，不是測站實測；約只有 5 天）", "pm10": "PM10 日平均 μg/m³（同上）",
                   "pm25_level": "PM2.5 換算環境部 AQI 分級（良好／普通／敏感族群不健康／不健康／非常不健康／危害）",
                   "past": "true＝已過去的日子（模式回算值，不是測站實測）"},
        "locations": locs,
    }


def refresh(cfg, now):
    doc = build(cfg, fetch(cfg), now)
    try:
        add_air(doc, fetch_air(cfg))
        doc["air"] = {"ok": True, "error": None}
    except (SourceError, ValueError, KeyError, TypeError, AttributeError) as e:  # 加值資料：抓不到就沒有，不擋天氣
        doc["air"] = {"ok": False, "error": str(e)[:160]}
    return doc
