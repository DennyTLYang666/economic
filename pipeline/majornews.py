# -*- coding: utf-8 -*-
"""重大新聞：每類（戰爭、關貿、金融、天災、政治、央行）都抓最新的，有沒有市場影響都收；舊新聞依月份永久保存，另整理成回測資料。

輸出：data/site/major.json（最近 30 天）、data/site/major/YYYY-MM.json（各月份）、major/index.json、major/backtest.json（統計）、major/backtest.csv（逐則明細）。
同一件事多家報導合併成一則，n＝幾家媒體報導，用來判斷重要程度。只存標題與連結，不存內文。

  python -m pipeline.majornews --backfill 2023-12 2026-12   # 回補舊新聞（每月每類 4 個請求；補過的月份會跳過，--force 重抓）
"""
import argparse
import bisect
import csv
import hashlib
import io
import json
import re
import statistics
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from . import newsfeed
from .impact import US
from .common import ROOT, SourceError, TZ, atomic_write, http_get, parse_d, url, write_pair

DIR = "major"
WINDOW = timedelta(hours=72)
FORWARD = [1, 5, 20, 60, 120]
SRC_MAX = 20
ALSO = 3


def load_cfg(raw):
    cfg = dict(raw or {})
    for k, v in (("enabled", True), ("types", []), ("recent_days", 30), ("per_type_month", 60), ("per_type_recent", 60), ("min_outlets", 4), ("csv_min_outlets", 2), ("spike", 2), ("spike_min", 8), ("trusted", ""),
                 ("auto_months", 12), ("backtest_symbols", ["twii", "spx"])):
        cfg.setdefault(k, v)
    cfg["_re"] = {t["id"]: (re.compile(t["must"]), re.compile(t["drop"]) if t.get("drop") else None) for t in cfg["types"]}
    cfg["_ok"] = re.compile(cfg["trusted"])
    return cfg


TAIL = re.compile(r"(\s*[|｜]\s*[^|｜]{1,14}|\s*-\s+[^-\s]{2,4}(\s*-\s*[^-\s]{2,4})?)+\s*$")


def clean(t):
    """去掉標題尾巴的版面名稱（「- 國際」「| 國際要聞 | 全球」）；去掉後太短就保留原樣。"""
    s = TAIL.sub("", t)
    return s if len(s) >= 8 else t


# ---------- 抓取 ----------
def feed(q):
    u = "%s?q=%s&hl=zh-TW&gl=TW&ceid=TW:zh-Hant" % (url("NEWS"), urllib.parse.quote(q))
    try:
        return [dict(it, t=clean(it["t"])) for it in newsfeed.parse_feed(http_get(u, retries=2, timeout=20), 100)]
    except ET.ParseError as e:
        raise SourceError("新聞格式無法解析：%s" % e)


def wanted(it, ty, cfg):
    must, drop = cfg["_re"][ty]
    text = it["t"] + " " + it.get("s", "")
    return bool(must.search(it["t"])) and not (drop and drop.search(text)) and len(it["t"]) >= 8


def fetch(jobs, cfg, pause=0.3, workers=2):
    """jobs＝[(類型, 搜尋詞, 起日, 迄日)]，起日以前、迄日（含）以後的不要；不限就給空字串。回傳 ([(新聞, 類型)], 錯誤清單)。"""
    def one(j):
        time.sleep(pause)
        try:
            return j, feed(j[1]), None
        except SourceError as e:
            return j, [], str(e)
    raw, errs = [], []
    with ThreadPoolExecutor(workers) as ex:
        for (ty, q, lo, hi), got, err in ex.map(one, jobs):
            raw += [(it, ty) for it in got if it.get("d") and lo <= it["d"][:10] < (hi or "9") and wanted(it, ty, cfg)]
            if err:
                errs.append("重大新聞 %s：%s" % (q[:16], err[:120]))
    return raw, errs


