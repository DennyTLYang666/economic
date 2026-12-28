# -*- coding: utf-8 -*-
"""地圖機能（OpenStreetMap POI，給 CRM 拜訪地圖／物件週邊用；2026-12-16 新增）→ data/site/poi/

移植自 field-map/fetch_taoyuan_poi.py（分類規則、Overpass 查詢條件相同），改成「每天補一點」：
  - 以格子為單位一次抓一整格的全部機能（格子 0.04°，約 4 km；格網原點全台共用，見 config/poi.json 的 grid）。
  - 每格 max_age_days（預設 30）天內抓過就不再抓；每次只補「沒抓過或過期」的格子（沒抓過的優先，其次最舊的），最多 max_tiles_per_run 格。
  - 一次只送一個請求、每次間隔 interval_s 秒；429 依 backoff_429_s 退避後重試，還是 429 就停；403 立刻停；
    連續 max_consecutive_fail 格失敗也停；超過 time_budget_s 秒就停（剩下的下次再補）。
  - 某格失敗：那一格保留舊檔、舊時間，其他格照常更新（部分失敗不覆蓋舊輸出）。
    重抓筆數掉到舊的 min_keep_ratio 以下（舊的至少 20 筆時）視為異常，也保留舊檔。
輸出（data/site/poi/）：
  index.json／.js     格網、區域、分類、每格 {n: 筆數, at: 抓取時間, h: 內容識別碼}、summary（格數、筆數、最舊／最新）
  t_<ix>_<iy>.json／.js  一格的 POI，每筆 [緯度, 經度, 名稱, 分類, 類型]；沒有資料的格子不出檔（index 裡 n=0）
  LICENSE.md          ODbL 授權說明（資料是 OSM 的衍生資料庫，公開時須以 ODbL 提供並標示來源）
  ix＝floor((經度 − origin_lon) ÷ tile)、iy＝floor((緯度 − origin_lat) ÷ tile)。index 的 tiles 裡沒有的格子＝還沒抓過（顯示「沒有機能資料」，不可當成「附近沒有」）。

單獨執行（在 eco-data 資料夾）：
  python -m pipeline.poi --status                     # 看各區格數、待補格數，不連網
  python -m pipeline.poi --plan                       # 列出下次會抓哪些格，不連網
  python -m pipeline.poi --max 5                      # 實際補抓最多 5 格
  python -m pipeline.poi --from-cache ../field-map/cache   # 把 field-map 已抓的原始快取轉成輸出（不連網；抓取時間＝快取檔時間）
  python -m pipeline.poi --from-cache ../field-map/cache --rebuild --upgrade   # 換分類規則後：快取重做，其餘格子補細分類

每筆：[緯度, 經度, 名稱, 大類, 類型, 細分類]。細分類（SUBS）的名稱／圖示／顏色寫進 index.json 的 subs。
改了 build_query 就把 QUERY_VER 加 1：舊查詢抓的格子排在「沒抓過」之後慢慢重抓。
"""
import argparse
import hashlib
import json
import math
import re
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from . import poi_tax
from .common import ROOT, TZ, SourceError, atomic_write, write_pair

UA = "eco-data/1.0 (scheduled OSM POI batch fetch; one request at a time)"  # 通用名稱，不帶個人資訊；Overpass 對空白／預設 UA 常回 403
SUBDIR = "poi"
MIN_GUARD = 20  # 舊資料至少這麼多筆，才檢查「筆數暴跌」

DEFAULT = {
    "enabled": True,
    "grid": {"origin_lat": 21.60, "origin_lon": 117.95, "tile": 0.04},
    "regions": [],
    "max_age_days": 30,
    "max_tiles_per_run": 20,
    "interval_s": 5,
    "backoff_429_s": [60, 180],
    "max_consecutive_fail": 3,
    "time_budget_s": 420,
    "query_timeout_s": 90,
    "min_keep_ratio": 0.5,
    "endpoints": ["https://overpass-api.de/api/interpreter"],
}

# 分類規則：與 field-map 的 cats 完全一致（順序也一致）
CAT_NAMES = {"food": "餐飲", "daily": "日常", "transit": "交通", "health": "醫療", "culture": "文化", "other": "其他"}
# 細分類（Denny 2026-12-18：六大類太粗、點看不出是什麼）。順序＝比對優先順序＝畫面上的分類順序。
# (id, 名稱, 圖示, 顏色, 大類, OSM 標籤值)；大類沿用 CAT_NAMES，舊的讀取端（只看第 4 欄）照常可用。
SUBS = [
    ("conv", "超商", "🏪", "#e8710a", "daily", ["convenience"]),
    ("market", "超市市場", "🛒", "#2e7d32", "daily", ["supermarket", "marketplace", "greengrocer", "butcher", "seafood", "mall", "department_store", "wholesale"]),
    # 餐飲中類（Denny 2026-12-19 要分更細；小類見 pipeline/poi_tax.py）。舊的 food（餐廳小吃）、drink（飲料咖啡）已拆開
    ("meal", "餐廳（吃飯）", "🍛", "#d84315", "food", ["restaurant", "food_court", "noodles", "bbq"]),
    ("noodle", "麵食水餃", "🍜", "#e64a19", "food", []),
    ("breakfast", "早餐早午餐", "🍳", "#f57c00", "food", []),
    ("fastfood", "速食", "🍔", "#bf360c", "food", ["fast_food"]),
    ("snack", "點心小吃", "🍢", "#ef6c00", "food", ["deli"]),
    ("drink", "手搖飲料", "🧋", "#8d6e63", "food", ["beverages", "bubble_tea"]),
    ("cafe", "咖啡茶館", "☕", "#6d4c41", "food", ["cafe", "coffee", "tea"]),
    ("sweet", "甜點烘焙", "🍰", "#c2185b", "food", ["ice_cream", "bakery", "pastry"]),
    ("gift", "伴手禮", "🎁", "#ad1457", "food", ["confectionery"]),
    ("bar", "酒吧", "🍺", "#5d4037", "food", ["bar", "pub", "biergarten"]),
    ("rail", "車站捷運", "🚉", "#1565c0", "transit", ["station", "halt", "subway_entrance", "tram_stop"]),
    ("road", "交流道", "🛣️", "#37474f", "transit", ["motorway_junction"]),
    ("bus", "公車站", "🚏", "#42a5f5", "transit", ["bus_stop", "bus_station"]),
    ("parking", "停車場", "🅿️", "#3949ab", "transit", ["parking", "parking_entrance"]),
    ("moto", "機車停車", "🛵", "#5c6bc0", "transit", ["motorcycle_parking"]),
    ("fuel", "加油充電", "⛽", "#00838f", "transit", ["fuel", "charging_station"]),
    ("bike", "公共自行車", "🚲", "#00897b", "transit", ["bicycle_rental"]),
    ("hospital", "醫院", "🏥", "#c62828", "health", ["hospital"]),
    ("clinic", "診所牙醫", "🩺", "#e53935", "health", ["clinic", "doctors", "doctor", "dentist", "physiotherapist", "alternative", "centre", "rehabilitation"]),
    ("pharmacy", "藥局藥妝", "💊", "#ad1457", "health", ["pharmacy", "chemist"]),
    ("care", "長照社福", "🤝", "#6d4c41", "health", ["social_facility", "nursing_home", "childcare"]),
    ("school", "學校幼兒園", "🏫", "#f9a825", "other", ["school", "kindergarten", "university", "college"]),
    ("tutor", "補習才藝", "✏️", "#fbc02d", "other", ["prep_school", "language_school", "music_school", "driving_school", "dancing_school"]),
    ("bank", "銀行郵局", "🏦", "#00695c", "other", ["bank", "atm", "post_office", "bureau_de_change"]),
    ("gov", "公家機關", "🏛️", "#455a64", "other", ["townhall", "government", "courthouse", "police", "fire_station", "community_centre", "public_building", "library"]),
    ("toilet", "廁所", "🚻", "#78909c", "other", ["toilets"]),
    ("worship", "宮廟教會", "⛩️", "#8e24aa", "culture", ["place_of_worship", "shrine", "temple", "wayside_shrine", "monastery"]),
    ("park", "公園運動", "🌳", "#43a047", "culture", ["park", "garden", "playground", "fitness_centre", "sports_centre", "stadium", "swimming_pool"]),
    ("sight", "景點文化", "📸", "#ab47bc", "culture", ["attraction", "museum", "viewpoint", "gallery", "artwork", "arts_centre", "theatre", "cinema",
                                                     "monument", "memorial", "archaeological_site", "ruins", "castle", "camp_site", "picnic_site", "zoo", "theme_park"]),
    ("stay", "住宿", "🏨", "#7e57c2", "culture", ["hotel", "hostel", "guest_house", "motel", "apartment"]),
    ("fun", "娛樂唱歌", "🎤", "#c2185b", "culture", ["karaoke_box", "nightclub", "amusement_arcade", "escape_game", "bowling_alley"]),
    ("car", "汽機車", "🔧", "#546e7a", "other", ["car_repair", "car", "motorcycle", "car_wash", "tyres", "car_parts", "motorcycle_repair", "car_rental", "taxi"]),
    ("service", "生活服務", "🧺", "#607d8b", "other", ["laundry", "dry_cleaning", "hairdresser", "beauty", "massage", "parcel_locker", "courier", "veterinary",
                                                     "telecommunication", "mobile_phone", "optician", "lottery", "funeral_directors", "copyshop", "photo", "tailor",
                                                     "funeral_hall", "crematorium", "place_of_mourning", "public_bath"]),
    ("shop", "其他商店", "🛍️", "#757575", "other", []),   # 其他 shop=*（服飾、電器、五金…）
    ("other", "其他", "📍", "#9e9e9e", "other", []),
]
SUB_OF = {}
for _s in SUBS:
    for _k in _s[5]:
        SUB_OF.setdefault(_k, _s[0])
