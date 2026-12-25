# -*- coding: utf-8 -*-
"""地圖每月整批更新：五地（臺北、新北、桃園、新竹、臺南）的 OSM 底圖、診所藥局、傳統市場、國中小學區。

  python -m pipeline.mapbuild --src 下載資料夾 --fetch      # 先下載（門牌約 500 MB、OSM 約 340 MB、名冊約 20 MB），再全部重做
  python -m pipeline.mapbuild --src 下載資料夾              # 用下載好的重做，不連網
  python -m pipeline.mapbuild --src 下載資料夾 --only osm   # 只做其中一段：city（門牌＋名冊＋學區）、osm
需要 osmium、pdfplumber（requirements-map.txt）；日更（pipeline.run）不需要。
學區表是每學年一份的 PDF／CSV，網址年年不同，放在 <src>/school/ 由人換檔（說明在 config/school.json），不自動抓。
沒有 <src>/school/ 時學區檔沿用上一版。
來源連不上（有的縣市主機擋國外 IP，GitHub 上連不到）：那一項沿用 repo 裡的上一版，其他照做，最後印 ::warning::；全部都沒抓到才算失敗。
下載資料夾不可放進 repo（門牌原始檔很大）。
"""
import argparse
import http.client
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

from . import addrgeo, doors, gov_poi, lin, lvr, poi, school
from .common import ROOT, TZ, SourceError, atomic_write

REGION = {"taoyuan": "taoyuan", "taipei": "taipei", "newtaipei": "newtaipei", "hsinchu_city": "hsinchu", "hsinchu_county": "hsinchu", "tainan": "tainan"}
SHORT = {"taoyuan": "桃園", "taipei": "臺北", "newtaipei": "新北", "hsinchu_city": "新竹市", "hsinchu_county": "新竹縣", "tainan": "臺南"}
AREA = "map_area.json"
GEO = "gov_geo.json"      # 名冊地址 → 座標（公開的診所、藥局、市場地址）；門牌檔這次抓不到的縣市用它
FETCH_SECONDS = 1800     # 門牌檔：開始下載後超過這個時間就不再抓下一個縣市（沿用上一版）


def log(m):
    print(m, flush=True)


