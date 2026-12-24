# -*- coding: utf-8 -*-
"""國有財產署 標售不動產（給 CRM 案源管理；2026-12-24 新增）→ data/site/fnp.json／.js

來源：財政部國有財產署開放資料（政府資料開放授權條款－第1版），免金鑰，JSON 一次給全國：
  9655 標售不動產（data.gov.tw 9655）、13145 預告標售（13145）、9659 未標脫土地（9659）。
輸出 items（只留 config/fnp.json 的縣市；同一標的多筆地號、建號合成一筆）：
  id、kind（標售／預告標售／未標脫）、city、district、mark（地號／建號／門牌，多筆用「、」）、addr（段名或路名）、use 使用分區、
  land_ping／build_ping 坪數（原始資料是平方公尺，×0.3025）、price_wan 公告底價（萬；只有標售有）、deposit_wan 保證金、
  batch（年、批、標號）、bid_date 開標日、post_date、url 公告 PDF、share 權利範圍、value_m2 公告現值（元/㎡；只有未標脫有）、note。
注意：預告標售是「之後可能標售」的清單，沒有底價和日期，很多是幾年前就列的；未標脫只有公告現值，不是售價。
失敗時呼叫端保留上一版檔案（updated 不變）。
"""
import hashlib
import json
import re

from .common import SourceError, http_get, url

PING = 0.3025
MAX_NOTE = 160
SETS = {"FNP_SALE": "標售", "FNP_PLAN": "預告標售", "FNP_LEFT": "未標脫"}
NAME = {"FNP_SALE": "標售不動產", "FNP_PLAN": "預告標售不動產", "FNP_LEFT": "未標脫土地"}
NEED = {"FNP_SALE": {"name", "year", "batch-no", "number", "mark", "area", "base-price", "bid-date"},
        "FNP_PLAN": {"name", "mark", "area", "use"}, "FNP_LEFT": {"name", "address", "area-sub", "bid-no", "bid-date"}}


def load_cfg(doc):
    d = doc or {}
    return {"enabled": d.get("enabled", True), "cities": [c.replace("台", "臺") for c in d.get("cities") or []]}


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _date(v):
    """2027-01-13 或民國 115-12-17 → 西元 YYYY-MM-DD"""
    m = re.match(r"(\d{3,4})-(\d{1,2})-(\d{1,2})$", str(v or "").strip())
    if not m:
        return None
    y = int(m.group(1))
    return "%04d-%02d-%02d" % (y + 1911 if y < 1911 else y, int(m.group(2)), int(m.group(3)))


def _place(mark, cities):
    """「桃園市大溪區信義段0173-0000地號」→ (桃園市, 大溪區, 信義段)；看不出縣市或區回 None"""
    s = re.sub(r"\s+", "", str(mark or "")).replace("台", "臺")
    m = re.match(r"(%s)([一-龥]{1,3}區)(.*)$" % "|".join(map(re.escape, cities)), s)
    if not m:
        return None
    a = re.match(r"(.+?(?:路|街|大道)(?:[一二三四五六七八九十]段)?(?:\d+巷)?|[一-龥]+段(?:[一-龥]{1,4}小段)?)", m.group(3))
    return m.group(1), m.group(2), a.group(1) if a else ""


def _note(v):
    t = re.sub(r"\s+", " ", re.sub(r"<br\s*/?>", " ", str(v or ""))).strip()
    return t[:MAX_NOTE] + ("…" if len(t) > MAX_NOTE else "")


def _key(prefix, text):
    return prefix + hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def fetch():
    out = {}
    for name in SETS:
        rows = json.loads(http_get(url(name), timeout=60).decode("utf-8-sig"))
        if not isinstance(rows, list):
            raise SourceError("國產署 %s 格式不對" % NAME[name])
        rows = [r for r in rows if isinstance(r, dict) and r.get("name") != "NoData"]  # 沒有案件時給一筆 name=NoData
        if rows and not NEED[name] <= set(rows[0]):
            raise SourceError("國產署 %s 欄位變了：少 %s" % (NAME[name], "、".join(sorted(NEED[name] - set(rows[0])))))
        out[name] = rows
    return out


