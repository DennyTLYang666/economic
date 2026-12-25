# -*- coding: utf-8 -*-
"""共用工具（只用標準函式庫）。"""
import csv
import http.client
import json
import os
import time
import urllib.error
import urllib.request
from datetime import date, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TZ = timezone(timedelta(hours=8))  # 台北時間，固定 +08:00
UA = "Mozilla/5.0 (eco-dashboard/3.0; +https://github.com)"
KEEP_DAYS = 1130  # 每個標的最多保留的日資料筆數，也是補抓歷史的天數（3 年多一點：算三年漲跌用；加密貨幣每天都有一筆）

URLS = {
    "YAHOO": "https://query1.finance.yahoo.com/v8/finance/chart",
    "SPOT_GOLDAPI": "https://api.gold-api.com/price",  # 貴金屬現貨（XAUUSD…；見 pipeline/spot.py）
    "SPOT_SWISSQUOTE": "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument",  # 現貨備援
    "FRED": "https://fred.stlouisfed.org/graph/fredgraph.csv",
    "CALENDAR": "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    "CALENDAR_NEXT": "https://nfs.faireconomy.media/ff_calendar_nextweek.json",
    "NEWS": "https://news.google.com/rss/search",
    "KALSHI": "https://api.elections.kalshi.com/trade-api/v2/markets",
    "POLYMARKET": "https://gamma-api.polymarket.com/events",
    "AI": "https://api.anthropic.com/v1/messages",
    "NDC_META": "https://data.gov.tw/api/v2/rest/dataset/6099",
    "ESUN_FX": "https://www.esunbank.com/api/client/ExchangeRate/LastRateInfo?sc_lang=zh-TW",
    "TWSE_INST": "https://www.twse.com.tw/rwd/zh/fund/BFI82U",
    "TAIFEX_FUT": "https://openapi.taifex.com.tw/v1/DailyMarketReportFut",
    "FUND_TLIFE": "https://178.taiwanlife.com/w/djjson/CtbclifeSearchJSONNEW.djjson?P1=ctbclife&P2=False&P3=False&P4=0&P5=0&",
    # 不動產經紀業名冊（給 CRM 同業資料；見 pipeline/brokers.py）
    "BROKER_TY": "https://opendata.tycg.gov.tw/api/dataset/035c5823-7131-4a8c-8fed-d4e260e2872b/resource/2b60bbab-9291-4003-9f59-bf247b058866/download",
    "BROKER_MOI": "https://opdadm.moi.gov.tw/api/v1/no-auth/resource/api/dataset/7EBDF5C8-58E7-4393-8C7B-018CFE00642A/resource/21C19CB2-61BF-400C-9CD3-D9E3543BEFE5/download",
    "ADDR_META": "https://data.gov.tw/api/v2/rest/dataset/157689",  # 桃園市門牌位置坐標（每月一期，下載網址每期不同）
    "BROKER_BRANCH": "https://opdadm.moi.gov.tw/api/v1/no-auth/resource/api/dataset/FB2CD39C-E39B-4CB8-92FF-FAACDD6F8FD0/resource/91823D5D-6686-4DFB-AC35-97776C3D279B/download",
    "WEATHER": "https://api.open-meteo.com/v1/forecast",
    "AIR": "https://air-quality-api.open-meteo.com/v1/air-quality",  # 空氣品質 PM2.5／PM10（CAMS 模式；見 pipeline/weather.py）
    "FOOD_TOUR": "https://media.taiwan.net.tw/XMLReleaseAll_public/v2.0/Zh_tw/Restaurant-json.zip",  # 觀光資訊資料庫 餐飲（data.gov.tw 7779；見 pipeline/food.py）
    "FOOD_FDA": "https://data.fda.gov.tw/data/opendata/export/97/csv",  # 食品業者登錄資料集（data.gov.tw 8938，ZIP 內 CSV，約 17 MB）  # 天氣預報（給 CRM；見 pipeline/weather.py）
    # 國有財產署 標售／預告標售／未標脫（給 CRM 案源；見 pipeline/fnp.py）
    "FNP_SALE": "https://od.fnp.gov.tw/api/JSON/9655",
    "FNP_PLAN": "https://od.fnp.gov.tw/api/JSON/13145",
    "FNP_LEFT": "https://od.fnp.gov.tw/api/JSON/9659",
    "PARKING_TY": "https://opendata.tycg.gov.tw/api/dataset/d8a0dbc5-42fc-49ba-a280-1700ff78427a/resource/552ed03e-8daf-4b5f-8c6a-b466d378833b/download",  # 桃園市 停車率（路外、路邊）（data.gov.tw 173678，CSV 約 2.6 MB；見 pipeline/parking.py）
    "FUND_NANSHAN": "https://ilp.nanshanlife.com.tw/w/custom/djjson/SearchProductJSON.djjson?P1=nanshan&P2=False&P3=False&P4=False&P5=0&P=0",
    "NAV_TLIFE": "https://178.taiwanlife.com/w/bcd/",  # 台壽基金歷史淨值（同上）
    "NAV_NANSHAN": "https://ilp.nanshanlife.com.tw/w/bcd/",  # 南山基金歷史淨值（官網走勢圖用；見 pipeline/navhist.py）
}


