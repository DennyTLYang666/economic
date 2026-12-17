# -*- coding: utf-8 -*-
"""驗證新資料來源（證交所三大法人、期交所夜盤）的真實格式。在有網路的地方執行：
    python -m pipeline.probe            # 或 GitHub Actions →「驗證資料來源」→ Run workflow
會印出每個來源的回應開頭（前 600 字）與解析結果；解析失敗就代表格式和程式預期不同，把輸出貼給維護者調整 chips.py。
不會寫入任何檔案。"""
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from . import bankfx, chips, ratesprob
from .common import TZ, UA, SourceError, http_get, url


def show(title, fn):
    print("=" * 8, title)
    try:
        fn()
    except SourceError as e:
        print("[失敗]", e)
    except Exception as e:  # noqa: BLE001
        print("[例外]", type(e).__name__, e)


def twse():
    d = datetime.now(TZ).date()
    for _ in range(10):  # 往回找最近一個有資料的交易日
        if d.weekday() < 5:
            u = "%s?type=day&dayDate=%s&response=json" % (url("TWSE_INST"), d.strftime("%Y%m%d"))
            raw = http_get(u)
            print("GET", u, "→", len(raw), "bytes")
            got = chips.parse_inst(raw)
            if got:
                print(raw[:600].decode("utf-8", "replace"))
                print("解析結果：", got[0], got[1])
                return
            print(d, "沒有資料（休市或尚未公布）")
        d -= timedelta(days=1)
    print("近 10 天都沒有解析出資料")


def taifex():
    raw = http_get(url("TAIFEX_FUT"))
    print("GET", url("TAIFEX_FUT"), "→", len(raw), "bytes")
    print(raw[:600].decode("utf-8", "replace"))
    n = chips.parse_night(raw)
    print("夜盤解析結果：", n if n else "沒有找到台指期盤後時段（開放資料可能不含盤後，或欄位名稱不同）")


def esun():
    raw = http_get(url("ESUN_FX"), post=True)
    print("POST", url("ESUN_FX"), "→", len(raw), "bytes")
    print(raw[:300].decode("utf-8", "replace"))
    got, when = bankfx.parse(raw)
    if when:
        print("玉山更新時間：", when)
    for code in ("USD", "JPY", "EUR"):
        print(code, got.get(code, "沒有解析到"))
    print("共解析到 %d 個幣別" % len(got), "｜", bankfx._peek(raw) if not got else "")


def polymarket():
    """利率預期的 Polymarket 查詢回 HTTP 406 時用：每個查詢各試幾種標頭，印出狀態碼、回應類型與開頭，看是哪個參數或標頭被拒。"""
    cfg = ratesprob.load_cfg(None)
    heads = [("目前程式（UA＋Accept */*）", {"User-Agent": UA, "Accept": "*/*"}),
             ("Accept application/json", {"User-Agent": UA, "Accept": "application/json"}),
             ("不帶 UA", {"Accept": "application/json"})]
    qs = list(cfg["queries"]) + ["limit=5", "slug=fed-decision-in-january"]
    for q in qs:
        u = "%s?%s" % (url("POLYMARKET"), q)
        for name, h in heads:
            try:
                with urllib.request.urlopen(urllib.request.Request(u, headers=h), timeout=25) as r:
                    raw = r.read()
                    try:
                        body = json.loads(raw)
                        n = len(body) if isinstance(body, list) else len(body.get("events") or body.get("data") or [])
                    except ValueError:
                        n = "非 JSON"
                    print("%s ｜ %s → %s，%s 筆，%s" % (q, name, r.status, n, r.headers.get("Content-Type")))
            except urllib.error.HTTPError as e:
                print("%s ｜ %s → HTTP %s，%s：%s" % (q, name, e.code, e.headers.get("Content-Type"), e.read()[:200].decode("utf-8", "replace")))
            except OSError as e:
                print("%s ｜ %s → 連線失敗：%s" % (q, name, e))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    show("證交所：三大法人買賣金額統計表（BFI82U）", twse)
    show("期交所：期貨每日交易行情（夜盤）", taifex)
    show("玉山銀行：牌告匯率（現金／即期／網銀優惠）", esun)
    show("Polymarket：FOMC 利率市場查詢（排查 HTTP 406）", polymarket)
