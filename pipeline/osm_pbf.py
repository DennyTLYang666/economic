# -*- coding: utf-8 -*-
"""OpenStreetMap 台灣整包檔（Geofabrik taiwan-latest.osm.pbf，約 340 MB）→ 一次做完設定範圍內的全部機能格子。

五個縣市約 800 格，用 Overpass 一格一格抓要 40 天，也給公用站太大負擔；整包檔一個請求就夠，每月做一次。
收哪些點和 poi.build_query 完全相同（改一邊要改另一邊；tests/test_osm_pbf.py 會檢查），分類、分格沿用 poi.py。
面（公園、學校）取外框中心，和 Overpass 的 out center 相同。需要套件 osmium（只有每月這支要裝，日更不用）。
"""
import re

from . import poi

URL = "https://download.geofabrik.de/asia/taiwan-latest.osm.pbf"
_AM = re.compile(poi.AMENITY_EXCLUDE)
_OFFICE = re.compile("government|post_office|courier|telecommunication")
_LEISURE = re.compile("park|garden|playground|fitness_centre|sports_centre|stadium|swimming_pool|amusement_arcade|bowling_alley|escape_game")
_RAIL = re.compile("station|halt|tram_stop|subway_entrance")
KEYS = ("amenity", "shop", "healthcare", "office", "tourism", "historic", "leisure", "highway", "railway", "public_transport")


def wanted(t):
    """標籤是否符合 poi.build_query 的任一條件"""
    if t.get("amenity") and not _AM.search(t["amenity"]):
        return True
    if t.get("shop") or t.get("healthcare") or t.get("historic"):
        return True
    if t.get("tourism") and "information" not in t["tourism"]:
        return True
    return bool((t.get("office") and _OFFICE.search(t["office"])) or (t.get("leisure") and _LEISURE.search(t["leisure"]))
                or t.get("highway") in ("bus_stop", "motorway_junction") or (t.get("railway") and _RAIL.search(t["railway"]))
                or t.get("public_transport") == "station")


def elements(path):
    """逐一產生 {"type", "id", "lat", "lon", "tags"}（和 Overpass 回應同樣的形狀）"""
    import osmium
    # 道路（highway=*）有上百萬條，只需要公車站和交流道這兩種「點」→ 另外掃一次，不要和其他標籤混在一起
    road = osmium.FileProcessor(str(path), osmium.osm.NODE).with_filter(osmium.filter.TagFilter(("highway", "bus_stop"), ("highway", "motorway_junction")))
    for o in road:
        if o.location.valid():
            yield {"type": "node", "id": o.id, "lat": o.location.lat, "lon": o.location.lon, "tags": dict(o.tags)}
    keys = osmium.filter.KeyFilter(*[k for k in KEYS if k != "highway"])
    fp = osmium.FileProcessor(str(path)).with_locations().with_areas(keys).with_filter(keys)
    for o in fp:
        t = dict(o.tags)
        if not wanted(t):
            continue
        if o.is_node():
            if o.location.valid():
                yield {"type": "node", "id": o.id, "lat": o.location.lat, "lon": o.location.lon, "tags": t}
        elif o.is_way():
            pts = [(n.location.lat, n.location.lon) for n in o.nodes if n.location.valid()]
            if pts:
                yield _box("way", o.id, pts, t)
        elif o.is_area() and not o.from_way():
            pts = [(n.location.lat, n.location.lon) for ring in o.outer_rings() for n in ring if n.location.valid()]
            if pts:
                yield _box("relation", o.orig_id(), pts, t)


def _box(kind, i, pts, t):
    la, lo = [p[0] for p in pts], [p[1] for p in pts]
    return {"type": kind, "id": i, "center": {"lat": (min(la) + max(la)) / 2, "lon": (min(lo) + max(lo)) / 2}, "tags": t}


def tiles(cfg, path):
    """{格子: [點…]}：只留設定範圍內的格子；沒有點的格子也有空清單（＝查過、真的沒有）。"""
    keys = set(poi.all_keys(cfg))
    out, junctions, seen = {k: [] for k in keys}, [], set()
    for el in elements(path):
        uid = (el["type"], el["id"])
        if uid in seen:
            continue
        seen.add(uid)
        p = poi.to_poi(el)
        if not p:
            continue
        k = "%d_%d" % poi.tile_of(cfg, p[0], p[1])
        if k not in keys:
            continue
        (junctions if p[7] == "ic" else out[k]).append(p)
    for p in poi.merge_junctions(junctions):    # 跨格子的同一個交流道也合成一點
        k = "%d_%d" % poi.tile_of(cfg, p[0], p[1])
        if k in out:
            out[k].append(p)
    for rows in out.values():
        rows.sort(key=lambda p: (p[0], p[1], p[2]))
    return out
