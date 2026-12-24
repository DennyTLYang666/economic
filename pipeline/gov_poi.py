# -*- coding: utf-8 -*-
"""官方名冊 → 地圖補充點：健保特約診所、藥局（衛福部健保署）與傳統市集（經濟部）。

名冊只有地址，用各縣市門牌資料（pipeline/doors.py）比對成座標；只收「門牌」「近似門牌」（同路段、號差 4 以內），
只比對到路段的不放（誤差可到幾百公尺）。合約終止日已過的不收。
輸出 data/series/gov_extra.json（依格子分好；來源 nhi、mkt），poi.put_tile 併進 data/site/poi/ 的格子，和 OSM 重複時留官方那筆。
第 10 欄：{"d": 診療科別, "h": 看診時段 21 碼（星期一到日 × 上午、下午、晚上；1＝看診）, "t": 電話, "o": 市場營業時間, "ap": 1＝近似門牌}
"""
import csv
import json
import re
from pathlib import Path

from . import poi
from .common import SourceError, atomic_write
from .doors import decode, parse

FILE = "gov_extra.json"
URLS = {
    "clinic": "https://info.nhi.gov.tw/api/iode0000s01/Dataset?rId=A21030000I-D21004-009",
    "pharmacy": "https://info.nhi.gov.tw/api/iode0000s01/Dataset?rId=A21030000I-D21005-001",
}
OK_LEVEL = ("門牌", "近似門牌")
DAYS, PARTS = "一二三四五六日", ("上午", "下午", "晚上")
DENTAL = re.compile(r"牙|齒|口腔")


def hours(s):
    """「星期一上午看診、星期一下午休診…」→ 21 碼；格式不對＝空字串（未知）。"""
    got = {}
    for m in re.finditer(r"星期([一二三四五六日])(上午|下午|晚上)(看診|休診)", str(s or "")):
        got[(m.group(1), m.group(2))] = "1" if m.group(3) == "看診" else "0"
    if len(got) != 21 or "1" not in got.values():
        return ""
    return "".join(got[(d, p)] for d in DAYS for p in PARTS)


def _txt(s, n):
    return re.sub(r"[\x00-\x1f<>]", "", str(s or "")).strip()[:n]


def read_rows(path):
    if not Path(path).exists():
        raise SourceError("沒有 %s" % Path(path).name)
    return list(csv.DictReader(decode(Path(path).read_bytes()).splitlines()))


def records(src, today):
    """名冊 → [{src, name, addr, cls, kind, x(第 10 欄)}]，只留到期日還沒過、地址在收錄縣市的。回傳 (列, 統計)。"""
    out, stat = [], {}
    for fn in ("clinic", "pharmacy"):
        st = stat[fn] = {"rows": 0, "expired": 0}
        for r in read_rows(Path(src) / (fn + ".csv")):
            ad = r.get("地址") or ""
            if not parse(ad):
                continue
            st["rows"] += 1
            end = re.sub(r"\D", "", r.get("終止合約或歇業日期") or "")
            if len(end) == 8 and end < today:
                st["expired"] += 1
                continue
            name, dept, kind = _txt(r.get("醫事機構名稱"), 60), _txt(r.get("診療科別"), 60), str(r.get("醫事機構種類") or "")
            dept = "、".join(re.sub(r"\(.*?\)", "", x) for x in dept.split(",") if x and x != "不分科")
            if fn == "pharmacy":
                cls = "drugstore" if re.search(r"屈臣氏|康是美|寶雅|日藥本舖|松本清", name) else "pharmacy"
            elif "牙" in kind or (dept and all(DENTAL.search(x) for x in dept.split("、"))):
                cls = "dental"
            elif "中醫" in kind or dept.startswith("中醫"):
                cls = "tcm"
            elif re.search(r"復健科", dept) and len(dept.split("、")) == 1:
                cls = "rehab"
            else:
                cls = "general"
            x = {}
            if dept and cls not in ("dental", "tcm"):
                x["d"] = dept
            h = hours(r.get("固定看診時段"))
            if h:
                x["h"] = h
            t = re.sub(r"[^\d()#\-]", "", str(r.get("電話") or ""))[:20]
            if len(t) >= 7:
                x["t"] = t
            out.append({"src": "nhi", "f": fn, "name": name, "addr": ad, "cls": cls, "kind": "pharmacy" if fn == "pharmacy" else "clinic", "x": x})
    st = stat["market"] = {"rows": 0, "expired": 0}
    if (Path(src) / "market.csv").exists():
        for r in read_rows(Path(src) / "market.csv"):
            city, ad = (r.get("縣市") or "").replace("台", "臺"), (r.get("市集地址") or "").replace("台", "臺")
            ad = re.sub(r"(?<=[東西南北華山平原])北(?=\d)", "路", ad) if not re.search(r"[路街]", ad) else ad   # 名冊錯字：「中華北95號」＝中華路
            if city and not ad.startswith(city[:2]):
                ad = city + ad
            if not parse(ad):
                if any(ad.startswith(x) for x in ("臺北市", "新北市", "桃園市", "新竹", "臺南市")):
                    st["rows"] += 1
                    st["bad_addr"] = st.get("bad_addr", 0) + 1
                continue
            st["rows"] += 1
            name = re.sub(r"^(?:臺北市|新北市|桃園市|新竹[市縣]|臺南市)(?=.{3})", "", _txt((r.get("市集名稱") or "").replace("台", "臺"), 40))
            x = {"o": _txt(r.get("營業時間"), 20)} if _txt(r.get("營業時間"), 20) else {}
            out.append({"src": "mkt", "f": "market", "name": name, "addr": ad, "cls": "trad", "kind": "marketplace", "x": x})
    return out, stat