def _dump(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def city_job(args):
    """（子行程）一個縣市：門牌讀一次，同時做 里鄰小格、名冊座標、里名統計、學區。"""
    cid, src, grid, addrs = args
    t0 = time.time()
    b, vil, seen = lin.Builder(grid), {}, set()

    def tee(rows):
        for r in rows:
            k = (r[0], r[1], r[2], round(r[8] / 3), round(r[9] / 3))   # 同一鄰 3 公尺內的門牌只算一次
            if k not in seen:
                seen.add(k)
                la, lo = doors.twd97_to_wgs84(r[8], r[9])
                b.add(cid, r[0], r[1], r[2], la, lo)
            d = vil.setdefault(r[0], {})
            d[r[1]] = d.get(r[1], 0) + 1
            yield r
    geo = doors.geocode(addrs, str(Path(src) / "addr"), cities=[cid], source=lambda c, s: tee(doors.rows(c, s)))
    out = {"city": cid, "geo": geo, "lin": b.tiles(), "centers": [[d, la, lo, n] for (_, d), (la, lo, n) in b.centers().items()],
           "school": school.build_city(cid, str(Path(src) / "school"), vil) if (Path(src) / "school").is_dir() else None, "vil": vil}
    p = Path(src) / "work"
    p.mkdir(exist_ok=True)
    (p / (cid + ".json")).write_text(_dump(out), encoding="utf-8")
    return cid, round(time.time() - t0), sum(sum(v.values()) for v in vil.values())


def door_job(args):
    """（子行程）實登定位用的門牌索引 data/series/doors/<縣市>.txt；做不成就沿用上一版"""
    root, src, cid = args
    try:
        return cid, lvr.build_doors(root, src, cid), ""
    except (SourceError, OSError) as e:
        return cid, 0, str(e)


def write_js(path, obj, key):
    atomic_write(path, "window.ECO_JSONP&&window.ECO_JSONP(%s,%s);\n" % (json.dumps(key), _dump(obj).replace("<", "\\u003c").replace("\u2028", "").replace("\u2029", "")))


def read_js(path):
    s = Path(path).read_text(encoding="utf-8")
    return json.loads(s[s.index(",") + 1:s.rindex(")")])


def old_lin(d, missing):
    """上一版 l_*.js 裡這些縣市的里鄰小格"""
    out = {}
    for p in d.glob("l_*_*.js"):
        try:
            doc = read_js(p)
        except (OSError, ValueError):
            continue
        g = [x for x in doc["g"] if x[0] in missing]
        if g:
            out[doc["k"]] = dict(doc, g=g)
    return out


def district_city(label):
    return next((c for c, s in SHORT.items() if label.startswith(s + " ")), "taoyuan")


def write_cities(root, works, scfg, now):
    """里鄰小格 l_*.js、學區 sch_*.js、各區中心與格子所屬縣市（data/series/map_area.json）"""
    d = poi.out_dir(Path(root) / "data" / "site")
    d.mkdir(parents=True, exist_ok=True)
    prev = poi.map_area(d) or {}
    missing = {c for c in doors.CITIES if c not in {w["city"] for w in works}}     # 這次沒有門牌檔的縣市：里鄰、中心點、學區沿用上一版
    docs = lin.merge([w["lin"] for w in works] + ([old_lin(d, missing)] if missing else []))
    keep = set()
    for k, doc in docs.items():
        fn = "l_%s.js" % k
        keep.add(fn)
        write_js(d / fn, doc, "data/site/poi/" + fn)
    for p in d.glob("l_*_*.js"):
        if p.name not in keep:
            p.unlink()
    info = dict(prev.get("cities") or {})        # 沒有學區原始檔（GitHub 上每月那支）：學區檔沿用上一版，只更新里鄰小格與名冊
    if any(not w["school"] for w in works):
        works = [dict(w, school=None) for w in works]
    extra = {}
    for w in works:
        for x in (w["school"] or {}).get("cross", []):
            extra.setdefault(x[0], []).append((w["city"], x))
    for w in works:
        cid, s = w["city"], w["school"]
        if not s:
            continue
        name = doors.CITIES[cid]["name"]
        for full, xs in extra.items():      # 別縣市的學校也收這裡的里（例：新北鳳鳴國小收桃園八德大發里）
            if not full.startswith(name) or full[len(name):] not in w["vil"]:
                continue
            dist = full[len(name):]
            for other, (_, v, r, sch, k, *nt) in xs:
                vv = next((n for n in w["vil"][dist] if doors.vkey(n) == doors.vkey(v)), None)
                if vv:
                    s["schools"].append(["%s（%s）" % (sch[0], SHORT[other]), sch[1], sch[2], sch[3]])
                    s["v"].setdefault(dist, {}).setdefault(vv, []).append([r, len(s["schools"]) - 1, k, (nt or [""])[0]])
        meta = (scfg.get("cities") or {}).get(cid) or {}
        doc = {"city": cid, "name": name, "year": meta.get("year") or {}, "url": meta.get("url") or "", "src": meta.get("src") or "",
               "note": "類型：0 基本學區、1 共同／自由學區；鄰範圍 0＝全里、[\"x\",…]＝除外。實際入學以學校與教育局公告為準。",
               "schools": s["schools"], "v": s["v"]}
        write_js(d / ("sch_%s.js" % cid), doc, "data/site/poi/sch_%s.js" % cid)
        n_v = sum(len(x) for x in w["vil"].values())
        cov = {lv: sum(1 for dd, vs in w["vil"].items() for v in vs if any(s["schools"][r[1]][1] == lv for r in s["v"].get(dd, {}).get(v, []))) for lv in "pj"}
        info[cid] = {"name": name, "short": SHORT[cid], "file": "sch_%s.js" % cid, "year": doc["year"], "url": doc["url"], "villages": n_v, "primary": cov["p"], "junior": cov["j"], "unread": len(s["unread"])}
    owner = {}
    for k, doc in docs.items():
        n = {}
        for g in doc["g"]:
            n[g[0]] = n.get(g[0], 0) + g[4].count(",") + 1
        owner[k] = max(sorted(n), key=lambda c: n[c])
    area = {"version": 1, "updated": now.isoformat(timespec="seconds"), "cities": info, "region_of": REGION,
            "districts": [["%s %s" % (SHORT[w["city"]], c[0]) if w["city"] != "taoyuan" else c[0], c[1], c[2]] for w in works for c in w["centers"]]
            + [x for x in prev.get("districts") or [] if district_city(x[0]) in missing],
            "tiles": {k: owner[k] for k in sorted(owner, key=poi.split_key)}}
    atomic_write(Path(root) / "data" / "series" / AREA, _dump(area))
    return area


def do_osm(cfg, site, pbf, now, min_ratio=0.5):
    """整包 OSM → 全部格子（含補充點）。整體筆數掉到舊資料一半以下就不採用。"""
    from . import osm_pbf
    got = osm_pbf.tiles(cfg, pbf)
    d = poi.out_dir(site)
    old = dict((poi.read_index(d) or {}).get("tiles") or {})
    was = {k: int(t.get("n") or 0) - int(t.get("x") or 0) for k, t in old.items() if t.get("at") and k in got}
    a, b = sum(was.values()), sum(len(got[k]) for k in was)
    if a >= 1000 and b < a * min_ratio:
        raise SourceError("OSM 整包檔的筆數從 %d 掉到 %d，不採用" % (a, b))
    extras, tiles = poi.load_extras(site), dict(old)
    at = now.isoformat(timespec="seconds")
    for k, rows in got.items():
        tiles[k] = dict(poi.put_tile(d, k, rows, extras), at=at, q=poi.QUERY_VER)
    poi.write_index(d, cfg, tiles, now)
    return {"tiles": len(got), "osm": sum(len(v) for v in got.values()), "same_area_before": a, "same_area_after": b}


def fetch(src):
    """下載全部來源。一個失敗不影響其他；回傳失敗說明。先抓最重要的（底圖、名冊），門牌最後。"""
    from . import osm_pbf
    src, bad = Path(src), []
    for sub in ("addr", "gov"):
        (src / sub).mkdir(parents=True, exist_ok=True)

    def grab(name, fn):
        log("下載：" + name)
        for i in range(2):
            try:
                return fn()
            except (SourceError, OSError, http.client.HTTPException, ValueError, KeyError, StopIteration) as e:
                err = str(e) or e.__class__.__name__
                if "超過" in err:       # 太慢：再抓一次也一樣
                    break
        bad.append("%s：%s" % (name, err[:160]))

    def roster(fn, u):
        raw = addrgeo.download(u, 600)
        if len(raw) < 1 << 20:
            raise SourceError("檔案太小（%d bytes），不採用" % len(raw))
        (src / "gov" / (fn + ".csv")).write_bytes(raw)
    grab("OSM 整包檔", lambda: addrgeo.download_file(osm_pbf.URL, src / "taiwan.osm.pbf", 1200))
    for f, u in gov_poi.URLS.items():
        grab("健保名冊 " + f, lambda: roster(f, u))
    t0 = time.monotonic()
    for cid, c in doors.CITIES.items():
        if time.monotonic() - t0 > FETCH_SECONDS:
            bad.append("門牌 %s：前面下載太久，這次不抓" % c["name"])
        else:
            grab("門牌 " + c["name"], lambda: doors.fetch(cid, src / "addr", budget=600))
    return bad


def load_geo(root):
    try:
        return json.loads((Path(root) / "data" / "series" / GEO).read_text(encoding="utf-8"))["geo"]
    except (OSError, ValueError, KeyError):
        return {}


def do_cities(root, src, cfg, now, workers):
    """門牌、名冊、學區。回傳沿用上一版的項目說明。"""
    kept = []
    have = [c for c in ("newtaipei", "taipei", "taoyuan", "tainan", "hsinchu_county", "hsinchu_city") if all((src / "addr" / f).exists() for f in doors.CITIES[c]["files"])]
    old = poi.map_area(poi.out_dir(root / "data" / "site"))
    if not old and not (src / "school").is_dir():
        raise SourceError("repo 裡沒有上一版的學區資料（data/series/map_area.json），也沒有學區原始檔：先在本機做一次 mapbuild，把 data/ 一起推上來")
    lost = [doors.CITIES[c]["name"] for c in doors.CITIES if c not in have]
    if lost:
        kept.append("門牌里鄰沿用上一版：" + "、".join(lost))
    roster = all((src / "gov" / (f + ".csv")).exists() for f in gov_poi.URLS)
    recs, stat = gov_poi.records(src / "gov", now.strftime("%Y%m%d")) if roster else ([], {})
    by = {c: [] for c in doors.CITIES}
    for r in recs:
        by[doors.parse(r["addr"])[0]].append(r["addr"])
    if have:
        with ProcessPoolExecutor(max(1, workers)) as ex:
            for cid, sec, n in ex.map(city_job, [(c, str(src), cfg["grid"], by[c]) for c in have]):
                log("%s：門牌 %d 筆，%d 秒" % (doors.CITIES[cid]["name"], n, sec))
            for cid, n, err in ex.map(door_job, [(str(root), str(src), c) for c in have]):
                if err:
                    kept.append("實登用的門牌索引沿用上一版：" + err)
    works = [json.loads((src / "work" / (c + ".json")).read_text(encoding="utf-8")) for c in doors.CITIES if c in have]
    if roster:
        geo = {a: g for a, g in load_geo(root).items() if (doors.parse(a) or ("",))[0] not in have}   # 沒門牌檔的縣市用上次轉好的座標
        for w in works:
            geo.update({a: g[:3] for a, g in w["geo"].items()})
        doc = gov_poi.write(root, gov_poi.carry_markets(root, src / "gov", gov_poi.build(recs, geo, cfg, stat), stat), stat, now)
        atomic_write(root / "data" / "series" / GEO, _dump({"version": 1, "geo": {a: [round(g[0], 5), round(g[1], 5), g[2]] for a, g in sorted(geo.items())}}))
        for f, st in doc["stat"].items():
            log("名冊 %s：%s" % (f, _dump(st)))
    else:
        kept.append("診所、藥局沿用上一版（健保名冊沒抓到）")
    if works:
        area = write_cities(root, works, json.loads((root / "config" / "school.json").read_text(encoding="utf-8")), now)
        for c in area["cities"].values():
            log("學區 %s：%d 個里，國小有對到 %d、國中 %d，沒讀出 %d 處" % (c["name"], c["villages"], c["primary"], c["junior"], c["unread"]))
    if not works and not roster:
        kept.append("（門牌與名冊全部沒有新資料）")
    return kept, bool(works or roster)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--src", required=True)
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--only", choices=("city", "osm"))
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args(argv)
    root, src, now = Path(a.root), Path(a.src), datetime.now(TZ).replace(microsecond=0)
    cfg = poi.load_cfg(json.loads((root / "config" / "poi.json").read_text(encoding="utf-8")))
    site = root / "data" / "site"
    warn, done = fetch(src) if a.fetch else [], False
    if a.only != "osm":
        kept, done = do_cities(root, src, cfg, now, a.workers)
        warn += kept
    pbf = src / "taiwan.osm.pbf"
    if a.only != "city" and pbf.exists():
        log("OSM：" + _dump(do_osm(cfg, site, pbf, now)))
        done = True
    elif done:
        log("併進格子：%d 格、補充 %d 筆" % poi.apply_extras(cfg, site, now))
        if a.only != "city":
            warn.append("底圖沿用上一版（OSM 整包檔沒抓到）")
    for m in warn:
        log("::warning::" + m)       # GitHub Actions 會列在執行結果頁
    if not done:
        log("::error::所有來源都沒有新資料，沒有更新")
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
