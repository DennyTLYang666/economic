# -*- coding: utf-8 -*-
"""測試用的假資料伺服器：模擬 Yahoo chart、FRED CSV、Forex Factory 日曆（不連外網）。

最後一天的收盤與漲跌幅照一份「暴跌日」情境設定，方便檢查氣氛標籤、今日重點等邏輯。
環境變數：
  MOCK_LAST_DATE   最後一個交易日（預設：台北時間昨天往前的最近平日；寫死日期過一陣子就會讓「資料過期」「下次公布」類測試失敗）
  MOCK_FAIL        逗號分隔的 Yahoo 代號，這些回 404（例如 "MU,^SOX"）
  MOCK_YAHOO_DOWN  設為 1 則 Yahoo 全部回 500
  MOCK_JUMP        例如 "^TWII=2.0"：把該代號最後一天價格乘上倍數（測資料異常防呆）
"""
import csv
import hashlib
import io
import json
import math
import os
import random
import re
import threading
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def mock_last_date():
    """假資料的最後一個交易日：有設 MOCK_LAST_DATE 就用它，否則用台北時間昨天往前的最近平日（測試不會因日期過期而失敗）"""
    v = os.environ.get("MOCK_LAST_DATE")
    if v:
        return date.fromisoformat(v)
    d = datetime.now(timezone(timedelta(hours=8))).date() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d

LAST = {  # 代號: (最後一天收盤, 最後一天漲跌 %)
    "^DJI": (51523.06, -3.44), "^GSPC": (7353.73, -4.36), "^IXIC": (24315.00, -5.52), "^SOX": (9011.14, -12.25),
    "TSM": (352.10, -11.03), "NVDA": (181.60, -9.26), "AMD": (404.40, -17.26), "MU": (656.39, -17.46),
    "2330.TW": (2240.0, -0.88), "^TWII": (41574.72, -3.20), "^KS11": (5383.65, -5.28), "^N225": (61077.90, -1.79),
    "^HSI": (24796.98, 3.67), "000001.SS": (3689.91, 0.10), "^BSESN": (79310.01, 2.60), "^GDAXI": (26283.28, -0.58),
    "TWD=X": (32.876, 0.35), "DX-Y.NYB": (101.3, -0.2), "JPY=X": (157.90, -0.4), "KRW=X": (1338.8, -0.3),
    "EURUSD=X": (1.1231, 0.2), "^TNX": (4.84, -0.05), "^VIX": (27.0, 60.0), "GC=F": (4100.0, 1.2),
    "BZ=F": (93.0, -3.0), "CL=F": (88.0, -2.5),
    "AUDUSD=X": (0.66, 0.3), "GBPUSD=X": (1.31, 0.1), "NZDUSD=X": (0.60, 0.2), "CNY=X": (7.18, -0.1), "ZAR=X": (18.2, 0.6),
    "CAD=X": (1.39, 0.1), "CHF=X": (0.88, -0.2), "HKD=X": (7.78, 0.0), "SGD=X": (1.32, 0.1),
    "^VXN": (31.0, 40.0), "^VVIX": (130.0, 30.0), "^MOVE": (118.0, 9.0), "^SKEW": (151.0, 3.0), "^OVX": (48.0, 12.0), "^GVZ": (24.0, 8.0),
    "^IRX": (4.30, -0.01), "^FVX": (4.35, -0.04), "^TYX": (4.95, -0.03), "SI=F": (52.0, 1.5), "PL=F": (1400.0, 0.5), "PA=F": (930.0, 0.4),
    "NG=F": (3.1, 1.0), "HG=F": (5.5, 0.6), "ZC=F": (445.0, 0.2), "ZS=F": (1276.0, 0.3), "ZW=F": (550.0, -0.2),
    "^RUT": (2700.0, -4.0), "^STOXX50E": (6257.0, -0.6), "^FTSE": (10938.0, -0.3),
    "THB=X": (33.9, 0.1), "VND=X": (25990.0, 0.0), "IDR=X": (18347.0, 0.1), "MYR=X": (4.155, 0.1), "INR=X": (92.8, 0.1),
    "USDT-USD": (1.0003, 0.01), "USDC-USD": (0.9999, 0.0), "BTC-USD": (98000.0, -2.1), "ETH-USD": (3450.0, -3.0), "SOL-USD": (162.0, -4.2),
}
ETF = {"SPY": 735, "EEM": 58, "ILF": 27, "INDA": 52, "MCHI": 55, "VNM": 14, "ASEA": 18, "EWJ": 85, "VGK": 78, "EWT": 62,
       "ACWI": 135, "AAXJ": 88, "XLK": 260, "XLV": 150, "XLE": 98, "GDX": 62, "GNR": 70, "VNQ": 92, "HYG": 79, "EMB": 91,
       "LQD": 110, "CWB": 81, "BIL": 91.5, "AOR": 70, "VT": 135, "IEF": 96}
for _k, _v in ETF.items():
    LAST[_k] = (float(_v), 0.4 if _k not in ("EEM", "GDX", "XLK") else -1.8)