# ---------- 同一件事合併 ----------
def cluster(old, raw, weights, ok=re.compile("")):
    """old＝已存的事件；raw＝新抓的 [(新聞, 類型)]。同類、72 小時內、標題相近的算同一件事。"""
    out = []
    for o in old:
        c = dict(o)
        c["_b"] = [(newsfeed.bigrams(newsfeed.norm(t)), t) for t in [o["t"]] + [a["t"] for a in o.get("also", [])]]
        c["_t"] = datetime.fromisoformat(o["d"])
        out.append(c)
    seen = {(newsfeed.norm(x["t"]), x["s"]) for c in out for x in [c] + c.get("also", [])}  # 不同媒體用同一個標題（轉載通訊社）要算兩家
    for it, ty in sorted(raw, key=lambda x: x[0]["d"]):
        key = newsfeed.norm(it["t"])
        s = it.get("s", "")
        if (key, s) in seen:
            continue
        seen.add((key, s))
        t, b = datetime.fromisoformat(it["d"]), newsfeed.bigrams(key)
        hit = next((c for c in reversed(out) if c["ty"] == ty and abs(c["_t"] - t) <= WINDOW and any(newsfeed.same_event(b, it["t"], mb, mt) for mb, mt in c["_b"])), None)
        if hit is None:
            out.append({"id": hashlib.sha1((ty + key + it["d"][:7]).encode("utf-8")).hexdigest()[:10], "t": it["t"], "u": it["u"], "s": s, "d": it["d"], "ty": ty, "n": 1, "ss": [s], "also": [], "_b": [(b, it["t"])], "_t": t})
            continue
        if len(hit["_b"]) < 6:
            hit["_b"].append((b, it["t"]))
        if s in hit["ss"]:
            continue
        if len(hit["ss"]) < SRC_MAX:
            hit["ss"].append(s)
        hit["n"] = max(hit["n"], len(hit["ss"]))
        other = {"s": s, "t": it["t"], "u": it["u"]}
        rank = lambda x: (bool(ok.search(x)), weights.get(x, 0))
        if rank(s) > rank(hit["s"]):  # 代表報導用權重較高的媒體；時間維持最早那則
            other = {k: hit[k] for k in ("s", "t", "u")}
            hit.update(t=it["t"], u=it["u"], s=s)
        if len(hit["also"]) < ALSO:
            hit["also"].append(other)
    return [{k: v for k, v in c.items() if not k.startswith("_")} for c in out if ok.search(c["s"])]


def top(items, per):
    """每類留 per 則：報導家數多的優先，同數取新的。"""
    out, cnt = [], {}
    for it in sorted(sorted(items, key=lambda x: x["d"], reverse=True), key=lambda x: -(x["n"] + x.get("r", 0))):
        cnt[it["ty"]] = cnt.get(it["ty"], 0) + 1
        if cnt[it["ty"]] <= per:
            out.append(it)
    return sorted(out, key=lambda x: x["d"], reverse=True)


def volume(raw):
    """每類每天幾則：{類型: {日期: 則數}}。"""
    vol = {}
    for it, ty in raw:
        d = vol.setdefault(ty, {})
        d[it["d"][:10]] = d.get(it["d"][:10], 0) + 1
    return vol


def related(items, raw):
    """r＝同一天同類新聞裡，有幾則在講相近的事（標題至少 4 個相同的兩字詞）；用來挑出當天的代表報導。"""
    by = {}
    for it, ty in raw:
        by.setdefault((ty, it["d"][:10]), []).append(newsfeed.bigrams(newsfeed.norm(it["t"])))
    for it in items:
        b = newsfeed.bigrams(newsfeed.norm(it["t"]))
        it["r"] = sum(len(b & x) >= 4 for x in by.get((it["ty"], it["d"][:10]), []))
    return items


def is_big(it, vol, cfg):
    """大新聞：月份過完、有新聞量的，看那天是不是明顯比平常多；當月還沒過完，看幾家媒體報導。"""
    if vol:
        v = vol.get(it["ty"], {})
        low = next((t["spike_min"] for t in cfg["types"] if t["id"] == it["ty"] and t.get("spike_min")), cfg["spike_min"])
        return v.get(it["d"][:10], 0) >= max(low, cfg["spike"] * statistics.median(v.values())) if v else False
    return it["n"] >= cfg["min_outlets"]


# ---------- 各月份檔 ----------
def month_path(out, m):
    return Path(out) / DIR / (m + ".json")


