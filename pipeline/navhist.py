# -*- coding: utf-8 -*-
"""南山基金歷史淨值（給網頁算技術指標）→ data/site/funds_nanshan_nav.json。

來源是官網基金頁畫走勢圖用的介面，實測（2026-12-24）：
  - 境內基金（V41＝A）走 tBCDNavList，境外走 BCDNavList；查詢代碼是唯一鍵「-」前面那段，同代碼的不同級別淨值相同。
  - 最多只回最近一年（約 220–260 筆），起日往前填也一樣；所以每天累積，歷史會越來越長（最多 KEEP 個日期）。
  - 委託投資帳戶（D）、ETF（C）沒有歷史淨值，只能從每天的清單累積。
省請求：清單本來就有每檔的最新淨值與漲跌，接得上就直接接，不再逐檔抓；第一次、斷檔、或超過 RESYNC 天才重抓那一檔。
淨值沒有還原配息：官網報酬率（含息）和淨值漲幅對不起來的，記在 div，網頁要標示。
指標本身在網頁算（eco-dashboard assets/js/ta.js），這裡只提供淨值。
"""
import time
from datetime import date, timedelta

from .common import SourceError, http_get, num, url
from .funds import normalize, parse_date

KEEP = 520        # 最多保留的日期數（約 2 年）
RESYNC = 30       # 幾天重抓一次，順便修正官網事後更正的淨值
MAX_FAILS = 5     # 連續失敗幾次就停（官網可能在擋），剩下的下次再補
DIV_GAP = 0.3     # 官網今年以來報酬 − 淨值漲幅 超過幾個百分點，視為有配息
DIV_KEEP = 400    # 配息標記保留天數（每年 1 月「今年以來」歸零，還看不出差距）


def parse(raw):
    """'20251224,20251226 28.25,28.19 <!--…-->' → [(date, nav)]；沒有資料時官網回一個 \\x00。"""
    parts = raw.decode("ascii", errors="ignore").strip("\x00 \r\n").split(" ")
    if len(parts) < 2 or not parts[0][:8].isdigit():
        return []
    ds, vs = parts[0].split(","), parts[1].split(",")
    if len(ds) != len(vs):
        raise SourceError("歷史淨值格式不符（日期 %d 筆、淨值 %d 筆）" % (len(ds), len(vs)))
    out = []
    for d, v in zip(ds, vs):
        v = num(v)
        if v and v > 0:
            out.append((date(int(d[:4]), int(d[4:6]), int(d[6:8])), v))
    return sorted(out)


def fetch(base, ty, today):
    name = "tBCDNavList" if ty == "A" else "BCDNavList"
    return parse(http_get("%s%s.djbcd?a=%s&b=1&c=%s&d=%s" % (url("NAV_NANSHAN"), name, base, (today - timedelta(days=366)).isoformat(),
                                                              today.isoformat()), retries=1, timeout=20))


def unpack(doc):
    """網站檔 → {代碼: {date: nav}}"""
    ds = [date.fromisoformat(d) for d in (doc or {}).get("dates", [])]
    return {b: {d: v for d, v in zip(ds, vs) if v is not None} for b, vs in ((doc or {}).get("nav") or {}).items()}


def pack(hist):
    ds = sorted({d for h in hist.values() for d in h})[-KEEP:]
    return [d.isoformat() for d in ds], {b: [h.get(d) for d in ds] for b, h in sorted(hist.items()) if any(d in h for d in ds)}


def has_gap(h, d, nav, diff):
    """清單最新一筆（日期 d、淨值 nav、漲跌 diff）和已存的前一筆接不接得上。"""
    prev = [x for x in h if x < d]
    if not prev:
        return True
    last = max(prev)
    if (d - last).days > 7:  # 7 天：讓得過一般連假；農曆年會多抓一次，無妨
        return True
    return diff is not None and abs((nav - diff) - h[last]) > max(0.011, h[last] * 0.0006)


def div_gap(h, ytd):
    """官網今年以來報酬（含息）− 淨值漲幅。報酬率的基準日沒公布，取最近 4 筆中最接近的一筆；算不出來回 None。"""
    if ytd is None or not h:
        return None
    ds = sorted(h)
    base = [d for d in ds if d.year == ds[-1].year - 1]
    if not base:
        return None
    b = h[base[-1]]
    return min((ytd - (h[d] / b - 1) * 100 for d in ds[-4:] if d.year == ds[-1].year), key=abs)


def update(old, rows, today, now, pause=0.25, on_item=None):
    """old＝上一版網站檔或 None；rows＝南山清單原始列。回傳 (doc, 說明, 警告)。"""
    hist, sync, div = unpack(old), dict((old or {}).get("sync") or {}), dict((old or {}).get("div") or {})
    funds = {}
    for r in rows:
        if r.get("V40"):
            f = normalize(r, "nanshan")
            f["diff"] = num(r.get("V19"))
            funds.setdefault(f["b"], f)
    fetched = failed = streak = 0
    first_err = None
    for i, (b, f) in enumerate(sorted(funds.items()), 1):
        if on_item:
            on_item(i, b)
        h, d = hist.setdefault(b, {}), parse_date(f["dt"])
        fresh = bool(d and f["nav"] and today - timedelta(days=60) <= d <= today)
        synced = sync.get(b)
        need = not synced or (today - date.fromisoformat(synced)).days >= RESYNC
        # 官網沒有歷史的（委託帳戶）不看斷檔，否則每次都會白抓
        if not need and fresh and d not in h and len(h) >= 60:
            need = has_gap(h, d, f["nav"], f["diff"])
        if need and streak < MAX_FAILS:
            try:
                h.update(fetch(b, f["ty"], today))
                sync[b] = today.isoformat()
                fetched, streak = fetched + 1, 0
            except (SourceError, ValueError) as e:
                failed, streak, first_err = failed + 1, streak + 1, first_err or str(e)[:120]
            time.sleep(pause)
        if fresh:
            h[d] = f["nav"]
        g = div_gap(h, f["ytd"])
        if g is not None and g > DIV_GAP:
            div[b] = today.isoformat()
    for b in [b for b in hist if b not in funds]:  # 已下架
        hist.pop(b), sync.pop(b, None)
    div = {b: x for b, x in div.items() if b in funds and (today - date.fromisoformat(x)).days <= DIV_KEEP}
    if not any(hist.values()):
        raise SourceError("沒有任何歷史淨值")
    dates, nav = pack(hist)
    doc = {"updated": now.isoformat(timespec="seconds"), "source": "南山人壽投資型商品網站（基金淨值）", "dates": dates, "nav": nav, "div": div, "sync": sync}
    warn = ["南山歷史淨值：%d 檔這次沒抓到，下次再補（%s）" % (failed, first_err)] if failed else []
    return doc, "%d 檔、重抓 %d" % (len(nav), fetched), warn
