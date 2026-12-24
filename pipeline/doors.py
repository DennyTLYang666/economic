# -*- coding: utf-8 -*-
"""五地門牌檔（桃園市、臺北市、新北市、新竹市、新竹縣、臺南市）：地址 → 座標，座標 → 里鄰。

來源（各縣市民政局／民政處，政府資料開放授權條款第 1 版，座標都是 TWD97 二度分帶 121）：
  桃園市 data.gov.tw 157689（每月）、臺北市 155472（每月）、新北市 168887（每月）、新竹市 157547（每年）、
  新竹縣 172380（不定期）、臺南市 120044（每年一版）。
門牌座標是戶政人工套圖，各縣市都註明「僅供參考」；用的人要當大概位置。
整份下載後在本機比對，不送任何地址到外部服務。原始檔很大（合計約 510 MB），不進 repo：放在 --src 指定的資料夾。

各縣市格式不同，這裡統一成：(區, 里, 鄰, 路段, 巷, 弄, 號, 之, x, y)
  新竹市只有一欄「地址」（三民路２巷１號），要自己拆；其他縣市分欄。
  新竹縣是 cp950 編碼，其餘 UTF-8。
"""
import csv
import io
import json
import re
from functools import lru_cache
from pathlib import Path

from . import addrgeo
from .addrgeo import norm, twd97_to_wgs84
from .common import SourceError, http_get

TPE = "松山 信義 大安 中山 中正 大同 萬華 文山 南港 內湖 士林 北投"
NTP = "板橋 三重 中和 永和 新莊 新店 樹林 鶯歌 三峽 淡水 汐止 瑞芳 土城 蘆洲 五股 泰山 林口 深坑 石碇 坪林 三芝 石門 八里 平溪 雙溪 貢寮 金山 萬里 烏來"
TNN = ("新營 鹽水 白河 柳營 後壁 東山 麻豆 下營 六甲 官田 大內 佳里 學甲 西港 七股 將軍 北門 新化 善化 新市 安定 山上 玉井 楠西 南化 左鎮 "
       "仁德 歸仁 關廟 龍崎 永康 東 南 北 安南 安平 中西")
HCY = "竹北市 竹東鎮 新埔鎮 關西鎮 湖口鄉 新豐鄉 芎林鄉 橫山鄉 北埔鄉 寶山鄉 峨眉鄉 尖石鄉 五峰鄉"


def _codes(fmt, names, step, suffix="區"):
    return {fmt % ((i + 1) * step): n + suffix for i, n in enumerate(names.split())}


# id → 名稱、地址開頭會出現的寫法、門牌檔、區代碼、資料集編號
CITIES = {
    "taoyuan": {"name": "桃園市", "alias": ["桃園市", "桃園縣"], "files": ["taoyuan.csv"], "dataset": "157689", "dist": dict(addrgeo.DIST)},
    "taipei": {"name": "臺北市", "alias": ["臺北市"], "files": ["taipei.csv"], "dataset": "155472", "dist": _codes("63000%03d", TPE, 10)},
    "newtaipei": {"name": "新北市", "alias": ["新北市", "臺北縣"], "files": ["newtaipei.csv"], "dataset": "168887", "dist": _codes("65000%03d", NTP, 10)},
    "hsinchu_city": {"name": "新竹市", "alias": ["新竹市"], "files": ["hsinchu_city_e.csv", "hsinchu_city_n.csv", "hsinchu_city_x.csv"], "dataset": "157547",
                     "dist": {"1001801": "東區", "1001802": "北區", "1001803": "香山區"}},
    "hsinchu_county": {"name": "新竹縣", "alias": ["新竹縣"], "files": ["hsinchu_county.csv"], "dataset": "172380", "dist": _codes("10004%02d", HCY, 1, "")},
    "tainan": {"name": "臺南市", "alias": ["臺南市", "臺南縣"], "files": ["tainan.csv"], "dataset": "120044", "dist": _codes("67%05d", TNN, 100)},
}
_FULL = re.compile(r"^(.*?(?:路|街|大道)(?:[一二三四五六七八九十]+段|\d+段)?)?(.*?)(?:(\d+)巷)?(?:(\d+)弄)?(\d+)(?:之(\d+))?號")
VAR = str.maketrans({"鷄": "雞", "舘": "館", "台": "臺", "峯": "峰", "双": "雙", "磘": "窯", "濓": "濂", "塩": "鹽", "羗": "羌", "豊": "豐", "脚": "腳", "晋": "晉"})


_CNUM = "零一二三四五六七八九"


@lru_cache(maxsize=200000)
def roadkey(s):
    """路名比對用：異體字統一、阿拉伯數字路名改國字（經國2路＝經國二路、同德11街＝同德十一街）、去掉「科學園區」。"""
    def cn(m):
        n = int(m.group(1))
        if n > 99:
            return m.group(0)
        a, b = divmod(n, 10)
        return ((_CNUM[a] if a > 1 else "") + "十" if a else "") + (_CNUM[b] if b or not a else "") + m.group(2)
    s = re.sub(r"科學(?:工業)?園區", "", str(s or "")).translate(VAR).replace("褔", "福")
    return re.sub(r"(\d{1,2})(路|街|大道)", cn, s)


