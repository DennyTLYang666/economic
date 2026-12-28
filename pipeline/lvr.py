# -*- coding: utf-8 -*-
"""五地實價登錄（買賣）→ 地圖用的成交點與各區行情。

  python -m pipeline.lvr --src 下載資料夾 --fetch     # 下載近 5 年（約 30 個 zip、450 MB）後全部重做
  python -m pipeline.lvr --src 下載資料夾             # 用下載好的重做，不連網

來源：內政部不動產成交案件實際資訊（實價登錄）開放資料，每月 1、11、21 日發布；政府資料開放授權條款第 1 版。
定位：門牌對 data/series/doors/<縣市>.txt（由 doors.py 的門牌檔做成的精簡索引），不送任何地址到外部服務。
  <src>/addr/ 有門牌原始檔的縣市會順便重做索引；沒有就用 repo 裡的。
  repo 裡還沒有索引的縣市，--fetch 會下載門牌檔來做；抓不到（有的縣市主機擋國外 IP）就先跳過那個縣市，來源說明會寫「尚未收錄」。

規則（和 CRM 的實登行情同一套口徑）：
  * 只收有建物的買賣；土地、單賣車位沒有門牌，不收。預售屋買賣（b 檔）只寫「某路附近」，不收。
  * 不列：備註是親友等特殊關係、持分、公設保留地、道路用地、污染；總價 < 50 萬；坪數不合理；單價離群（同區同型態中位數的 1/4 以下或 4 倍以上）。
  * 成交日早於完工日＝預售時買的，交屋才登記：旗標 1，畫面看得到，但不算進成屋行情。
  * 單價＝(總價−車位價)÷(建物坪−車位坪)；車位沒登錄價格或坪數時用同縣市中位數推估（旗標 4）。
  * 門牌找不到、只能對到路段中點的不放（點在錯的位置比沒有更糟）；數量寫在 d_index 的 cities。
備註原文、移轉編號、「之幾」戶號、地號都不輸出。

輸出 data/site/poi/：
  d_<ix>_<iy>.js  {"k", "c": {區: 縣市 id}（東區、北區好幾個縣市都有）, "roads": [[區, "民族路二段12巷3弄"], …], "r": [[緯偏移, 經偏移, 路索引, "225之1", 型態, 總樓層, 完工年月, 約略, [成交…]], …]}
                  偏移＝(座標−格子西南角)×1e5；年月＝民國年*100+月；成交＝[年月, 樓層(0＝整棟), 總價萬, 坪數, 單價萬/坪, 房, 旗標, 土地坪(只有透天)]（新→舊）
                  旗標：1 預售時買的、2 含車位、4 車位價或坪數是推估
                  "g": [社區代碼, …]；r 的第 10 欄（有才寫）＝第幾個社區（1 起算）。社區＝同地段、同母地號、同完工年（大樓、華廈、套房；公寓分開），是推估，實登沒有社區名稱
  d_heat.js/.json 熱力圖的方格：兩種大小（約 1 公里、約 250 公尺），每格各型態近 1／3／5 年的筆數與中位數（透天是總價萬，其他是單價萬/坪）
                  {"lv": [{"s": 一個地圖格子切幾份, "r": [[欄, 列, 型態, 筆數1, 中位1, 筆數3, 中位3, 筆數5, 中位5], …]}, …]}；不含預售時買的，少於 4 筆中位數寫 0
                  最後再接三欄：近 1／3／5 年的另一個中位數（透天是單價，其他是總價）
  d_area.js/.json 各層行情：{"a": [[縣市 id, 區], …], "d": 行政區, "s": 地段}；每層 [[a 的第幾個, 名稱, 緯, 經, [[型態, 筆數1, 單價1, 總價1, 筆數3, 單價3, 總價3, 筆數5, 單價5, 總價5], …]], …]
  d_vill.js/.json 同上，只有 "v": 里（門牌對到的里；選了才載）
  d_index.js      資料截至日、型態名稱、各縣市筆數與定位率、各區各型態近 1／3 年中位數
"""
import argparse
import csv
import hashlib
import http.client
import io
import json
import math
import re
import subprocess
import sys
import time
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path
from statistics import median

from . import addrgeo, doors, lin, poi
from .common import ROOT, TZ, SourceError, atomic_write, write_pair

