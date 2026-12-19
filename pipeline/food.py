# -*- coding: utf-8 -*-
"""地圖機能的補充來源：OSM 沒收錄的在地美食（Denny 2026-12-18：竹圍漁港雙胞胎這類平民美食很重要）。

來源（都是政府資料開放授權條款第 1 版；畫面要標示來源）：
  tour    交通部觀光署 觀光資訊資料庫「餐飲」（data.gov.tw 7779）：各縣市推薦的餐廳，有座標，每天更新。
  fda     衛福部食藥署「食品業者登錄資料集」（data.gov.tw 8938）的「餐飲場所」：有登錄的餐飲業者，只有地址，每年一月更新。
          地址用桃園市門牌位置坐標（pipeline/addrgeo.py，整份下載後本機比對，不送地址到外部）轉座標，只收比對到「門牌」的（誤差小）。
          名稱是登記名稱，可能和招牌不同；連鎖超商總公司名稱（統一超商…）、外送合約平台、學校與機關的廚房不收。
  manual  config/poi_extra.json 的 manual：手動補的店（名稱＋地址或座標），OSM 和上面兩個都沒有時用。

去重（Denny：不要重覆展示）：
  補充來源彼此之間：手動 > 觀光署 > 食藥署（距離 80 公尺內、名稱一個包含另一個＝同一家）。
  和 OSM：寫格子時（poi.put_tile）再比一次，OSM 有的就不放。連鎖店（同一登記名稱 chain_min 家以上，名稱是公司名、對不上店名）
          改用距離：40 公尺內 OSM 有餐飲、超商、超市的點就不放。

輸出：data/series/poi_extra.json（依格子分好的補充點）；poi.apply_extras 併進 data/site/poi/ 的格子檔（第 7 欄＝來源）。

單獨執行（在 eco-data 資料夾）：
  python -m pipeline.food            # 下載三個來源、產生補充點、併進格子（約 2 分鐘，要下載約 110 MB）
  python -m pipeline.food --status   # 只看目前的補充點筆數，不連網
"""
import argparse
import csv
import io
import json
import re
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from . import addrgeo, poi
from .common import ROOT, TZ, SourceError, atomic_write, http_get, url

DEFAULT = {
    "enabled": True,
    "cities": ["桃園市"],           # 食藥署資料要有門牌坐標才能用：目前只有桃園市（addrgeo）
    "max_age_days": 30,             # 日更時，補充點超過這麼多天才重做（來源一年／一天更新，但下載量大）
    "dedupe_m": 80,
    "fda_levels": ["門牌"],         # 只收比對到門牌的（近似門牌、路段誤差約 400～550 公尺，不收）
    "exclude": ["統一超商", "全家便利商店", "萊爾富", "富達零售", "來來超商", "全聯實業", "外送合約平台", "外送平台",
                "國民小學", "國民中學", "高級中學", "高級中等學校", "大學", "學院", "幼兒園", "托嬰", "醫院", "國軍", "營區",
                "監獄", "看守所", "公所", "員工餐廳", "國小", "國中", "高中", "高職", "學校", "實驗教育", "附設", "部隊", "空軍", "陸軍", "海軍",
                "憲兵", "消防", "警察", "教養院", "安養", "長照", "護理之家", "托育", "補習班", "安親"],
    "chain_min": 15,                # 同一個登記名稱在範圍內有這麼多家＝連鎖（名稱是公司名，和 OSM 的店名對不上）：40 公尺內 OSM 有餐飲點就不放
    "manual": [],
}
SRC_ORDER = {"manual": 0, "tour": 1, "fda": 2}


def log(msg):
    print(msg, flush=True)


def load_cfg(doc):
    cfg = dict(DEFAULT, **(doc or {}))
    cfg["cities"] = [str(c) for c in cfg.get("cities") or []]
    cfg["max_age_days"] = max(1, int(cfg.get("max_age_days") or DEFAULT["max_age_days"]))
    cfg["dedupe_m"] = max(10, int(cfg.get("dedupe_m") or DEFAULT["dedupe_m"]))
    cfg["exclude"] = [str(x) for x in cfg.get("exclude") or []]
    cfg["chain_min"] = max(2, int(cfg.get("chain_min") or DEFAULT["chain_min"]))
    cfg["manual"] = [m for m in cfg.get("manual") or [] if isinstance(m, dict) and m.get("name")]
    return cfg