def vkey(s):
    """里名比對用：異體字統一（鷄林＝雞林、上舘＝上館、公舘＝公館）、去空白。"""
    return re.sub(r"石石曹|石𥕢|石曹", "石曹", re.sub(r"\s+", "", str(s or ""))).translate(VAR)


# 門牌檔缺字的里名（罕用字存成 ?、括號或拆字）→ 正確里名（依各縣市里名與學區表核對）
VILLAGE_FIX = {("竹東鎮", "?林里"): "雞林里", ("竹東鎮", "上?里"): "上館里", ("香山區", "香C-"): "香村里", ("龍崎區", "石[石曹]里"): "石𥕢里",
               ("中和區", "瓦■里"): "瓦磘里", ("中和區", "灰■里"): "灰磘里", ("樹林區", "■寮里"): "獇寮里", ("土城區", "?廷里"): "峯廷里",
               ("三峽區", "永?里"): "永舘里", ("瑞芳區", "?洞里"): "濂洞里", ("瑞芳區", "爪?里"): "爪峯里", ("坪林區", "石石曹里"): "石𥕢里"}


def village(d, s):
    s = s.strip()
    if (d, s) in VILLAGE_FIX:
        return VILLAGE_FIX[(d, s)]
    if d == "竹東鎮" and s.startswith("上") and "\ufffd" in s:
        return "上館里"
    if d == "北埔鄉" and re.match(r"水[?？]村", s):
        return "水磜村"
    return re.sub(r"[()（）\[\]]", "", s)


