# -*- coding: utf-8 -*-
"""重大事件（戰爭、關稅、金融動盪、天災…）與事後影響。

事件由 config/impact.json 人工建檔（日期、來源都要查證過），這裡用已經有的日線算「事件前最後一個收盤 → 之後第 1、5、20、60、120 個交易日」的變化，
加上期間最大波動、多久回到事件前、同類事件的中位數，並從新聞彙整挑出相關報導。文字是規則式產生，不用 AI、不做預測。
變化是「事件之後發生的」，不等於「事件造成的」：同一段期間常有別的事件，overlap 會列出來。

  python -m pipeline.impact --backfill          # 補抓太早、日線檔沒有的事件行情（每個標的 1 個請求；補過就不再抓）
  python -m pipeline.impact --add --date 2027-01-05 --title "…" --type war --summary "…" --src "來源名|https://…"
"""
import argparse
import json
import re
import statistics
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import fetch
from .common import ROOT, SourceError, TZ, atomic_write, http_get, load_series, parse_d, url

PRE = 60            # 用事件前幾個交易日估「平常波動」
PRE_MIN = 30
PEAK = 60           # 最大波動看事件後幾個交易日
MAX_GAP = 10        # 基準收盤離事件超過這麼多天＝那段沒有資料
MIN_GROUP = 3       # 同類事件少於這個數不算中位數
NEWS_KEEP = 8
RECENT_DAYS = 7
PRE_DAYS = 110      # 事件前要留的日曆天（約 60 多個交易日）
POST_DAYS = 200     # 事件後要留的日曆天（約 130 個交易日）
US = {"spx", "sox", "vix", "us10y", "brent", "xauusd", "dxy", "usdtwd"}  # 收盤比台灣晚的市場，用 base_us
PX_FILE = "impact_px.json"


def load_cfg(raw):
    cfg = dict(raw or {})
    cfg.setdefault("enabled", True)
    cfg.setdefault("symbols", [])
    cfg.setdefault("horizons", [1, 5, 20, 60, 120])
    cfg.setdefault("types", [])
    cfg.setdefault("events", [])
    return cfg


def check(cfg):
    """設定檔的錯誤清單（測試與 --add 用）。"""
    errs, seen, types = [], set(), {t["id"] for t in cfg["types"]}
    for e in cfg["events"]:
        name = e.get("id") or e.get("title") or "?"
        if not e.get("id") or e["id"] in seen:
            errs.append("%s：id 缺漏或重複" % name)
        seen.add(e.get("id"))
        if not parse_d(e.get("date")):
            errs.append("%s：date 要像 2026-02-28" % name)
        for k in ("base", "base_us"):
            if e.get(k) and not parse_d(e[k]):
                errs.append("%s：%s 日期格式不對" % (name, k))
        if e.get("type") not in types:
            errs.append("%s：沒有這個類型 %s" % (name, e.get("type")))
        if e.get("dir") not in ("shock", "relief"):
            errs.append("%s：dir 要是 shock（衝擊）或 relief（緩和）" % name)
        if not e.get("src") or not all(str(s.get("u", "")).startswith("https://") for s in e["src"]):
            errs.append("%s：至少要一個 https 來源" % name)
        try:
            re.compile(e.get("match") or "")
        except re.error:
            errs.append("%s：match 不是正確的正規表示式" % name)
    return errs


def base_day(e, sid):
    """最後一個還沒反映事件的交易日上限。預設＝事件日（台灣日期）的前一天；事件發生在兩地收盤之間時由設定檔指定。"""
    d = parse_d(e["base_us"] if sid in US and e.get("base_us") else e.get("base"))
    return d or parse_d(e["date"]) - timedelta(days=1)