SUB_INFO = {x[0]: x for x in SUBS}
# 舊資料只剩類型、分不出是不是 shop=*：常見的商店類型列在這裡，升級時歸「其他商店」
SHOP_KINDS = {"clothes", "electronics", "shoes", "variety_store", "hardware", "jewelry", "furniture", "pet", "books", "gift", "sports",
              "bicycle", "stationery", "toys", "florist", "bed", "religion", "computer", "kitchen", "ticket", "outdoor", "medical_supply",
              "herbalist", "pawnbroker", "doityourself", "baby_goods", "musical_instrument", "watches", "cosmetics", "bag", "fabric",
              "houseware", "interior_decoration", "second_hand", "tobacco", "wine", "alcohol", "paint", "craft", "art", "games", "video_games"}
# 沒有名稱也收的（找停車、加油、廁所、ATM 時很有用）；名稱留空，畫面用分類名代替
UNNAMED_OK = {"parking", "moto", "fuel", "bike", "toilet", "bank"}
KIND_KEYS = ["amenity", "healthcare", "shop", "office", "railway", "public_transport", "highway", "leisure", "tourism", "historic", "social_facility"]
AMENITY_EXCLUDE = ("bench|waste_basket|bicycle_parking|parking_space|vending_machine|shelter|"
                   "drinking_water|post_box|recycling|waste_disposal|telephone|fountain|clock|grit_bin|hunting_stand")
# 查詢內容改了就加 1：舊版查詢抓的格子會排在「沒抓過」之後慢慢重抓（index tiles[k].q）
QUERY_VER = 5   # 5：2026-12-24 加交流道、捷運站／出口分開（整包 OSM 檔一次做完，見 osm_pbf.py）； 3：2026-12-19 加小類與屬性；4：同日晚 停車細節、娛樂、官網／品牌 Wikidata（要 OSM 標籤，舊格子排隊重抓）

LICENSE_MD = """# 地圖機能資料（data/site/poi/）授權說明

本資料夾的 POI（店家、車站、醫院、學校等機能點）取自 **OpenStreetMap**，經 Overpass API 查詢後由 eco-data 整理（分格、分類、只留有名稱的點）。

- 原始資料：© OpenStreetMap contributors — https://www.openstreetmap.org/copyright
- 本資料夾是 OpenStreetMap 的**衍生資料庫**，依 **Open Database License（ODbL）1.0** 提供：https://opendatacommons.org/licenses/odbl/1-0/
  - 你可以自由使用、分享、改作；公開使用時須標示「© OpenStreetMap contributors」。
  - 若公開散布改作後的資料庫，須同樣以 ODbL 提供。
- 每筆格式：`[緯度, 經度, 名稱, 大類, 類型, 中類, 來源, 小類, 屬性]`（來源空字串＝OSM；小類、情境定義在 `index.json` 的 `taxonomy`；屬性有「~」＝分類依名稱推測，外帶、座位等沒標＝未知）；大類 food 餐飲、daily 日常、transit 交通、health 醫療、culture 文化、other 其他；細分類（超商、停車場、診所牙醫…）的名稱、圖示、顏色在 `index.json` 的 `subs`；類型是 OSM 的標籤值（例如 convenience、bus_stop）。停車場、加油、廁所、ATM 等沒有名稱也收，名稱留空。
- 第 10 欄（有才有）：`{"w": 店家網站（OSM website／contact:website）, "q": 品牌 Wikidata ID（OSM brand:wikidata）, "d": 診療科別, "h": 看診時段（21 碼，星期一到日 × 上午、下午、晚上，1＝看診）, "t": 電話, "o": 營業時間}`；地圖卡的「官方品牌」只在 q 和 `taxonomy.brands[].qid` 相同時顯示，品牌官網取自 Wikidata P856。
- **餐飲補充**（第 7 欄有值的列）：OSM 沒收錄的在地餐飲，來自政府開放資料，依「政府資料開放授權條款－第 1 版」（https://data.gov.tw/license）使用，已和 OSM 去重（同名或名稱相近、距離近＝同一家，只顯示 OSM 那筆）：
  - `tour`：交通部觀光署 觀光資訊資料庫（餐飲）。
  - `fda`：衛生福利部食品藥物管理署 食品業者登錄資料集（餐飲場所）；地址以桃園市門牌位置坐標轉座標，只收比對到門牌的。**名稱是登記名稱，可能和招牌不同**。
  - `nhi`：衛生福利部中央健康保險署 健保特約醫事機構（診所、藥局）：機構名稱、診療科別、固定看診時段、電話；已去掉合約到期的，位置由門牌資料比對。**只有健保特約的，自費診所不在內；看診時段以診所公告為準**。
  - `mkt`：經濟部商業發展署 全國傳統市集名冊（位置由門牌資料比對；地址不完整的沒有放）。
  - `tyc`：桃園市政府 停車率（路外、路邊）。
  - `manual`：eco-data 手動補充（`config/poi_extra.json`）。
  - 每格 `index.json` 的 `x` 是補充點筆數；格子只有補充點、沒有 `at`＝OSM 還沒抓過。
  - `h` 是這格內容的識別碼：`h` 變了＝內容變了（筆數相同也看得出來），沒變就不用重抓。
- `l_<ix>_<iy>.js`（座標 → 里、鄰）由各縣市政府「門牌位置坐標」資料整理，`sch_<縣市>.js`（國中小學區）由各縣市教育局（處）公告的學區表整理，依政府資料開放授權條款使用或引用公告內容；**實際入學以學校與教育局公告為準**。
- 每格的抓取時間在 `index.json` 的 `tiles`；資料可能過期或不完整（OSM 在台灣的小店收錄不完整），**沒有資料不代表附近沒有**。
- 本資料夾不含任何客戶或個人資料。

---
This folder contains POI data extracted from OpenStreetMap (© OpenStreetMap contributors), made available under the Open Database License (ODbL) 1.0.
Rows with a 7th field are food places added from Taiwan government open data (Tourism Administration; Food and Drug Administration), Open Government Data License v1.0.
"""


