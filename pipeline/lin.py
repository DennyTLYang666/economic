# -*- coding: utf-8 -*-
"""座標 → 里、鄰（五地）：由門牌檔做的 0.0002°（約 20～22 公尺）小格，給地圖查學區用。

data/site/poi/l_<ix>_<iy>.js（和機能格子同一套編號；只出 .js，地圖用 JSONP 讀）：
  {"k": "ix_iy", "w": 206, "m": 3, "g": [[縣市 id, 區, 里, 鄰, "差分"], …]}
  小格編號＝列*w＋欄（列、欄從格子西南角往外多算 m 格，跨格子邊界也查得到）；差分用 36 進位、逗號分隔（第一個是起點）。
每個小格記「門牌最多的那個鄰」；第二多的鄰占三成以上也一起記（路口、里界兩邊都列，由畫面標「學區交界」）。
只有里鄰與格子位置，沒有門牌號。公園、田地等附近沒有門牌的地方查不到，要顯示「查不到」，不可拿遠處的里代替。
"""
import math
from collections import Counter

STEP = 0.0002
MARGIN = 3
B36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def b36(n):
    out = ""
    while True:
        n, r = divmod(n, 36)
        out = B36[r] + out
        if not n:
            return out


def cell_of(grid, lat, lon):
    """全台小格座標（以格網原點起算）"""
    return math.floor((lon - grid["origin_lon"]) / STEP + 1e-7), math.floor((lat - grid["origin_lat"]) / STEP + 1e-7)


class Builder:
    """逐筆門牌 add()，最後 tiles() 出格子。"""

    def __init__(self, grid):
        self.grid = grid
        self.n = round(grid["tile"] / STEP)
        self.cells = {}
        self.sum = {}
        self.ids, self.names = {}, []

    def add(self, city, d, v, nb, lat, lon):
        key = (city, d, v, nb)
        i = self.ids.get(key)
        if i is None:
            i = self.ids[key] = len(self.names)
            self.names.append(key)
        c = cell_of(self.grid, lat, lon)
        box = self.cells.get(c)
        if box is None:
            box = self.cells[c] = {}
        box[i] = box.get(i, 0) + 1
        s = self.sum.setdefault((city, d), [0, 0.0, 0.0])
        s[0] += 1
        s[1] += lat
        s[2] += lon

    def centers(self):
        """各區門牌的平均位置（＝人住的地方，不是行政區幾何中心）"""
        return {k: (round(s[1] / s[0], 5), round(s[2] / s[0], 5), s[0]) for k, s in self.sum.items()}

    def tiles(self):
        n, w = self.n, self.n + 2 * MARGIN
        out = {}
        for (cx, cy), box in self.cells.items():
            top = sorted(box.items(), key=lambda x: (-x[1], x[0]))
            total = sum(box.values())
            keep = [i for r, (i, c) in enumerate(top[:2]) if r == 0 or c >= 0.3 * total]
            for ix in {(cx - MARGIN) // n, cx // n, (cx + MARGIN) // n}:
                for iy in {(cy - MARGIN) // n, cy // n, (cy + MARGIN) // n}:
                    x, y = cx - ix * n + MARGIN, cy - iy * n + MARGIN
                    if 0 <= x < w and 0 <= y < w:
                        t = out.setdefault((ix, iy), {})
                        for i in keep:
                            t.setdefault(i, []).append(y * w + x)
        docs = {}
        for (ix, iy), groups in out.items():
            if not any(MARGIN <= c % w < w - MARGIN and MARGIN <= c // w < w - MARGIN for cs in groups.values() for c in cs):
                continue    # 只有邊緣外的小格：這格本身沒有門牌
            g = []
            for i in sorted(groups, key=lambda i: self.names[i]):
                prev, enc = 0, []
                for c in sorted(groups[i]):
                    enc.append(b36(c - prev))
                    prev = c
                g.append(list(self.names[i]) + [",".join(enc)])
            docs["%d_%d" % (ix, iy)] = {"k": "%d_%d" % (ix, iy), "w": w, "m": MARGIN, "g": g}
        return docs


def merge(docs):
    """同一格有兩個縣市（分開做的）→ 併成一份"""
    out = {}
    for d in docs:
        for k, t in d.items():
            if k in out:
                out[k] = dict(out[k], g=out[k]["g"] + t["g"])
            else:
                out[k] = t
    return out


def near(doc, grid, lat, lon, reach=3):
    """查一個點：[(距離格數, 縣市, 區, 里, 鄰)…] 近的在前（和地圖上的 JS 同一個算法；測試用）"""
    n = round(grid["tile"] / STEP)
    # 量到小格「中心」，不取整：學區交界時才分得出哪邊近
    fx, fy = (lon - grid["origin_lon"]) / STEP - 0.5, (lat - grid["origin_lat"]) / STEP - 0.5
    ix, iy = (int(x) for x in doc["k"].split("_"))
    x0, y0, w = fx - ix * n + doc["m"], fy - iy * n + doc["m"], doc["w"]
    hit = []
    for c, d, v, nb, enc in doc["g"]:
        p, best = 0, None
        for s in enc.split(","):
            p += int(s, 36)
            q = math.hypot(p % w - x0, p // w - y0)
            if q <= reach and (best is None or q < best):
                best = q
        if best is not None:
            hit.append((round(best, 2), c, d, v, nb))
    return sorted(hit)