# ---------- 計算 ----------
def measure(rows, bd, kind, horizons):
    """rows＝[(日期, 收盤)] 由舊到新。回傳單一標的的結果；事件前後沒有資料回傳 None。"""
    i0 = max((i for i, r in enumerate(rows) if r[0] <= bd), default=None)
    if i0 is None or (bd - rows[i0][0]).days > MAX_GAP or not rows[i0][1]:
        return None
    b, post = rows[i0][1], rows[i0 + 1:]
    diff = (lambda v, ref: v - ref) if kind == "rate" else (lambda v, ref: (v / ref - 1) * 100)
    pre = [r[1] for r in rows[max(0, i0 - PRE): i0 + 1]]
    moves = [diff(pre[k], pre[k - 1]) for k in range(1, len(pre)) if pre[k - 1]]
    sd = statistics.pstdev(moves) if len(moves) >= PRE_MIN else None
    h, big = [], []
    for n in horizons:
        v = diff(post[n - 1][1], b) if len(post) >= n else None
        h.append(None if v is None else round(v, 2))
        big.append(bool(v is not None and sd and abs(v) >= 2 * sd * n ** 0.5))  # 超過平常波動 2 倍（波動隨天數開根號放大）
    out = {"base": [rows[i0][0].isoformat(), round(b, 4)], "h": h, "big": big, "sd": None if sd is None else round(sd, 2), "n": len(post)}
    win = post[:PEAK]
    if win:
        k = max(range(len(win)), key=lambda j: abs(diff(win[j][1], b)))
        x = diff(win[k][1], b)
        back = next((j + 1 for j in range(k + 1, len(post)) if diff(post[j][1], b) * x <= 0), None)
        out.update(ext=round(x, 2), extd=win[k][0].isoformat(), exti=k + 1, back=back)
        out["last"] = [post[-1][0].isoformat(), round(diff(post[-1][1], b), 2)]
    return out


def fmt(v, kind):
    s = "%+.2f 個百分點" % v if kind == "rate" else "%+.1f%%" % v
    return s.replace("-", "−")


def story(rows, syms, horizons):
    """規則式的幾句話：第一天反應、一個月後、哪個標的波動最超出平常、多久回到事件前。"""
    out, by = [], {r["id"]: r for r in rows}
    pick = [s for s in syms if s.get("key") and s["id"] in by]
    say = lambda i: "、".join("%s %s" % (s["name"], fmt(by[s["id"]]["h"][i], s["kind"])) for s in pick if by[s["id"]]["h"][i] is not None)
    for n, label in ((1, "第一個交易日"), (20, "約一個月後（20 個交易日）"), (120, "約半年後（120 個交易日）")):
        t = say(horizons.index(n)) if n in horizons else ""
        if t:
            out.append("%s：%s。" % (label, t))
    odd = [s for s in syms if s["id"] in by and by[s["id"]]["big"][0]]
    if odd:
        out.append("第一天就明顯超出平常波動的：%s。" % "、".join(s["name"] for s in odd))
    elif any(by[s["id"]]["h"][0] is not None for s in syms if s["id"] in by):
        out.append("第一天各標的的變化都在平常波動範圍內。")
    for s in pick:
        r = by[s["id"]]
        if r.get("ext") is None or not r["sd"] or abs(r["ext"]) < 2 * r["sd"] * r["exti"] ** 0.5:
            continue
        verb = "跌回" if r["ext"] > 0 else "漲回"
        back = "第 %d 個交易日%s事件前水準" % (r["back"], verb) if r["back"] else "到 %s 還沒%s事件前水準" % (r["last"][0], verb)
        out.append("%s 三個月內最大變化 %s（%s，第 %d 個交易日），%s。" % (s["name"], fmt(r["ext"], s["kind"]), r["extd"], r["exti"], back))
    return out


def groups(events, syms, types, horizons):
    """同類「衝擊」事件的中位數；緩和事件（停火、暫緩）方向相反，不混在一起算。"""
    out = []
    for t in types:
        evs = [e for e in events if e["type"] == t["id"] and e["dir"] == "shock" and e["rows"]]
        if len(evs) < MIN_GROUP:
            continue
        rows = []
        for s in syms:
            cells = []
            for i in range(len(horizons)):
                v = [r["h"][i] for e in evs for r in e["rows"] if r["id"] == s["id"] and r["h"][i] is not None]
                cells.append({"n": len(v), "med": round(statistics.median(v), 2), "up": sum(x > 0 for x in v)} if len(v) >= MIN_GROUP else None)
            if any(cells):
                rows.append({"id": s["id"], "h": cells})
        if rows:
            out.append({"type": t["id"], "n": len(evs), "events": [e["id"] for e in evs], "rows": rows})
    return out


# ---------- 相關新聞 ----------
def _brief(it):
    return {k: it[k] for k in ("id", "t", "u", "s", "d", "n") if it.get(k)}