class Blocked(SourceError):
    """被拒（403）或退避後仍被限流（429）：這次整段停止，避免被封 IP。"""


def log(msg):
    print(msg, flush=True)


def _env_float(name, default):
    v = os.environ.get(name)
    try:
        return float(v) if v not in (None, "") else default
    except ValueError:
        return default


def load_cfg(doc):
    cfg = dict(DEFAULT, **(doc or {}))
    g = dict(DEFAULT["grid"], **(cfg.get("grid") or {}))
    cfg["grid"] = {"origin_lat": float(g["origin_lat"]), "origin_lon": float(g["origin_lon"]), "tile": float(g["tile"])}
    if not 0.005 <= cfg["grid"]["tile"] <= 0.5:
        raise ValueError("grid.tile 要在 0.005～0.5 度之間")
    regs = []
    for r in cfg.get("regions") or []:
        b = r.get("bbox")
        if r.get("id") and isinstance(b, list) and len(b) == 4 and all(isinstance(x, (int, float)) for x in b) and b[0] < b[2] and b[1] < b[3]:
            regs.append({"id": r["id"], "name": r.get("name") or r["id"], "bbox": [float(x) for x in b]})
    cfg["regions"] = regs
    for k in ("max_age_days", "max_tiles_per_run", "max_consecutive_fail"):
        cfg[k] = max(1, int(cfg.get(k) or DEFAULT[k]))
    cfg["interval_s"] = _env_float("ECO_POI_INTERVAL", max(1.0, float(cfg.get("interval_s") or 0)))  # 測試時設 0；正式至少間隔 1 秒
    zero = os.environ.get("ECO_POI_INTERVAL") == "0"
    cfg["backoff_429_s"] = [0.0 if zero else max(5.0, float(x)) for x in (cfg.get("backoff_429_s") or [])][:4]
    cfg["time_budget_s"] = float(cfg.get("time_budget_s") or DEFAULT["time_budget_s"])
    cfg["query_timeout_s"] = int(cfg.get("query_timeout_s") or 90)
    cfg["min_keep_ratio"] = float(cfg.get("min_keep_ratio") or 0)
    eps = [e for e in (cfg.get("endpoints") or []) if isinstance(e, str) and e.startswith("http")]
    if os.environ.get("ECO_URL_OVERPASS"):  # 測試用：改打假伺服器
        eps = [os.environ["ECO_URL_OVERPASS"]]
    cfg["endpoints"] = eps or list(DEFAULT["endpoints"])
    return cfg


# ---------- 格網 ----------
def tile_of(cfg, lat, lon):
    g = cfg["grid"]
    return (math.floor((lon - g["origin_lon"]) / g["tile"] + 1e-9), math.floor((lat - g["origin_lat"]) / g["tile"] + 1e-9))


def tile_bbox(cfg, ix, iy):
    g = cfg["grid"]
    s, w = round(g["origin_lat"] + iy * g["tile"], 6), round(g["origin_lon"] + ix * g["tile"], 6)
    return s, w, round(s + g["tile"], 6), round(w + g["tile"], 6)


def region_keys(cfg, region):
    S, W, N, E = region["bbox"]
    g = cfg["grid"]
    x0 = math.floor((W - g["origin_lon"]) / g["tile"] + 1e-9)
    x1 = math.ceil((E - g["origin_lon"]) / g["tile"] - 1e-9)
    y0 = math.floor((S - g["origin_lat"]) / g["tile"] + 1e-9)
    y1 = math.ceil((N - g["origin_lat"]) / g["tile"] - 1e-9)
    return ["%d_%d" % (ix, iy) for ix in range(x0, x1) for iy in range(y0, y1)]


def all_keys(cfg):
    seen, out = set(), []
    for r in cfg["regions"]:
        for k in region_keys(cfg, r):
            if k not in seen:
                seen.add(k)
                out.append(k)
    return out


def split_key(key):
    a, b = key.split("_")
    return int(a), int(b)


# ---------- 查詢與分類（與 field-map 相同） ----------
def build_query(s, w, n, e, timeout):
    box = "(%.5f,%.5f,%.5f,%.5f)" % (s, w, n, e)
    filters = [
        '["amenity"]["amenity"!~"%s"]' % AMENITY_EXCLUDE,
        '["shop"]',
        '["healthcare"]',
        '["office"~"government|post_office|courier|telecommunication"]',
        '["tourism"]["tourism"!~"information"]',
        '["historic"]',
        '["leisure"~"park|garden|playground|fitness_centre|sports_centre|stadium|swimming_pool|amusement_arcade|bowling_alley|escape_game"]',
        '["highway"~"^(bus_stop|motorway_junction)$"]',
        '["railway"~"station|halt|tram_stop|subway_entrance"]',
        '["public_transport"="station"]',
    ]
    body = "".join("nwr%s%s;" % (f, box) for f in filters)
    return "[out:json][timeout:%d];(%s);out center tags;" % (timeout, body)


def sub_of_kind(kind, has_shop=False):
    """類型（OSM 標籤值）→ 細分類 id；舊資料（只有類型）升級也用這個。"""
    return SUB_OF.get(kind) or ("shop" if has_shop or kind in SHOP_KINDS else "other")


def classify(tags):
    """回傳 (大類, 細分類, 類型)。依 SUBS 順序找第一個符合的標籤值（例：同時有 amenity=restaurant、shop=bakery → 餐廳）。"""
    vals = [tags.get(k) for k in KIND_KEYS if tags.get(k)]
    for sid, _n, _i, _c, cat, keys in SUBS:
        for v in vals:
            if v in keys:
                return cat, sid, v
    if tags.get("shop"):
        return "other", "shop", tags["shop"]
    return "other", "other", (vals[0] if vals else "")


def to_poi(el):
    t = el.get("tags") or {}
    lat = el.get("lat", (el.get("center") or {}).get("lat"))
    lon = el.get("lon", (el.get("center") or {}).get("lon"))
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    name = t.get("name:zh") or t.get("name:zh-TW") or t.get("name") or t.get("brand") or t.get("operator") or ""
    name = " ".join(str(name).split())
    cat, sub, kind = classify(t)
    if not name and sub not in UNNAMED_OK:
        return None
    row = make_row(lat, lon, name[:80], kind, sub, "", t)
    ex = link_info(t)
    return row + [ex] if ex else row


URL_OK = re.compile(r"^https?://[^\s<>\"']{3,200}$", re.I)
QID_OK = re.compile(r"^Q\d{1,10}$")


def link_info(t):
    """第 10 欄（有才放）：{"w": 官網（OSM website／contact:website，只收 http(s)）, "q": brand:wikidata}。"""
    out = {}
    for k in ("website", "contact:website", "url"):
        v = str(t.get(k) or "").strip().split(";")[0].strip()
        if v and not v.lower().startswith(("http://", "https://")) and re.match(r"^[\w.-]+\.[a-z]{2,}(/|$)", v, re.I):
            v = "https://" + v
        if URL_OK.match(v):
            out["w"] = v
            break
    q = str(t.get("brand:wikidata") or "").strip()
    if QID_OK.match(q):
        out["q"] = q
    return out


