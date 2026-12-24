# -*- coding: utf-8 -*-
"""桃園市門牌位置坐標（data.gov.tw 157689，桃園市政府民政局，每月更新）→ 地址轉座標。

只用在公開的營業地址（經紀業分處所）；不送任何地址到外部服務，整份門牌檔下載後在本機比對。
比對順序（精度寫進 geo_level）：
  門牌      同區、同路段、同巷弄、同號（之幾不同、樓層不同都算同一棟）
  近似門牌  同路段巷弄找最近的同側門牌（號差 ≤ 4）；巷內找不到時，用巷口（主路上與巷同號附近）
  路口      「A路與B路口」：兩條路最接近的兩個門牌的中點
  路段      同區同路段所有門牌的中位點（只寫路名、或門牌號在資料裡找不到時）
地號（XX段123地號）不是門牌，比對不到；預售接待中心多半是這種。
驗證（2026-12-10，用桃園名冊本身附的座標對照 1,094 家）：門牌 1,022 家中位誤差 0 公尺、九成 ≤ 6 公尺；
近似門牌、路段中位誤差約 400～550 公尺，用的人要當「大概位置」（CRM 地圖畫空心點並註明）。
門牌資料本身是戶政人工套圖，可能有誤差（資料集備註），只供參考。
"""
import csv
import html
import io
import json
import math
import re
from pathlib import Path
import time
import urllib.error
import urllib.request
from statistics import median

from .common import UA, SourceError, http_get, url

DATASET = "157689"
NAME = "桃園市門牌位置坐標資料"
DIST = {"6800100": "桃園區", "6800200": "中壢區", "6800300": "大溪區", "6800400": "楊梅區", "6800500": "蘆竹區", "6800600": "大園區",
        "6800700": "龜山區", "6800800": "八德區", "6800900": "龍潭區", "6801000": "平鎮區", "6801100": "新屋區", "6801200": "觀音區", "6801300": "復興區"}
NAMES = sorted(set(DIST.values()), key=len, reverse=True)
FW = str.maketrans("０１２３４５６７８９－（）　", "0123456789-() ")
CN = dict(zip("一二三四五六七八九", range(1, 10)))
NEED = ("鄉鎮市區代碼", "街路段", "巷", "弄", "號", "橫座標", "縱座標")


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


def cn_num(s):
    """一～九十九（段、巷用）；已是數字就直接轉"""
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if s.startswith("十"):
        return 10 + CN.get(s[1:], 0)
    if "十" in s:
        t, _, o = s.partition("十")
        return CN.get(t, 0) * 10 + (CN.get(o, 0) if o else 0)
    return CN.get(s, 0)


def norm(s):
    s = html.unescape(s or "").translate(FW).replace("台", "臺").replace(" ", "")
    return re.sub(r"([一二三四五六七八九十]+)段", lambda m: "%d段" % cn_num(m.group(1)), s)


def _int(s):
    m = re.match(r"(\d+)", norm(s))
    return int(m.group(1)) if m else 0


ROAD = r"[^與及、，,.。/]+?(?:路|街|大道)(?:\d+段)?"


def parse(addr):
    """「桃園市中壢區青溪里永能路47號(1樓)」→ {d, road, lane, alley, no, sub, road2}；認不出路名回 None。
    沒有門牌號時 no=None（只到路或巷）；「A路與B路口」時 road2=B。"""
    a = re.sub(r"\([^)]*\)", "", norm(addr))
    a = re.sub(r"^(?:臺灣省)?桃園(?:市|縣)", "", a)
    d = next((n for n in NAMES if a.startswith(n) or a.startswith(n[:-1] + "市")), None)  # 升格前的「中壢市」也認
    if not d:
        return None
    a = a[len(d):]
    a = re.sub(r"^[^\d路街道巷弄號]{1,4}?[里村](?=.*?(路|街|大道))", "", a)  # 青溪里永能路… → 永能路…
    a = re.sub(r"^\d+鄰", "", a)
    m = re.match("(%s)(.*)$" % ROAD, a)
    if not m:
        return None
    road, rest = m.group(1), m.group(2)
    lane = re.match(r"\D{0,2}?(\d+)巷", rest)
    alley = re.search(r"(\d+)弄", rest)
    no = re.search(r"(\d+)(?:之(\d+))?號", rest)
    x = None if no else re.match(r"[與及、，,.。/]?(%s)(?:交叉路|交叉|交|路)?口" % ROAD, rest)
    return {"d": d, "road": road, "lane": int(lane.group(1)) if lane else 0, "alley": int(alley.group(1)) if alley else 0,
            "no": int(no.group(1)) if no else None, "sub": int(no.group(2) or 0) if no else 0, "road2": x.group(1) if x else None}


def latest(meta_raw):
    """dataset API 的 distribution 取最新一期（描述裡的「115年10月」最大者）"""
    try:
        dist = json.loads(meta_raw.decode("utf-8"))["result"]["distribution"]
    except (ValueError, KeyError, TypeError):
        raise SourceError("門牌資料集描述讀不到")
    def ym(d):
        m = re.search(r"(\d{2,3})年(\d{1,2})月", (d.get("resourceDescription") or "").translate(FW))
        return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    best = max(dist, key=ym) if dist else None
    if not best or not best.get("resourceDownloadUrl"):
        raise SourceError("門牌資料集沒有可下載的檔案")
    y, mo = ym(best)
    return best["resourceDownloadUrl"], ("%d年%d月" % (y, mo) if y else best.get("resourceDescription") or "")