def month_doc(out, m):
    try:
        return json.loads(month_path(out, m).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def load_month(out, m):
    return month_doc(out, m).get("items", [])


def save_month(out, m, items, vol=None):
    atomic_write(month_path(out, m), json.dumps(dict({"month": m, "items": items}, **({"vol": vol} if vol else {})), ensure_ascii=False, separators=(",", ":")) + "\n")


def months(out):
    return sorted(p.stem for p in (Path(out) / DIR).glob("????-??.json"))


def merge_in(out, raw, cfg, weights, whole=False):
    """把新抓的併進各月份檔。當月不先裁掉（剛發生的事報導還少），過了的月份才留前幾名。whole＝這批是整個月的回補，同時記下每天的新聞量。"""
    this = datetime.now(TZ).strftime("%Y-%m")
    for m in sorted({it["d"][:7] for it, _ in raw}):
        cur, new = month_doc(out, m), [x for x in raw if x[0]["d"][:7] == m]
        items, vol = cluster(cur.get("items", []), new, weights, cfg["_ok"]), cur.get("vol")
        if whole and m != this:
            items, vol = related(items, new), volume(new)
        save_month(out, m, top(items, cfg["per_type_month"] * (5 if m == this else 1)), vol)


# ---------- 新聞之後的市場變化 ----------
def eff_day(ts, sid):
    """新聞出來之後，第一個還沒收盤的交易日（當地日期）。台股 13:30 收盤，之後的新聞算隔天；美股等晚收盤的市場約台灣清晨 4～5 點收，之前的新聞還算前一天。
    這樣「之後的變化」的起點一定在新聞之後，不會偷看未來。"""
    t = datetime.fromisoformat(ts)
    return (t - timedelta(hours=4) if sid in US else t + timedelta(hours=10, minutes=30)).date()


def after(rows, days, d, kind):
    """回傳 (首日反應, [之後第 1、5、20、60、120 個交易日])。
    d＝eff_day。首日反應＝新聞前一個收盤 → d（或之後第一個交易日）收盤；之後的變化從那個收盤起算。還沒有資料的是 None。"""
    i = bisect.bisect_left(days, d)
    if i == 0 or i >= len(rows) or (days[i] - d).days > 10:
        return None, [None] * len(FORWARD)
    diff = (lambda a, b: round(a - b, 3)) if kind == "rate" else (lambda a, b: round((a / b - 1) * 100, 2))
    return diff(rows[i][1], rows[i - 1][1]), [diff(rows[i + n][1], rows[i][1]) if i + n < len(rows) else None for n in FORWARD]


def backtest(out, cfg, symcfg, daily):
    """逐則明細（CSV）與「大新聞日」統計：每類、每個標的，和同期間「任何一天」相比。"""
    kinds = {s["id"]: s.get("kind", "price") for s in symcfg["symbols"]}
    syms = [s for s in cfg["backtest_symbols"] if daily.get(s)]
    days = {s: [r[0] for r in daily[s]] for s in syms}
    docs = [month_doc(out, m) for m in months(out)]
    items = [dict(it, big=is_big(it, x.get("vol"), cfg)) for x in docs for it in x["items"]]
    first = min((parse_d(it["d"][:10]) for it in items), default=None)
    cache = {}
    get = lambda s, d: cache.setdefault((s, d), after(daily[s], days[s], d, kinds.get(s)))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["日期", "類型", "標題", "來源", "報導家數", "大新聞日", "連結"] + ["%s_%s" % (s, h) for s in syms for h in ["首日"] + ["+%d日" % n for n in FORWARD]])
    names, big = {t["id"]: t["name"] for t in cfg["types"]}, {}
    for it in sorted(items, key=lambda x: x["d"]):
        if it["big"]:
            big.setdefault(it["ty"], []).append(it["d"])
        if it["n"] < cfg["csv_min_outlets"] and not it["big"]:
            continue
        cells = []
        for s in syms:
            r0, fw = get(s, eff_day(it["d"], s))
            cells += ["" if v is None else v for v in [r0] + fw]
        safe = lambda t: "'" + t if t[:1] in "=+-@" else t  # Excel 會把這些開頭當公式
        w.writerow([it["d"][:10], names.get(it["ty"], it["ty"]), safe(it["t"]), safe(it["s"]), it["n"], "是" if it["big"] else "", it["u"]] + cells)
    stat = lambda v: {"n": len(v), "med": round(statistics.median(v), 2), "up": round(100 * sum(x > 0 for x in v) / len(v))} if v else None
    col = lambda s, ds: [stat([x for x in c if x is not None]) for c in zip(*[[r0] + fw for r0, fw in (get(s, d) for d in ds)])]
    trade = lambda s, ts: sorted({days[s][i] for i in (bisect.bisect_left(days[s], eff_day(t, s)) for t in ts) if i < len(days[s])})  # 週末幾天的新聞都落在同一個交易日，只算一次
    base = {s: col(s, [d for d in days[s] if first and d >= first]) for s in syms}
    groups = [{"type": t["id"], "days": len({x[:10] for x in big[t["id"]]}), "rows": [{"id": s, "h": col(s, trade(s, big[t["id"]]))} for s in syms]} for t in cfg["types"] if big.get(t["id"])]
    return {"from": first.isoformat() if first else None, "items": len(items), "min_outlets": cfg["min_outlets"], "horizons": [0] + FORWARD, "symbols": syms,
            "base": [{"id": s, "h": base[s]} for s in syms], "groups": groups,
            "note": "大新聞日＝那天同類新聞量達當月平常的 %g 倍以上；當月還沒過完，看同一件事是否至少 %d 家報導。之後的變化從新聞出來後第一個收盤起算（台股 13:30 以後的新聞算隔天）；較舊的新聞來源多半只給日期、沒有時刻，會有一天左右的誤差。相鄰的新聞日期間會重疊，實際獨立樣本比筆數少；舊新聞是搜尋引擎回傳的樣本、不是全部報導，也可能偏向事後看來重要的事。過去結果不代表未來，不是投資建議。" % (cfg["spike"], cfg["min_outlets"])}, "\ufeff" + buf.getvalue()