RANGE_DAYS = {"5d": 5, "1mo": 22, "3mo": 66, "6mo": 130, "1y": 252, "2y": 504, "5y": 1260}
FRED_LEVEL = {"DTWEXBGS": 121.0, "DFII10": 1.9, "DGS2": 4.1, "T10YIE": 2.3, "VIXCLS": 20.0, "DFEDTARU": 4.0, "BAMLH0A0HYM2": 3.2}
FRED_MONTHLY = {"CPIAUCNS": (310.0, 0.003), "CPILFENS": (318.0, 0.0025), "PPIFID": (145.0, 0.004), "PCEPI": (126.0, 0.003),
                "PAYEMS": (159000.0, 90.0), "UNRATE": (4.2, 0.0),
                "PCEPILFE": (125.0, 0.0025), "ICSA": (210000.0, 400.0), "RSAFS": (700000.0, 0.003), "INDPRO": (103.0, 0.001),
                "A191RL1Q225SBEA": (2.0, 0.03), "UMCSENT": (62.0, 1.0), "HOUST": (1350.0, 6.0), "JTSJOL": (7200.0, 25.0),
                "CP0000EZCCM086NEST": (120.0, 0.002), "CLVMNACSCAB1GQEA": (2900000.0, 0.001), "LRUNTTTTJPM156S": (2.6, 0.0),
                "VALEXPTWM052N": (60000.0, 0.01), "MORTGAGE30US": (6.2, 0.01), "M2SL": (22000.0, 0.003)}
SPOT = {"XAU": 4090.0, "XAG": 51.8, "XPT": 1395.0, "XPD": 926.0}


def bdays_back(end, n):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def rng_for(key):
    return random.Random(int(hashlib.md5(key.encode()).hexdigest()[:8], 16))


def yahoo_body(sym, rng_name, last_date):
    if re.match(r"^ZQ[FGHJKMNQUVXZ]\d\d\.CBT$", sym):  # 聯邦基金期貨：價格＝100−隱含利率（MOCK_ZQ_RATE，預設 3.80）
        px = 100 - float(os.environ.get("MOCK_ZQ_RATE", "3.80"))
        day = bdays_back(last_date, 1)[0]
        ts = int(datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc).timestamp())
        return {"chart": {"result": [{"meta": {"gmtoffset": 0, "regularMarketPrice": px, "regularMarketTime": ts},
                                      "timestamp": [ts], "indicators": {"quote": [{"close": [px]}]}}], "error": None}}
    if sym not in LAST:
        return None
    n = RANGE_DAYS.get(rng_name, 22)
    last, chg = LAST[sym]
    jump = dict(x.split("=") for x in os.environ.get("MOCK_JUMP", "").split(",") if "=" in x)
    if sym in jump:
        last *= float(jump[sym])
    days = bdays_back(last_date, n)
    r = rng_for(sym)
    vol = 0.004 if sym not in ("^VIX", "^VXN", "^OVX", "^GVZ", "^MOVE", "^VVIX") else 0.04
    px = [last]
    px.insert(0, last / (1 + chg / 100))
    while len(px) < n:
        px.insert(0, px[0] / (1 + r.gauss(0.0003, vol)))
    px = px[-n:]
    ts = [int(datetime(d.year, d.month, d.day, 12, tzinfo=timezone.utc).timestamp()) for d in days]
    return {"chart": {"result": [{"meta": {"gmtoffset": 0, "regularMarketPrice": px[-1], "regularMarketTime": ts[-1],
                                           "regularMarketDayHigh": px[-1] * 1.01, "regularMarketDayLow": px[-1] * 0.985},
                                  "timestamp": ts, "indicators": {"quote": [{"close": px, "high": [x * 1.01 for x in px], "low": [x * 0.985 for x in px]}]}}], "error": None}}


def twse_body(d):
    """假資料：外資每天賣超（−100 ～ −700 億，依日期變化），其餘固定。金額單位「元」，格式同證交所。"""
    f = -(1 + d.toordinal() % 7) * 100
    parts = [("自營商(自行買賣)", 8.4), ("自營商(避險)", -0.15), ("投信", 7.83), ("外資及陸資(不含外資自營商)", float(f))]
    tot = sum(v for _, v in parts)
    row = lambda n, v: [n, "{:,.0f}".format(abs(v) * 1e8 + 5e9), "{:,.0f}".format(5e9), "{:+,.0f}".format(v * 1e8)]
    data = [row(n, v) for n, v in parts] + [row("外資自營商", -0.06), row("合計", tot)]
    return {"stat": "OK", "date": d.strftime("%Y%m%d"), "title": "三大法人買賣金額統計表",
            "fields": ["單位名稱", "買進金額", "賣出金額", "買賣差額"], "data": data}


def taifex_rows(last_date):
    nd = last_date + timedelta(days=1)
    while nd.weekday() >= 5:
        nd += timedelta(days=1)
    mk = lambda c, month, sess, last: {"Date": nd.strftime("%Y%m%d"), "Contract": c, "ContractMonth(Week)": month, "Open": str(last - 20),
                                       "High": str(last + 15), "Low": str(last - 30), "Last": str(last), "Change": "-120", "%": "-0.31",
                                       "Volume": "88000", "SettlementPrice": "-", "TradingSession": sess}
    return [mk("TX", "202611", "一般", 39700), mk("TX", "202611", "盤後", 39100), mk("TX", "202612", "盤後", 39050),
            mk("TX", "202611/202612", "盤後", 50), mk("MTX", "202611", "盤後", 39099), mk("TX", "202612", "一般", 39650)]