def _add(it, mark, m2, use):
    """同一標的再加一筆地號／建號"""
    if mark and mark not in it["_marks"]:
        it["_marks"].append(mark)
    if m2:
        k = "land_ping" if "地號" in mark else "build_ping"
        it[k] = it.get(k, 0) + m2 * PING
    if use and use not in it["_uses"]:
        it["_uses"].append(use)


def build(cfg, raw, now):
    items, skipped = {}, 0

    def item(key, kind, place, **kw):
        if key not in items:
            items[key] = dict({"id": key, "kind": kind, "city": place[0], "district": place[1], "addr": place[2], "_marks": [], "_uses": []},
                              **{k: v for k, v in kw.items() if v not in (None, "")})
        return items[key]

    def where(mark):
        nonlocal skipped
        p = _place(mark, cfg["cities"])
        if not p and any(c[:2] in str(mark) for c in cfg["cities"]):
            skipped += 1  # 有寫縣市但看不出行政區（門牌沒寫區）
        return p

    for r in raw["FNP_SALE"]:
        p = where(r["mark"])
        if not p or str(r.get("stop") or "0") != "0":  # stop=1：已停止標售
            continue
        batch = "%s年第%s批第%s標" % (r["year"], r["batch-no"], r["number"])
        base, dep = _num(r["base-price"]), _num(r.get("earnest"))
        it = item("S-%s-%s-%s-%s" % (r["year"], r["batch-no"], _key("", r["name"])[:4], r["number"]), "標售", p, batch="%s %s" % (r["name"], batch), bid_date=_date(r["bid-date"]),
                  post_date=_date(r.get("post-date")), price_wan=round(base / 1e4, 1) if base else None, deposit_wan=round(dep / 1e4, 1) if dep else None,
                  url="%s#%s" % (r["bulletin-url"], "標號" + str(r["number"])) if str(r.get("bulletin-url") or "").startswith("https://") else None, note=_note(r.get("memo")))
        _add(it, r["mark"], _num(r["area"]), r.get("use"))
    for r in raw["FNP_LEFT"]:
        p = where(r["address"])
        if not p:
            continue
        a, b = _num(r.get("rate1")), _num(r.get("rate2"))
        it = item(_key("L-", r["bid-no"] + r["name"] + r["bid-date"]), "未標脫", p, batch=r["bid-no"], bid_date=_date(r["bid-date"]),
                  share="%d/%d" % (a, b) if a and b and a != b else None, value_m2=int(_num(r.get("pprc-total")) or 0) or None)
        _add(it, r["address"], _num(r["area-sub"]), r.get("purp"))
    for r in raw["FNP_PLAN"]:
        p = where(r["mark"])
        if p:
            it = item(_key("P-", r["mark"]), "預告標售", p, note=_note(r.get("memo")))
            if not it["_marks"]:
                _add(it, r["mark"], _num(r["area"]), r.get("use"))
    out = []
    for it in items.values():
        marks, uses = it.pop("_marks"), it.pop("_uses")
        it["mark"] = "、".join(marks[:6]) + ("…等 %d 筆" % len(marks) if len(marks) > 6 else "")
        it["use"] = "、".join(uses)[:80]
        for k in ("land_ping", "build_ping"):
            if k in it:
                it[k] = round(it[k], 2)
        out.append({k: v for k, v in it.items() if v not in (None, "")})
    out.sort(key=lambda x: (list(SETS.values()).index(x["kind"]), x.get("bid_date") or "", x["city"], x["district"], x["id"]))
    return {
        "updated": now.isoformat(timespec="seconds"),
        "cities": cfg["cities"],
        "source": {"name": "財政部國有財產署", "license": "政府資料開放授權條款－第1版",
                   "urls": ["https://data.gov.tw/dataset/9655", "https://data.gov.tw/dataset/13145", "https://data.gov.tw/dataset/9659"],
                   "note": "標售條件、點交與權利範圍以國產署公告為準；預告標售沒有底價與日期；未標脫只有公告現值"},
        "counts": {k: sum(x["kind"] == k for x in out) for k in SETS.values()},
        "nationwide": {SETS[k]: len(v) for k, v in raw.items()},
        "skipped_no_district": skipped,
        "items": out,
    }


def refresh(cfg, now):
    return build(cfg, fetch(), now)