# ---------- 對外 ----------
def build(out, cfg, symcfg, daily, now):
    """由各月份檔整理出 major.json（最近 recent_days 天）。每則附新聞後到最新收盤的變化；還沒開盤的就沒有，照樣列出。"""
    lim = (now - timedelta(days=cfg["recent_days"])).date()
    ms = {(now - timedelta(days=k)).strftime("%Y-%m") for k in range(0, cfg["recent_days"] + 1)}
    items = [dict(it) for m in sorted(ms) for it in load_month(out, m) if parse_d(it["d"][:10]) >= lim]
    kinds, days = {s["id"]: s.get("kind", "price") for s in symcfg["symbols"]}, {}
    # 最近 3 天的全部優先保留（剛發生的事報導家數還少，不能因此被擠掉），其餘依報導家數取
    new = [it for it in items if parse_d(it["d"][:10]) >= (now - timedelta(days=2)).date()]
    keep = {it["id"] for it in top(new, cfg["per_type_recent"])} | {it["id"] for it in top(items, cfg["per_type_recent"])}
    res = []
    for it in items:
        if it["id"] not in keep:
            continue
        it.pop("ss", None)
        mv = {}
        for s in ("twii", "spx", "brent"):
            rows = daily.get(s) or []
            ds = days.setdefault(s, [r[0] for r in rows])
            i = bisect.bisect_left(ds, eff_day(it["d"], s))
            if 0 < i < len(rows):
                a, b = rows[-1][1], rows[i - 1][1]
                mv[s] = round(a - b, 2) if kinds.get(s) == "rate" else round((a / b - 1) * 100, 2)
        if mv:
            it["mv"] = mv
        if not it["also"]:
            it.pop("also")
        res.append(it)
    res.sort(key=lambda x: x["d"], reverse=True)
    newest = {t["id"]: next((it["d"] for it in res if it["ty"] == t["id"]), None) for t in cfg["types"]}
    return {"updated": now.isoformat(timespec="seconds"), "recent_days": cfg["recent_days"], "types": [{"id": t["id"], "name": t["name"], "newest": newest[t["id"]]} for t in cfg["types"]], "items": res}


def auto_events(out, cfg, known, now):
    """事後影響頁用：近 auto_months 個月，每類每月最大的一件（大新聞日裡報導最多的），自動列為事件；和人工建檔的同類事件相差 5 天內就不重複。"""
    res = []
    lim = (now - timedelta(days=31 * cfg["auto_months"])).strftime("%Y-%m")
    for m in months(out):
        if m < lim:
            continue
        for t in cfg["types"]:
            doc = month_doc(out, m)
            c = [it for it in doc["items"] if it["ty"] == t["id"] and is_big(it, doc.get("vol"), cfg) and max(it["n"], it.get("r", 0)) >= cfg["min_outlets"]]
            c.sort(key=lambda x: (-(x["n"] + x.get("r", 0)), x["d"]))
            for it in c:
                d = parse_d(it["d"][:10])
                if any(e["type"] == t["id"] and abs((parse_d(e["date"]) - d).days) <= 5 for e in known + res):
                    continue
                res.append({"id": "n-" + it["id"], "date": d.isoformat(), "title": it["t"], "type": t["id"], "dir": "news", "auto": True, "n": max(it["n"], it.get("r", 0)),
                            "src": [{"n": it["s"], "u": it["u"]}] + [{"n": a["s"], "u": a["u"]} for a in it.get("also", [])]})
                break
    return res