def fred_csv(sid, start):
    last = mock_last_date()
    rows = ["observation_date,%s" % sid]
    if sid == "DFF":  # 有效聯邦基金利率：固定 3.88
        days = bdays_back(last - timedelta(days=1), 30)
        rows += ["%s,3.88" % d.isoformat() for d in days]
    elif sid == "DFEDTARU":  # 目標區間上限：固定 4.00（3.75–4.00）
        days = bdays_back(last - timedelta(days=1), 520)
        rows += ["%s,4.00" % d.isoformat() for d in days]
    elif sid in FRED_LEVEL:
        r = rng_for(sid)
        v = FRED_LEVEL[sid]
        days = bdays_back(last - timedelta(days=1), 520)
        vals = []
        for _ in days:
            v = max(0.05, v + r.gauss(0, 0.01 * (1 if v < 10 else v * 0.1)))
            vals.append(v)
        rows += ["%s,%.4f" % (d.isoformat(), x) for d, x in zip(days, vals)]
    elif sid == "ECBDFR":  # 利率階梯：約 300 個營業日前是 2.25，之後 2.00
        days = bdays_back(last - timedelta(days=1), 520)
        rows += ["%s,%.2f" % (d.isoformat(), 2.25 if i < 220 else 2.0) for i, d in enumerate(days)]
    elif sid in FRED_MONTHLY:
        base, step = FRED_MONTHLY[sid]
        months = []
        y, m = last.year, last.month - 1
        for _ in range(36):
            months.append(date(y, m, 1))
            m -= 1
            if m == 0:
                y, m = y - 1, 12
        months.reverse()
        for i, d in enumerate(months):
            v = base * (1 + step) ** i if step < 1 else base + step * i
            rows.append("%s,%.3f" % (d.isoformat(), v))
    else:
        return None
    return "\n".join(rows) + "\n"


def ndc_csv():
    head = "Date,工業生產指數(Index2021=100),領先指標綜合指數,領先指標不含趨勢指數,景氣對策信號綜合分數,失業率(%),五大銀行新承做放款平均利率(年息百分比)"
    rows = [head]
    y, m = 2024, 1
    for i in range(34):
        rows.append("%04d%02d,%.2f,%.2f,%.2f,%d,%.2f,%.3f" % (y, m, 100 + i * 0.8, 105 + i * 0.1, 100 + i * 0.05, 24 + (i % 7), 3.4 - 0.01 * (i % 5), 2.4 + 0.002 * i))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return ("\ufeff" + "\n".join(rows) + "\n").encode("utf-8")


def poly_events():
    """模擬 Polymarket Gamma /events：兩個 FOMC 會議事件＋一個無關事件。"""
    def mk(i, q, yes, vol=1000):
        return {"id": str(i), "question": q, "outcomes": '["Yes","No"]', "outcomePrices": json.dumps(["%.3f" % yes, "%.3f" % (1 - yes)]),
                "volume": str(vol), "closed": False, "active": True}
    dec = {"id": "e1", "title": "Fed decision in December?", "markets": [
        mk(1, "Will the Fed decrease interest rates by 25 bps after the December 2026 meeting?", 0.40, 50000),
        mk(2, "Will the Fed decrease interest rates by 50+ bps after the December 2026 meeting?", 0.03, 20000),
        mk(3, "Will there be no change in Fed interest rates after the December 2026 meeting?", 0.55, 80000),
        mk(4, "Will the Fed increase interest rates by 25+ bps after the December 2026 meeting?", 0.02, 5000)]}
    jan = {"id": "e2", "title": "Fed decision in January?", "markets": [
        mk(5, "Will the Fed decrease interest rates by 25 bps after the January 2027 meeting?", 0.30),
        mk(6, "Will there be no change in Fed interest rates after the January 2027 meeting?", 0.60)]}  # 合計 90%：要正規化
    other = {"id": "e3", "title": "Will Bitcoin hit $150k?", "markets": [mk(7, "Will Bitcoin hit $150k in 2026?", 0.2)]}
    count = {"id": "e4", "title": "How many Fed rate cuts in 2026?", "markets": [mk(8, "Will the Fed cut rates 3 times in 2026?", 0.4)]}
    return [other, count, dec, jan]


def kalshi_markets():
    """模擬 Kalshi /markets：12 月會議 5 個選項（降 43、不動 55、升 2）＋1 月（合計 90%）＋不在 FOMC 清單的月份。"""
    def mk(t, bid, ask, last):
        return {"ticker": "KXFEDDECISION-" + t, "yes_bid_dollars": "%.4f" % bid, "yes_ask_dollars": "%.4f" % ask, "last_price_dollars": "%.4f" % last, "volume_fp": "1000.50"}
    return {"cursor": "", "markets": [
        mk("26DEC-C25", 0.39, 0.41, 0.30), mk("26DEC-C26", 0.02, 0.04, 0.03), mk("26DEC-H0", 0.10, 0.95, 0.55),  # H0 價差太大：用成交價
        mk("26DEC-H25", 0.01, 0.01, 0.01), mk("26DEC-H26", 0.01, 0.01, 0.01),
        mk("27JAN-C25", 0.30, 0.30, 0.30), mk("27JAN-H0", 0.60, 0.60, 0.60), mk("29MAY-H0", 0.9, 0.9, 0.9)]}


