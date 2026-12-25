# -*- coding: utf-8 -*-
"""貴金屬現貨（XAUUSD、XAGUSD、XPTUSD、XPDUSD）。

Yahoo 已經沒有現貨代號，GC=F 等是 COMEX 期貨，價格和現貨有價差，所以現貨另外抓、自己一條序列，不和期貨混用。
來源沒有歷史，只能從第一次抓到的那天開始累積：滿 2 天才有日漲跌、6 天才有週、22 天才有月。
主來源 gold-api.com，失敗時改用 Swissquote 公開報價（買賣中間價）。symbols.json 用 "spot": "XAU" 標記、"fut" 指定對照的期貨。
"""
import json
import time
from datetime import datetime, timedelta, timezone

from .common import SourceError, http_get, url

MAX_AGE = timedelta(days=4)  # 報價時間超過這個就不採用（週末＋一天假日仍算正常）
MAX_GAP = 0.05               # 和對照期貨差超過 5% 視為異常，不寫入


def trade_day(at):
    """外匯交易日：紐約 17:00 換日。用 UTC 22:00 近似（夏令時間差 1 小時）；週六、週日算在週五。"""
    d = (at.astimezone(timezone.utc) + timedelta(hours=2)).date()
    return d - timedelta(days=max(0, d.weekday() - 4))


def _gold_api(code):
    r = json.loads(http_get("%s/%s" % (url("SPOT_GOLDAPI"), code), retries=1))
    return float(r["price"]), datetime.fromisoformat(r["updatedAt"].replace("Z", "+00:00"))


def _swissquote(code):
    r = json.loads(http_get("%s/%s/USD" % (url("SPOT_SWISSQUOTE"), code), retries=1))[0]
    p = r["spreadProfilePrices"][0]
    return (float(p["bid"]) + float(p["ask"])) / 2, datetime.fromtimestamp(r["ts"] / 1000, timezone.utc)


SOURCES = (("gold-api.com", _gold_api), ("Swissquote", _swissquote))


def fetch(code, now, ref=None):
    """回傳 (交易日, 價格, 來源名稱, 報價時間)；兩個來源都不能用就丟 SourceError。ref＝對照期貨價，用來擋異常值。"""
    errs = []
    for name, fn in SOURCES:
        try:
            px, at = fn(code)
            if px <= 0 or now - at > MAX_AGE:
                raise SourceError("報價過舊或不合理（%s）" % at.isoformat(timespec="minutes"))
            if ref and abs(px / ref - 1) > MAX_GAP:
                raise SourceError("和期貨差 %.1f%%，疑似異常" % ((px / ref - 1) * 100))
            return trade_day(at), px, name, at
        except (SourceError, ValueError, KeyError, TypeError, IndexError, AttributeError) as e:
            errs.append("%s：%s" % (name, str(e)[:100]))
    raise SourceError("；".join(errs))


def update(symbols, daily, status, now, tz, pause=0.0):
    """更新所有現貨序列（直接改 daily、status）。回傳警告清單；失敗的沿用上次的值並標示。"""
    warn = []
    for s in symbols:
        rows = daily.get(s.get("fut")) or []
        try:
            day, px, name, at = fetch(s["spot"], now, rows[-1][1] if rows else None)
            m = dict(daily.get(s["id"]) or [])
            m[day] = px
            daily[s["id"]] = sorted(m.items())
            status[s["id"]] = {"ok": True, "symbol": name, "market_time": at.astimezone(tz).isoformat(timespec="minutes")}
        except SourceError as e:
            status[s["id"]] = {"ok": False, "error": str(e)}
            warn.append("%s 現貨：%s" % (s["short"], str(e)[:200]))
        time.sleep(pause)
    return warn
