# -*- coding: utf-8 -*-
"""地圖每月整批更新：五地（臺北、新北、桃園、新竹、臺南）的 OSM 底圖、診所藥局、傳統市場、國中小學區。

  python -m pipeline.mapbuild --src 下載資料夾 --fetch      # 先下載（門牌約 500 MB、OSM 約 340 MB、名冊約 20 MB），再全部重做
  python -m pipeline.mapbuild --src 下載資料夾              # 用下載好的重做，不連網
  python -m pipeline.mapbuild --src 下載資料夾 --only osm   # 只做其中一段：city（門牌＋名冊＋學區）、osm
需要 osmium、pdfplumber（requirements-map.txt）；日更（pipeline.run）不需要。
學區表是每學年一份的 PDF／CSV，網址年年不同，放在 <src>/school/ 由人換檔（說明在 config/school.json），不自動抓。
沒有 <src>/school/ 時學區檔沿用上一版。下載資料夾不可放進 repo（門牌原始檔很大）。
"""
import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

from . import addrgeo, doors, gov_poi, lin, poi, school
from .common import ROOT, TZ, SourceError, atomic_write

REGION = {"taoyuan": "taoyuan", "taipei": "taipei", "newtaipei": "newtaipei", "hsinchu_city": "hsinchu", "hsinchu_county": "hsinchu", "tainan": "tainan"}
SHORT = {"taoyuan": "桃園", "taipei": "臺北", "newtaipei": "新北", "hsinchu_city": "新竹市", "hsinchu_county": "新竹縣", "tainan": "臺南"}
AREA = "map_area.json"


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


def write_js(path, obj, key):
    atomic_write(path, "window.ECO_JSONP&&window.ECO_JSONP(%s,%s);\n" % (json.dumps(key), _dump(obj).replace("<", "\\u003c").replace("\u2028", "").replace("\u2029", "")))


def write_cities(root, works, scfg, now):
    """里鄰小格 l_*.js、學區 sch_*.js、各區中心與格子所屬縣市（data/series/map_area.json）"""
    d = poi.out_dir(Path(root) / "data" / "site")
    d.mkdir(parents=True, exist_ok=True)
    docs = lin.merge([w["lin"] for w in works])
    keep = set()
    for k, doc in docs.items():
        fn = "l_%s.js" % k
        keep.add(fn)
        write_js(d / fn, doc, "data/site/poi/" + fn)
    for p in d.glob("l_*_*.js"):
        if p.name not in keep:
            p.unlink()
    info = {}
    if any(not w["school"] for w in works):      # 沒有學區原始檔（GitHub 上每月那支）：學區檔沿用上一版，只更新里鄰小格與名冊
        info = (poi.map_area(d) or {}).get("cities") or {}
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
            "districts": [["%s %s" % (SHORT[w["city"]], c[0]) if w["city"] != "taoyuan" else c[0], c[1], c[2]] for w in works for c in w["centers"]],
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
    src = Path(src)
    for sub in ("addr", "gov"):
        (src / sub).mkdir(parents=True, exist_ok=True)
    for cid in doors.CITIES:
        log("下載門牌：" + doors.CITIES[cid]["name"])
        doors.fetch(cid, src / "addr")
    for fn, u in gov_poi.URLS.items():
        raw = addrgeo.download(u, 600)
        if len(raw) < 1 << 20:
            raise SourceError("健保名冊 %s 太小（%d bytes），不採用" % (fn, len(raw)))
        (src / "gov" / (fn + ".csv")).write_bytes(raw)
    from . import osm_pbf
    log("下載 OSM 整包檔")
    addrgeo.download_file(osm_pbf.URL, src / "taiwan.osm.pbf", 1800)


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
    if a.fetch:
        fetch(src)
    if a.only != "osm":
        recs, stat = gov_poi.records(src / "gov", now.strftime("%Y%m%d"))
        by = {c: [] for c in doors.CITIES}
        for r in recs:
            by[doors.parse(r["addr"])[0]].append(r["addr"])
        jobs = [(c, str(src), cfg["grid"], by[c]) for c in ("newtaipei", "taipei", "taoyuan", "tainan", "hsinchu_county", "hsinchu_city")]
        with ProcessPoolExecutor(max(1, a.workers)) as ex:
            for cid, sec, n in ex.map(city_job, jobs):
                log("%s：門牌 %d 筆，%d 秒" % (doors.CITIES[cid]["name"], n, sec))
        works = [json.loads((src / "work" / (c + ".json")).read_text(encoding="utf-8")) for c in doors.CITIES]
        geo = {}
        for w in works:
            geo.update(w["geo"])
        doc = gov_poi.write(root, gov_poi.carry_markets(root, src / "gov", gov_poi.build(recs, geo, cfg, stat), stat), stat, now)
        for f, st in doc["stat"].items():
            log("名冊 %s：%s" % (f, _dump(st)))
        scfg = json.loads((root / "config" / "school.json").read_text(encoding="utf-8"))
        area = write_cities(root, works, scfg, now)
        for c in area["cities"].values():
            log("學區 %s：%d 個里，國小有對到 %d、國中 %d，沒讀出 %d 處" % (c["name"], c["villages"], c["primary"], c["junior"], c["unread"]))
    if a.only != "city":
        log("OSM：" + _dump(do_osm(cfg, site, src / "taiwan.osm.pbf", now)))
    else:
        log("併進格子：%d 格、補充 %d 筆" % poi.apply_extras(cfg, site, now))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