def clean_name(s):
    s = " ".join(str(s or "").split())
    s = re.sub(r"(股份)?有限公司$", "", s).strip()
    s = re.sub(r"(國際餐飲|國際)$", "", s).strip() or s   # 「八方雲集國際」→「八方雲集」
    return s[:80]


def sub_of(name, hint=None):
    """名稱 → 餐飲中類（依 pipeline/poi_tax.py 的名稱規則推測；hint＝手動補充填的 food／drink）。"""
    return row(0, 0, name, "manual", hint)[5]


def row(lat, lon, name, src, hint=None):
    """補充點：9 欄（和格子同格式）。只有名稱，小類一律是推測（屬性帶「~」）。"""
    r = poi.make_row(float(lat), float(lon), clean_name(name), "restaurant", "meal", src)   # 先看名稱
    if hint == "drink" and r[7] == "meal_other":   # 名稱看不出來、手動補充說是飲料
        r = poi.make_row(float(lat), float(lon), clean_name(name), "beverages", "drink", src)
        r[7], r[5] = "drink_other", "drink"
    if "~" not in r[8].split(","):
        r[8] = ",".join(["~"] + [x for x in r[8].split(",") if x])
    return r


def _in_cities(addr, cities):
    a = str(addr or "").replace("臺", "台").replace("桃園縣", "桃園市")
    return any(a.startswith(c.replace("臺", "台")) for c in cities)


# ---------- 來源 ----------
def parse_tour(blob, cities):
    """觀光資訊資料庫 餐飲（Restaurant-json.zip）→ 列。只收設定城市、有座標的。"""
    z = zipfile.ZipFile(io.BytesIO(blob))
    name = next((n for n in z.namelist() if n.lower().startswith("restaurantlist") and n.lower().endswith(".json")), None)
    if not name:
        raise SourceError("觀光餐飲壓縮檔裡沒有 RestaurantList.json")
    items = json.loads(z.read(name).decode("utf-8-sig"))
    while isinstance(items, dict):
        items = next((v for v in items.values() if isinstance(v, (list, dict))), [])
    out = []
    for x in items or []:
        pa = x.get("PostalAddress") or {}
        lat, lon, nm = x.get("PositionLat"), x.get("PositionLon"), x.get("RestaurantName")
        if not nm or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or not lat or not lon:
            continue
        if not _in_cities(str(pa.get("City") or "") + str(pa.get("StreetAddress") or ""), cities):
            continue
        out.append(row(lat, lon, nm, "tour"))
    return out


def parse_fda(blob, cities, exclude):
    """食品業者登錄（CSV 壓縮檔）→ [(名稱, 地址)]：只收「餐飲場所」、設定城市、不在排除名單的；同名同址只留一筆。"""
    z = zipfile.ZipFile(io.BytesIO(blob))
    name = next((n for n in z.namelist() if n.lower().endswith(".csv")), None)
    if not name:
        raise SourceError("食品業者登錄壓縮檔裡沒有 CSV")
    out, seen = [], set()
    with z.open(name) as fh:
        r = csv.reader(io.TextIOWrapper(fh, encoding="utf-8-sig", errors="replace"))
        head = next(r, [])
        try:
            iname, iaddr, ikind = head.index("公司或商業登記名稱"), head.index("業者地址"), head.index("登錄項目")
        except ValueError:
            raise SourceError("食品業者登錄的欄位不見了（%s）" % "、".join(head[:6]))
        for x in r:
            if len(x) <= max(iname, iaddr, ikind) or x[ikind] != "餐飲場所":
                continue
            nm, ad = x[iname].strip(), x[iaddr].strip()
            if not nm or not _in_cities(ad, cities) or any(e in nm for e in exclude):
                continue
            k = (nm, ad)
            if k not in seen:
                seen.add(k)
                out.append(k)
    return out


