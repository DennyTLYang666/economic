"""停車補充點：桃園市政府「停車率（路外、路邊）」開放資料（data.gov.tw 173678，桃園市政府經濟發展局）。

OSM 在台灣很少標路邊停車格，公有停車場的車位數也常沒標；這份市府資料有：
  路外停車（公有停車場，約 200 處）、路邊停車（路段，約 800 段；「(機車)」＝機車格），各有座標與總車位數。
CSV 也有「剩餘車位數」，但下載到的是累積的歷次快照（沒有時間欄），不是即時空位 → 不收，畫面也不顯示。

輸出：data/series/parking_extra.json（依格子分好的補充點，來源 tyc）；poi.apply_extras 併進 data/site/poi/ 的格子。
和 OSM 停車場重複的留市府的（有總車位數），OSM 的型式／收費標註併進來（poi.prefer_gov_parking）。

單獨執行（在 eco-data 資料夾）：
  python -m pipeline.parking            # 下載（約 2.6 MB，1 個請求）→ 補充點 → 併進格子
  python -m pipeline.parking --status   # 只看目前筆數，不連網
"""
import argparse
import csv
import io
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

from . import poi
from .common import ROOT, TZ, SourceError, atomic_write, http_get, url

FILE = "parking_extra.json"
DEFAULT = {"enabled": True, "max_age_days": 7, "bbox": [24.55, 120.95, 25.15, 121.50]}   # bbox：南、西、北、東（桃園市）
COLS = ("類別", "地區", "場域名稱", "經度", "緯度", "總車位數")


def log(msg):
    print("[parking] " + msg, file=sys.stderr, flush=True)


def load_cfg(doc):
    cfg = dict(DEFAULT)
    for k, v in (doc or {}).items():
        if not k.startswith("_"):
            cfg[k] = v
    return cfg


def clean(s, n=60):
    s = re.sub(r"[\x00-\x1f<>]", "", str(s or "")).strip()
    return s[:n]


def parse(blob, bbox):
    """CSV → 補充點 9 欄。同一處（類別＋名稱＋座標）出現多次（歷次快照）只留最後一筆。座標不在範圍內、沒有名稱的不收。"""
    text = blob.decode("utf-8-sig", errors="replace") if isinstance(blob, (bytes, bytearray)) else str(blob)
    rd = csv.DictReader(io.StringIO(text))
    miss = [c for c in COLS if c not in (rd.fieldnames or [])]
    if miss:
        raise SourceError("欄位不對（少了 %s）" % "、".join(miss))
    last = {}
    for r in rd:
        kind, name = clean(r.get("類別"), 10), clean(r.get("場域名稱"))
        try:
            lat, lon = float(r.get("緯度") or ""), float(r.get("經度") or "")
        except ValueError:
            continue
        if not name or not (bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3]):
            continue
        last[(kind, name, round(lat, 5), round(lon, 5))] = r
    rows = []
    for (kind, name, lat, lon), r in last.items():
        moto = "機車" in name
        road = kind.startswith("路邊")
        cap = re.match(r"^\s*(\d{1,5})", str(r.get("總車位數") or ""))
        if road:
            base = re.sub(r"\s*[(（]機車[)）]\s*", "", name)
            disp, cls = base + ("路邊機車格" if moto else "路邊停車格"), ("motopark" if moto else "roadside")
        else:
            disp, cls = re.sub(r"\s*[(（]桃交[)）]\s*", "", name) or name, ("motopark" if moto else "carpark")   # (桃交)＝桃園市停車管理單位標記；拿掉才對得上 OSM 的名稱
        attr = ["gov"] + (["pr"] if road else []) + (["n%d" % int(cap.group(1))] if cap and int(cap.group(1)) > 0 else [])
        sub = "moto" if cls == "motopark" else "parking"
        rows.append([lat, lon, disp, "transit", "street_parking" if road else "parking", sub, "tyc", cls, ",".join(attr)])
    rows.sort(key=lambda x: (x[0], x[1], x[2]))
    return rows


def path(root):
    return Path(root) / "data" / "series" / FILE


def read_doc(root):
    try:
        return json.loads(path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def due(cfg, root, now):
    d = read_doc(root)
    try:
        return not d or now - datetime.fromisoformat(d["updated"]) >= timedelta(days=cfg["max_age_days"])
    except (KeyError, TypeError, ValueError):
        return True


def refresh(cfg, pcfg, root, now, get=http_get):
    """下載 → 補充點 → 存 data/series/parking_extra.json → 併進格子。失敗就不動舊檔（舊的補充點照用）。"""
    try:
        rows = parse(get(url("PARKING_TY"), timeout=90), cfg["bbox"])
    except (SourceError, OSError, ValueError) as e:
        return {"ok": False, "error": str(e)[:200], "updated": (read_doc(root) or {}).get("updated")}
    if len(rows) < 50:   # 正常約 1,000 處：太少視為異常，保留舊的
        return {"ok": False, "error": "筆數異常（%d）" % len(rows), "updated": (read_doc(root) or {}).get("updated")}
    tiles = {}
    for r in rows:
        ix, iy = poi.tile_of(pcfg, r[0], r[1])
        tiles.setdefault("%d_%d" % (ix, iy), []).append(r)
    doc = {"version": 1, "updated": now.isoformat(timespec="seconds"),
           "source": {"name": poi.EXTRA_SRC["tyc"], "publisher": "桃園市政府經濟發展局", "dataset": "https://data.gov.tw/dataset/173678",
                      "url": url("PARKING_TY"), "license": "政府資料開放授權條款－第 1 版（https://data.gov.tw/license）"},
           "note": "路外＝公有停車場、路邊＝路段停車格；只收總車位數（CSV 的剩餘車位數是歷次快照，不是即時）。",
           "fields": ["lat", "lon", "name", "cat", "kind", "sub", "src", "cls", "attr"],
           "count": len(rows), "tiles": {k: tiles[k] for k in sorted(tiles, key=poi.split_key)}}
    path(root).parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path(root), json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    n_tiles, n_add = poi.apply_extras(pcfg, Path(root) / "data" / "site", now)
    return {"ok": True, "updated": doc["updated"], "count": len(rows), "tiles": n_tiles}


def main(argv=None):
    ap = argparse.ArgumentParser(description="停車補充點（桃園市政府開放資料）")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args(argv)

    def read(name):
        try:
            return json.loads((ROOT / "config" / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    cfg, pcfg = load_cfg(read("parking.json")), poi.load_cfg(read("poi.json"))
    if a.status:
        d = read_doc(ROOT) or {}
        print(json.dumps({"updated": d.get("updated"), "count": d.get("count")}, ensure_ascii=False))
        return 0
    st = refresh(cfg, pcfg, ROOT, datetime.now(TZ).replace(microsecond=0))
    print(json.dumps(st, ensure_ascii=False))
    return 0 if st.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