def attach_news(events, cfg_events, items, old):
    """每件事件最近的報導。新聞頁只留幾天，所以和上一次的結果合併，保留最新 NEWS_KEEP 則。"""
    prev = {e.get("id"): e.get("news") or [] for e in (old or {}).get("events", [])}
    used = set()
    for e, c in zip(events, cfg_events):
        hit = []
        if c.get("match"):
            pat = re.compile(c["match"])
            hit = [it for it in items if "world" in (it.get("tg") or []) and (it.get("d") or "")[:10] >= c["date"] and pat.search(it["t"])]
        used |= {it["id"] for it in hit}
        merged = {n["u"]: n for n in prev.get(e["id"], []) + [_brief(it) for it in hit]}
        e["news"] = sorted(merged.values(), key=lambda n: n.get("d", ""), reverse=True)[:NEWS_KEEP]
    return used


def recent(items, used, now):
    """最近一週的重大新聞裡，還沒對應到任何建檔事件的（提醒要不要建檔）。"""
    lim = (now - timedelta(days=RECENT_DAYS)).isoformat()
    l = [it for it in items if (it.get("tg") or [""])[0] == "world" and it["id"] not in used and (it.get("d") or "") >= lim and (it.get("hot") or it.get("n", 1) >= 2)]
    l.sort(key=lambda it: (-(it.get("imp") or 0), it.get("d", "")))
    return sorted((_brief(it) for it in l[:NEWS_KEEP]), key=lambda n: n.get("d", ""), reverse=True)