def calendar_json():
    base = mock_last_date() + timedelta(days=1)
    ev = [("Non-Farm Employment Change", "USD", "High", 0, "13:30", "65K", "29K"),
          ("Unemployment Rate", "USD", "High", 0, "13:30", "4.2%", "4.2%"),
          ("CPI y/y", "USD", "High", 4, "13:30", "3.7%", "3.4%"),
          ("Core CPI m/m", "USD", "High", 4, "13:30", "0.3%", "0.3%"),
          ("PPI m/m", "USD", "Medium", 5, "13:30", "0.2%", "0.1%"),
          ("Some Low Event", "USD", "Low", 1, "10:00", "", ""),
          ("National Core CPI y/y", "JPY", "High", -2, "07:30", "2.0%", "1.9%", "2.1%"),
          ("CPI y/y", "GBP", "High", -1, "07:00", "3.4%", "3.1%", "3.5%"),
          ("Unemployment Rate", "EUR", "High", -3, "10:00", "6.3%", "6.3%", "6.4%"),
          ("CPI y/y", "CNY", "High", 3, "09:30", "0.5%", "0.4%")]
    out = []
    for t, c, imp, off, hhmm, fc, pv, *act in ev:
        d = base + timedelta(days=off)
        h, m = map(int, hhmm.split(":"))
        out.append({"title": t, "country": c, "impact": imp, "forecast": fc, "previous": pv, "actual": act[0] if act else "",
                    "date": datetime(d.year, d.month, d.day, h, m, tzinfo=timezone(timedelta(hours=-5))).isoformat()})
    return out


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode("utf-8") if n else ""
        if self.path.split("?")[0] == "/esun":  # 玉山牌告匯率資料介面（POST，回 JSON）；MOCK_ESUN_DOWN=1 模擬被擋（回網頁）、MOCK_ESUN_BAD=1 放一筆賣出低於買入
            if os.environ.get("MOCK_ESUN_DOWN") == "1":
                return self._send(200, "<!DOCTYPE html><html><head><title>Challenge Validation</title></head><body>Challenge Validation</body></html>", "text/html; charset=utf-8")
            tw = LAST["TWD=X"][0]  # 各幣別牌告用「市場中間價」上下浮動產生，和 config/bankfx.json 的 mid 算式對得上
            mids = {"USD": tw, "JPY": tw / LAST["JPY=X"][0], "EUR": tw * LAST["EURUSD=X"][0], "CNY": tw / LAST["CNY=X"][0], "AUD": tw * LAST["AUDUSD=X"][0],
                    "HKD": tw / LAST["HKD=X"][0], "GBP": tw * LAST["GBPUSD=X"][0], "SGD": tw / LAST["SGD=X"][0], "CAD": tw / LAST["CAD=X"][0]}
            nm = {"USD": "美元", "JPY": "日圓", "EUR": "歐元", "CNY": "人民幣", "AUD": "澳幣", "HKD": "港幣", "GBP": "英鎊", "SGD": "新加坡幣", "CAD": "加拿大幣"}
            rows = []
            for code, m in mids.items():
                r = lambda x: ("%.4f" % x)
                rows.append({"Name": nm[code], "BBoardRate": round(m * 0.997, 4), "SBoardRate": round(m * 1.003, 4), "CashBBoardRate": r(m * 0.992) if code != "SGD" else "",
                             "CashSBoardRate": r(m * 1.008) if code != "SGD" else "", "BuyIncreaseRate": r(m * 0.999), "SellDecreaseRate": r(m * 1.001) if code != "CAD" else "-",
                             "UpdateTime": "/Date(1795663520000)/", "CCY": code + "/TWD", "Key": nm[code]})
            rows[0].update({"BBoardRate": 32.94, "SBoardRate": 33.04, "CashBBoardRate": "32.69", "CashSBoardRate": "33.24", "BuyIncreaseRate": "32.971", "SellDecreaseRate": "33.009"})  # 美元用固定值，測試好對
            if os.environ.get("MOCK_ESUN_BAD") == "1":
                rows = [x for x in rows if x["CCY"] != "AUD/TWD"] + [{"Name": "澳幣", "BBoardRate": 30.0, "SBoardRate": 29.0, "CashBBoardRate": "", "CashSBoardRate": "", "BuyIncreaseRate": "", "SellDecreaseRate": "", "UpdateTime": "/Date(1795663520000)/", "CCY": "AUD/TWD"}]
            return self._send(200, json.dumps({"DiscontFlag": "T", "Rates": rows, "Time": ["00:00:00"]}, ensure_ascii=False))
        if self.path.split("?")[0] == "/overpass":  # Overpass（地圖機能，假資料）；MOCK_OVERPASS=429／403／500／remark／few 模擬限流、被拒、壞掉、逾時、筆數暴跌
            H.overpass_calls = getattr(H, "overpass_calls", 0) + 1
            mode = os.environ.get("MOCK_OVERPASS", "")
            if mode in ("429", "403", "500"):
                return self._send(int(mode), "{}")
            if mode == "remark":
                return self._send(200, json.dumps({"elements": [], "remark": "runtime error: Query timed out in \"query\" at line 1 after 90 seconds."}))
            return self._send(200, json.dumps({"elements": overpass_elements(urllib.parse.parse_qs(body).get("data", [""])[0], few=(mode == "few"))}))
        if self.path.split("?")[0] == "/ai":
            if os.environ.get("MOCK_AI_FAIL") == "1" or self.headers.get("x-api-key") != "test-key":
                return self._send(401, "{}")
            H.last_ai_prompt = body
            return self._send(200, json.dumps({"content": [{"type": "text", "text": '[{"i":0,"s":"美股單日重挫，道瓊跌逾千點。"},{"i":1,"s":"新台幣走貶，美元兌台幣升破 32。"}]'}]}))
        self._send(404, "{}")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        last_date = mock_last_date()
        if u.path.startswith("/yahoo/"):
            sym = urllib.parse.unquote(u.path[len("/yahoo/"):])
            if os.environ.get("MOCK_YAHOO_DOWN") == "1":
                return self._send(500, "{}")
            if sym in os.environ.get("MOCK_FAIL", "").split(","):
                return self._send(404, json.dumps({"chart": {"result": None, "error": {"description": "Not Found"}}}))
            body = yahoo_body(sym, (q.get("range") or ["5d"])[0], last_date)
            if body is None:
                return self._send(404, json.dumps({"chart": {"result": None, "error": {"description": "No data"}}}))
            return self._send(200, json.dumps(body))
        if u.path.startswith(("/spot1/", "/spot2/")):  # 貴金屬現貨；MOCK_SPOT_DOWN=1 主來源壞、=2 兩個都壞、MOCK_SPOT_ODD=1 價格離譜
            first, code, now = u.path.startswith("/spot1/"), u.path.split("/")[2], datetime.now(timezone.utc)
            if os.environ.get("MOCK_SPOT_DOWN") == "2" or (first and os.environ.get("MOCK_SPOT_DOWN") == "1"):
                return self._send(404, "{}")
            px = SPOT[code] * (2 if os.environ.get("MOCK_SPOT_ODD") else 1)
            if first:
                return self._send(200, json.dumps({"price": px, "updatedAt": now.isoformat(timespec="seconds").replace("+00:00", "Z")}))
            return self._send(200, json.dumps([{"spreadProfilePrices": [{"bid": px - 1, "ask": px + 1}], "ts": now.timestamp() * 1000}]))
        if u.path == "/twse":  # 三大法人買賣金額統計表（BFI82U 格式）；週末與 MOCK_LAST_DATE 之後沒有資料
            day = (q.get("dayDate") or [""])[0]
            try:
                d = date(int(day[:4]), int(day[4:6]), int(day[6:]))
            except ValueError:
                return self._send(200, json.dumps({"stat": "查詢日期格式錯誤"}))
            if os.environ.get("MOCK_TWSE_DOWN") == "1":
                return self._send(500, "{}")
            if d.weekday() >= 5 or d > last_date:
                return self._send(200, json.dumps({"stat": "很抱歉，沒有符合條件的資料!"}))
            return self._send(200, json.dumps(twse_body(d)))
        if u.path == "/taifex":
            return self._send(200, json.dumps(taifex_rows(last_date)))
        if u.path == "/addr/meta":  # 桃園市門牌位置坐標的 dataset API（兩期，取新的）；MOCK_ADDR_DOWN=1 回 500
            if os.environ.get("MOCK_ADDR_DOWN"):
                return self._send(500, "{}")
            base = "http://127.0.0.1:%d" % self.server.server_address[1]
            dist = [{"resourceDescription": "桃園市門牌位置坐標資料(115年9月)", "resourceDownloadUrl": base + "/addr/old"},
                    {"resourceDescription": "桃園市門牌位置坐標資料(115年10月)", "resourceDownloadUrl": base + "/addr/csv"}]
            return self._send(200, json.dumps({"result": {"distribution": dist}}, ensure_ascii=False))
        if u.path == "/food/tour":   # 觀光餐飲（MOCK_FOOD_DOWN=tour 回 500）
            if os.environ.get("MOCK_FOOD_DOWN") in ("tour", "all"):
                return self._send(500, b"down", "text/plain")
            return self._send(200, food_tour_zip(), "application/zip")
        if u.path == "/food/fda":    # 食品業者登錄（MOCK_FOOD_DOWN=fda 回 500）
            if os.environ.get("MOCK_FOOD_DOWN") in ("fda", "all"):
                return self._send(500, b"down", "text/plain")
            return self._send(200, food_fda_zip(), "application/zip")
        if u.path == "/parking":   # 桃園市停車率（路外、路邊）假資料；MOCK_PARKING_DOWN=1 回 500
            if os.environ.get("MOCK_PARKING_DOWN"):
                return self._send(500, b"down", "text/plain")
            rows = ["類別,地區,場域名稱,經度,緯度,總車位數,剩餘車位數"]
            for i in range(60):   # parking.refresh 少於 50 筆當異常
                rows.append("路外停車,桃園區,測試停車場%d(桃交),%.5f,%.5f,%d,%d" % (i, 121.30 + i * 0.001, 24.99, 50 + i, i))
            rows.append("路邊停車,桃園區,中山路(機車),121.3020,24.9940,40,3")
            return self._send(200, ("\n".join(rows) + "\n").encode("utf-8-sig"), "text/csv; charset=utf-8")
        if u.path == "/addr/csv":
            return self._send(200, addr_csv().encode("utf-8-sig"), "text/csv; charset=utf-8")
        if u.path.startswith("/fnp/"):  # 國有財產署（假資料）；MOCK_FNP_DOWN=1 回 500
            if os.environ.get("MOCK_FNP_DOWN"):
                return self._send(500, b"down", "text/plain")
            from test_fnp import RAW
            return self._send(200, json.dumps(RAW[u.path[5:]], ensure_ascii=False).encode("utf-8"))
        if u.path == "/weather":  # 天氣預報（Open-Meteo 格式，假資料）；地點幾個就回幾筆；MOCK_WEATHER_DOWN=1 回 500
            if os.environ.get("MOCK_WEATHER_DOWN"):
                return self._send(500, b"down", "text/plain")
            n = len((q.get("latitude") or [""])[0].split(","))
            days = int((q.get("forecast_days") or ["7"])[0])
            dates = ["2026-12-%02d" % (13 + i) for i in range(days)]
            one = {"daily": {"time": dates, "weather_code": [61] * days, "temperature_2m_max": [20.0] * days, "temperature_2m_min": [15.0] * days,
                             "precipitation_probability_max": [80] * days, "precipitation_sum": [2.0] * days, "wind_speed_10m_max": [12.0] * days,
                             "apparent_temperature_max": [21.5] * days, "apparent_temperature_min": [14.2] * days, "uv_index_max": [6.4] * days,
                             "precipitation_hours": [5.0] * days, "wind_gusts_10m_max": [40.3] * days, "wind_direction_10m_dominant": [60] * days,
                             "sunshine_duration": [18000.0] * days, "relative_humidity_2m_mean": [85] * days},
                   "hourly": {"time": ["%sT%02d:00" % (d, h) for d in dates for h in range(24)], "precipitation_probability": [h * 3 for d in dates for h in range(24)]}}
            return self._send(200, json.dumps([one] * n if n > 1 else one))
        if u.path == "/air":  # 空氣品質（Open-Meteo 格式，假資料）：最後一天只有 9 小時；MOCK_AIR_DOWN=1 回 500
            if os.environ.get("MOCK_AIR_DOWN"):
                return self._send(500, b"down", "text/plain")
            n = len((q.get("latitude") or [""])[0].split(","))
            days = int((q.get("forecast_days") or ["7"])[0])
            hrs = ["2026-12-%02dT%02d:00" % (13 + i, h) for i in range(days) for h in range(24)]
            val = lambda v: [v if i < len(hrs) - 15 else None for i in range(len(hrs))]
            one = {"hourly": {"time": hrs, "pm2_5": val(35.0), "pm10": val(60.0)}}
            return self._send(200, json.dumps([one] * n if n > 1 else one))
        if u.path.startswith("/broker/"):  # 不動產經紀業名冊（假資料，全部虛構）；MOCK_BROKER_DOWN=1 回 500
            if os.environ.get("MOCK_BROKER_DOWN"):
                return self._send(500, b"down", "text/plain")
            return self._send(200, broker_csv(u.path.rsplit("/", 1)[1]).encode("utf-8-sig"), "text/csv; charset=utf-8")
        if u.path == "/fred":
            c = fred_csv((q.get("id") or [""])[0], (q.get("cosd") or [""])[0])
            return self._send(404, "not found") if c is None else self._send(200, c, "text/csv")
        if u.path == "/fund/tlife":
            if os.environ.get("MOCK_FUND_FAIL") in ("1", "tlife"):
                return self._send(500, "{}")
            import fund_fixtures as ff
            rows = ff.rows(1, date="2026/11/06", co="tlife")
            if os.environ.get("MOCK_FUND_DROP"):
                rows = rows[int(os.environ["MOCK_FUND_DROP"]):]
            body = json.dumps({"ResultSet": {"ExpireTime": "x", "DataLength": len(rows), "Result": rows}}, ensure_ascii=False)
            return self._send(200, body.encode("cp950", errors="replace"), "application/json; charset=big5")
        if u.path == "/fund/nanshan":
            if os.environ.get("MOCK_FUND_FAIL") in ("1", "nanshan"):
                return self._send(500, "{}")
            import fund_fixtures as ff
            part = ff.split_nanshan(ff.rows(2, per_seed=2, co="nanshan", with_extra=True))[int((q.get("m") or ["0"])[0])]
            return self._send(200, json.dumps({"ResultSet": {"ExpireTime": "x", "DataLength": len(part), "Result": part}}, ensure_ascii=False))
        if u.path.startswith("/nav/"):  # 南山歷史淨值；MOCK_NAV_FAIL=1 回 500；代碼 NS001 沒有資料（官網回一個 \\x00）
            if os.environ.get("MOCK_NAV_FAIL"):
                return self._send(500, "down")
            from datetime import date as _d, timedelta as _t
            end, a = _d.fromisoformat(q["d"][0]), q["a"][0]
            if a == "NS001":
                return self._send(200, b"\x00", "text/html")
            ds = [d for d in (end - _t(days=k) for k in range(365, -1, -1)) if d.weekday() < 5]
            body = ",".join(d.strftime("%Y%m%d") for d in ds) + " " + ",".join("%.4f" % (10 + i * 0.01) for i in range(len(ds))) + " <!--x-->"
            return self._send(200, body, "text/html")
        if u.path == "/news":
            if os.environ.get("MOCK_NEWS_FAIL") == "1":
                return self._send(503, "down")
            qq = (q.get("q") or [""])[0]
            from email.utils import format_datetime
            from datetime import datetime as _dt, timezone as _tz, timedelta as _td
            when = lambda i: format_datetime(_dt.now(_tz.utc) - _td(hours=i))
            base = qq.split(" when")[0]
            items = "".join("<item><title>%s 新聞%d - 測試報</title><link>https://news.example/%s/%d</link><pubDate>%s</pubDate><source url=\"https://x\">測試報</source></item>" % (base, i, abs(hash(base)) % 99999, i, when(i)) for i in range(1, 5))
            if os.environ.get("MOCK_NEWS_BIG") == "1":  # 新聞頁測試：同一事件多家報導＋一般新聞
                items += ("<item><title>美股大跌 道瓊重挫千點 - 中央社</title><link>https://cna.example/1</link><pubDate>%s</pubDate><source url=\"https://c\">中央社</source></item>" % when(2) +
                          "<item><title>美股重挫 道瓊暴跌千點 恐慌升溫 - 經濟日報</title><link>https://udn.example/1</link><pubDate>%s</pubDate><source url=\"https://u\">經濟日報</source></item>" % when(3) +
                          "<item><title>美股收盤 道瓊大跌 費半崩 - 自由時報</title><link>https://ltn.example/1</link><pubDate>%s</pubDate><source url=\"https://l\">自由時報</source></item>" % when(4) +
                          "<item><title>新台幣貶值 美元匯率升破32 - 鉅亨網</title><link>https://cnyes.example/1</link><pubDate>%s</pubDate><source url=\"https://n\">鉅亨網</source></item>" % when(5))
            return self._send(200, '<?xml version="1.0" encoding="UTF-8"?><rss><channel>%s</channel></rss>' % items, "application/rss+xml")
        if u.path == "/kalshi":
            if "1" in (os.environ.get("MOCK_KALSHI_FAIL"), os.environ.get("MOCK_POLY_FAIL")):  # MOCK_POLY_FAIL＝兩個預測市場都壞
                return self._send(503, "down")
            return self._send(200, json.dumps(kalshi_markets()))
        if u.path == "/poly":
            if os.environ.get("MOCK_POLY_FAIL") == "1":
                return self._send(503, "down")
            return self._send(200, json.dumps(poly_events()))
        if u.path == "/ndc/meta":
            if os.environ.get("MOCK_NDC_FAIL") == "1":
                return self._send(500, "{}")
            base = "http://%s" % self.headers.get("Host")
            return self._send(200, json.dumps({"success": True, "result": {"distribution": [{"format": "JSON", "resourceDownloadUrl": base + "/nope"}, {"format": "CSV", "resourceDownloadUrl": base + "/ndc/csv"}]}}))
        if u.path == "/ndc/csv":
            return self._send(200, ndc_csv(), "text/csv; charset=utf-8")
        if u.path == "/ndc/zip":  # 真實的下載連結是 ZIP：manifest.csv ＋ 資料檔（big5 編碼）
            import io, zipfile
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("manifest.csv", "file,desc\nndc.csv,景氣指標\n")
                z.writestr("ndc.csv", ndc_csv().decode("utf-8-sig").encode("cp950", errors="replace"))
            return self._send(200, buf.getvalue(), "application/zip")
        if u.path == "/cal/this":
            return self._send(200, json.dumps(calendar_json()))
        return self._send(404, "not found")