BASE = "https://plvr.land.moi.gov.tw/"
CODE = {"taoyuan": "h", "taipei": "a", "newtaipei": "f", "hsinchu_city": "o", "hsinchu_county": "j", "tainan": "d"}
YEARS = 5
PING = 3.305785
TYPES = ["大樓", "華廈", "公寓", "透天", "套房", "店面", "辦公", "其他"]
TYPE_OF = (("住宅大樓", 0), ("華廈", 1), ("公寓", 2), ("透天", 3), ("套房", 4), ("店面", 5), ("辦公", 6))
SPECIAL = re.compile("公設保留地|公共設施保留地|道路|持分|親友|特殊關係|員工|污染|汙染")
PARK_YUAN, PARK_PING, PARK_MIN = 1500000, 8.5, 30          # 車位推估的最後預設值、分組至少幾筆
PARK_PRICE_OK, PARK_AREA_OK = (100000, 8000000), (1.0, 20.0)
FEW = 4                  # 少於幾筆不算中位數
HEAT = (4, 16)           # 熱力圖方格：一個地圖格子（0.04 度）切幾份；約 1 公里、約 250 公尺
COMM_M = 300             # 社區的門牌離中心最遠幾公尺（實際 99% 在 125 公尺內）
META = "lvr_area.json"   # data/series：poi.write_index 用它把 lvr 資訊放進 index
CN = {c: i for i, c in enumerate("零一二三四五六七八九")}
CNS = "零一二三四五六七八九"
FIELDS = ("鄉鎮市區", "交易標的", "土地位置建物門牌", "土地移轉總面積平方公尺", "交易年月日", "交易筆棟數", "移轉層次", "總樓層數", "建物型態", "建築完成年月",
          "建物移轉總面積平方公尺", "建物現況格局-房", "總價元", "車位移轉總面積平方公尺", "車位總價元", "備註", "編號")
LAND = ("編號", "土地位置", "土地移轉面積平方公尺", "地號")
LAND_FILE = "_lvr_land_a_land.csv"          # 土地檔（一筆成交可能好幾列）


def log(m):
    print(m, flush=True)


# ---------- 下載 ----------
def curl(u, path, jar, seconds=180):
    """官網憑證鏈在部分環境 Python 不接受，用系統 curl。失敗丟 SourceError。"""
    r = subprocess.run(["curl", "-sS", "-L", "--fail", "--retry", "2", "--retry-delay", "3", "--connect-timeout", "20", "--max-time", str(seconds),
                        "-b", str(jar), "-c", str(jar), "-o", str(path), u], capture_output=True)
    if r.returncode:
        raise SourceError("%s：%s" % (u, r.stderr.decode("utf-8", "replace").strip()[:200] or "curl %d" % r.returncode))


def good(path):
    try:
        with zipfile.ZipFile(path) as z:
            return "h_lvr_land_a.csv" in z.namelist() and z.testzip() is None
    except (OSError, zipfile.BadZipFile):
        return False


def seasons(html, years=YEARS):
    """清單頁的季別（115S3…），新→舊，多抓兩季（登記比成交晚）"""
    s = sorted(set(re.findall(r"\b(\d{3}S[1-4])\b", html)), reverse=True)
    return s[:years * 4 + 2]


def fetch(src, get=curl):
    """下載到 <src>/lvr/。少一份就整個失敗：缺一季會讓行情悄悄變錯，寧可沿用上一版。"""
    d = Path(src) / "lvr"
    d.mkdir(parents=True, exist_ok=True)
    jar = d / "cookie.txt"
    get(BASE + "DownloadOpenData", d / "warm.html", jar, 60)
    get(BASE + "DownloadHistory_ajax_list", d / "list.html", jar, 60)
    html = (d / "list.html").read_text(encoding="utf-8", errors="replace")
    ss, rel = seasons(html), sorted(set(re.findall(r"downloadLast\('(\d{8})'\)", html)))
    if len(ss) < YEARS * 4 or not rel:
        raise SourceError("實登下載清單讀不到（季 %d、期 %d），網頁格式可能改了" % (len(ss), len(rel)))
    todo = [("s%s.zip" % s, "DownloadSeason?season=%s&type=zip&fileName=lvr_landcsv.zip" % s) for s in ss]
    todo += [("t%s.zip" % r, "DownloadHistory?type=history&fileName=" + r) for r in rel]
    todo += [("u.zip", "Download?type=zip&fileName=lvr_landcsv.zip")]
    names = []
    for fn, q in todo:
        part = d / (fn + ".part")
        for i in range(2):
            get(BASE + q, part, jar)
            if good(part):
                break
        else:
            raise SourceError("實登檔案打不開：" + fn)
        part.replace(d / fn)
        names.append(fn)
    (d / "files.json").write_text(json.dumps(names), encoding="utf-8")     # 只用這次清單上的檔，不混到以前留下的
    return names


def asof(zips):
    """最新一期的登記截止日（民國 yyymmdd）"""
    with zipfile.ZipFile(zips[-1]) as z:
        m = re.search(r"登記日期\s*(\d+)年(\d+)月(\d+)日至\s*(\d+)年(\d+)月(\d+)日之買賣", z.read("build_time.xml").decode("utf-8", "replace"))
    if not m:
        raise SourceError("最新一期讀不到登記截止日")
    return int(m.group(4)) * 10000 + int(m.group(5)) * 100 + int(m.group(6))


