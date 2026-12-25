# -*- coding: utf-8 -*-
"""股市技術指標用的日線（概覽「股市」各組）→ data/site/stocks_ta.json。純函式，不連網。

收盤價來自 daily.csv、最高最低價來自 hl.csv（報價時 Yahoo 本來就一起回，沒有多發請求）；指標在網頁算（eco-dashboard assets/js/ta.js）。
各市場休市日不同，所以每個標的各自帶日期。盤中執行時最後一筆是盤中價，網頁會標示。
"""
GROUPS = ("us", "ai", "asia")
DAYS = 380     # 要能畫一整年的 120 日線
HL_MIN = 200   # 最高／最低價少於這個天數就補抓 2 年


def ids(cfg):
    return [s["id"] for s in cfg["symbols"] if s["group"] in GROUPS and s.get("yahoo")]


def build(cfg, daily, hl, now, status=None):
    names, items = {g["id"]: g["name"] for g in cfg["groups"]}, []
    for s in cfg["symbols"]:
        rows = (daily.get(s["id"]) or [])[-DAYS:]
        if s["group"] not in GROUPS or len(rows) < 60:
            continue
        m = hl.get(s["id"]) or {}
        # 收盤價可能落在存下的高低之外（盤中即時價比較新）：把高低撐開，KD 才不會超出 0～100
        items.append({"id": s["id"], "name": s["name"], "short": s["short"], "group": s["group"], "dec": s["dec"],
                      "time": ((status or {}).get(s["id"]) or {}).get("market_time"),
                      "dates": [d.isoformat() for d, _ in rows], "c": [round(v, 2) for _, v in rows],
                      "h": [round(max(m[d][0], v), 2) if d in m else None for d, v in rows],
                      "l": [round(min(m[d][1], v), 2) if d in m else None for d, v in rows]})
    if not items:
        return None
    return {"updated": now.isoformat(timespec="seconds"), "source": "Yahoo Finance 日線（未還原股利）",
            "groups": [{"id": g, "name": names.get(g, g)} for g in GROUPS], "items": items}