def build(recs, geo, cfg, stat):
    """名冊列＋座標 → {格子: [補充點 10 欄]}"""
    from . import poi_tax
    tiles, seen = {}, set()
    for f in stat:
        stat[f].update(placed=0, road_only=0, missed=0)
    for r in recs:
        g, st = geo.get(r["addr"]), stat[r["f"]]
        if not g:
            st["missed"] += 1
            continue
        if g[2] not in OK_LEVEL:
            st["road_only"] += 1
            continue
        st["placed"] += 1
        key = (r["src"], r["name"], round(g[0], 4), round(g[1], 4))
        if key in seen:
            continue
        seen.add(key)
        sub = poi_tax.CLS_INFO[r["cls"]][3]
        x = dict(r["x"], **({"ap": 1} if g[2] != "門牌" else {}))
        row = [round(g[0], 5), round(g[1], 5), r["name"], poi.SUB_INFO[sub][4], r["kind"], sub, r["src"], r["cls"], "", x]
        tiles.setdefault("%d_%d" % poi.tile_of(cfg, g[0], g[1]), []).append(row)
    for rows in tiles.values():
        rows.sort(key=lambda p: (p[0], p[1], p[2]))
    return tiles


def carry_markets(root, gov, tiles, stat):
    """沒有 market.csv（市集名冊由人下載，一年才變一次）：沿用上一版的市場點，不可變成「附近沒有市場」。"""
    if (Path(gov) / "market.csv").exists():
        return tiles
    try:
        old = json.loads((Path(root) / "data" / "series" / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return tiles
    for k, rows in (old.get("tiles") or {}).items():
        mk = [r for r in rows if r[6] == "mkt"]
        if mk:
            tiles[k] = sorted(tiles.get(k, []) + mk, key=lambda p: (p[0], p[1], p[2]))
    stat["market"] = dict((old.get("stat") or {}).get("market") or {}, kept_old=True)
    return tiles


def write(root, tiles, stat, now, dates=None):
    doc = {"version": 1, "updated": now.isoformat(timespec="seconds"), "source": {"nhi": poi.EXTRA_SRC["nhi"], "mkt": poi.EXTRA_SRC["mkt"]},
           "stat": stat, "dates": dates or {}, "n": sum(len(v) for v in tiles.values()), "tiles": {k: tiles[k] for k in sorted(tiles, key=poi.split_key)}}
    atomic_write(Path(root) / "data" / "series" / FILE, json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    return doc