# ---------- 門牌索引 ----------
def pack_doors(items):
    """{(區, 路, 巷, 弄): {(號, 之): (x, y)}} → 文字：每行一條巷弄，座標公尺、和前一筆的差"""
    out = []
    for key in sorted(items):
        px = py = 0
        cell = []
        for (no, sub), (x, y) in sorted(items[key].items()):
            x, y = round(x), round(y)
            cell.append("%d%s,%d,%d" % (no, "-%d" % sub if sub else "", x - px, y - py))
            px, py = x, y
        out.append("%s\t%s\t%d\t%d\t%s" % (*key, " ".join(cell)))
    return "\n".join(out) + "\n"


def unpack_doors(text):
    out = {}
    for line in text.splitlines():
        p = line.split("\t")
        if len(p) != 5:
            continue
        x = y = 0
        box = out[(p[0], p[1], int(p[2]), int(p[3]))] = {}
        for c in p[4].split(" "):
            k, dx, dy = c.split(",")
            no, _, sub = k.partition("-")
            x, y = x + int(dx), y + int(dy)
            box[(int(no), int(sub or 0))] = (x, y)
    return out


def door_file(root, cid):
    return Path(root) / "data" / "series" / "doors" / (cid + ".txt")


def build_doors(root, src, cid):
    """門牌原始檔 → 索引。筆數比原來少一成以上就不採用。"""
    idx, n = {}, 0
    for d, _v, _nb, road, lane, alley, no, sub, x, y in doors.rows(cid, str(Path(src) / "addr")):
        box = idx.setdefault((d, road, lane, alley), {})
        if (no, sub) not in box:
            box[(no, sub)] = (x, y)
            n += 1
    p = door_file(root, cid)
    if p.exists():
        old = p.read_text(encoding="utf-8").count(",") // 2
        if n < old * 0.9:
            raise SourceError("%s 門牌從 %d 掉到 %d，不採用" % (doors.CITIES[cid]["name"], old, n))
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(p, pack_doors(idx))
    return n


# ---------- 讀實登 ----------
def _f(s):
    try:
        v = float(s or 0)
        return v if math.isfinite(v) else 0.0
    except ValueError:
        return 0.0


def _i(s):
    return int(s) if str(s or "").strip().isdigit() else 0


def cn(s):
    """中文數字 → 整數（二十三 → 23）；不是數字回 0"""
    if not s or any(c not in CN and c not in "十百" for c in s):
        return _i(s)
    n = cur = 0
    for c in s:
        if c in CN:
            cur = CN[c]
        else:
            n += (cur or 1) * (10 if c == "十" else 100)
            cur = 0
    return n + cur


def floor_of(s):
    """移轉層次 → 樓層；全＝0（整棟）、地下＝負、好幾層取最低的地上層、讀不出來＝None"""
    s = str(s or "")
    if s.startswith("全"):
        return 0
    fs = []
    for t in re.split("[，,、]", s):
        m = re.fullmatch(r"(地下)?([零一二三四五六七八九十百]+)層", t.strip())
        if m:
            fs.append(-cn(m.group(2)) if m.group(1) else cn(m.group(2)))
        elif t.strip() == "地下層":
            fs.append(-1)
    up = [f for f in fs if f > 0]
    return min(up) if up else (max(fs) if fs else None)


def kind_of(s):
    return next((i for k, i in TYPE_OF if s.startswith(k)), 7)