def geocode_fda(pairs, addr_raw, levels, chain_min=15):
    """[(名稱, 地址)] → 列；只收精度在 levels 裡的。連鎖（同名 chain_min 家以上）的列第 8 欄標 1。回傳 (列, 統計)。"""
    hits = addrgeo.geocode([a for _, a in pairs], addr_raw) if pairs else {}
    many = {n for n, c in __import__("collections").Counter(n for n, _ in pairs).items() if c >= chain_min}
    out, stat = [], {"total": len(pairs), "kept": 0, "imprecise": 0, "missing": 0, "chain_names": len(many)}
    for nm, ad in pairs:
        h = hits.get(ad)
        if not h:
            stat["missing"] += 1
        elif h[2] not in levels:
            stat["imprecise"] += 1
        else:
            out.append(row(h[0], h[1], nm, "fda") + ([1] if nm in many else []))
            stat["kept"] += 1
    return out, stat


def manual_rows(items, addr_raw):
    """手動補充：有 lat/lon 直接用；只有地址就用門牌比對（門牌或近似門牌才收）。回傳 (列, 沒放進去的名稱)。"""
    out, miss = [], []
    need = [m["address"] for m in items if m.get("address") and not (m.get("lat") and m.get("lon"))]
    hits = addrgeo.geocode(need, addr_raw) if need and addr_raw else {}
    for m in items:
        if m.get("lat") and m.get("lon"):
            out.append(row(m["lat"], m["lon"], m["name"], "manual", m.get("sub")))
            continue
        h = hits.get(m.get("address"))
        if h and h[2] in ("門牌", "近似門牌"):
            out.append(row(h[0], h[1], m["name"], "manual", m.get("sub")))
        else:
            miss.append(m["name"])
    return out, miss


def merge_sources(rows, limit_m):
    """補充來源彼此去重：手動 > 觀光署 > 食藥署；同來源裡同名同座標的也去掉。"""
    rows = sorted(rows, key=lambda r: SRC_ORDER.get(r[6], 9))
    kept = []
    g = {}
    for r in rows:
        a, b = int(r[0] * 1000), int(r[1] * 1000)
        near = [x for i in range(-5, 6) for j in range(-5, 6) for x in g.get((a + i, b + j), ())]
        if any(poi.same_place(r, x, limit_m) or (x[2] == r[2] and abs(x[0] - r[0]) < 1e-4 and abs(x[1] - r[1]) < 1e-4) for x in near):
            continue
        kept.append(r)
        g.setdefault((a, b), []).append(r)
    return kept


def by_tile(pcfg, rows):
    keys = set(poi.all_keys(pcfg))
    out = {}
    for r in rows:
        k = "%d_%d" % poi.tile_of(pcfg, r[0], r[1])
        if k in keys:   # 設定區域外的不放
            out.setdefault(k, []).append(r)
    return out


# ---------- 整體 ----------
def extra_path(root):
    return Path(root) / "data" / "series" / poi.EXTRA_FILE