def overpass_elements(query, few=False):
    """依查詢框產生假 POI（全部虛構）：格內 25 個有名稱的點＋1 個 way（中心點）＋1 個沒名稱＋1 個重複＋1 個落在鄰格。"""
    m = re.search(r"\(([-\d.]+),([-\d.]+),([-\d.]+),([-\d.]+)\)", query)
    s, w, n, e = (float(x) for x in m.groups())
    kinds = [("amenity", "restaurant"), ("shop", "convenience"), ("highway", "bus_stop"), ("amenity", "clinic"), ("leisure", "park"), ("amenity", "bank")]
    els = [{"type": "node", "id": i + 1, "lat": s + (n - s) * (i + 1) / 30, "lon": w + (e - w) * (i + 1) / 30,
            "tags": {kinds[i % 6][0]: kinds[i % 6][1], "name": "測試點%d" % i}} for i in range(1 if few else 25)]
    if few:
        return els
    els.append({"type": "way", "id": 900, "center": {"lat": (s + n) / 2, "lon": (w + e) / 2}, "tags": {"shop": "supermarket", "name:zh": "測試超市", "name": "Test"}})
    els.append({"type": "node", "id": 901, "lat": s + 0.001, "lon": w + 0.001, "tags": {"amenity": "cafe"}})
    els.append(dict(els[0]))
    els.append({"type": "node", "id": 902, "lat": n + 0.001, "lon": w + 0.001, "tags": {"amenity": "school", "name": "鄰格學校"}})
    return els