def write_extra(out, cfg, symcfg, daily, now):
    doc, text = backtest(out, cfg, symcfg, daily)
    write_pair(Path(out) / DIR / "backtest.json", dict(doc, updated=now.isoformat(timespec="seconds")), "data/site/major/backtest.json")
    atomic_write(Path(out) / DIR / "backtest.csv", text)
    idx = []
    for m in reversed(months(out)):
        items = load_month(out, m)
        idx.append({"m": m, "n": len(items), "ty": {t["id"]: sum(i["ty"] == t["id"] for i in items) for t in cfg["types"]}})
    write_pair(Path(out) / DIR / "index.json", {"updated": now.isoformat(timespec="seconds"), "months": idx}, "data/site/major/index.json")
    return doc


def refresh(out, cfg, symcfg, daily, weights, now, pause=0.3):
    """每次更新：抓最近幾天、併入月份檔、重算。全部來源失敗才丟 SourceError。回傳 (文件, 錯誤清單)。"""
    days = 4 if months(out) else 30
    raw, errs = fetch([(t["id"], "%s when:%dd" % (q, days), "", "") for t in cfg["types"] for q in t["live"]], cfg, pause)
    if errs and not raw:
        raise SourceError("重大新聞全部抓不到（%s）" % errs[0])
    merge_in(out, raw, cfg, weights)
    last = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    if not month_doc(out, last).get("vol"):  # 上個月剛過完：整月重查一次，記下每天的新聞量
        errs += backfill(out, cfg, weights, last, last, pause=pause)
    write_extra(out, cfg, symcfg, daily, now)
    return build(out, cfg, symcfg, daily, now), errs


def backfill(out, cfg, weights, start, end, force=False, pause=0.4):
    y, m = map(int, start.split("-"))
    done, errs = set() if force else {k for k in months(out) if month_doc(out, k).get("vol")}, []
    this = datetime.now(TZ).strftime("%Y-%m")
    while "%04d-%02d" % (y, m) <= end:
        key, nxt = "%04d-%02d" % (y, m), "%04d-%02d" % ((y + 1, 1) if m == 12 else (y, m + 1))
        if key not in done or key == this:
            cut = [key + "-01", key + "-09", key + "-17", key + "-25", nxt + "-01"]  # 每次最多回傳 100 則，切成四段才夠
            early = lambda s: (parse_d(s) - timedelta(days=1)).isoformat()  # 搜尋結果會偏重每段的第一天：往前多查一天，那天的不要
            raw, e = fetch([(t["id"], "%s after:%s before:%s" % (t["history"], early(a), b), a, b) for t in cfg["types"] for a, b in zip(cut, cut[1:])], cfg, pause)
            errs += ["%s %s" % (key, x) for x in e]
            if raw and not e:  # 有任何一組失敗就不存，下次重跑會再補
                merge_in(out, raw, cfg, weights, whole=True)
            print("%s：抓到 %d 則，存 %d 件%s" % (key, len(raw), len(load_month(out, key)), "，失敗 %d 組" % len(e) if e else ""), flush=True)
            if len(e) >= 6:
                errs.append("連續失敗，先停（來源可能擋住了），稍後重跑會從這裡繼續")
                break
        y, m = map(int, nxt.split("-"))
    return errs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--backfill", nargs=2, metavar=("起月", "迄月"), required=True)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(a.root)
    rd = lambda n: json.loads((root / "config" / n).read_text(encoding="utf-8"))
    errs = backfill(root / "data" / "site", load_cfg(rd("major_news.json")), rd("news_topics.json")["hot"]["sources"], a.backfill[0], a.backfill[1], a.force)
    for e in errs[:10]:
        print("  - " + e)
    return 2 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