def read_doc(root):
    try:
        return json.loads(extra_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def due(cfg, root, now):
    d = read_doc(root)
    try:
        return not d or now - datetime.fromisoformat(d["updated"]) >= timedelta(days=cfg["max_age_days"])
    except (KeyError, TypeError, ValueError):
        return True


def refresh(cfg, pcfg, root, now, get=http_get):
    """下載來源 → 補充點 → 存 data/series/poi_extra.json → 併進格子。
    任一來源失敗：用上一次存的那個來源的點（不讓整批補充點消失）；全部失敗就不動舊檔。回傳狀態。"""
    old = read_doc(root) or {}
    old_rows = [poi.norm_extra(r) for rows in (old.get("tiles") or {}).values() for r in rows]
    st = {"sources": {}, "errors": []}
    rows = []
    addr_raw = None
    try:   # 食藥署與手動補充都要用門牌坐標轉地址
        addr_raw, ver = addrgeo.fetch()
        st["sources"]["addr"] = {"ok": True, "version": ver}
    except (SourceError, OSError, ValueError) as e:
        st["sources"]["addr"] = {"ok": False, "error": str(e)[:200]}
        st["errors"].append("門牌坐標：%s" % str(e)[:160])
    for src, key, fn in (("tour", "FOOD_TOUR", lambda b: parse_tour(b, cfg["cities"])),
                         ("fda", "FOOD_FDA", None)):
        try:
            if src == "fda" and addr_raw is None:
                raise SourceError("沒有門牌坐標，地址轉不了座標")
            blob = get(url(key), timeout=180)
            if src == "tour":
                got = fn(blob)
                st["sources"][src] = {"ok": True, "rows": len(got)}
            else:
                got, stat = geocode_fda(parse_fda(blob, cfg["cities"], cfg["exclude"]), addr_raw, cfg["fda_levels"], cfg["chain_min"])
                st["sources"][src] = dict(stat, ok=True, rows=len(got))
            if not got:
                raise SourceError("沒有資料")
            rows += got
        except (SourceError, OSError, ValueError, zipfile.BadZipFile, KeyError) as e:
            keep = [r for r in old_rows if r[6] == src]
            st["sources"][src] = {"ok": False, "error": str(e)[:200], "kept_old": len(keep)}
            st["errors"].append("%s：%s（沿用舊的 %d 筆）" % (poi.EXTRA_SRC[src], str(e)[:160], len(keep)))
            rows += keep
    man, miss = manual_rows(cfg["manual"], addr_raw)
    rows += man
    st["sources"]["manual"] = {"ok": not miss, "rows": len(man), "missing": miss}
    if miss:
        st["errors"].append("手動補充找不到座標：%s（地址要寫到門牌號，或直接填 lat/lon）" % "、".join(miss[:5]))
    if not any(v.get("ok") for k, v in st["sources"].items() if k in ("tour", "fda")) and not man:
        st["ok"] = False
        return st
    merged = merge_sources(rows, cfg["dedupe_m"])
    tiles = by_tile(pcfg, merged)
    doc = {"version": 1, "updated": now.isoformat(timespec="seconds"),
           "sources": {k: {"name": poi.EXTRA_SRC.get(k, k), **v} for k, v in st["sources"].items()},
           "license": "政府資料開放授權條款－第 1 版（https://data.gov.tw/license）；手動補充為 eco-data 自建",
           "note": "OSM 沒收錄的在地美食；寫進 data/site/poi/ 格子時再和 OSM 去重。食藥署的名稱是登記名稱，可能和招牌不同。",
           "fields": ["lat", "lon", "name", "cat", "kind", "sub", "src", "cls", "attr", "chain"],
           "count": sum(len(v) for v in tiles.values()), "tiles": {k: tiles[k] for k in sorted(tiles, key=poi.split_key)}}
    extra_path(root).parent.mkdir(parents=True, exist_ok=True)
    atomic_write(extra_path(root), json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    n_tiles, n_add = poi.apply_extras(pcfg, Path(root) / "data" / "site", now, tiles, cfg["dedupe_m"])
    st.update(ok=not st["errors"], count=doc["count"], merged=n_add, tiles=n_tiles, updated=doc["updated"])
    return st


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--status", action="store_true", help="只看目前的補充點，不連網")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(a.root)
    read = lambda n: json.loads((root / "config" / n).read_text(encoding="utf-8")) if (root / "config" / n).exists() else {}
    cfg, pcfg = load_cfg(read("poi_extra.json")), poi.load_cfg(read("poi.json"))
    if a.status:
        d = read_doc(root)
        log("沒有補充點" if not d else "補充點 %d 筆（%s）：%s" % (d["count"], d["updated"], "；".join(
            "%s %s" % (v.get("name"), v.get("rows", v.get("error"))) for v in d["sources"].values())))
        return 0
    st = refresh(cfg, pcfg, root, datetime.now(TZ).replace(microsecond=0))
    for k, v in st["sources"].items():
        log("  %s：%s" % (poi.EXTRA_SRC.get(k, k), json.dumps(v, ensure_ascii=False)))
    for e in st["errors"]:
        log("  ! " + e)
    if st.get("ok") is False and "count" not in st:
        log("全部來源失敗，舊資料不動")
        return 1
    log("補充點 %d 筆，併進格子後留下 %d 筆（其餘和 OSM 重複）" % (st["count"], st["merged"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
