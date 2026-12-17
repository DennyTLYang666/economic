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
  index.json／.js     格網、區域、分類、每格 {n: 筆數, at: 抓取時間}、summary（格數、筆數、最舊／最新）
  t_<ix>_<iy>.json／.js  一格的 POI，每筆 [緯度, 經度, 名稱, 分類, 類型]；沒有資料的格子不出檔（index 裡 n=0）
  LICENSE.md          ODbL 授權說明（資料是 OSM 的衍生資料庫，公開時須以 ODbL 提供並標示來源）
  ix＝floor((經度 − origin_lon) ÷ tile)、iy＝floor((緯度 − origin_lat) ÷ tile)。index 的 tiles 裡沒有的格子＝還沒抓過（顯示「沒有機能資料」，不可當成「附近沒有」）。

單獨執行（在 eco-data 資料夾）：
  python -m pipeline.poi --status                     # 看各區格數、待補格數，不連網
  python -m pipeline.poi --plan                       # 列出下次會抓哪些格，不連網
  python -m pipeline.poi --max 5                      # 實際補抓最多 5 格
  python -m pipeline.poi --from-cache ../field-map/cache   # 把 field-map 已抓的原始快取轉成輸出（不連網；抓取時間＝快取檔時間）
"""
import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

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
CATS = {
    "food": ["restaurant", "cafe", "fast_food", "food_court"],
    "daily": ["supermarket", "convenience", "marketplace", "mall", "department_store"],
    "transit": ["bus_stop", "station", "parking", "fuel", "bicycle_rental"],
    "health": ["hospital", "clinic", "pharmacy", "doctors", "dentist"],
    "culture": ["attraction", "museum", "viewpoint", "gallery", "place_of_worship", "park"],
    "other": ["bank", "post_office", "police", "fire_station", "school", "kindergarten"],
}
CAT_NAMES = {"food": "餐飲", "daily": "日常", "transit": "交通", "health": "醫療", "culture": "文化", "other": "其他"}
KIND_KEYS = ["amenity", "shop", "tourism", "historic", "leisure", "highway", "railway", "public_transport"]
AMENITY_EXCLUDE = ("bench|waste_basket|bicycle_parking|parking_space|vending_machine|shelter|"
                   "drinking_water|post_box|recycling|toilets|waste_disposal")

LICENSE_MD = """# 地圖機能資料（data/site/poi/）授權說明

本資料夾的 POI（店家、車站、醫院、學校等機能點）取自 **OpenStreetMap**，經 Overpass API 查詢後由 eco-data 整理（分格、分類、只留有名稱的點）。

- 原始資料：© OpenStreetMap contributors — https://www.openstreetmap.org/copyright
- 本資料夾是 OpenStreetMap 的**衍生資料庫**，依 **Open Database License（ODbL）1.0** 提供：https://opendatacommons.org/licenses/odbl/1-0/
  - 你可以自由使用、分享、改作；公開使用時須標示「© OpenStreetMap contributors」。
  - 若公開散布改作後的資料庫，須同樣以 ODbL 提供。
- 每筆格式：`[緯度, 經度, 名稱, 分類, 類型]`；分類 food 餐飲、daily 日常、transit 交通、health 醫療、culture 文化、other 其他；類型是 OSM 的標籤值（例如 convenience、bus_stop）。
- 每格的抓取時間在 `index.json` 的 `tiles`；資料可能過期或不完整（OSM 在台灣的小店收錄不完整），**沒有資料不代表附近沒有**。
- 本資料夾不含任何客戶或個人資料。

---
This folder contains POI data extracted from OpenStreetMap (© OpenStreetMap contributors), made available under the Open Database License (ODbL) 1.0.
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
        '["tourism"]["tourism"!~"information"]',
        '["historic"]',
        '["leisure"~"park|garden|playground|fitness_centre|sports_centre"]',
        '["highway"="bus_stop"]',
        '["railway"~"station|halt|tram_stop|subway_entrance"]',
        '["public_transport"="station"]',
    ]
    body = "".join("nwr%s%s;" % (f, box) for f in filters)
    return "[out:json][timeout:%d];(%s);out center tags;" % (timeout, body)


def classify(tags):
    vals = {tags.get(k) for k in KIND_KEYS if tags.get(k)}
    for cid, keys in CATS.items():
        for k in keys:
            if k in vals:
                return cid, k
    for k in KIND_KEYS:
        if tags.get(k):
            return "other", tags[k]
    return "other", ""


def to_poi(el):
    t = el.get("tags") or {}
    lat = el.get("lat", (el.get("center") or {}).get("lat"))
    lon = el.get("lon", (el.get("center") or {}).get("lon"))
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    name = t.get("name:zh") or t.get("name:zh-TW") or t.get("name") or t.get("brand") or t.get("operator") or ""
    name = " ".join(str(name).split())
    if not name:
        return None
    cat, kind = classify(t)
    return [round(lat, 5), round(lon, 5), name[:80], cat, str(kind)[:40]]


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
    out.sort(key=lambda p: (p[0], p[1], p[2]))
    return out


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
        done = [k for k in keys if k in tiles]
        ats = [a for a in (_parse_at(tiles[k].get("at")) for k in done) if a]
        return {"tiles": len(keys), "done": len(done), "pending": len(keys) - len(done),
                "expired": sum(1 for a in ats if now - a > limit), "with_data": sum(1 for k in done if tiles[k].get("n")),
                "pois": sum(int(tiles[k].get("n") or 0) for k in done),
                "oldest": min(ats).isoformat(timespec="seconds") if ats else None,
                "newest": max(ats).isoformat(timespec="seconds") if ats else None}

    whole = stat(all_keys(cfg))
    whole["regions"] = [dict(stat(region_keys(cfg, r)), id=r["id"], name=r["name"]) for r in cfg["regions"]]
    whole["pois_all"] = sum(int(t.get("n") or 0) for t in tiles.values())  # 含已不在設定區域內的舊格子
    return whole