def make_row(lat, lon, name, kind, sub, src="", tags=None):
    """一筆 POI：[lat, lon, name, 大類, 類型, 中類, 來源, 小類, 屬性]。中類以小類的上層為準（例：amenity=restaurant 但名稱是早餐店 → 早餐）。"""
    cls, attr = poi_tax.fine(sub, kind, name, tags)
    sub = poi_tax.CLS_INFO[cls][3]
    if src and "~" not in attr.split(","):   # 補充來源只有名稱：一律是推測
        attr = ",".join(["~"] + [x for x in attr.split(",") if x])
    return [round(lat, 5), round(lon, 5), name, SUB_INFO[sub][4], str(kind)[:40], sub, src or "", cls, attr]


def upgrade_rows(rows):
    """舊格式（5～8 欄）→ 9 欄：沒有原始標籤，只能依類型＋名稱補中類、小類（名稱判斷的標「~」推測）。已是 9 欄且一致的不動。"""
    out, changed = [], False
    for r in rows:
        if len(r) >= 9 and r[7] in poi_tax.CLS_INFO and poi_tax.CLS_INFO[r[7]][3] == r[5] and r[5] in SUB_INFO:
            out.append(r)
            continue
        sub = sub_of_kind(r[4])
        if len(r) >= 6 and r[5] == "shop" and sub == "other":
            sub = "shop"   # 原本依 shop=* 判斷、規則表沒列的類型
        out.append(make_row(r[0], r[1], r[2], r[4], sub, (r[6] if len(r) > 6 else "") or ""))
        changed = True
    return out, changed


def merge_junctions(rows, limit_m=3000):
    """交流道：OSM 每個出口各一點 → 同名、3 公里內合成一點（平均位置）；名稱不是「…交流道」的（轉接道、出口編號）不收。"""
    out, groups = [], {}
    for r in rows:
        if r[7] != "ic":
            out.append(r)
        elif "交流道" in r[2]:
            gs = groups.setdefault(r[2], [])
            g = next((g for g in gs if _dist2(g[0], r) <= limit_m * limit_m), None)
            if g:
                g.append(r)
            else:
                gs.append([r])
    for gs in groups.values():
        for g in gs:
            r = list(g[0])
            r[0], r[1] = round(sum(x[0] for x in g) / len(g), 5), round(sum(x[1] for x in g) / len(g), 5)
            out.append(r)
    return out


def tile_pois(cfg, key, elements):
    """一格的查詢結果 → 只留座標落在這一格的點（跨格的交給鄰格），去重、排序。"""
    want = split_key(key)
    seen, out = set(), []
    for el in elements or []:
        uid = "%s%s" % (el.get("type"), el.get("id"))
        if uid in seen:
            continue
        seen.add(uid)
        p = to_poi(el)
        if p and tile_of(cfg, p[0], p[1]) == want:
            out.append(p)
    out = merge_junctions(out)
    out.sort(key=lambda p: (p[0], p[1], p[2]))
    return out


# ---------- 補充來源（OSM 沒收錄的在地美食等；pipeline/food.py 產生 data/series/poi_extra.json） ----------
EXTRA_FILE = "poi_extra.json"
EXTRA_FILES = (EXTRA_FILE, "parking_extra.json", "gov_extra.json")   # 補充點來源檔（food.py、parking.py 各寫一份；併進格子時合在一起）
EXTRA_SRC = {"tour": "交通部觀光署 觀光資訊資料庫（餐飲）", "fda": "衛福部食藥署 食品業者登錄（餐飲場所）", "manual": "手動補充",
             "tyc": "桃園市政府 停車率（路外、路邊）開放資料",
             "nhi": "衛福部健保署 健保特約醫事機構（診所、藥局）", "mkt": "經濟部 全國傳統市集名冊"}
GOV_SRC = ("tyc", "nhi", "mkt")   # 官方名冊：和 OSM 重複時留官方那筆（prefer_gov_*），不走 dedupe 的店名比對
_NAME_DROP = re.compile(r"(股份)?有限公司|企業社|商行|小吃店|小吃部|小吃|餐廳|餐館|餐飲|美食|專賣店|分店|門市|總店|本店|[店館]$|[\s()（）\-－_·・.,，'’!！&＆]")


def name_key(s):
    """比對用名稱：去掉公司／小吃店／分店等字與空白標點，英文小寫。"""
    return _NAME_DROP.sub("", str(s or "").lower())


def _dist2(a, b):
    dy = (a[0] - b[0]) * 111000
    dx = (a[1] - b[1]) * 111000 * math.cos(math.radians(a[0]))
    return dx * dx + dy * dy


STRONG_M = 400   # 名稱很像（5 字以上、一個依序包含另一個）時的距離上限：觀光署座標常差 100～400 公尺


def _subseq(short, long):
    it = iter(long)
    return all(ch in it for ch in short)


def same_place(a, b, limit_m):
    """兩筆是不是同一個地方（a、b：[lat, lon, name, ...]）：
    - 名稱很像（較短的 5 字以上，且依序出現在另一個裡，例：航空港旋轉／航空港360度景觀旋轉）：STRONG_M 公尺內；
    - 名稱一個包含另一個（至少 2 字），或開頭 3 個字相同：limit_m 公尺內。"""
    ka, kb = name_key(a[2]), name_key(b[2])
    if len(ka) < 2 or len(kb) < 2:
        return False
    s, l = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
    if len(s) >= 5 and _subseq(s, l):
        lim = max(limit_m, STRONG_M)
    elif s in l or (len(s) >= 3 and ka[:3] == kb[:3]):
        lim = limit_m
    else:
        return False
    return _dist2(a, b) <= lim * lim


def _grid(rows):
    g = {}
    for r in rows:
        g.setdefault((int(r[0] * 1000), int(r[1] * 1000)), []).append(r)
    return g


CHAIN_M = 40
CHAIN_COL = 9   # 補充點的「連鎖」旗標欄（只在 data/series/poi_extra.json；寫進格子前拿掉）


def dedupe(base, extra, limit_m=80):
    """extra 裡和 base 是同一個地方的去掉（base 優先）。連鎖（第 10 欄＝1，名稱是公司名）改看距離：
    CHAIN_M 公尺內 base 有餐飲、超商、超市的點就去掉。回傳留下的 extra（只留前 9 欄）。"""
    g, out = _grid(base), []
    for r in extra:
        if len(r) > 6 and r[6] in GOV_SRC:   # 官方名冊：和 OSM 的重複已在 prefer_gov_parking／prefer_gov_list 處理；路名不可拿去和店名比
            out.append(r if len(r) > CHAIN_COL and isinstance(r[CHAIN_COL], dict) else r[:CHAIN_COL])
            continue
        a, b = int(r[0] * 1000), int(r[1] * 1000)
        near = [x for i in range(-5, 6) for j in range(-5, 6) for x in g.get((a + i, b + j), ())]   # ±約 500 m（STRONG_M）
        chain = len(r) > CHAIN_COL and r[CHAIN_COL]
        if chain and any(len(x) > 5 and (x[3] == "food" or x[5] in ("conv", "market")) and _dist2(r, x) <= CHAIN_M * CHAIN_M for x in near):
            continue
        if not any(same_place(r, x, limit_m) for x in near):
            out.append(r[:CHAIN_COL])
    return out


def series_dir(site_dir):
    return Path(site_dir).parent / "series"


RECLASS_SRC = ("tour", "fda", "manual")   # 只有名稱的補充來源：每次讀都用最新的名稱規則重分類