def decode(raw):
    for enc in ("utf-8-sig", "cp950"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp950", "replace")


def _col(head, *names):
    for i, h in enumerate(head):
        if any(h.strip().startswith(n) for n in names):
            return i
    return -1


def rows(city, src):
    """逐列產生 (區, 里, 鄰, 路段, 巷, 弄, 號, 之, x, y)。號讀不出來的列略過（號＝0 不會出現）。"""
    c = CITIES[city]
    for fn in c["files"]:
        p = Path(src) / fn
        head_enc = "utf-8-sig"
        with open(p, "rb") as f:
            try:
                f.read(4096).decode("utf-8-sig")
            except UnicodeDecodeError as e:
                if e.start < 4090:
                    head_enc = "cp950"
        with open(p, encoding=head_enc, errors="replace", newline="") as f:
            r = csv.reader(f)
            head = next(r, [])
            ia, iv, ib = _col(head, "鄉鎮市區代碼", "地址-行政區域代碼", "areacode"), _col(head, "村里", "village"), _col(head, "鄰", "neighbor")
            ist, il, iy, ino = _col(head, "街路段", "街或路段", "street"), _col(head, "巷", "lane"), _col(head, "弄", "alley"), _col(head, "號", "number")
            iar = _col(head, "地區", "area")
            if iar == ia:   # 新北的 areacode 也是 area 開頭
                iar = next((i for i, h in enumerate(head) if h.strip() == "area"), -1)
            ix, iy2, iad = _col(head, "橫座標", "x_3826"), _col(head, "縱座標", "y_3826"), _col(head, "地址") if ist < 0 else -1
            if min(ia, iv, ib, ix, iy2) < 0 or (ist < 0 and iad < 0):
                raise SourceError("%s 門牌檔欄位不見了：%s" % (c["name"], "、".join(head[:12])))
            dist = c["dist"]
            for x in r:
                try:
                    d = dist.get(x[ia].strip())
                    if not d:
                        continue
                    px, py = float(x[ix]), float(x[iy2])
                    nb = re.sub(r"\D", "", norm(x[ib]))
                    if iad >= 0:
                        m = _FULL.match(norm(x[iad]))
                        if not m:
                            continue
                        road = norm((m.group(1) or "") or (m.group(2) or ""))
                        lane, alley, no, sub = (int(m.group(i) or 0) for i in (3, 4, 5, 6))
                    else:
                        m = re.match(r"(\d+)(?:之(\d+))?號", norm(x[ino])) or re.match(r"(\d+)(?:之(\d+))?", norm(x[ino]))
                        if not m:
                            continue
                        road = norm(x[ist]) or (norm(x[iar]) if iar >= 0 else "")
                        lane, alley, no, sub = addrgeo._int(x[il]), addrgeo._int(x[iy]), int(m.group(1)), int(m.group(2) or 0)
                    yield d, village(d, x[iv]), int(nb or 0), roadkey(road), lane, alley, no, sub, px, py
                except (IndexError, ValueError):
                    continue


def parse(addr):
    """地址 → (縣市 id, {d, road, lane, alley, no, sub, road2})；認不出回 None。"""
    a = re.sub(r"\([^)]*\)", "", norm(addr))
    a = re.sub(r"^\d{3,6}", "", a)
    a = re.sub(r"^臺灣省", "", a)
    for cid, c in CITIES.items():
        al = next((x for x in c["alias"] if a.startswith(x)), None)
        if not al:
            continue
        b = a[len(al):]
        for d in sorted(set(c["dist"].values()), key=len, reverse=True):
            stem = d[:-1]
            if b.startswith(d) or (len(stem) >= 2 and re.match(re.escape(stem) + "[市鎮鄉]", b)):
                p = _road(b[len(d):])
                return (cid, dict(p, d=d)) if p else None
        return None
    return None


def _road(a):
    a = roadkey(a)
    a = re.sub(r"^[^\d路街道巷弄號]{1,4}?[里村](?=.*?(路|街|大道|號))", "", a)
    a = re.sub(r"^\d+鄰", "", a)
    m = re.match("(%s)(.*)$" % addrgeo.ROAD, a)
    if m:
        road, rest = m.group(1), m.group(2)
    else:   # 沒有路名的地名門牌（例：下湖12號）
        m = re.match(r"([^\d]{2,8}?)(\d+(?:之\d+)?號.*|\d+巷.*)$", a)
        if not m:
            return None
        road, rest = m.group(1), m.group(2)
    lane, alley = re.match(r"\D{0,2}?(\d+)巷", rest), re.search(r"(\d+)弄", rest)
    no = re.search(r"(\d+)(?:之(\d+))?號", rest) or re.search(r"(\d+)(?:之(\d+))?(?=、\d+)[^路街]*號", rest)
    first = re.search(r"(?:^|[巷弄])\D{0,2}?(\d+)(?:之(\d+))?(?:[、,.及~至\-]\d+(?:之\d+)?)*號", rest)   # 「12、14號」用第一個
    no = first or no
    return {"road": road, "lane": int(lane.group(1)) if lane else 0, "alley": int(alley.group(1)) if alley else 0,
            "no": int(no.group(1)) if no else None, "sub": int(no.group(2) or 0) if no else 0, "road2": None}


def geocode(addrs, src, cities=None, source=None):
    """{原地址: (lat, lng, 精度, 縣市 id, 區, 里, 鄰)}；精度同 addrgeo（門牌／近似門牌／路段）。只讀用得到的縣市。source：換掉讀門牌的方法（mapbuild 一次讀檔做好幾件事）。"""
    want = {}
    for a in set(filter(None, addrs)):
        p = parse(a)
        if p and (not cities or p[0] in cities):
            want.setdefault(p[0], {})[a] = p[1]
    out = {}
    for cid in cities or ():
        want.setdefault(cid, {})
    for cid, items in want.items():
        roads = {p["road"] for p in items.values()}
        idx, vil = {}, {}
        for d, v, nb, road, lane, alley, no, sub, x, y in (source or rows)(cid, src):
            if road not in roads:
                continue
            idx.setdefault((d, road, lane, alley), {}).setdefault((no, sub), (x, y))
            vil.setdefault((d, x, y), (v, nb))
        for a, p in items.items():
            hit = addrgeo._lookup(idx, p)
            if hit:
                (x, y), level = hit
                lat, lng = twd97_to_wgs84(x, y)
                v = vil.get((p["d"], x, y), ("", 0))
                out[a] = (lat, lng, level, cid, p["d"], v[0], v[1])
    return out


def links(city, get=http_get):
    """資料集目前的 CSV 下載網址（桃園、臺南每期／每年網址不同，取最新一版）。"""
    try:
        dist = json.loads(get("https://data.gov.tw/api/v2/rest/dataset/" + CITIES[city]["dataset"], timeout=60).decode("utf-8"))["result"]["distribution"]
    except (ValueError, KeyError, TypeError):
        raise SourceError("%s 門牌資料集描述讀不到" % CITIES[city]["name"])
    dist = [d for d in dist if str(d.get("resourceFormat")).upper() == "CSV" and d.get("resourceDownloadUrl")]
    if city == "hsinchu_city":
        out = []
        for key, fn in (("東區", 0), ("北區", 1), ("香山", 2)):
            out.append((CITIES[city]["files"][fn], next(d["resourceDownloadUrl"] for d in dist if key in d.get("resourceDescription", ""))))
        return out

    def ver(d):
        m = re.search(r"(\d{2,3})年(?:(\d{1,2})月)?", norm(d.get("resourceDescription")))
        return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)
    if not dist:
        raise SourceError("%s 門牌資料集沒有 CSV" % CITIES[city]["name"])
    return [(CITIES[city]["files"][0], max(dist, key=ver)["resourceDownloadUrl"])]


def fetch(city, src, get=http_get, budget=900):
    """下載門牌檔到 src（先寫 .part，完成才改名）。"""
    Path(src).mkdir(parents=True, exist_ok=True)
    for fn, link in links(city, get):
        raw = addrgeo.download(link, budget)
        if len(raw) < 1 << 20:
            raise SourceError("%s 門牌檔太小（%d bytes），不採用" % (CITIES[city]["name"], len(raw)))
        p = Path(src) / (fn + ".part")
        p.write_bytes(raw)
        p.replace(Path(src) / fn)