def start(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def broker_csv(kind, n=320):
    """虛構的經紀業名冊：n 家桃園業者，第 0 家加盟住商、第 1 家座標壞掉；分處所 2 筆（1 筆外縣市總公司）。"""
    import csv as _csv, io as _io
    buf = _io.StringIO()
    if kind == "ty":
        w = _csv.writer(buf)
        w.writerow(["省市縣市名稱", "鄉鎮市區名稱", "登錄號碼", "經紀業名稱", "經紀業地址", "電話", "執業項目_代銷", "執業項目_仲介", "執業狀態", "許可狀態", "TWD97-X坐標", "TWD97-Y坐標"])
        for i in range(n):
            w.writerow(["桃園市", ("桃園區", "中壢區")[i % 2], "M%04d" % i, "測試%03d不動產有限公司" % i, "桃園市桃園區測試路%d號" % i, "03-000 %04d" % i,
                        "N", "Y", "執業中", "許可有效", "" if i == 1 else "282011.822", "x" if i == 1 else "2765767.49"])
    elif kind == "moi":
        w = _csv.writer(buf)
        w.writerow(["Name_of_Broking_Agency", "location", "organizational_type", "BusinessAdministrationNumber", "Franchising_Name_of_franchising_company",
                    "businessitems_real_estate_broking", "businessitems_rea1_estate_selling"])
        w.writerow(["測試000不動產有限公司", "桃園市桃園區測試路0號", "公司", "00000000", "住商實業股份有限公司(住商不動產)", "Y", "N"])
        w.writerow(["信義房屋股份有限公司", "臺北市信義區測試路1號", "公司", "11111111", "", "Y", "N"])
        w.writerow(["測試002不動產有限公司", "新北市鶯歌區測試路9號", "公司", "22222222", "", "Y", "N"])   # 登記在外縣市，同一家
        w.writerow(["測試003不動產有限公司", "桃園市桃園區別條路8號", "公司", "55555555", "", "Y", "N"])   # 兩邊地址不同
        w.writerow(["只有備查廣告有限公司", "桃園市中壢區測試路10號", "公司", "33333333", "", "N", "Y"])
        w.writerow(["改名後不動產有限公司", "桃園市桃園區測試路5號", "公司", "44444444", "", "Y", "N"])     # 和名冊第 5 家同地址
    else:
        w = _csv.writer(buf)
        w.writerow(["Name_of_Broking_Agency", "City_of_Location", "CountyCode_Location", "Name_of_Branches", "Date_of_ Establishment", "Location", "Create_Year_And_Month"])
        w.writerow(["信義房屋股份有限公司", "桃園市", "68000", "測試店", "20200101", "桃園市中壢區測試路2號", "113-01"])
        w.writerow(["信義房屋股份有限公司", "臺北市", "63000", "台北店", "20200101", "臺北市信義區測試路3號", "113-01"])
    return buf.getvalue()


def addr_csv():
    """虛構的門牌坐標：中壢區測試路 2、2之1（二樓）、10 號，與測試路 8 巷 3 號"""
    head = "省市縣市代碼,鄉鎮市區代碼,村里,鄰,街路段,地區,巷,弄,號,橫座標,縱座標\n"
    rows = ["68,6800200,測試里,001,測試路,,,,２號,268000.000,2760000.000",
            "68,6800200,測試里,001,測試路,,,,２之１號二樓,268010.000,2760010.000",
            "68,6800200,測試里,001,測試路,,,,１０號,268100.000,2760100.000",
            "68,6800200,測試里,001,測試路,,８巷,,３號,268050.000,2760300.000",
            "68,6800200,測試里,002,測試街,,,,１號,268120.000,2760150.000"]
    return head + "\n".join(rows) + "\n"


def food_tour_zip():
    """虛構的觀光餐飲（觀光資料標準 v2 的形狀）：桃園 1 家（中壢測試路 2 號附近）、台北 1 家（不收）、沒座標 1 家（不收）"""
    import zipfile
    items = [{"RestaurantName": "觀光測試餐廳", "PositionLat": 24.94775, "PositionLon": 121.17826, "PostalAddress": {"City": "桃園市", "Town": "中壢區", "StreetAddress": "測試路2號"}},
             {"RestaurantName": "台北測試餐廳", "PositionLat": 25.04, "PositionLon": 121.5, "PostalAddress": {"City": "臺北市", "StreetAddress": "某路1號"}},
             {"RestaurantName": "沒座標餐廳", "PositionLat": None, "PositionLon": None, "PostalAddress": {"City": "桃園市"}}]
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("RestaurantList.json", json.dumps({"Restaurants": items}, ensure_ascii=False))
    return b.getvalue()


def food_fda_zip():
    """虛構的食品業者登錄（餐飲場所）：門牌比對得到 2 家（小吃、咖啡）、和觀光餐飲同一家 1 家、超商總公司（排除）、
    路段才比對得到（不收）、販售場所（不收）、新北市（不收）、同名同址重複 1 筆"""
    import zipfile
    rows = [["公司或商業登記名稱", "公司統一編號", "業者地址", "食品業者登錄字號", "登錄項目"],
            ["測試小吃店", "", "桃園市中壢區測試路10號", "H-1", "餐飲場所"],
            ["測試小吃店", "", "桃園市中壢區測試路10號", "H-1b", "餐飲場所"],
            ["好喝咖啡有限公司", "", "桃園市中壢區測試街1號", "H-2", "餐飲場所"],
            ["觀光測試餐廳股份有限公司", "", "桃園市中壢區測試路2號", "H-3", "餐飲場所"],
            ["統一超商股份有限公司", "", "桃園市中壢區測試路2號", "H-4", "餐飲場所"],
            ["路段小吃", "", "桃園市中壢區測試路999號", "H-5", "餐飲場所"],
            ["測試商行", "", "桃園市中壢區測試路10號", "H-6", "販售場所"],
            ["新北小吃", "", "新北市板橋區某路1號", "H-7", "餐飲場所"]]
    t = io.StringIO()
    csv.writer(t).writerows(rows)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("97_2.csv", t.getvalue().encode("utf-8-sig"))
    return b.getvalue()


def env_for(srv):
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    return {"ECO_URL_SPOT_GOLDAPI": base + "/spot1", "ECO_URL_SPOT_SWISSQUOTE": base + "/spot2", "ECO_URL_YAHOO": base + "/yahoo", "ECO_URL_FRED": base + "/fred", "ECO_URL_CALENDAR": base + "/cal/this",
            "ECO_URL_CALENDAR_NEXT": base + "/cal/next", "ECO_URL_NDC_META": base + "/ndc/meta", "ECO_URL_NEWS": base + "/news", "ECO_URL_KALSHI": base + "/kalshi", "ECO_URL_POLYMARKET": base + "/poly", "ECO_URL_AI": base + "/ai",
            "ECO_URL_FUND_TLIFE": base + "/fund/tlife", "ECO_URL_TWSE_INST": base + "/twse", "ECO_URL_ESUN_FX": base + "/esun", "ECO_URL_TAIFEX_FUT": base + "/taifex", "ECO_URL_FUND_NANSHAN": base + "/fund/nanshan", "ECO_URL_NAV_NANSHAN": base + "/nav/", "ECO_URL_NAV_TLIFE": base + "/nav/",
            "ECO_URL_ADDR_META": base + "/addr/meta",
            "ECO_URL_BROKER_TY": base + "/broker/ty", "ECO_URL_BROKER_MOI": base + "/broker/moi", "ECO_URL_BROKER_BRANCH": base + "/broker/branch",
            "ECO_URL_WEATHER": base + "/weather", "ECO_URL_AIR": base + "/air", "ECO_URL_FNP_SALE": base + "/fnp/FNP_SALE", "ECO_URL_FNP_PLAN": base + "/fnp/FNP_PLAN",
            "ECO_URL_FNP_LEFT": base + "/fnp/FNP_LEFT", "ECO_URL_OVERPASS": base + "/overpass", "ECO_POI_INTERVAL": "0",
            "ECO_URL_FOOD_TOUR": base + "/food/tour", "ECO_URL_FOOD_FDA": base + "/food/fda", "ECO_URL_PARKING_TY": base + "/parking"}


if __name__ == "__main__":
    s = start(8765)
    print("mock on", s.server_address)
    threading.Event().wait()