MAX_SECONDS = 420  # 整份門牌檔（約 95 MB）下載總時間上限。2026-12-10 在 GitHub Actions 實測約 4 分鐘；超過就這次略過座標，不拖垮整個更新（job 上限 15 分鐘，平常約 2.5 分）


def download(link, budget=MAX_SECONDS):
    """分段讀，累計超過 budget 秒就放棄（http_get 的 timeout 只管單次讀取，管不住總時間）"""
    t0 = time.monotonic()
    req = urllib.request.Request(link, headers={"User-Agent": UA, "Accept": "*/*"})
    buf = bytearray()
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                buf += chunk
                if time.monotonic() - t0 > budget:
                    raise SourceError("門牌檔下載超過 %d 秒（已下載 %d MB），這次略過分處所座標" % (budget, len(buf) >> 20))
    except (urllib.error.URLError, OSError) as e:
        raise SourceError("門牌檔下載失敗：%s" % getattr(e, "reason", e))
    return bytes(buf)


def download_file(link, path, budget=MAX_SECONDS):
    """大檔（OSM 整包）：直接寫進檔案，不佔記憶體；寫完才改名。"""
    part = Path(str(path) + ".part")
    t0, n = time.monotonic(), 0
    req = urllib.request.Request(link, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
            want = int(r.headers.get("Content-Length") or 0)
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                n += len(chunk)
                if time.monotonic() - t0 > budget:
                    raise SourceError("下載超過 %d 秒（已下載 %d MB）" % (budget, n >> 20))
    except (urllib.error.URLError, OSError) as e:
        raise SourceError("下載失敗：%s" % getattr(e, "reason", e))
    if n < 1 << 20 or (want and n != want):
        raise SourceError("檔案不完整（%d／%d bytes）" % (n, want))
    part.replace(path)


def fetch():
    link, ver = latest(http_get(url("ADDR_META"), timeout=60))
    return download(link), ver


def geocode(addrs, raw):
    """addrs：地址清單；raw：門牌 CSV bytes。回傳 {原地址: (lat, lng, 精度)}，只放比對得到的。"""
    want = {}
    for a in set(filter(None, addrs)):
        p = parse(a)
        if p:
            want[a] = p
    roads = {r for p in want.values() for r in (p["road"], p["road2"]) if r}
    if not roads:
        return {}
    idx = {}   # (d, road, lane, alley) → {(no, sub): (x, y)}
    rows = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
    head = next(rows, [])
    pos = {k: head.index(k) for k in NEED if k in head}
    if len(pos) < len(NEED):
        raise SourceError("門牌檔欄位不見了（%s）" % "、".join(k for k in NEED if k not in head))
    for r in rows:
        try:
            d = DIST.get(r[pos["鄉鎮市區代碼"]])
            road = norm(r[pos["街路段"]])
            if road not in roads:
                continue
            m = re.match(r"(\d+)(?:之(\d+))?號", norm(r[pos["號"]]))
            if not m:
                continue
            key = (d, road, _int(r[pos["巷"]]), _int(r[pos["弄"]]))
            idx.setdefault(key, {}).setdefault((int(m.group(1)), int(m.group(2) or 0)), (float(r[pos["橫座標"]]), float(r[pos["縱座標"]])))
        except (IndexError, ValueError):
            continue
    out = {}
    for a, p in want.items():
        hit = _lookup(idx, p)
        if hit:
            (x, y), level = hit
            lat, lng = twd97_to_wgs84(x, y)
            out[a] = (lat, lng, level)
    return out


def _near(nums, no, limit=4):
    """同側（單雙號相同）、號差 ≤ limit 的最近門牌。號差放寬到 30 時，對照名冊座標中位誤差 540 公尺，所以只認隔壁幾號。"""
    same = [k for k in nums if k[0] % 2 == no % 2 and abs(k[0] - no) <= limit]
    return min(same, key=lambda k: (abs(k[0] - no), k[1])) if same else None


def _road_pts(idx, d, road):
    return [xy for key, nums in idx.items() if key[:2] == (d, road) for xy in nums.values()]


def _cross(a, b, cell=150.0):
    """兩組點最接近的一對（格網加速）；距離超過 300 公尺當作不相交"""
    grid = {}
    for x, y in b:
        grid.setdefault((int(x // cell), int(y // cell)), []).append((x, y))
    best = None
    for x, y in a:
        gx, gy = int(x // cell), int(y // cell)
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                for q in grid.get((gx + i, gy + j), ()):
                    dd = (x - q[0]) ** 2 + (y - q[1]) ** 2
                    if best is None or dd < best[0]:
                        best = (dd, ((x + q[0]) / 2, (y + q[1]) / 2))
    return best[1] if best and best[0] <= 300 ** 2 else None


def _lookup(idx, p):
    base = (p["d"], p["road"])
    if p["road2"]:
        xy = _cross(_road_pts(idx, *base), _road_pts(idx, p["d"], p["road2"]))
        return (xy, "路口") if xy else None
    nums = idx.get(base + (p["lane"], p["alley"])) if p["no"] is not None else None
    if nums:
        for k in ((p["no"], p["sub"]), (p["no"], 0)):
            if k in nums:
                return nums[k], "門牌"
        k = _near(nums, p["no"])
        if k:
            return nums[k], "近似門牌"
    if p["lane"]:                                  # 巷內找不到（或只寫到巷）：用巷口（主路上同號附近）
        main = idx.get(base + (0, 0))
        k = main and _near(main, p["lane"])
        if k:
            return main[k], "近似門牌"
    pts = _road_pts(idx, *base)
    if pts:
        return (median(x for x, _ in pts), median(y for _, y in pts)), "路段"
    return None