def ym(s):
    """民國 yyymmdd → (yyymmdd, 年月)；不合理回 (0, 0)"""
    n = _i(s)
    return (n, n // 100) if n >= 100000 and 1 <= n // 100 % 100 <= 12 else (0, 0)


def read(zips, code, since, until):
    """一個縣市的房屋買賣（同編號以後面的檔為準）。since＝年月、until＝yyymmdd。"""
    rows, land = {}, {}
    for p in zips:
        with zipfile.ZipFile(p) as z:
            raw = z.read(code + "_lvr_land_a.csv").decode("utf-8-sig", "replace")
            lots = z.read(code + LAND_FILE).decode("utf-8-sig", "replace") if code + LAND_FILE in z.namelist() else ""
        rd = csv.DictReader(io.StringIO(raw))
        miss = [f for f in FIELDS if f not in (rd.fieldnames or [])]
        if miss:
            raise SourceError("%s 欄位不見了：%s" % (Path(p).name, "、".join(miss)))
        for r in rd:
            if r["編號"] and re.match("房地|建物", r["交易標的"] or ""):
                rows[r["編號"]] = r
        rd = csv.reader(io.StringIO(lots))
        head = next(rd, [])
        if any(f not in head for f in LAND):
            raise SourceError("%s 土地檔欄位不見了：%s" % (Path(p).name, "、".join(f for f in LAND if f not in head)))
        i, s, a, n = (head.index(f) for f in LAND)
        big = {}
        for x in rd:         # 一筆成交有好幾個地號：用移轉面積最大的那個（路地的持分通常很小）
            if len(x) > max(i, s, a, n) and x[s] and re.fullmatch(r"\d{8}", x[n]):
                v = _f(x[a])
                if x[i] not in big or v > big[x[i]][0]:
                    big[x[i]] = (v, x[s].strip(), x[n])
        land.update(big)
    out, drop = [], {"special": 0, "odd": 0, "old": 0}
    for r in rows.values():
        day, t = ym(r["交易年月日"])
        if not day or day > until or t < since:
            drop["old"] += 1
            continue
        if SPECIAL.search(r["備註"] or ""):
            drop["special"] += 1
            continue
        m = re.search(r"車位(\d+)", r["交易筆棟數"] or "")
        n = int(m.group(1)) if m else 0
        if not n and "車位" in r["交易標的"]:
            n = 1
        built = ym(r["建築完成年月"])
        out.append({"area": r["鄉鎮市區"], "addr": r["土地位置建物門牌"], "day": day, "ym": t, "k": kind_of(r["建物型態"] or ""), "fl": floor_of(r["移轉層次"]),
                    "fls": cn(re.sub("層$", "", r["總樓層數"] or "")), "built": built[1], "pre": bool(built[0] and built[0] > day), "total": _f(r["總價元"]),
                    "ping": _f(r["建物移轉總面積平方公尺"]) / PING, "land": _f(r["土地移轉總面積平方公尺"]) / PING, "room": _i(r["建物現況格局-房"]),
                    "np": n, "pp": _f(r["車位總價元"]), "pa": _f(r["車位移轉總面積平方公尺"]) / PING, "id": r["編號"],
                    "sect": land.get(r["編號"], (0, "", ""))[1], "lot": land.get(r["編號"], (0, "", ""))[2]})
    return out, drop


def price(rows):
    """算單價（元/坪）並去掉不合理的；回傳 (留下的, 不合理幾筆)"""
    pm, am = {}, {}
    for r in rows:
        r["pok"] = r["np"] > 0 and PARK_PRICE_OK[0] <= r["pp"] / r["np"] <= PARK_PRICE_OK[1] and r["pp"] < r["total"] * .6
        r["aok"] = r["np"] > 0 and PARK_AREA_OK[0] <= r["pa"] / r["np"] <= PARK_AREA_OK[1] and r["pa"] < r["ping"]
        if r["pok"]:
            for k in (r["ym"] // 100, None):
                pm.setdefault(k, []).append(r["pp"] / r["np"])
        if r["aok"]:
            for k in (r["k"], None):
                am.setdefault(k, []).append(r["pa"] / r["np"])
    pm = {k: median(v) for k, v in pm.items() if len(v) >= PARK_MIN}
    am = {k: median(v) for k, v in am.items() if len(v) >= PARK_MIN}
    for r in rows:
        p = r["pp"] if r["pok"] else pm.get(r["ym"] // 100, pm.get(None, PARK_YUAN)) * r["np"]
        a = r["pa"] if r["aok"] else am.get(r["k"], am.get(None, PARK_PING)) * r["np"]
        r["est"] = bool(r["np"]) and not (r["pok"] and r["aok"])
        net, area = r["total"] - p, r["ping"] - a
        r["unit"] = net / area if net > 0 and area > 0 and not (r["pa"] and r["pa"] >= r["ping"]) else 0
    g = {}
    for r in rows:
        if r["unit"] and r["k"] < 7:
            g.setdefault((r["area"], r["k"]), []).append(r["unit"])
    g = {k: median(v) for k, v in g.items() if len(v) >= 30}
    keep = []
    for r in rows:
        m = g.get((r["area"], r["k"]))
        if r["total"] < 500000 or not 0 < r["ping"] <= 1500 or (m and r["unit"] and not m / 4 <= r["unit"] <= m * 4):
            continue
        keep.append(r)
    return keep, len(rows) - len(keep)


def back(t, months):
    """民國年月往回幾個月"""
    n = t // 100 * 12 + t % 100 - 1 - months
    return n // 12 * 100 + n % 12 + 1


def medians(rows, until):
    """{區: {型態: {"1"|"3": [筆數, 單價中位, 總價中位]}}}；不含預售，少於 FEW 筆不給"""
    out = {}
    for y in (1, 3):
        since, g = back(until // 100, y * 12), {}
        for r in rows:
            if not r["pre"] and r["ym"] > since and r["k"] < 7 and r["area"] != "新竹市":     # 對不到門牌、不知道哪一區的不算進各區
                g.setdefault((r["area"], r["k"]), []).append(r)
        for (a, k), v in sorted(g.items()):
            u = [r["unit"] for r in v if r["unit"]]
            if len(u) >= FEW:
                out.setdefault(a, {}).setdefault(str(k), {})[str(y)] = [len(v), round(median(u) / 1e4, 1), round(median(r["total"] for r in v) / 1e4)]
    return out


def seg(road):
    """門牌索引的路名（段是阿拉伯數字）→ 平常的寫法"""
    return re.sub(r"(\d+)段", lambda m: ("十" if int(m.group(1)) > 9 else "") + (CNS[int(m.group(1)) % 10] if int(m.group(1)) % 10 else "") + "段", road)


def _num(v, nd=1):
    v = round(v, nd)
    return int(v) if v == int(v) else v


def deal(r):
    f = (1 if r["pre"] else 0) | (2 if r["np"] else 0) | (4 if r["est"] else 0)
    out = [r["ym"], r["fl"], round(r["total"] / 1e4), _num(r["ping"]), _num(r["unit"] / 1e4) if r["unit"] else None, r["room"], f]
    return out + [_num(r["land"])] if r["k"] == 3 else out


def locate(idx, cid, addr):
    """實登地址 → (解析結果, 精度, (x, y))；找不到回 None"""
    if cid == "hsinchu_city" and addr.startswith("新竹市新竹市"):       # 新竹市的實登不寫東區、北區、香山區：三區都找，只有一處（或都在 200 公尺內）才算
        hits = {}
        for d in doors.CITIES[cid]["dist"].values():
            h = locate(idx, cid, "新竹市" + d + addr[6:])
            if h:
                hits.setdefault(h[1], []).append(h)
        for lv in ("門牌", "近似門牌"):
            hs = hits.get(lv)
            if hs:
                return hs[0] if all(math.dist(hs[0][2], h[2]) <= 200 for h in hs) else None
        return next(iter(hits.values()))[0] if hits else None
    p = doors.parse(addr)
    if not p or p[0] != cid or not p[1]["no"]:
        return None
    p = p[1]
    m = re.search(re.escape(p["road"]) + r"([東西南北]\d+段)", doors.roadkey(addrgeo.norm(addr)))      # 竹北「光明六路東二段」：路名在「路」就斷了
    if m and (p["d"], p["road"] + m.group(1), p["lane"], p["alley"]) in idx:
        p = dict(p, road=p["road"] + m.group(1))
    h = addrgeo._lookup(idx, p)
    return (p, h[1], h[0]) if h else None


def place(rows, cid, idx, grid):
    """定位並合成一門牌一點 → ({格子: {(區, 路巷弄, 號, 型態): 點}}, 各精度筆數)"""
    tiles, stat, memo = {}, {"門牌": 0, "近似門牌": 0, "路段": 0, "": 0}, {}
    for r in rows:
        a = re.sub("號.*$", "號", r["addr"])
        if a not in memo:
            hit = locate(idx, cid, a)
            memo[a] = (hit[0], hit[1], doors.twd97_to_wgs84(*hit[2])) if hit else None
        m = memo[a]
        lv = m[1] if m else ""
        stat[lv if lv in stat else ""] += 1
        if lv not in ("門牌", "近似門牌"):
            continue
        p, _, (la, lo) = m
        r["area"], r["at"] = p["d"], (la, lo)         # 新竹市的區由門牌補上（各區行情用）
        ix, iy = math.floor((lo - grid["origin_lon"]) / grid["tile"] + 1e-9), math.floor((la - grid["origin_lat"]) / grid["tile"] + 1e-9)
        road = seg(p["road"]) + ("%d巷" % p["lane"] if p["lane"] else "") + ("%d弄" % p["alley"] if p["alley"] else "")
        no = "%d%s" % (p["no"], "之%d" % p["sub"] if p["sub"] else "")
        box = tiles.setdefault((ix, iy), {}).setdefault((p["d"], road, no, r["k"]), {
            "dy": round((la - grid["origin_lat"] - iy * grid["tile"]) * 1e5), "dx": round((lo - grid["origin_lon"] - ix * grid["tile"]) * 1e5), "near": lv != "門牌", "city": cid, "rows": []})
        box["rows"].append(r)
    return tiles, stat


def mid(v, nd):
    """中位數（萬）；少於 FEW 筆＝0"""
    v = [x for x in v if x]
    return _num(median(v) / 1e4, nd) if len(v) >= FEW else 0


def communities(cid, rows):
    """同地段、同母地號、同完工年＝一個社區（和 CRM 的 lvr_comm 同一個想法；特例沒有收）。寫進 r["cm"]，成屋成交不到 FEW 筆的不算。"""
    lot, g = {}, {}
    for r in rows:
        if r["k"] in (0, 1, 2, 4) and r["sect"]:
            lot.setdefault((r["area"], r["sect"], r["lot"], r["k"] == 2), []).append(r)
    for (area, sect, no, apt), v in lot.items():
        b = [r["built"] // 100 + (r["built"] % 100 - 1) / 12 for r in v if r["built"]]
        if b:
            g.setdefault((area, sect, no[:4], apt, round(median(b))), []).extend(v)
    for key, v in g.items():
        at = [r["at"] for r in v if "at" in r]
        if not at:
            continue
        la, lo = median(x[0] for x in at), median(x[1] for x in at)
        v = [r for r in v if "at" in r and math.hypot((r["at"][0] - la) * 110900, (r["at"][1] - lo) * 101000) <= COMM_M]     # 離太遠＝門牌或地號登錯
        if sum(not r["pre"] for r in v) >= FEW:
            c = hashlib.sha1(repr((cid,) + key).encode("utf-8")).hexdigest()[:10]     # 每次重做都一樣，也看不出地號
            for r in v:
                r["cm"] = c


def villages(root, cid, rows, grid):
    """門牌落在哪個里（l_*.js 的小格）。寫進 r["vill"]；查不到的不寫。"""
    need = {lin.cell_of(grid, *r["at"]) for r in rows if "at" in r}
    n, at = round(grid["tile"] / lin.STEP), {}
    d = poi.out_dir(Path(root) / "data" / "site")
    for ix, iy in {(x // n, y // n) for x, y in need}:
        try:
            s = (d / ("l_%d_%d.js" % (ix, iy))).read_text(encoding="utf-8")
            doc = json.loads(s[s.index(",") + 1:s.rindex(")")])
        except (OSError, ValueError):
            continue
        for city, area, vill, _nb, enc in doc["g"]:
            if city != cid:
                continue
            c = 0
            for x in enc.split(","):
                c += int(x, 36)
                at.setdefault((ix * n + c % doc["w"] - doc["m"], iy * n + c // doc["w"] - doc["m"]), Counter())[(area, vill)] += 1
    for r in rows:
        v = at.get(lin.cell_of(grid, *r["at"])) if "at" in r else None
        v = [x for x in v or () if x[0] == r["area"]]          # 小格壓在界線上時，區要和門牌的一樣
        if v:
            r["vill"] = v[0][1]


def levels(rows, until):
    """行政區 d、地段 s、里 v 的行情：{層: {(區, 名稱): [緯, 經, [[型態, 筆數, 單價, 總價（近 1、3、5 年）], …]]}}；規則和 medians 相同。位置＝門牌的中位數。"""
    since, out = [back(until // 100, y * 12) for y in (1, 3, 5)], {}
    for lv, f in (("d", "area"), ("s", "sect"), ("v", "vill")):
        g = {}
        for r in rows:
            if not r["pre"] and r["k"] < 7 and r["area"] != "新竹市" and r.get(f):
                g.setdefault((r["area"], r[f]), []).append(r)
        for key, v in g.items():
            at = [r["at"] for r in v if "at" in r]
            st = []
            for k in sorted({r["k"] for r in v}):
                row = [k]
                for t in since:
                    a = [r for r in v if r["k"] == k and r["ym"] > t]
                    row += [len(a), mid([r["unit"] for r in a], 1), mid([r["total"] for r in a], 0)]
                if row[7]:
                    st.append(row)
            if at and st:
                out.setdefault(lv, {})[key] = [round(median(x[0] for x in at), 5), round(median(x[1] for x in at), 5), st]
    return out


def level_doc(works, names):
    """各縣市的 levels() → 檔案內容"""
    a, ai, out = [], {}, {lv: [] for lv in names}
    for w in works:
        for lv in names:
            for (area, name), (la, lo, st) in sorted(w["lv"].get(lv, {}).items()):
                i = ai.setdefault((w["city"], area), len(a))
                if i == len(a):
                    a.append([w["city"], area])
                out[lv].append([i, name, la, lo, st])
    return dict(out, a=a)


def heat(tiles, until):
    """熱力圖的方格（格式見檔頭）；規則和 medians 相同：不含預售時買的、少於 FEW 筆不給中位數、各型態分開算"""
    since, out = [back(until // 100, y * 12) for y in (1, 3, 5)], []
    for s in HEAT:
        g, w = {}, 4000 // s                     # 偏移的單位是 1e-5 度，一格 0.04 度＝4000
        for (ix, iy), items in tiles.items():
            for (_, _, _, k), b in items.items():
                key = (ix * s + min(b["dx"] // w, s - 1), iy * s + min(b["dy"] // w, s - 1), k)
                g.setdefault(key, []).extend((r["ym"], r["total"], r["unit"]) if k == 3 else (r["ym"], r["unit"], r["total"]) for r in b["rows"] if not r["pre"])
        rows = []
        for key, v in sorted(g.items()):
            row, alt = list(key), []
            for t in since:
                a = [x for x in v if x[0] > t]
                row += [len(a), mid([x[1] for x in a], 0 if key[2] == 3 else 1)]
                alt.append(mid([x[2] for x in a], 1 if key[2] == 3 else 0))
            if row[7]:
                rows.append(row + alt)
        out.append({"s": s, "r": rows})
    return {"lv": out}


def tile_doc(key, items):
    roads, ri, out, cms = [], {}, [], {}
    for (d, road, no, k), b in sorted(items.items()):
        i = ri.get((d, road))
        if i is None:
            i = ri[(d, road)] = len(roads)
            roads.append([d, road])
        rs = sorted(b["rows"], key=lambda r: (-r["day"], r["fl"] or 0, r["total"], r["ping"]))
        out.append([b["dy"], b["dx"], i, no, k, max(r["fls"] for r in rs), max(r["built"] for r in rs), 1 if b["near"] else 0, [deal(r) for r in rs]])
        c = Counter(r["cm"] for r in rs if r.get("cm")).most_common(1)
        if c:
            out[-1].append(cms.setdefault(c[0][0], len(cms) + 1))
    return {"k": key, "g": list(cms), "c": {k[0]: b["city"] for k, b in sorted(items.items(), key=lambda x: x[0][0])}, "roads": roads, "r": out}


def fetch_doors(root, src, get=doors.fetch):
    """還沒有門牌索引的縣市：下載門牌檔到 <src>/addr（city_job 會做成索引）。回傳抓不到的說明；已有索引的不抓，由每月的 mapbuild 更新。"""
    bad = []
    for cid in CODE:
        if door_file(root, cid).exists():
            continue
        name = doors.CITIES[cid]["name"]
        log("下載門牌：" + name)
        try:
            get(cid, Path(src) / "addr", budget=1200)      # 臺南的主機很慢：2026-12-24 在 GitHub 上 600 秒只抓到 53 MB
        except (SourceError, OSError, http.client.HTTPException, ValueError, KeyError, StopIteration) as e:
            bad.append("%s 的門牌檔抓不到，這次沒有收錄：%s" % (name, (str(e) or type(e).__name__)[:160]))
    return bad


def has_doors(root, src, cid):
    return door_file(root, cid).exists() or all((Path(src) / "addr" / f).exists() for f in doors.CITIES[cid]["files"])


def city_job(a):
    """（子行程）一個縣市"""
    cid, root, src, zips, grid, since, until = a
    t0, made = time.time(), None
    if all((Path(src) / "addr" / f).exists() for f in doors.CITIES[cid]["files"]):
        made = build_doors(root, src, cid)
    if not door_file(root, cid).exists():
        raise SourceError("沒有 %s 的門牌索引（data/series/doors/%s.txt）" % (doors.CITIES[cid]["name"], cid))
    rows, drop = read(zips, CODE[cid], since, until)
    rows, drop["odd"] = price(rows)
    idx = unpack_doors(door_file(root, cid).read_text(encoding="utf-8"))
    tiles, stat = place(rows, cid, idx, grid)
    communities(cid, rows)
    villages(root, cid, rows, grid)
    return {"city": cid, "lv": levels(rows, until), "docs": tiles, "stat": stat, "drop": drop, "n": len(rows), "pre": sum(r["pre"] for r in rows), "med": medians(rows, until), "doors": made,
            "sec": round(time.time() - t0)}


def iso(d):
    return "%04d-%02d-%02d" % (d // 10000 + 1911, d // 100 % 100, d % 100)


def write_js(path, obj, key):
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c").replace("\u2028", "").replace("\u2029", "")
    atomic_write(path, "window.ECO_JSONP&&window.ECO_JSONP(%s,%s);\n" % (json.dumps(key), s))


def write(root, works, since, until, now):
    d = poi.out_dir(Path(root) / "data" / "site")
    d.mkdir(parents=True, exist_ok=True)
    try:
        old = json.loads((Path(root) / "data" / "series" / META).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    n = sum(w["n"] for w in works)
    if old.get("n") and n < old["n"] * 0.85:
        raise SourceError("實登筆數從 %d 掉到 %d，不採用" % (old["n"], n))
    tiles = {}
    for w in works:
        for k, v in w["docs"].items():
            tiles.setdefault("%d_%d" % k, {}).update(v)
    keep = set()
    for k, items in tiles.items():
        fn = "d_%s.js" % k
        keep.add(fn)
        write_js(d / fn, tile_doc(k, items), "data/site/poi/" + fn)
    write_pair(d / "d_heat.json", heat({tuple(map(int, k.split("_"))): v for k, v in tiles.items()}, until), "data/site/poi/d_heat.json")    # .js 給地圖頁，.json 給 CRM 伺服器
    write_pair(d / "d_area.json", level_doc(works, "ds"), "data/site/poi/d_area.json")
    write_pair(d / "d_vill.json", level_doc(works, "v"), "data/site/poi/d_vill.json")
    for p in d.glob("d_*_*.js"):
        if p.name not in keep:
            p.unlink()
    cities = {}
    for w in works:
        s = w["stat"]
        cities[w["city"]] = {"name": doors.CITIES[w["city"]]["name"], "n": w["n"], "on_map": s["門牌"] + s["近似門牌"], "near": s["近似門牌"], "pre": w["pre"],
                             "dropped": w["drop"]["special"] + w["drop"]["odd"], "med": w["med"]}
    miss = [doors.CITIES[c]["name"] for c in CODE if c not in cities]       # 寫在來源說明裡：地圖上空白是還沒收錄，不是沒有成交
    meta = {"version": 1, "updated": now.isoformat(timespec="seconds"), "asof": iso(until), "since": "%d-%02d" % (since // 100 + 1911, since % 100), "types": TYPES, "heat": 1, "levels": 1,
            "n": n, "on_map": sum(c["on_map"] for c in cities.values()), "source": "內政部不動產成交案件實際資訊（實價登錄）" + ("；%s尚未收錄" % "、".join(miss) if miss else ""), "url": BASE, "license": "政府資料開放授權條款第 1 版",
            "note": "成交行情參考，不是估價。不含土地、單賣車位、預售屋買賣；親友等特殊交易與明顯異常的不列；預售時買、交屋才登記的看得到但不算進行情。"}
    write_js(d / "d_index.js", dict(meta, cities=cities), "data/site/poi/d_index.js")
    atomic_write(Path(root) / "data" / "series" / META, json.dumps(dict(meta, tiles=sorted(tiles, key=poi.split_key)), ensure_ascii=False, separators=(",", ":")))
    return meta


def refresh_index(root, cfg, now):
    """index.json 補上實登的資料截至日與格子（地圖靠它知道哪裡有實登）"""
    d = poi.out_dir(Path(root) / "data" / "site")
    doc = poi.read_index(d)
    if doc:
        poi.write_index(d, cfg, doc["tiles"], now)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--src", required=True)
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args(argv)
    root, src, now = Path(a.root), Path(a.src), datetime.now(TZ).replace(microsecond=0)
    cfg = poi.load_cfg(json.loads((root / "config" / "poi.json").read_text(encoding="utf-8")))
    try:
        if a.fetch:
            log("下載完成：%d 個檔" % len(fetch(src)))
            for m in fetch_doors(root, src):
                log("::warning::" + m)       # GitHub Actions 會列在執行結果頁
        names = json.loads((src / "lvr" / "files.json").read_text(encoding="utf-8"))
        zips = [str(src / "lvr" / n) for n in sorted(names)]       # s 季 → t 各期 → u 本期：後面的蓋前面的
        until = asof(zips)
        since = back(until // 100, YEARS * 12)
        order = [c for c in ("newtaipei", "taoyuan", "tainan", "taipei", "hsinchu_county", "hsinchu_city") if has_doors(root, src, c)]
        if not order:
            raise SourceError("沒有任何縣市的門牌索引（data/series/doors/），門牌檔也抓不到")
        works = []
        with ProcessPoolExecutor(max(1, a.workers)) as ex:
            for w in ex.map(city_job, [(c, str(root), str(src), zips, cfg["grid"], since, until) for c in order]):
                s = w["stat"]
                log("%s：%d 筆，門牌 %d、近似 %d、只到路段 %d、對不到 %d；不列：特殊 %d、異常 %d；預售時買 %d；%d 秒" % (
                    doors.CITIES[w["city"]]["name"], w["n"], s["門牌"], s["近似門牌"], s["路段"], s[""], w["drop"]["special"], w["drop"]["odd"], w["pre"], w["sec"]))
                works.append(w)
        works.sort(key=lambda w: list(CODE).index(w["city"]))
        meta = write(root, works, since, until, now)
    except (SourceError, OSError, KeyError, ValueError) as e:
        log("::error::實登沒有更新，沿用上一版：%s" % (e if isinstance(e, SourceError) else "%s %s" % (type(e).__name__, e)))
        return 1
    refresh_index(root, cfg, now)
    log("實登：%d 筆，地圖上 %d 筆，登記到 %s" % (meta["n"], meta["on_map"], meta["asof"]))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
