# -*- coding: utf-8 -*-
"""不動產經紀業名冊（桃園市）→ data/site/re_brokers.json，給 CRM 的「同業」資料。

來源（政府資料開放平臺，政府資料開放授權條款-第1版，免費）：
  26477  桃園市合法不動產經紀業業者名冊：名稱、營業地址、電話、執業項目、狀態、TWD97 座標
  25114  內政部 不動產經紀業備查資料：統一編號、組織型態、加盟總部（品牌）、總公司地址
  127644 內政部 不動產經紀業設立分處所資料：直營連鎖在桃園的分店（店名、地址；沒有電話）
  157689 桃園市門牌位置坐標資料：分處所只有地址，用門牌比對補座標（見 pipeline/addrgeo.py；失敗只是沒座標，不影響名冊）

名冊把罕用字存成「?」（喆禮 → ?禮），有的電話掉了開頭的 0：repair() 修好再輸出，對照表在 config/broker_names.json。
內政部備查在桃園、市府名冊卻沒列的業者（多半是新許可）另放 permitted：有許可不等於已開業，沒有電話與登錄號碼。
只輸出公司層級的公開營業資料；負責人姓名不輸出。
名冊一個月才變動幾筆，日更時超過 REFRESH_DAYS 天才重抓；抓不到就保留上一版（加值資料，不讓整體失敗）。
"""
import csv
import html
import io
import json
import re
from collections import Counter
from pathlib import Path

from . import addrgeo
from .addrgeo import twd97_to_wgs84
from .common import SourceError, http_get, url

REFRESH_DAYS = 7
NAMES = Path(__file__).resolve().parent.parent / "config" / "broker_names.json"
CITY = "桃園市"
PERMIT_ONLY = "內政部備查有許可（市府執業名冊未列）"
MIN_BROKERS = 300  # 桃園約 1,100 家；少於這個數字視為來源異常，不更新
LICENSE = "政府資料開放授權條款-第1版"
DATASETS = (
    ("BROKER_TY", "26477", "桃園市合法不動產經紀業業者名冊"),
    ("BROKER_MOI", "25114", "內政部不動產經紀業備查資料"),
    ("BROKER_BRANCH", "127644", "內政部不動產經紀業設立分處所資料"),
)
NEED = {
    "BROKER_TY": ("經紀業名稱", "經紀業地址", "電話", "登錄號碼", "鄉鎮市區名稱", "執業狀態", "TWD97-X坐標", "TWD97-Y坐標"),
    "BROKER_MOI": ("Name_of_Broking_Agency", "location", "BusinessAdministrationNumber", "Franchising_Name_of_franchising_company"),
    "BROKER_BRANCH": ("Name_of_Broking_Agency", "City_of_Location", "Name_of_Branches", "Location"),
}
# 公司名稱本身就是品牌的直營連鎖（分處所資料用）
DIRECT = ("永慶房屋", "信義房屋", "台灣房屋", "住商不動產", "東森房屋", "中信房屋", "太平洋房屋", "有巢氏房屋", "21世紀不動產", "二十一世紀不動產",
          "大家房屋", "台慶不動產", "全國不動產")
ALIAS = {"二十一世紀不動產股份有限公司": "21世紀不動產", "中信房屋仲介股份有限公司": "中信房屋", "太平洋房屋仲介股份有限公司": "太平洋房屋",
         "台慶國際股份有限公司": "台慶不動產", "全國不動產經紀股份有限公司": "全國不動產", "二十一世紀不動產": "21世紀不動產"}




def brand_of(franchise, name):
    """(品牌, 型態, 加盟總部原文)；認不出來回 (None, None, None)。
    加盟：總部欄括號內是品牌（住商實業股份有限公司(住商不動產) → 住商不動產）。直營：公司名本身含品牌（信義房屋股份有限公司）。"""
    f = (franchise or "").strip()
    if f:
        m = re.search(r"[（(]([^）)]+)[）)]", f)
        inner = m.group(1).strip() if m else ""
        if inner.startswith("原"):  # 東森京瑑股份有限公司(原東森房屋股份有限公司)
            inner = re.sub(r"^原|股份有限公司|有限公司", "", inner)
        brand = inner or ALIAS.get(f) or re.sub(r"(仲介)?(經紀)?(股份)?有限公司$", "", f)
        return ALIAS.get(brand, brand), "加盟", f
    for b in DIRECT:
        if b in (name or ""):
            return ALIAS.get(b, b), "直營", None
    return None, None, None


def _s(v):
    v = re.sub(r"\s+", " ", (v or "")).strip()
    return v or None


def _area(addr):
    """地址開頭的（縣市, 行政區）；看不出來回 None"""
    m = re.match(r"\s*([^\d\s]{2}[市縣])([^\d\s]{1,3}?[區鄉鎮市])?", (addr or "").replace("台", "臺"))
    return (m.group(1), m.group(2)) if m else (None, None)