def write_index(d, cfg, tiles, now):
    doc = {
        "version": 1,
        "updated": now.isoformat(timespec="seconds"),
        "source": {"name": "OpenStreetMap", "via": "Overpass API", "url": "https://www.openstreetmap.org/copyright",
                   "license": "ODbL 1.0", "license_url": "https://opendatacommons.org/licenses/odbl/1-0/",
                   "attribution": "© OpenStreetMap contributors"},
        "note": "OSM 在台灣的小店收錄不完整：沒有資料要標「未收錄」，不可當成「附近沒有」。tiles 裡沒有的格子＝還沒抓過。",
        "grid": cfg["grid"],
        "key": "ix_iy；ix=floor((lon-origin_lon)/tile)，iy=floor((lat-origin_lat)/tile)；檔名 t_<ix>_<iy>.json",
        "regions": cfg["regions"],
        "fields": ["lat", "lon", "name", "cat", "kind"],
        "cats": CAT_NAMES,
        "max_age_days": cfg["max_age_days"],
        "tiles": {k: tiles[k] for k in sorted(tiles, key=split_key)},
        "summary": summary(cfg, tiles, now),
    }
    write_pair(Path(d) / "index.json", doc, "data/site/%s/index.json" % SUBDIR)
    lic = Path(d) / "LICENSE.md"
    if not lic.exists() or lic.read_text(encoding="utf-8") != LICENSE_MD:
        atomic_write(lic, LICENSE_MD)
    return doc


# ---------- 排程 ----------
def plan(cfg, tiles, now):
    """要抓的格子（全部，未截斷）：沒抓過的優先（依設定順序），其次過期的（最舊的先）。"""
    limit = timedelta(days=cfg["max_age_days"])
    never, expired = [], []
    for k in all_keys(cfg):
        t = tiles.get(k)
        if not t:
            never.append(k)
            continue
        at = _parse_at(t.get("at"))
        if at is None or now - at >= limit:
            expired.append((at.isoformat() if at else "", k))
    expired.sort()
    return never + [k for _, k in expired]


def refresh(cfg, site_dir, now, sleep=time.sleep, clock=time.monotonic, on_item=None):
    """補抓過期或沒抓過的格子。回傳 {fetched, failed, errors, stopped, due, summary, updated}。
    成功的格子立刻寫檔；最後（即使中途停止）寫 index。失敗的格子保留舊檔與舊時間。"""
    d = out_dir(site_dir)
    old = read_index(d)
    tiles = dict((old or {}).get("tiles") or {})
    due = plan(cfg, tiles, now)
    todo = due[:cfg["max_tiles_per_run"]]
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
            prev = int((tiles.get(key) or {}).get("n") or 0)
            if prev >= MIN_GUARD and len(pois) < prev * cfg["min_keep_ratio"]:
                res["failed"].append(key)
                res["errors"].append("格 %s：筆數從 %d 掉到 %d，保留舊資料" % (key, prev, len(pois)))
                continue
            write_tile(d, key, pois)
            tiles[key] = {"n": len(pois), "at": now.isoformat(timespec="seconds")}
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


def import_cache(cfg, cache_dir, site_dir, now, cache_origin=(24.40, 120.95), cache_tile=0.04):
    """field-map/cache/raw_<ix>_<iy>.json（field-map 自己的格網）→ 本格網的輸出；抓取時間＝快取檔修改時間。
    已有較新資料的格子不覆蓋。回傳 (匯入格數, 略過格數)。"""
    g = cfg["grid"]
    if abs(cache_tile - g["tile"]) > 1e-9:
        raise ValueError("快取格子大小 %s 和設定 %s 不同" % (cache_tile, g["tile"]))
    ox, oy = (cache_origin[1] - g["origin_lon"]) / g["tile"], (cache_origin[0] - g["origin_lat"]) / g["tile"]
    if abs(ox - round(ox)) > 1e-6 or abs(oy - round(oy)) > 1e-6:
        raise ValueError("快取格網原點和設定的格網對不齊")
    ox, oy = round(ox), round(oy)
    d = out_dir(site_dir)
    tiles = dict((read_index(d) or {}).get("tiles") or {})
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
        if cur and cur >= at:
            n_skip += 1
            continue
        pois = tile_pois(cfg, key, els if isinstance(els, list) else [])
        write_tile(d, key, pois)
        tiles[key] = {"n": len(pois), "at": at.isoformat()}
        n_in += 1
    write_index(d, cfg, tiles, now)
    return n_in, n_skip


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--status", action="store_true", help="只看狀態，不連網")
    ap.add_argument("--plan", action="store_true", help="列出下次要抓的格子，不連網")
    ap.add_argument("--max", type=int, help="這次最多抓幾格（覆寫設定）")
    ap.add_argument("--from-cache", help="field-map 的 cache 資料夾（raw_<ix>_<iy>.json）")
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
        n_in, n_skip = import_cache(cfg, a.from_cache, site, now, cache_origin=(lat, lon))
        log("匯入 %d 格、略過 %d 格" % (n_in, n_skip))
    tiles = (read_index(out_dir(site)) or {}).get("tiles") or {}
    if a.status or a.from_cache:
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
