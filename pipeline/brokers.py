# -*- coding: utf-8 -*-
"""不動產經紀業名冊（桃園市）→ data/site/re_brokers.json，給 CRM 的「同業」資料。

來源（政府資料開放平臺，政府資料開放授權條款-第1版，免費）：
  26477  桃園市合法不動產經紀業業者名冊：名稱、營業地址、電話、執業項目、狀態、TWD97 座標
  25114  內政部 不動產經紀業備查資料：統一編號、組織型態、加盟總部（品牌）、總公司地址
  127644 內政部 不動產經紀業設立分處所資料：直營連鎖在桃園的分店（店名、地址；沒有電話）

只輸出公司層級的公開營業資料；負責人姓名不輸出。
名冊一個月才變動幾筆，日更時超過 REFRESH_DAYS 天才重抓；抓不到就保留上一版（加值資料，不讓整體失敗）。
"""
import csv
import io
import math
import re

from .common import SourceError, http_get, url

REFRESH_DAYS = 7
CITY = "桃園市"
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


def twd97_to_wgs84(x, y):
    """TWD97 TM2（中央經線 121°）→ (緯度, 經度)"""
    a, b, k0, dx = 6378137.0, 6356752.314245, 0.9999, 250000
    lon0, e = math.radians(121), math.sqrt(1 - (b / a) ** 2)
    x -= dx
    mu = y / k0 / (a * (1 - e ** 2 / 4 - 3 * e ** 4 / 64 - 5 * e ** 6 / 256))
    e1 = (1 - math.sqrt(1 - e ** 2)) / (1 + math.sqrt(1 - e ** 2))
    fp = (mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * math.sin(2 * mu) + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32) * math.sin(4 * mu)
          + (151 * e1 ** 3 / 96) * math.sin(6 * mu) + (1097 * e1 ** 4 / 512) * math.sin(8 * mu))
    e2 = (e * a / b) ** 2
    c1, t1 = e2 * math.cos(fp) ** 2, math.tan(fp) ** 2
    r1 = a * (1 - e ** 2) / (1 - e ** 2 * math.sin(fp) ** 2) ** 1.5
    n1 = a / math.sqrt(1 - e ** 2 * math.sin(fp) ** 2)
    d = x / (n1 * k0)
    lat = fp - n1 * math.tan(fp) / r1 * (d * d / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1 ** 2 - 9 * e2) * d ** 4 / 24
                                          + (61 + 90 * t1 + 298 * c1 + 45 * t1 ** 2 - 3 * c1 ** 2 - 252 * e2) * d ** 6 / 720)
    lon = lon0 + (d - (1 + 2 * t1 + c1) * d ** 3 / 6 + (5 - 2 * c1 + 28 * t1 - 3 * c1 ** 2 + 8 * e2 + 24 * t1 ** 2) * d ** 5 / 120) / math.cos(fp)
    return round(math.degrees(lat), 6), round(math.degrees(lon), 6)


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
    return {k: parse_csv(http_get(url(k), timeout=60), k) for k, _, _ in DATASETS}


def build(raw, now):
    moi = {r["Name_of_Broking_Agency"].strip(): r for r in raw["BROKER_MOI"] if (r.get("Name_of_Broking_Agency") or "").strip()}
    local = {k: r for k, r in moi.items() if (r.get("location") or "").startswith("桃園")}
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
                        "brand": brand, "kind": kind, "franchisor": franchisor})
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
                         "ubn": _s(n.get("BusinessAdministrationNumber")), "org_type": _s(n.get("organizational_type")),
                         "biz_items": _items(n.get("businessitems_real_estate_broking"), n.get("businessitems_rea1_estate_selling")),
                         "brand": brand, "kind": kind, "franchisor": franchisor})
    brokers.sort(key=lambda b: (b["district"] or "", b["name"]))
    branches.sort(key=lambda b: (b["hq"], b["store"] or "", b["address"] or ""))
    return {"updated": now.isoformat(timespec="seconds"), "city": CITY, "license": LICENSE,
            "sources": [{"id": i, "name": nm, "url": "https://data.gov.tw/dataset/" + i, "rows": len(raw[k])} for k, i, nm in DATASETS],
            "counts": {"brokers": len(brokers), "branches": len(branches), "with_brand": sum(1 for b in brokers + branches if b["brand"]),
                       "with_coords": sum(1 for b in brokers if b["lat"] is not None)},
            "brokers": brokers, "branches": branches}