def _items(broke, sell):
    return "、".join(k for k, v in (("仲介", broke), ("代銷", sell)) if (v or "").strip().upper() == "Y") or None


def parse_csv(raw, key):
    for enc in ("utf-8-sig", "cp950"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SourceError("%s：編碼無法辨識" % key)
    rows = list(csv.DictReader(io.StringIO(text)))
    miss = [c for c in NEED[key] if not rows or c not in rows[0]]
    if miss:
        raise SourceError("%s：欄位不見了（%s）" % (key, "、".join(miss)))
    return rows


def fetch():
    raw = {k: parse_csv(http_get(url(k), timeout=60), k) for k, _, _ in DATASETS}
    try:
        raw["ADDR"], raw["ADDR_VER"] = addrgeo.fetch()
    except SourceError as e:
        raw["ADDR"], raw["ADDR_ERR"] = None, str(e)[:200]
    return raw


def _match(bad, good):
    """除了「?」那格，其他字都一樣"""
    return "?" in bad and len(bad) == len(good) and all(a in (b, "?") for a, b in zip(bad, good))


def repair(brokers, branches, fix=None):
    """補名冊缺字與電話開頭的 0（就地改）。只改對得上統一編號、而且只差缺字的名稱"""
    fix = fix or json.loads(NAMES.read_text(encoding="utf-8"))
    for x in brokers + branches:
        key = "name" if "name" in x else "hq"
        bad = x[key]
        good = fix["names"].get(x.get("ubn") or "") or fix.get("no_ubn", {}).get(bad)
        if good and _match(bad, good):
            x[key] = good
            if x.get("store"):
                x["store"] = x["store"].replace(bad, good)
        for k in ("address", "hq_address", "moi_address", "store"):                     # 有的字寫成 &#33747;（菓）
            if x.get(k):
                x[k] = html.unescape(x[k])
        for k in ("address", "hq_address", "moi_address"):
            for a, b in fix["address"].items():
                if x.get(k):
                    x[k] = x[k].replace(a, b)
        if re.fullmatch(r"9\d{8}|3\d{7}", x.get("phone") or ""):       # 手機 9 碼、03 市話 8 碼：試算表存成數字，0 不見了
            x["phone"] = "0" + x["phone"]


def other_addr(a, b):
    """內政部登記地址 b 和市府名冊地址 a 不是同一個門牌時回 b（可能是另一個店面或舊址）；看不懂門牌就不說"""
    x, y = addrgeo.parse(a or ""), addrgeo.parse(b or "")
    key = lambda p: (p["road"], p.get("lane"), p.get("no"), p.get("sub"))   # noqa: E731
    return b if x and y and x.get("no") and y.get("no") and key(x) != key(y) else None


def permitted_only(moi_rows, brokers):
    """內政部備查在桃園、市府名冊沒有的業者。same_addr：同地址的名冊業者（可能是改名或接手，不自動合併）"""
    names, ubns, at, out = {b["name"] for b in brokers}, {b["ubn"] for b in brokers if b["ubn"]}, {}, []
    flat = lambda s: re.sub(r"[\s()（）]", "", (s or "").replace("台", "臺"))   # noqa: E731
    for b in brokers:
        if b["address"]:
            at.setdefault(flat(b["address"]), []).append(b["name"])
    for r in moi_rows:
        addr, name = _s(r.get("location")), _s(r.get("Name_of_Broking_Agency"))
        if not name or not (addr or "").startswith(CITY[:2]):
            continue
        brand, kind, franchisor = brand_of(r.get("Franchising_Name_of_franchising_company"), name)
        x = {"name": name, "ubn": _s(r.get("BusinessAdministrationNumber")), "address": addr, "city": CITY, "district": _area(addr)[1],
             "org_type": _s(r.get("organizational_type")), "reg_state": PERMIT_ONLY,
             "biz_items": _items(r.get("businessitems_real_estate_broking"), r.get("businessitems_rea1_estate_selling")),
             "brand": brand, "kind": kind, "franchisor": franchisor}
        repair([x], [])
        if x["name"] in names or (x["ubn"] and x["ubn"] in ubns):
            continue
        names.add(x["name"])
        x["same_addr"] = at.get(flat(x["address"]), [])
        out.append(x)
    return sorted(out, key=lambda b: (b["district"] or "", b["name"]))


def geocode_branches(branches, raw):
    """分處所（與只有備查的業者）補座標；回傳 geo 狀態（寫進 doc["geo"]）"""
    geo = {"source": {"id": addrgeo.DATASET, "name": addrgeo.NAME, "url": "https://data.gov.tw/dataset/" + addrgeo.DATASET,
                      "version": raw.get("ADDR_VER")}, "ok": None, "error": raw.get("ADDR_ERR")}
    hits = {}
    if raw.get("ADDR"):
        try:
            hits = addrgeo.geocode([b["address"] for b in branches], raw["ADDR"])
            geo["ok"] = True
        except SourceError as e:
            geo.update(ok=False, error=str(e)[:200])
    elif geo["error"]:
        geo["ok"] = False
    for b in branches:
        lat, lng, level = hits.get(b["address"], (None, None, None))
        b.update(lat=lat, lng=lng, geo_level=level)
    geo["levels"] = dict(Counter(b["geo_level"] or "沒有" for b in branches))
    return geo


def build(raw, now):
    moi = {r["Name_of_Broking_Agency"].strip(): r for r in raw["BROKER_MOI"] if (r.get("Name_of_Broking_Agency") or "").strip()}
    local = {k: r for k, r in moi.items() if (r.get("location") or "").startswith("桃園")}
    seen = Counter((r.get("Name_of_Broking_Agency") or "").strip() for r in raw["BROKER_MOI"])
    # 公司名全國不重複，登記在外縣市也是同一家；商號（企業社…）會同名，只認桃園的
    local.update({k: r for k, r in moi.items() if k not in local and k.endswith("公司") and seen[k] == 1})
    brokers = []
    for r in raw["BROKER_TY"]:
        name = _s(r.get("經紀業名稱"))
        if not name:
            continue
        n = local.get(name, {})
        try:
            lat, lng = twd97_to_wgs84(float(r["TWD97-X坐標"]), float(r["TWD97-Y坐標"]))
            if not (21.5 < lat < 25.5 and 119 < lng < 122.5):
                lat = lng = None
        except (TypeError, ValueError):
            lat = lng = None
        brand, kind, franchisor = brand_of(n.get("Franchising_Name_of_franchising_company"), name)
        brokers.append({"name": name, "reg_no": _s(r.get("登錄號碼")), "address": _s(r.get("經紀業地址")),
                        "phone": re.sub(r"\s+", "", r.get("電話") or "") or None, "city": _s(r.get("省市縣市名稱")) or CITY,
                        "district": _s(r.get("鄉鎮市區名稱")), "biz_items": _items(r.get("執業項目_仲介"), r.get("執業項目_代銷")),
                        "reg_state": "／".join(x for x in (_s(r.get("執業狀態")), _s(r.get("許可狀態"))) if x) or None, "lat": lat, "lng": lng,
                        "ubn": _s(n.get("BusinessAdministrationNumber")), "org_type": _s(n.get("organizational_type")),
                        "brand": brand, "kind": kind, "franchisor": franchisor,
                        "moi_address": other_addr(_s(r.get("經紀業地址")), _s(n.get("location")))})
    if len(brokers) < MIN_BROKERS:
        raise SourceError("桃園名冊只有 %d 筆（少於 %d），可能來源異常" % (len(brokers), MIN_BROKERS))
    branches = []
    for r in raw["BROKER_BRANCH"]:
        if CITY[:2] not in (r.get("City_of_Location") or ""):
            continue
        hq = _s(r.get("Name_of_Broking_Agency"))
        if not hq:
            continue
        n = moi.get(hq, {})
        brand, kind, franchisor = brand_of(n.get("Franchising_Name_of_franchising_company"), hq)
        branches.append({"hq": hq, "store": _s(r.get("Name_of_Branches")), "address": _s(r.get("Location")), "hq_address": _s(n.get("location")),
                         "hq_city": _area(n.get("location"))[0], "hq_district": _area(n.get("location"))[1],
                         "ubn": _s(n.get("BusinessAdministrationNumber")), "org_type": _s(n.get("organizational_type")),
                         "biz_items": _items(n.get("businessitems_real_estate_broking"), n.get("businessitems_rea1_estate_selling")),
                         "brand": brand, "kind": kind, "franchisor": franchisor})
    repair(brokers, branches)
    permitted = permitted_only(raw["BROKER_MOI"], brokers)
    geo = geocode_branches(branches + permitted, raw)
    brokers.sort(key=lambda b: (b["district"] or "", b["name"]))
    branches.sort(key=lambda b: (b["hq"], b["store"] or "", b["address"] or ""))
    return {"updated": now.isoformat(timespec="seconds"), "city": CITY, "license": LICENSE,
            "sources": [{"id": i, "name": nm, "url": "https://data.gov.tw/dataset/" + i, "rows": len(raw[k])} for k, i, nm in DATASETS],
            "counts": {"brokers": len(brokers), "branches": len(branches), "permitted": len(permitted), "with_brand": sum(1 for b in brokers + branches if b["brand"]),
                       "with_coords": sum(1 for b in brokers if b["lat"] is not None),
                       "branches_with_coords": sum(1 for b in branches if b["lat"] is not None)},
            "geo": geo,
            "brokers": brokers, "branches": branches, "permitted": permitted}