def norm_extra(r):
    """補充點統一成 9 欄（＋連鎖旗標）；舊版（7、8 欄：第 8 欄是連鎖旗標）依名稱補小類。"""
    if len(r) >= 9 and r[7] in poi_tax.CLS_INFO and r[6] not in RECLASS_SRC:
        return r
    if len(r) >= 9 and r[6] in RECLASS_SRC:
        kind = r[4] if r[4] in ("restaurant", "beverages") else "restaurant"
        chain = r[CHAIN_COL] if len(r) > CHAIN_COL else 0
        return make_row(r[0], r[1], r[2], kind, sub_of_kind(kind), r[6]) + ([1] if chain else [])
    chain = r[7] if len(r) == 8 else 0
    hint = "beverages" if (len(r) > 5 and r[5] == "drink") else (r[4] if len(r) > 4 else "restaurant")
    row = make_row(r[0], r[1], r[2], hint, sub_of_kind(hint), r[6] if len(r) > 6 else "manual")
    return row + ([1] if chain else [])


def load_extras(site_dir):
    """{格子: [[lat, lon, name, cat, kind, sub, src, cls, attr, (chain)], ...]}（EXTRA_FILES 合在一起）；沒有檔案＝{}。"""
    out = {}
    for fn in EXTRA_FILES:
        try:
            doc = json.loads((series_dir(site_dir) / fn).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tiles = (doc.get("tiles") or {}) if isinstance(doc, dict) else {}
        for k, v in tiles.items():
            out.setdefault(k, []).extend(norm_extra(r) for r in v)
    return out


PARK_SAME_M = 40   # 政府停車場和 OSM 沒名稱的停車場：這麼近就當同一個


def prefer_gov_parking(osm_rows, extra):
    """政府停車資料（來源 tyc）和 OSM 停車場重複時，留政府的（有總車位數），OSM 的型式、收費、開放等標註併進去。
    同一個＝名稱相近（same_place，80 m），或 OSM 那筆沒名稱、40 m 內。只比停車類。回傳 (留下的 OSM, 補充點)。"""
    gov = [r for r in extra if len(r) > 7 and r[6] == "tyc" and r[7] in poi_tax.PARK_CLS]
    if not gov:
        return osm_rows, extra
    gov = [list(r) for r in gov]
    keep = []
    for o in osm_rows:
        if len(o) > 7 and o[7] in poi_tax.PARK_CLS:
            hit = next((g for g in gov if (g[7] == "motopark") == (o[7] == "motopark") and
                        (same_place(g, o, 80) or (not str(o[2] or "").strip() and _dist2(g, o) <= PARK_SAME_M * PARK_SAME_M))), None)
            if hit:
                have = set(str(hit[8]).split(",")) - {""}
                add = [a for a in str(o[8] if len(o) > 8 else "").split(",") if a and a not in have and a != "~" and not (a.startswith("n") and any(h.startswith("n") for h in have))]
                hit[8] = ",".join(list(str(hit[8]).split(",")) + add).strip(",")
                continue
        keep.append(o)
    others = [r for r in extra if not (len(r) > 7 and r[6] == "tyc" and r[7] in poi_tax.PARK_CLS)]
    return keep, gov + others


MED_DROP = re.compile(r"診所|醫院|藥局|牙醫|中醫|附設|市場|公有|公設|零售|傳統|市集|[臺台]北市|新北市|桃園市|新竹[市縣]|[臺台]南市|[\s()（）\-－_·・.,，]")


def _med_key(s):
    return MED_DROP.sub("", str(s or "").lower().replace("台", "臺"))


def prefer_gov_list(osm_rows, extra, limit_m=(120, 250)):
    """健保特約診所藥局（nhi）、傳統市集（mkt）和 OSM 重複時留官方的，OSM 的官網、品牌併進去。
    同一個＝同中類，而且去掉「診所／藥局／市場」後名稱相同（250 m 內）或一個包含另一個（120 m 內）。只比診所、藥局、傳統市場。"""
    gov = [[dict(x) if isinstance(x, dict) else x for x in r] for r in extra if len(r) > 7 and r[6] in ("nhi", "mkt")]
    if not gov:
        return osm_rows, extra
    g = _grid(gov)
    keep = []
    for o in osm_rows:
        if len(o) > 7 and (o[5] in ("clinic", "pharmacy") or o[7] == "trad"):
            a, b, k = int(o[0] * 1000), int(o[1] * 1000), _med_key(o[2])
            hit = None
            for i in range(-3, 4):
                for j in range(-3, 4):
                    for x in g.get((a + i, b + j), ()):
                        if x[5] != o[5] or hit is not None:
                            continue
                        kx, d2 = _med_key(x[2]), _dist2(x, o)
                        same = bool(k) and bool(kx) and k == kx and d2 <= limit_m[1] ** 2
                        part = len(k) >= 2 and len(kx) >= 2 and (k in kx or kx in k) and d2 <= limit_m[0] ** 2
                        blank = not k and x[7] == "trad" and o[7] == "trad" and d2 <= limit_m[0] ** 2
                        if same or part or blank:
                            hit = x
            if hit is not None:
                ex = o[9] if len(o) > 9 and isinstance(o[9], dict) else {}
                if ex:
                    if len(hit) <= 9:
                        hit.append({})
                    for q, v in ex.items():
                        hit[9].setdefault(q, v)
                if o[7] == "drugstore":
                    hit[7] = "drugstore"
                continue
        keep.append(o)
    return keep, [r for r in extra if not (len(r) > 7 and r[6] in ("nhi", "mkt"))] + gov


def put_tile(d, key, osm_rows, extras, limit_m=80):
    """寫一格：OSM 的點＋這格的補充點（和 OSM 重複的不放）。回傳 index 的部分欄位 {n, x}。"""
    # 只重做補充點時，被官方名冊取代的 OSM 點已經不在檔案裡 → 它的官網、品牌、藥妝分類從上一版的官方點接過來
    old = {(r[0], r[1], r[2], r[5]): r for r in osm_rows if len(r) > 9 and r[6] in ("nhi", "mkt") and isinstance(r[9], dict)}
    osm_rows = [r for r in osm_rows if not (len(r) > 6 and r[6])]   # 第 7 欄有值＝補充點（重做時換新的）
    osm_rows, ex = prefer_gov_parking(osm_rows, (extras or {}).get(key) or [])
    osm_rows, ex = prefer_gov_list(osm_rows, ex)
    for r in ex if old else ():
        o = old.get((r[0], r[1], r[2], r[5])) if r[6] in ("nhi", "mkt") else None
        if o:
            more = {k: o[9][k] for k in ("w", "q") if k in o[9]}
            if more:
                r[9:] = [dict(more, **(r[9] if len(r) > 9 and isinstance(r[9], dict) else {}))]
            if o[7] == "drugstore":
                r[7] = "drugstore"
    add = dedupe(osm_rows, ex, limit_m)
    rows = osm_rows + add
    rows.sort(key=lambda p: (p[0], p[1], p[2]))
    write_tile(d, key, rows)
    return {"n": len(rows), "x": len(add)} if add else {"n": len(rows)}


def _read_rows(d, key):
    try:
        rows = json.loads((Path(d) / ("t_%s.json" % key)).read_text(encoding="utf-8"))
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def apply_extras(cfg, site_dir, now, extras=None, limit_m=80):
    """補充點重新併進所有格子（補充來源更新後用）。還沒抓過 OSM 的格子也放補充點（index 沒有 at＝仍算沒抓過）。回傳 (格數, 補充筆數)。"""
    d = out_dir(site_dir)
    extras = load_extras(site_dir) if extras is None else extras
    tiles = dict((read_index(d) or {}).get("tiles") or {})
    keys = set(all_keys(cfg)) | set(tiles) | set(extras)
    n_tiles = n_add = 0
    for key in sorted(keys, key=split_key):
        t = tiles.get(key) or {}
        osm = _read_rows(d, key) if t.get("at") and t.get("n") else []
        if not t.get("at") and not extras.get(key):
            tiles.pop(key, None)
            write_tile(d, key, [])
            continue
        part = put_tile(d, key, osm, extras, limit_m)
        new = {k: v for k, v in t.items() if k not in ("n", "x")}
        new.update(part)
        tiles[key] = new
        n_tiles += 1
        n_add += part.get("x", 0)
    write_index(d, cfg, tiles, now)
    return n_tiles, n_add


# ---------- 連線 ----------
def _host(ep):
    return urllib.parse.urlsplit(ep).netloc or ep


def post(endpoint, query, timeout):
    data = urllib.parse.urlencode({"data": query}).encode()
    req = urllib.request.Request(endpoint, data=data, headers={
        "User-Agent": UA, "Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=timeout + 30) as r:
        return json.loads(r.read().decode("utf-8"))


def parse_response(j):
    els = j.get("elements") if isinstance(j, dict) else None
    if not isinstance(els, list):
        raise ValueError("回應沒有 elements")
    remark = (j.get("remark") or "").lower()
    if "error" in remark or "timed out" in remark or "out of memory" in remark:
        raise ValueError("Overpass：%s" % (j.get("remark") or "")[:120])  # 逾時會回「部分」結果，不能當完整的一格
    return els


def fetch_tile(cfg, query, sleep=time.sleep):
    """依序試各端點（每次一個請求、端點之間也間隔）；429 退避後整格重試；403 立刻停。"""
    backoffs = list(cfg["backoff_429_s"])
    while True:
        errs, limited = [], False
        for i, ep in enumerate(cfg["endpoints"]):
            if i:
                sleep(cfg["interval_s"])
            try:
                return parse_response(post(ep, query, cfg["query_timeout_s"]))
            except urllib.error.HTTPError as e:
                if e.code == 403:
                    raise Blocked("%s 回 HTTP 403（被拒），這次停止，避免被封 IP" % _host(ep))
                errs.append("%s HTTP %s" % (_host(ep), e.code))
                if e.code == 429:
                    limited = True
                    break
            except (urllib.error.URLError, OSError, ValueError) as e:
                errs.append("%s %s" % (_host(ep), str(getattr(e, "reason", e))[:80]))
        last = "；".join(errs) or "沒有可用的端點"  # 每個端點的錯誤都留著，才看得出是全部被擋還是單一站壞掉
        if not limited:
            raise SourceError(last)
        if not backoffs:
            raise Blocked("%s；退避後仍被限流，這次停止" % last)
        wait = backoffs.pop(0)
        log("      Overpass 限流（429），等 %d 秒再試" % wait)
        sleep(wait)


# ---------- 輸出 ----------
def out_dir(site_dir):
    return Path(site_dir) / SUBDIR


def read_index(d):
    try:
        doc = json.loads((Path(d) / "index.json").read_text(encoding="utf-8"))
        return doc if isinstance(doc.get("tiles"), dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def write_tile(d, key, pois):
    base = Path(d) / ("t_%s.json" % key)
    if pois:
        write_pair(base, pois, "data/site/%s/%s" % (SUBDIR, base.name))
    else:  # 這格沒有資料：不出檔（index 裡 n=0 就知道已抓過）
        for p in (base, base.with_suffix(".js")):
            if p.exists():
                p.unlink()


def _parse_at(s):
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def summary(cfg, tiles, now):
    """整體與各區的狀態：格數、已抓、沒抓過、過期、筆數、最舊／最新抓取時間。"""
    limit = timedelta(days=cfg["max_age_days"])

    def stat(keys):
        done = [k for k in keys if (tiles.get(k) or {}).get("at")]
        ats = [a for a in (_parse_at(tiles[k].get("at")) for k in done) if a]
        return {"tiles": len(keys), "done": len(done), "pending": len(keys) - len(done),
                "expired": sum(1 for a in ats if now - a > limit), "with_data": sum(1 for k in done if tiles[k].get("n")),
                "pois": sum(int((tiles.get(k) or {}).get("n") or 0) for k in keys),
                "extra": sum(int((tiles.get(k) or {}).get("x") or 0) for k in keys),
                "oldest": min(ats).isoformat(timespec="seconds") if ats else None,
                "newest": max(ats).isoformat(timespec="seconds") if ats else None}

    whole = stat(all_keys(cfg))
    whole["regions"] = [dict(stat(region_keys(cfg, r)), id=r["id"], name=r["name"]) for r in cfg["regions"]]
    whole["pois_all"] = sum(int(t.get("n") or 0) for t in tiles.values())  # 含已不在設定區域內的舊格子
    return whole


def tile_hash(rows):
    """格子內容的識別碼（8 碼）。CRM 的 server/poi_svc.py 用同一個算法核對，改這裡兩邊要一起改。"""
    text = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def with_hash(d, tiles):
    """每格補上 h（依現在的格子檔算）。沒資料或讀不到檔的不給 h。"""
    out = {}
    for k, t in tiles.items():
        t = {a: b for a, b in (t or {}).items() if a != "h"}
        rows = _read_rows(d, k) if t.get("n") else []
        out[k] = dict(t, h=tile_hash(rows)) if rows else t
    return out


def write_index(d, cfg, tiles, now):
    tiles = with_hash(d, tiles)
    doc = {
        "version": 2,
        "updated": now.isoformat(timespec="seconds"),
        "source": {"name": "OpenStreetMap", "via": "Overpass API", "url": "https://www.openstreetmap.org/copyright",
                   "license": "ODbL 1.0", "license_url": "https://opendatacommons.org/licenses/odbl/1-0/",
                   "attribution": "© OpenStreetMap contributors"},
        "note": "OSM 在台灣的小店收錄不完整：沒有資料要標「未收錄」，不可當成「附近沒有」。tiles 裡沒有的格子＝還沒抓過。",
        "grid": cfg["grid"],
        "key": "ix_iy；ix=floor((lon-origin_lon)/tile)，iy=floor((lat-origin_lat)/tile)；檔名 t_<ix>_<iy>.json",
        "regions": cfg["regions"],
        "fields": ["lat", "lon", "name", "cat", "kind", "sub", "src", "cls", "attr"],
        "src": dict(EXTRA_SRC, _說明="第 7 欄有值＝補充來源（不是 OSM），已和 OSM 去重；空字串或沒有第 7 欄＝OpenStreetMap。tiles[k].x＝這格的補充筆數；沒有 at＝還沒抓過 OSM"),
        "cats": CAT_NAMES,
        "subs": [{"id": x[0], "name": x[1], "icon": x[2], "color": x[3], "cat": x[4], "kinds": x[5]} for x in SUBS],   # kinds：舊格式（5 欄）用類型對應
        "taxonomy": poi_tax.taxonomy_doc(CAT_NAMES, SUBS),   # 大／中／小分類與情境（兩張地圖共用）
        "unnamed": "名稱空白＝OSM 沒有名稱（停車場、加油、廁所、ATM 等也收），畫面用細分類名稱代替",
        "query_ver": QUERY_VER,
        "max_age_days": cfg["max_age_days"],
        "tiles": {k: tiles[k] for k in sorted(tiles, key=split_key)},
        "summary": summary(cfg, tiles, now),
    }
    doc["extra_sources"] = extra_sources(d)   # 補充來源的名稱與更新日（卡片要標來源與日期）
    files, scc = write_names(d, cfg, tiles, now)
    doc["search"] = {"files": files, "n": sum(f["n"] for f in files), "note": "店名搜尋索引（一個區域一份；搜尋時先載查詢點所在的那份）"}
    lvr = lvr_area(d)
    if lvr:
        doc["lvr"] = {k: lvr[k] for k in ("asof", "since", "updated", "n", "on_map", "source", "url", "license", "note", "types", "heat", "levels", "tiles") if k in lvr}   # heat：有 d_heat.js（熱力圖）；levels：有 d_area.js、d_vill.js（各層行情）；tiles：有 d_<ix>_<iy>.js（實價登錄）的格子；各區行情在 d_index.js
    area = map_area(d)
    if area:
        doc["area"] = {"cities": area["cities"], "updated": area["updated"], "lin": sorted(area["tiles"], key=split_key),
                       "note": "lin：有 l_<ix>_<iy>.js（座標→里、鄰）的格子；cities[].file＝學區檔"}
    doc["scen_counts"] = scc   # 每個情境全區符合幾個點：太少的情境地圖上標「資料少」
    write_pair(Path(d) / "index.json", doc, "data/site/%s/index.json" % SUBDIR)
    lic = Path(d) / "LICENSE.md"
    if not lic.exists() or lic.read_text(encoding="utf-8") != LICENSE_MD:
        atomic_write(lic, LICENSE_MD)
    return doc


def extra_sources(d):
    """{來源代碼: {name, updated}}：從 data/series 的補充檔讀更新時間。"""
    out = {}
    for fn in EXTRA_FILES:
        try:
            doc = json.loads((series_dir(Path(d).parent) / fn).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        srcs = set()
        for rows in (doc.get("tiles") or {}).values():
            for r in rows:
                if len(r) > 6 and r[6]:
                    srcs.add(r[6])
        for k in sorted(srcs):
            out[k] = {"name": EXTRA_SRC.get(k, k), "updated": doc.get("updated")}
    return out


def district_centers():
    """桃園各區中心點（和天氣用同一份設定）；還沒跑過 mapbuild（沒有 map_area.json）時用。"""
    try:
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "weather.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    locs = cfg.get("locations") or cfg.get("districts") or []
    return [[x["id"], x["lat"], x["lon"]] for x in locs if isinstance(x, dict) and x.get("id") and "lat" in x and "lon" in x]


def map_area(d):
    """mapbuild 寫的 data/series/map_area.json：各區中心、格子主要屬於哪個縣市、學區檔清單；沒有＝None。"""
    try:
        doc = json.loads((series_dir(Path(d).parent) / "map_area.json").read_text(encoding="utf-8"))
        return doc if isinstance(doc.get("tiles"), dict) and isinstance(doc.get("cities"), dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def lvr_area(d):
    """pipeline/lvr.py 寫的 data/series/lvr_area.json：實登的資料截至日與有資料的格子；沒有＝None。"""
    try:
        doc = json.loads((series_dir(Path(d).parent) / "lvr_area.json").read_text(encoding="utf-8"))
        return doc if isinstance(doc.get("tiles"), list) and doc.get("asof") else None
    except (OSError, ValueError, AttributeError):
        return None


NAMES_SKIP = {"stop", "exit"}   # 公車站牌太多又重名、捷運出口只有編號，不放進搜尋


def write_names(d, cfg, tiles, now):
    """搜尋用的店名索引 names_<區域>.json／.js（地圖搜尋時才載入）：有名稱的點，不只畫面上已載入的格子。
    每格 [[名稱, 緯度偏移, 經度偏移, 小類索引], …]；偏移＝(座標−格子西南角)×1e4（約 11 m），小類索引對 taxonomy.cls 的順序。
    格子歸哪個區域：門牌最多的縣市（map_area.json），沒有就用第一個含它的設定區域。回傳 (檔案清單, 情境筆數)。"""
    g = cfg["grid"]
    ci = {c[0]: i for i, c in enumerate(poi_tax.CLS)}
    scen = [(x[0], set(x[4]), set(x[5]), set(x[6])) for x in poi_tax.SCENARIOS]
    scc = {x[0]: 0 for x in scen}
    area = map_area(d) or {}
    regs = [r["id"] for r in cfg["regions"]] or ["all"]
    first = {}
    for r in cfg["regions"]:
        for k in region_keys(cfg, r):
            first.setdefault(k, r["id"])
    parts, count = {r: {} for r in regs}, {r: 0 for r in regs}
    for key in sorted(tiles, key=split_key):
        if not (tiles[key] or {}).get("n"):
            continue
        try:
            rows = json.loads((Path(d) / ("t_%s.json" % key)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        ix, iy = split_key(key)
        la0, lo0 = g["origin_lat"] + iy * g["tile"], g["origin_lon"] + ix * g["tile"]
        keep = []
        for r in rows if isinstance(rows, list) else []:
            c = r[7] if len(r) > 7 else ""
            at = set(str(r[8] if len(r) > 8 else "").split(",")) - {""}
            for sid, cl, anyset, noneset in scen:
                if c in cl and (not anyset or at & anyset) and not (at & noneset):
                    scc[sid] += 1
            if len(r) < 3 or not r[2] or c in NAMES_SKIP:
                continue
            keep.append([r[2], round((r[0] - la0) * 1e4), round((r[1] - lo0) * 1e4), ci.get(c, -1)])
        if keep:
            rid = (area.get("region_of") or {}).get((area.get("tiles") or {}).get(key)) or first.get(key) or regs[0]
            rid = rid if rid in parts else regs[0]
            parts[rid][key] = keep
            count[rid] += len(keep)
    ds = area.get("districts") or district_centers()
    names = {r["id"]: r["name"] for r in cfg["regions"]}
    files = []
    for rid in regs:
        fn = "names_%s.json" % rid
        doc = {"version": 2, "updated": now.isoformat(timespec="seconds"), "region": rid, "grid": g, "n": count[rid], "scale": 1e4,
               "fields": ["name", "dlat", "dlon", "cls"], "cls": [c[0] for c in poi_tax.CLS],
               "note": "搜尋用；公車站牌、捷運出口與沒有名稱的點不放。授權同格子（OSM ODbL；補充來源依政府資料開放授權）。",
               "districts": ds, "districts_note": "各區中心點（門牌的平均位置）；搜尋結果標「約○○區」＝離哪個中心最近，邊界附近可能不準", "tiles": parts[rid]}
        write_pair(Path(d) / fn, doc, "data/site/%s/%s" % (SUBDIR, fn))
        files.append({"id": rid, "name": names.get(rid, ""), "file": fn, "n": count[rid], "tiles": sorted(parts[rid], key=split_key)})
    for old in ("names.json", "names.js"):   # 舊版單一檔（2026-12-24 起依區域拆）
        if (Path(d) / old).exists():
            (Path(d) / old).unlink()
    return files, scc


# ---------- 排程 ----------
def plan(cfg, tiles, now):
    """要抓的格子（全部，未截斷）：沒抓過的優先（依設定順序），其次舊版查詢抓的（tiles[k].q < QUERY_VER），
    再來過期的；後兩者都是最舊的先。"""
    limit = timedelta(days=cfg["max_age_days"])
    never, oldq, expired = [], [], []
    for k in all_keys(cfg):
        t = tiles.get(k)
        if not t or not t.get("at"):   # 只有補充點、還沒抓過 OSM 的也算沒抓過
            never.append(k)
            continue
        at = _parse_at(t.get("at"))
        if int(t.get("q") or 1) < QUERY_VER:
            oldq.append((at.isoformat() if at else "", k))
        elif at is None or now - at >= limit:
            expired.append((at.isoformat() if at else "", k))
    oldq.sort()
    expired.sort()
    return never + [k for _, k in oldq] + [k for _, k in expired]


def refresh(cfg, site_dir, now, sleep=time.sleep, clock=time.monotonic, on_item=None):
    """補抓過期或沒抓過的格子。回傳 {fetched, failed, errors, stopped, due, summary, updated}。
    成功的格子立刻寫檔；最後（即使中途停止）寫 index。失敗的格子保留舊檔與舊時間。"""
    d = out_dir(site_dir)
    old = read_index(d)
    tiles = dict((old or {}).get("tiles") or {})
    due = plan(cfg, tiles, now)
    todo = due[:cfg["max_tiles_per_run"]]
    extras = load_extras(site_dir)
    res = {"fetched": [], "failed": [], "errors": [], "stopped": None, "due": len(due), "planned": len(todo)}
    t0, fails = clock(), 0
    try:
        for k, key in enumerate(todo, 1):
            if k > 1:
                if clock() - t0 > cfg["time_budget_s"]:
                    res["stopped"] = "time"
                    break
                sleep(cfg["interval_s"])
            if on_item:
                on_item(k, key)
            ix, iy = split_key(key)
            try:
                els = fetch_tile(cfg, build_query(*tile_bbox(cfg, ix, iy), cfg["query_timeout_s"]), sleep=sleep)
            except Blocked as e:
                res["failed"].append(key)
                res["errors"].append("格 %s：%s" % (key, e))
                res["stopped"] = "blocked"
                break
            except SourceError as e:
                res["failed"].append(key)
                res["errors"].append("格 %s：%s" % (key, e))
                fails += 1
                if fails >= cfg["max_consecutive_fail"]:
                    res["stopped"] = "fail"
                    res["errors"].append("連續 %d 格失敗，這次停止" % fails)
                    break
                continue
            fails = 0
            pois = tile_pois(cfg, key, els)
            t = tiles.get(key) or {}
            prev = int(t.get("n") or 0) - int(t.get("x") or 0) if t.get("at") else 0   # 只比 OSM 的筆數（不含補充點）
            if prev >= MIN_GUARD and len(pois) < prev * cfg["min_keep_ratio"]:
                res["failed"].append(key)
                res["errors"].append("格 %s：筆數從 %d 掉到 %d，保留舊資料" % (key, prev, len(pois)))
                continue
            tiles[key] = dict(put_tile(d, key, pois, extras), at=now.isoformat(timespec="seconds"), q=QUERY_VER)
            res["fetched"].append(key)
    finally:
        if res["fetched"] or old is None:
            doc = write_index(d, cfg, tiles, now)
        else:
            doc = old
            doc["summary"] = summary(cfg, tiles, now)  # 過期格數會隨時間變，回報用最新的
    res["summary"] = doc["summary"]
    res["updated"] = doc.get("updated")
    return res


def import_cache(cfg, cache_dir, site_dir, now, cache_origin=(24.40, 120.95), cache_tile=0.04, rebuild=False):
    """field-map/cache/raw_<ix>_<iy>.json（field-map 自己的格網）→ 本格網的輸出；抓取時間＝快取檔修改時間。
    已有較新資料的格子不覆蓋；rebuild=True 時抓取時間相同的也重做（換分類規則後用）。
    快取是舊版查詢抓的，標 q=1（之後排程會照順序用新查詢重抓）。回傳 (匯入格數, 略過格數)。"""
    g = cfg["grid"]
    if abs(cache_tile - g["tile"]) > 1e-9:
        raise ValueError("快取格子大小 %s 和設定 %s 不同" % (cache_tile, g["tile"]))
    ox, oy = (cache_origin[1] - g["origin_lon"]) / g["tile"], (cache_origin[0] - g["origin_lat"]) / g["tile"]
    if abs(ox - round(ox)) > 1e-6 or abs(oy - round(oy)) > 1e-6:
        raise ValueError("快取格網原點和設定的格網對不齊")
    ox, oy = round(ox), round(oy)
    d = out_dir(site_dir)
    tiles = dict((read_index(d) or {}).get("tiles") or {})
    extras = load_extras(site_dir)
    n_in, n_skip = 0, 0
    for p in sorted(Path(cache_dir).glob("raw_*_*.json")):
        try:
            cx, cy = (int(x) for x in p.stem[4:].split("_"))
            els = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            n_skip += 1
            continue
        key = "%d_%d" % (cx + ox, cy + oy)
        at = datetime.fromtimestamp(p.stat().st_mtime, TZ).replace(microsecond=0)
        cur = _parse_at((tiles.get(key) or {}).get("at"))
        if cur and (cur > at or (cur == at and not rebuild)):
            n_skip += 1
            continue
        pois = tile_pois(cfg, key, els if isinstance(els, list) else [])
        tiles[key] = dict(put_tile(d, key, pois, extras), at=at.isoformat(), q=1)
        n_in += 1
    write_index(d, cfg, tiles, now)
    return n_in, n_skip


def upgrade(cfg, site_dir, now):
    """把還是舊格式（5 欄）的格子檔補上細分類（不連網；類型→細分類）。回傳改了幾格。"""
    d = out_dir(site_dir)
    tiles = dict((read_index(d) or {}).get("tiles") or {})
    n = 0
    for key, t in tiles.items():
        f = d / ("t_%s.json" % key)
        if not t.get("n") or not f.exists():
            continue
        try:
            rows = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows, changed = upgrade_rows(rows if isinstance(rows, list) else [])
        if changed:
            write_tile(d, key, rows)
            n += 1
    if n:   # 沒有改到格子就不重寫 index（更新時間不動）
        write_index(d, cfg, tiles, now)
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--status", action="store_true", help="只看狀態，不連網")
    ap.add_argument("--plan", action="store_true", help="列出下次要抓的格子，不連網")
    ap.add_argument("--max", type=int, help="這次最多抓幾格（覆寫設定）")
    ap.add_argument("--from-cache", help="field-map 的 cache 資料夾（raw_<ix>_<iy>.json）")
    ap.add_argument("--rebuild", action="store_true", help="和 --from-cache 一起用：抓取時間相同的格子也重做（換分類規則後用）")
    ap.add_argument("--upgrade", action="store_true", help="把舊格式（沒有細分類）的格子檔補上細分類，不連網")
    ap.add_argument("--cache-origin", default="24.40,120.95", help="快取的格網原點「南,西」（field-map 預設 24.40,120.95）")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(a.root)
    try:
        raw = json.loads((root / "config" / "poi.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log("讀不到 config/poi.json：%s" % e)
        return 1
    cfg = load_cfg(raw)
    if a.max:
        cfg["max_tiles_per_run"] = max(1, a.max)
    site, now = root / "data" / "site", datetime.now(TZ).replace(microsecond=0)
    if a.from_cache:
        lat, lon = (float(x) for x in a.cache_origin.split(","))
        n_in, n_skip = import_cache(cfg, a.from_cache, site, now, cache_origin=(lat, lon), rebuild=a.rebuild)
        log("匯入 %d 格、略過 %d 格" % (n_in, n_skip))
    if a.upgrade:
        log("補細分類 %d 格" % upgrade(cfg, site, now))
    tiles = (read_index(out_dir(site)) or {}).get("tiles") or {}
    if a.status or a.from_cache or a.upgrade:
        s = summary(cfg, tiles, now)
        for r in s["regions"]:
            log("%s：%d 格｜已抓 %d（有資料 %d）｜沒抓過 %d｜過期 %d｜%d 筆｜最舊 %s｜最新 %s"
                % (r["name"], r["tiles"], r["done"], r["with_data"], r["pending"], r["expired"], r["pois"], r["oldest"], r["newest"]))
        return 0
    if a.plan:
        due = plan(cfg, tiles, now)
        log("待補 %d 格，下次抓：%s" % (len(due), "、".join(due[:cfg["max_tiles_per_run"]]) or "（無）"))
        return 0
    if not cfg["enabled"]:
        log("config/poi.json 的 enabled=false，略過")
        return 0
    n = min(len(plan(cfg, tiles, now)), cfg["max_tiles_per_run"])
    res = refresh(cfg, site, now, on_item=lambda k, key: log("  [%d/%d] 格 %s" % (k, n, key)))
    log("完成：抓 %d 格、失敗 %d 格、待補 %d 格%s" % (len(res["fetched"]), len(res["failed"]), res["due"] - len(res["fetched"]),
                                            "；停止原因：" + res["stopped"] if res["stopped"] else ""))
    for m in res["errors"][:10]:
        log("[警告] " + m)
    return 2 if res["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