class SourceError(Exception):
    """單一來源失敗；呼叫端決定要不要中止。"""


def url(name):
    """來源網址可用環境變數 ECO_URL_<名稱> 覆寫（測試用）。"""
    return os.environ.get("ECO_URL_" + name, URLS[name])


def http_get(u, retries=2, timeout=25, backoff=None, post=False):  # post=True：送空的 POST（玉山牌告的資料介面只收 POST）
    if backoff is None:
        backoff = float(os.environ.get("ECO_BACKOFF", "2.0"))  # 測試時設 0
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(u, data=(b"" if post else None), method=("POST" if post else "GET"), headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code not in (429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, OSError) as e:
            last = str(getattr(e, "reason", e))
        except http.client.HTTPException as e:  # 例：IncompleteRead（下載到一半斷線）；不是 OSError，沒接住會讓整次更新中止
            last = "%s（下載不完整）" % e.__class__.__name__
        if i < retries:
            time.sleep(backoff * (i + 1))
    raise SourceError("%s：%s" % (u.split("?")[0], last))


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def write_pair(path, obj, key):
    """寫 .json（網站讀取）與同名 .js（雙擊 index.html 以 file:// 開啟時的備援載入）。"""
    path = Path(path)
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    atomic_write(path, text + "\n")
    atomic_write(path.with_suffix(".js"), "window.ECO_JSONP&&window.ECO_JSONP(%s,%s);\n" % (json.dumps(key), text))


def parse_d(s):
    try:
        return date.fromisoformat((s or "").strip())
    except ValueError:
        return None


def num(s):
    try:
        v = float((s or "").strip().replace(",", ""))
        return v if v == v and abs(v) != float("inf") else None
    except ValueError:
        return None


# ---------- 序列檔：data/series/daily.csv（id,date,close）、fred.csv（id,date,value） ----------
def load_series(path, value_col):
    out = {}
    path = Path(path)
    if not path.exists():
        return out
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            d, v = parse_d(r.get("date")), num(r.get(value_col))
            if r.get("id") and d and v is not None:
                out.setdefault(r["id"], []).append((d, v))
    for k in out:
        out[k].sort()
    return out


def save_series(path, series, value_col, keep=KEEP_DAYS):
    lines = ["id,date,%s" % value_col]
    for k in sorted(series):
        for d, v in series[k][-keep:]:
            lines.append("%s,%s,%s" % (k, d.isoformat(), ("%.5f" % v).rstrip("0").rstrip(".")))
    new = "\n".join(lines) + "\n"
    path = Path(path)
    if path.exists() and path.read_text(encoding="utf-8") == new:
        return False  # 沒變化就不寫，避免無謂的 commit
    atomic_write(path, new)
    return True


def merge_bars(rows, bars, keep=KEEP_DAYS):
    """把新的 (date, value) 併入舊序列：同日期以新值為準。"""
    m = dict(rows or [])
    m.update(dict(bars))
    return sorted(m.items())[-keep:]