# ---------- 早期事件的行情（日線檔只留約三年，事件資料要另外留） ----------
def load_px(path):
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return {e: {s: [(parse_d(d), float(v)) for d, v in rows] for s, rows in m.items()} for e, m in raw.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def save_px(path, px):
    body = ",\n".join("%s:%s" % (json.dumps(e), json.dumps({s: [[d.isoformat(), round(v, 4)] for d, v in rows] for s, rows in sorted(px[e].items())}, separators=(",", ":")))
                      for e in sorted(px))
    new = "{\n" + body + "\n}\n"
    path = Path(path)
    if path.exists() and path.read_text(encoding="utf-8") == new:
        return False
    atomic_write(path, new)
    return True


def window(e):
    d = parse_d(e["date"])
    return d - timedelta(days=PRE_DAYS), d + timedelta(days=POST_DAYS)


def keep_px(cfg, daily, px):
    """日線檔會把最舊的裁掉：快要被裁到的事件先另存一份，之後才算得出來。"""
    for e in cfg["events"]:
        lo, hi = window(e)
        for s in cfg["symbols"]:
            rows = daily.get(s) or []
            if s not in px.get(e["id"], {}) and rows and rows[0][0] <= lo <= rows[0][0] + timedelta(days=60) and rows[-1][0] >= hi:
                px.setdefault(e["id"], {})[s] = [r for r in rows if lo <= r[0] <= hi]
    return px


def yahoo_window(sym, lo, hi):
    ts = lambda d: int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
    body = json.loads(http_get("%s/%s?period1=%d&period2=%d&interval=1d&includePrePost=false" % (url("YAHOO"), urllib.parse.quote(sym), ts(lo), ts(hi + timedelta(days=1)))))
    res = (body.get("chart") or {}).get("result")
    if not res:
        raise SourceError("%s 沒有資料" % sym)
    r = res[0]
    off = (r.get("meta") or {}).get("gmtoffset", 0) or 0
    closes = ((r.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    rows = {fetch.bar_date(t, off): float(v) for t, v in zip(r.get("timestamp") or [], closes) if v is not None and v == v}
    return sorted((d, v) for d, v in rows.items() if lo <= d <= hi)


def backfill(cfg, symcfg, daily, px, pause=0.3):
    """日線檔與 px 都沒涵蓋到的事件，去 Yahoo 補。回傳 (補了幾組, 錯誤清單)。"""
    yh, n, errs = {s["id"]: s.get("yahoo") or [] for s in symcfg["symbols"]}, 0, []
    for e in cfg["events"]:
        lo, hi = window(e)
        for s in cfg["symbols"]:
            rows = daily.get(s) or []
            if s in px.get(e["id"], {}) or (rows and rows[0][0] <= lo) or not yh.get(s):
                continue
            try:
                got = yahoo_window(yh[s][0], lo, hi)
                if len(got) < PRE_MIN:
                    raise SourceError("只有 %d 筆" % len(got))
                px.setdefault(e["id"], {})[s] = got
                n += 1
            except (SourceError, ValueError, KeyError, TypeError) as x:
                errs.append("%s／%s：%s" % (e["id"], s, x))
            time.sleep(pause)
    return n, errs


# ---------- 對外 ----------
def build(cfg, symcfg, daily, px, items, old, now):
    meta = {s["id"]: s for s in symcfg["symbols"]}
    keys = set(cfg.get("key") or cfg["symbols"][:4])
    syms = [{"id": i, "name": (cfg.get("names") or {}).get(i) or meta[i].get("short") or meta[i]["name"], "kind": meta[i].get("kind", "price"), "dec": meta[i].get("dec", 2), "key": i in keys}
            for i in cfg["symbols"] if i in meta]
    hz, today, evs = cfg["horizons"], now.date(), []
    cevs = sorted((e for e in cfg["events"] if parse_d(e["date"]) <= today), key=lambda e: e["date"], reverse=True)
    for e in cevs:
        rows = []
        for s in syms:
            r = measure(px.get(e["id"], {}).get(s["id"]) or daily.get(s["id"]) or [], base_day(e, s["id"]), s["kind"], hz)
            if r:
                rows.append(dict(id=s["id"], **r))
        d0 = parse_d(e["date"])
        near = [o["id"] for o in cevs if o["id"] != e["id"] and 0 <= (parse_d(o["date"]) - d0).days <= 180]  # 半年內又發生的事件：後段變化不能全算在這件頭上
        evs.append({"id": e["id"], "date": e["date"], "title": e["title"], "type": e["type"], "dir": e["dir"], "region": e.get("region", ""),
                    "ongoing": bool(e.get("ongoing")), "days": (today - d0).days, "summary": e.get("summary", ""), "points": e.get("points") or [], "src": e["src"],
                    "text": story(rows, syms, hz), "rows": rows, "overlap": near[::-1]})
    used = attach_news(evs, cevs, items or [], old)
    return {"updated": now.isoformat(timespec="seconds"), "horizons": hz, "symbols": syms, "types": cfg["types"], "events": evs,
            "groups": groups(evs, syms, cfg["types"], hz), "recent": recent(items or [], used, now),
            "note": "數字是事件之後的市場變化，不代表都是這件事造成的；同類事件樣本少，過去的反應不保證會重演。不是預測，也不是投資建議。"}


def _files(root):
    rd = lambda p: json.loads((root / p).read_text(encoding="utf-8"))
    symcfg, sdir = rd("config/symbols.json"), root / "data" / "series"
    daily = load_series(sdir / "daily.csv", "close")
    for s in symcfg["symbols"]:
        if daily.get(s["id"]) and s.get("yahoo"):
            daily[s["id"]] = fetch.fix_dst(daily[s["id"]], s["yahoo"][0])
    return load_cfg(rd("config/impact.json")), symcfg, daily, sdir / PX_FILE


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--add", action="store_true")
    for k in ("date", "title", "type", "summary", "region", "match", "base", "base-us", "id"):
        ap.add_argument("--" + k, default="")
    ap.add_argument("--dir", choices=("shock", "relief"), default="shock")
    ap.add_argument("--ongoing", action="store_true")
    ap.add_argument("--src", action="append", default=[], help="來源名|網址，可重複")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(a.root)
    if a.add:
        path = root / "config" / "impact.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        ev = {"id": a.id or "%s-%s" % (a.type, a.date), "date": a.date, "title": a.title, "type": a.type, "dir": a.dir, "region": a.region, "ongoing": a.ongoing,
              "base": a.base, "base_us": a.base_us, "summary": a.summary, "match": a.match, "src": [dict(zip(("n", "u"), s.split("|", 1))) for s in a.src]}
        doc["events"].append({k: v for k, v in ev.items() if v})
        errs = check(load_cfg(doc)) + ([] if a.title else ["要有 --title"])
        if errs:
            sys.exit("沒有寫入：" + "；".join(errs))
        doc["events"].sort(key=lambda e: e["date"])
        atomic_write(path, json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
        print("已新增：%s %s（下次更新就會算出影響）" % (a.date, a.title))
        return 0
    cfg, symcfg, daily, path = _files(root)
    px = keep_px(cfg, daily, load_px(path))
    n, errs = backfill(cfg, symcfg, daily, px) if a.backfill else (0, [])
    save_px(path, px)
    print("另存行情的事件 %d 件；這次補抓 %d 組" % (len(px), n))
    for m in errs:
        print("  - " + m)
    return 2 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
