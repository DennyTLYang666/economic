# -*- coding: utf-8 -*-
"""更新入口：抓資料 → 併入序列 → 算出網站 JSON。

  python -m pipeline.run --mode snapshot   # 盤中快照：報價、日曆、2 年期殖利率（快）；新聞超過 3 小時才更新
  python -m pipeline.run --mode daily      # 每日更新：再加 FRED 總經、新聞、南山／台壽基金
  python -m pipeline.run --offline         # 不連網，只用現有序列重算（本機改版面、跑測試用）

結束碼：0＝全部成功；2＝網站已更新但部分來源失敗；1＝失敗（網站資料維持原樣）。
新聞與基金是「加值資料」：失敗只會標示、保留上一版，不會讓整體失敗。
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import bankfx, brokers, build, chips, events, fetch, fnp, food, funds, impact, majornews, navhist, news, newsfeed, outlook, parking, poi, ratesprob, spot, stockta, weather
from .common import KEEP_DAYS, ROOT, TZ, SourceError, atomic_write, load_series, merge_bars, save_series, write_pair

MIN_OK_RATIO = 0.5  # 報價成功的標的低於這個比例，視為整體失敗，不更新網站
NEWS_MAX_AGE = timedelta(hours=3)


def log(msg):
    print(msg, flush=True)


class Progress:
    """處理進度：每個大階段一行「[n/總數] 名稱」，階段內逐項顯示「第 k/總數 項（百分比）」。
    在命令列視窗用同一行刷新；導向檔案（例如 GitHub Actions 記錄）時只印階段和每 25% 一行。"""

    def __init__(self, stages):
        self.stages, self.i, self.total, self.name, self.t0, self.shown = stages, 0, 0, "", time.time(), -1
        self.tty = sys.stdout.isatty()

    def stage(self, name, total=0):
        self.done()
        self.i += 1
        self.total, self.name, self.t0, self.shown = total, name, time.time(), -1
        self._line("[%d/%d] %s%s" % (self.i, self.stages, name, "（共 %d 項）" % total if total else ""), end="\n")

    def tick(self, k, label=""):
        if not self.total:
            return
        pct = int(k * 100 / self.total)
        if self.tty:
            self._line("      %3d%%  %d/%d  %s" % (pct, k, self.total, label[:40]), end="\r")
        elif pct // 25 > self.shown // 25 or k == self.total:
            self._line("      %3d%%  %d/%d" % (pct, k, self.total), end="\n")
        self.shown = pct

    def done(self):
        if self.name and self.tty and self.total:
            print(" " * 70, end="\r", flush=True)

    def _line(self, text, end):
        print(text, end=end, flush=True)

    def note(self, text):
        self.done()
        print("      " + text, flush=True)


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def stale(doc, max_age, now):
    try:
        return now - datetime.fromisoformat(doc["updated"]) > max_age
    except (TypeError, KeyError, ValueError):
        return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=("snapshot", "daily"), default="snapshot")
    ap.add_argument("--root", default=str(ROOT), help="專案根目錄")
    ap.add_argument("--offline", action="store_true", help="不連網，只重算")
    ap.add_argument("--pause", type=float, default=0.25, help="每次請求之間的間隔秒數")
    ap.add_argument("--news", choices=("auto", "yes", "no"), default="auto")
    ap.add_argument("--funds", choices=("auto", "yes", "no"), default="auto")
    ap.add_argument("--brokers", choices=("auto", "yes", "no"), default="auto", help="不動產經紀業名冊：auto＝日更且超過 %d 天才抓" % brokers.REFRESH_DAYS)
    ap.add_argument("--poi", choices=("auto", "yes", "no"), default="auto", help="地圖機能（OSM）：auto＝日更時補抓過期或沒抓過的格子（每次有上限）")
    ap.add_argument("--food", choices=("auto", "yes", "no"), default="auto", help="地圖機能補充來源（在地美食，pipeline/food.py）：auto＝日更且超過 max_age_days 才重做")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    root = Path(args.root)
    cfg = json.loads((root / "config" / "symbols.json").read_text(encoding="utf-8"))
    theme_cfg = json.loads((root / "config" / "fund_themes.json").read_text(encoding="utf-8"))
    manual = (read_json(root / "config" / "events.json") or {}).get("events", [])
    ccfg = events.load_cfg(read_json(root / "config" / "calendar.json"))
    intl = read_json(root / "config" / "macro_intl.json") or {}
    rcfg = ratesprob.load_cfg(read_json(root / "config" / "rates.json"))
    t_start = time.time()
    watch = read_json(root / "config" / "fund_watch.json") or {}
    sdir, out = root / "data" / "series", root / "data" / "site"
    daily, fred = load_series(sdir / "daily.csv", "close"), load_series(sdir / "fred.csv", "value")
    navs = load_series(sdir / "fund_nav.csv", "nav")
    ocfg = read_json(root / "config" / "outlook.json") or {}
    track = set(ocfg.get("track") or [])  # 要累積盤中最高／最低價的標的（預估成績單用）
    ta_ids = set(stockta.ids(cfg))  # 股市技術指標也要最高／最低價
    hl = outlook.load_hl(sdir / "hl.csv")
    for s in cfg["symbols"]:  # 以前存的期貨、匯率在夏令時間會早一天，載入時順手修正（修過的不會再動）
        for sym in (s.get("yahoo") or [])[:1]:
            if daily.get(s["id"]):
                daily[s["id"]] = fetch.fix_dst(daily[s["id"]], sym)
            if hl.get(s["id"]):
                hl[s["id"]] = dict(fetch.fix_dst(sorted(hl[s["id"]].items()), sym))
    inst = chips.load_inst(sdir / "inst.csv")
    night = read_json(sdir / "night_cache.json")
    bcfg = read_json(root / "config" / "bankfx.json") or bankfx.DEFAULT
    bank_doc = None
    if bcfg.get("enabled") is False:
        bcfg = {}  # enabled=false：整段略過（不抓、不警告、網站不顯示卡片）
    now = datetime.now(TZ)
    today = now.date()
    # 先算出這次會做哪些階段，進度才能顯示「第 n／共 m 步」
    old_f, old_n = read_json(out / "funds.json"), read_json(out / "news.json")
    plan_funds = not args.offline and args.funds != "no" and (args.funds == "yes" or args.mode == "daily" or not old_f)
    plan_news = not args.offline and args.news != "no" and (args.news == "yes" or args.mode == "daily" or not old_n or stale(old_n, NEWS_MAX_AGE, now))
    full = not args.offline and (args.mode == "daily" or not fred)
    old_b = read_json(out / "re_brokers.json")
    plan_brokers = not args.offline and args.brokers != "no" and (
        args.brokers == "yes" or (args.mode == "daily" and (stale(old_b, timedelta(days=brokers.REFRESH_DAYS), now)
                                                            or "geo" not in old_b)))  # 舊版檔案（還沒有分處所座標）視同過期
    wcfg = weather.load_cfg(read_json(root / "config" / "weather.json"))
    plan_weather = not args.offline and wcfg.get("enabled") is not False and bool(wcfg["locations"])  # 每次都抓（天氣、空氣品質各 1 個請求）
    old_w = read_json(out / "weather.json")
    fnp_cfg = fnp.load_cfg(read_json(root / "config" / "fnp.json"))
    old_g = read_json(out / "fnp.json")
    plan_fnp = not args.offline and fnp_cfg["enabled"] is not False and bool(fnp_cfg["cities"]) and (args.mode == "daily" or not old_g)  # 3 個請求；一天一次就夠
    pcfg = poi.load_cfg(read_json(root / "config" / "poi.json"))
    plan_poi = (not args.offline and args.poi != "no" and pcfg["enabled"] is not False and bool(pcfg["regions"])
                and (args.poi == "yes" or args.mode == "daily"))  # 盤中快照不抓（只佈署上一次日更的結果）
    old_p = poi.read_index(poi.out_dir(out))
    fcfg = food.load_cfg(read_json(root / "config" / "poi_extra.json"))
    plan_food = (not args.offline and args.food != "no" and fcfg["enabled"] is not False and bool(pcfg["regions"])
                 and (args.food == "yes" or (args.mode == "daily" and food.due(fcfg, root, now))))
    kcfg = parking.load_cfg(read_json(root / "config" / "parking.json"))
    plan_park = (not args.offline and args.food != "no" and kcfg["enabled"] is not False and bool(pcfg["regions"])
                 and (args.food == "yes" or (args.mode == "daily" and parking.due(kcfg, root, now))))
    prog = Progress(2 + (0 if args.offline else 7) + (1 if full else 0) + 3 * int(plan_funds) + 3 * int(plan_news) + int(plan_brokers) + int(plan_weather) + int(plan_fnp)
                    + int(plan_poi) + int(plan_food) + int(plan_park))
    status, problems = {}, []
    src = {"yahoo": {"ok": 0, "fail": 0, "errors": []}, "fred": {"ok": 0, "fail": 0, "errors": []},
           "calendar": {"ok": False, "error": None, "note": None}, "news": {"ok": None, "errors": 0},
           "funds": {"ok": None, "errors": []}, "navhist": {"ok": None, "error": None}, "rates": {"ok": None},
           "brokers": {"ok": None, "error": None, "updated": (old_b or {}).get("updated")},
           "weather": {"ok": None, "error": None, "updated": (old_w or {}).get("updated")},
           "fnp": {"ok": None, "error": None, "updated": (old_g or {}).get("updated")},
           "poi": {"ok": None, "error": None, "updated": (old_p or {}).get("updated"), "summary": (old_p or {}).get("summary")},
           "poi_extra": {"ok": None, "error": None, "updated": (food.read_doc(root) or {}).get("updated")},
           "parking": {"ok": None, "error": None, "updated": (parking.read_doc(root) or {}).get("updated")}}

    auto_events = read_json(sdir / "calendar_cache.json") or []
    if not isinstance(auto_events, list):
        auto_events = []

    quotes = [s for s in cfg["symbols"] if s.get("yahoo")]
    from_fred = {s["id"]: s["from_fred"] for s in cfg["symbols"] if s.get("from_fred")}

    if not args.offline:
        prog.stage("報價（Yahoo）", len(quotes))
        for k, s in enumerate(quotes, 1):
            prog.tick(k, s["id"])
            try:
                bars, info, used = fetch.fetch_symbol(s, daily.get(s["id"], []), today,
                                                      full=s["id"] in ta_ids and len(hl.get(s["id"], {})) < stockta.HL_MIN)
                hlmap = info.pop("hl", None)
                if hlmap and s["id"] in track | ta_ids:
                    hl.setdefault(s["id"], {}).update(hlmap)
                daily[s["id"]] = merge_bars(daily.get(s["id"]), bars)
                status[s["id"]] = dict(info, ok=True, symbol=used)
                src["yahoo"]["ok"] += 1
            except SourceError as e:
                status[s["id"]] = {"ok": False, "error": str(e)}
                src["yahoo"]["fail"] += 1
                src["yahoo"]["errors"].append("%s：%s" % (s["id"], e))
            time.sleep(args.pause)
            if src["yahoo"]["fail"] > len(quotes) * (1 - MIN_OK_RATIO):
                break  # 失敗已過半，不必再逐一重試
        if src["yahoo"]["ok"] < len(quotes) * MIN_OK_RATIO:
            log("[失敗] 報價只成功 %d／%d 項，視為整體失敗，網站資料維持原樣。" % (src["yahoo"]["ok"], len(quotes)))
            for m in src["yahoo"]["errors"][:8]:
                log("  - " + m)
            return 1

        prog.stage("貴金屬現貨（XAUUSD 等）")
        problems += spot.update([s for s in cfg["symbols"] if s.get("spot")], daily, status, now, TZ, pause=args.pause)

        everything = args.mode == "daily" or not fred
        todo = [f for f in cfg["fred"] if everything or f["id"] in from_fred.values()]  # 盤中快照只更新「當成報價用」的序列
        prog.stage("總經（FRED）", len(todo))
        for k, f in enumerate(todo, 1):
            prog.tick(k, f["id"])
            try:
                start = (today - timedelta(days=KEEP_DAYS if (everything or not fred.get(f["id"])) else 45)).isoformat()
                fred[f["id"]] = merge_bars(fred.get(f["id"]), fetch.fred_series(f["id"], start))
                src["fred"]["ok"] += 1
            except SourceError as e:
                src["fred"]["fail"] += 1
                src["fred"]["errors"].append("%s：%s" % (f["id"], e))
            time.sleep(args.pause)
        if everything:
            prog.stage("台灣總經（國發會）")
            ndc_cols = {i["id"]: i["col"] for i in intl.get("indicators", []) if i.get("src") == "ndc"}
            if ndc_cols:
                try:
                    for iid, pts in fetch.fetch_ndc(ndc_cols, intl.get("ndc_csv")).items():
                        fred["NDC_" + iid] = merge_bars(fred.get("NDC_" + iid), pts)
                    src["fred"]["ok"] += 1
                except Exception as e:  # 台灣總經是加分項，任何錯誤都不能拖垮整個更新
                    src["fred"]["fail"] += 1
                    src["fred"]["errors"].append("國發會景氣指標：%s（台灣總經沿用上次資料）" % str(e)[:140])
        prog.stage("法人買賣超與夜盤")
        try:
            problems += chips.update_inst(inst, today, now, pause=args.pause)
        except Exception as e:  # 籌碼是加分項：任何錯誤都不拖垮整個更新
            problems.append("三大法人：%s" % str(e)[:140])
        if args.mode == "daily" or 5 <= now.hour < 15:  # 夜盤收盤後（05:00）到下午才有新資料，其餘時間沿用快取
            try:
                got = chips.fetch_night()
                if got:
                    night = got
                    atomic_write(sdir / "night_cache.json", json.dumps(got, ensure_ascii=False) + "\n")
                elif args.mode == "daily" and today.weekday() < 5:
                    problems.append("夜盤：期交所資料裡找不到台指期盤後時段（沿用上次）")
            except Exception as e:
                problems.append("夜盤：%s" % str(e)[:140])
        prog.stage("經濟日曆")
        try:
            auto_events, note = fetch.fetch_calendar()
            src["calendar"]["ok"] = True
            src["calendar"]["note"] = note  # 下週資料常常還沒發布，只記錄、不算失敗
            atomic_write(sdir / "calendar_cache.json", json.dumps(auto_events, ensure_ascii=False) + "\n")
        except (SourceError, ValueError, OSError) as e:
            src["calendar"]["error"] = str(e)[:200]
    else:
        src["calendar"]["ok"] = bool(auto_events)

    # 沒有 Yahoo 報價、改用 FRED 序列的標的（例如 2 年期殖利率）
    for sid, fid in from_fred.items():
        if fred.get(fid):
            daily[sid] = merge_bars(daily.get(sid), fred[fid])
            status.setdefault(sid, {"ok": True, "symbol": "FRED:" + fid})

    feed_events, feed_cache = [], sdir / "feeds_cache.json"
    if ccfg["feeds"] and not args.offline:
        feed_events, fwarn = events.fetch_feeds(ccfg["feeds"], today)
        if fwarn and not feed_events:  # 全部訂閱都失敗：沿用上一次成功的內容
            feed_events = read_json(feed_cache) or []
        elif feed_events:
            atomic_write(feed_cache, json.dumps(feed_events, ensure_ascii=False) + "\n")
        problems += ["日曆" + w for w in fwarn]
    elif ccfg["feeds"]:
        feed_events = read_json(feed_cache) or []
    rates_doc = None
    if not args.offline:
        prog.stage("利率預期（Kalshi、聯邦基金期貨）")
        try:  # 加值資料：失敗就沿用上一版，不影響其他資料
            rates_doc, rwarn = ratesprob.build(rcfg, fred.get("DFEDTARU"), today, now)
            src["rates"] = {"ok": True, "poly": rates_doc["poly"]["ok"], "futures": rates_doc["futures"]["ok"]}
            problems += rwarn
        except (SourceError, ValueError, KeyError, TypeError, OSError) as e:
            src["rates"] = {"ok": False}
            problems.append("利率預期失敗，沿用上一版：%s" % str(e)[:140])
    if not args.offline and bcfg.get("currencies"):
        prog.stage("銀行牌告匯率（玉山）")
        try:  # 加值資料：失敗就沿用上一次抓到的（存在 data/series/bankfx_cache.json），不影響其他資料
            bq, bwhen = bankfx.fetch()
            bank_doc, bwarn = bankfx.build(bcfg, bq, daily, now, bwhen)
            atomic_write(sdir / "bankfx_cache.json", json.dumps(bank_doc, ensure_ascii=False) + "\n")
            problems += bwarn
        except (SourceError, ValueError, KeyError, TypeError, OSError) as e:
            problems.append("銀行牌告匯率失敗，沿用上次：%s" % str(e)[:300])
            bank_doc = read_json(sdir / "bankfx_cache.json")
    elif bcfg.get("currencies"):
        bank_doc = read_json(sdir / "bankfx_cache.json")
    prog.stage("整理成網站資料")
    docs = build.build_all(cfg, daily, fred, auto_events, manual, status, today, ccfg, feed_events, intl)
    chips_doc = chips.build_chips(inst, daily.get("twii"), night, read_json(root / "config" / "chips.json"))
    if chips_doc:
        docs["chips"] = chips_doc
    if bank_doc:
        docs["bankfx"] = bank_doc
    ta_doc = stockta.build(cfg, daily, hl, now, status)
    if ta_doc:
        docs["stocks_ta"] = ta_doc
    outlook_doc = outlook.build_outlook(ocfg, hl, today)
    if outlook_doc:
        docs["outlook"] = outlook_doc

    if rates_doc:
        docs["rates"] = rates_doc

    # ---------- 基金（加值資料：失敗就保留上一版） ----------
    ids_path = sdir / "fund_ids.json"
    prev_ids = read_json(ids_path) or {}
    old_funds = read_json(out / "funds.json")
    want_funds = not args.offline and args.funds != "no" and (args.funds == "yes" or args.mode == "daily" or not old_funds)
    if want_funds:
        prog.stage("基金（台壽、南山）", 2)
        raw = {}
        for k, (co, fn) in enumerate((("tlife", funds.fetch_tlife), ("nanshan", funds.fetch_nanshan)), 1):
            prog.tick(k - 1, funds.CO[co])
            try:
                raw[co] = fn()
            except (SourceError, ValueError, OSError) as e:
                raw[co] = None
                src["funds"]["errors"].append("基金（%s）：%s" % (funds.CO[co], str(e)[:160]))
        if None in raw.values() and old_funds:
            src["funds"]["ok"] = False  # 只成功一家：統計會失真，整組保留上一版
        else:
            try:
                fdocs, new_ids, _ = funds.build(raw, theme_cfg, daily, cfg["symbols"], prev_ids, watch, today, navs)
                docs.update(fdocs)
                prev_ids.update(new_ids)
                atomic_write(ids_path, json.dumps(prev_ids, ensure_ascii=False, separators=(",", ":")) + "\n")
                src["funds"]["ok"] = True
            except (SourceError, ValueError, KeyError) as e:
                src["funds"]["ok"] = False
                src["funds"]["errors"].append("基金整理失敗：%s" % str(e)[:160])
        problems += src["funds"]["errors"]
        nav_errs = []
        for co, (_, co_name, *_) in navhist.SRC.items():  # 加值資料（技術指標用）：失敗就沿用上一版
            prog.stage("%s基金歷史淨值" % co_name)
            if not raw.get(co):
                continue
            name = "funds_%s_nav" % co
            try:
                docs[name], nav_note, nav_warn = navhist.update(read_json(out / (name + ".json")), raw[co], today, now, pause=args.pause, on_item=prog.tick, co=co)
                nav_errs += nav_warn
                prog.note(nav_note)
            except (SourceError, ValueError, KeyError, TypeError) as e:
                nav_errs.append("%s歷史淨值失敗，沿用上一版：%s" % (co_name, str(e)[:140]))
        src["navhist"] = {"ok": not nav_errs, "error": "；".join(nav_errs) or None}
        problems += nav_errs
    elif old_funds:  # 這次不更新基金，但代理指數走勢要跟著報價更新太貴；沿用上一版即可
        src["funds"]["ok"] = None

    # ---------- 新聞（加值資料） ----------
    old_news = read_json(out / "news.json")
    themes_for_news = [t for t in theme_cfg["themes"]]
    want_news = not args.offline and args.news != "no" and (args.news == "yes" or args.mode == "daily" or not old_news
                                                              or stale(old_news, NEWS_MAX_AGE, now))
    if want_news:
        prog.stage("新聞（Google News）", len(news.wanted(cfg, themes_for_news, theme_cfg.get("groups", []))))
        try:
            ndoc, nerr = news.refresh(cfg, themes_for_news, old_news, pause=min(args.pause, 0.3), groups=theme_cfg.get("groups", []),
                                      on_item=lambda k, key: prog.tick(k, key))
            docs["news"] = ndoc
            src["news"] = {"ok": True, "errors": len(nerr)}
        except SourceError as e:
            src["news"] = {"ok": False, "errors": 1}
            log("[提醒] 新聞更新失敗，沿用上一版：%s" % str(e)[:120])

    # ---------- 「新聞」頁（主題彙整，保存 30 天）；和上面的標的新聞一起更新 ----------
    if want_news:
        old_nf = read_json(out / "newsfeed.json")
        ncfg = newsfeed.load_cfg(root / "config" / "news_topics.json")
        prog.stage("新聞彙整（主題標籤）", newsfeed.total_requests(ncfg))
        try:
            expired = []
            nfdoc, nferr, n_ai = newsfeed.refresh(ncfg, old_nf, now, pause=min(args.pause, 0.3), on_item=lambda k, key: prog.tick(k, key),
                                                  api_key=os.environ.get("ANTHROPIC_API_KEY") or None, expired=expired)
            docs["newsfeed"] = nfdoc
            try:  # 超過保存天數的新聞依月份封存（平常不載入，新聞頁按「看更早的新聞」才讀）
                newsfeed.update_archive(out / newsfeed.ARCHIVE_DIR, expired, nfdoc["topics"], now)
            except OSError as e:
                nferr.append("新聞封存寫入失敗：%s" % str(e)[:80])
            src["newsfeed"] = {"ok": True, "errors": len(nferr), "items": len(nfdoc["items"]), "ai": n_ai if nfdoc["ai"] else None}
            problems += nferr[:3]
        except SourceError as e:
            src["newsfeed"] = {"ok": False, "errors": 1}
            log("[提醒] 新聞彙整失敗，沿用上一版：%s" % str(e)[:120])

    # ---------- 重大新聞（每類都抓最新的，有沒有市場影響都收；舊的依月份保存供回測） ----------
    mcfg = majornews.load_cfg(read_json(root / "config" / "major_news.json"))
    if mcfg["enabled"] and mcfg["types"]:
        try:
            if want_news:
                prog.stage("重大新聞（戰爭、關貿、金融、天災…）")
                weights = newsfeed.load_cfg(root / "config" / "news_topics.json")["hot"]["sources"]
                docs["major"], merr = majornews.refresh(out, mcfg, cfg, daily, weights, now, pause=min(args.pause, 0.3))
                problems += merr[:3]
            elif majornews.months(out):  # 沒抓新聞的這次：新聞沿用，漲跌跟著最新報價重算
                docs["major"] = majornews.build(out, mcfg, cfg, daily, now)
                docs["major"]["updated"] = (read_json(out / "major.json") or docs["major"])["updated"]
            if docs.get("major"):
                src["major"] = {"ok": True, "items": len(docs["major"]["items"]), "newest": {t["id"]: t["newest"] for t in docs["major"]["types"]}}
        except (SourceError, ValueError, KeyError, TypeError, IndexError, AttributeError, OSError) as e:  # 加值資料：失敗保留上一版
            src["major"] = {"ok": False, "error": str(e)[:200]}
            problems.append("重大新聞：" + str(e)[:160])

    # ---------- 重大事件與事後影響（用現有日線計算，不另外連網；要在新聞彙整之後） ----------
    icfg = impact.load_cfg(read_json(root / "config" / "impact.json"))
    if icfg["enabled"] and icfg["events"]:
        try:
            px_path = sdir / impact.PX_FILE
            px = impact.keep_px(icfg, daily, impact.load_px(px_path))
            impact.save_px(px_path, px)
            nf = docs.get("newsfeed") or read_json(out / "newsfeed.json") or {}
            mj = docs.get("major") or read_json(out / "major.json") or {}
            pool = (nf.get("items") or []) + [dict(it, tg=["world"]) for it in mj.get("items", [])]
            auto = majornews.auto_events(out, mcfg, icfg["events"], now) if mcfg["enabled"] else []
            idoc = impact.build(icfg, cfg, daily, px, pool, read_json(out / "impact.json"), now, auto, [{"id": t["id"], "name": t["name"]} for t in mcfg["types"]])
            docs["impact"] = idoc
            src["impact"] = {"ok": True, "events": len(idoc["events"]), "no_data": [e["id"] for e in idoc["events"] if not e["rows"]]}
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError) as e:  # 加值資料：失敗保留上一版
            src["impact"] = {"ok": False, "error": str(e)[:200]}
            problems.append("重大事件影響：" + str(e)[:160])

    # ---------- 不動產經紀業名冊（給 CRM；加值資料：失敗保留上一版） ----------
    if plan_brokers:
        prog.stage("不動產經紀業名冊（桃園市）", len(brokers.DATASETS))
        try:
            bdoc = brokers.build(brokers.fetch(), now)
            old_n = len((old_b or {}).get("brokers") or [])
            if old_n and len(bdoc["brokers"]) < old_n * 0.7:
                raise SourceError("筆數從 %d 掉到 %d，先不更新" % (old_n, len(bdoc["brokers"])))
            docs["re_brokers"] = bdoc
            src["brokers"].update(ok=True, updated=bdoc["updated"], count=bdoc["counts"]["brokers"], branches=bdoc["counts"]["branches"],
                                  branches_geo=bdoc["counts"]["branches_with_coords"], geo_version=bdoc["geo"]["source"]["version"])
            if bdoc["geo"].get("error"):
                problems.append("門牌座標：" + bdoc["geo"]["error"][:160])
        except (SourceError, ValueError, KeyError) as e:
            src["brokers"].update(ok=False, error=str(e)[:200])
            problems.append("經紀業名冊：" + str(e)[:160])

    # ---------- 天氣預報（給 CRM 排拜訪；加值資料：失敗保留上一版，updated 不變，CRM 依時間標示過期） ----------
    if plan_weather:
        prog.stage("天氣預報（Open-Meteo）")
        try:
            wdoc = weather.refresh(wcfg, now)
            docs["weather"] = wdoc
            src["weather"].update(ok=True, updated=wdoc["updated"], locations=len(wdoc["locations"]), days=len(wdoc["locations"][0]["days"]), air=wdoc["air"])
            if not wdoc["air"]["ok"]:
                problems.append("空氣品質：" + wdoc["air"]["error"])
        except (SourceError, ValueError, KeyError, TypeError) as e:
            src["weather"].update(ok=False, error=str(e)[:200])
            problems.append("天氣預報：" + str(e)[:160])

    # ---------- 國有財產署標售（給 CRM 案源管理；加值資料：失敗保留上一版） ----------
    if plan_fnp:
        prog.stage("國有財產署標售", len(fnp.SETS))
        try:
            gdoc = fnp.refresh(fnp_cfg, now)
            docs["fnp"] = gdoc
            src["fnp"].update(ok=True, updated=gdoc["updated"], count=len(gdoc["items"]), counts=gdoc["counts"])
        except (SourceError, ValueError, KeyError, TypeError) as e:
            src["fnp"].update(ok=False, error=str(e)[:200])
            problems.append("國產署標售：" + str(e)[:160])

    # ---------- 地圖機能：舊格式格子補小類（不連網；分類規則或欄位改版後，還沒重抓的格子先用類型＋店名換成新格式） ----------
    if (plan_poi or plan_food or plan_park) and old_p:
        try:
            n_up = poi.upgrade(pcfg, out, now)
            if n_up:
                log("地圖機能：%d 格換成新格式（小類）" % n_up)
        except (ValueError, KeyError, TypeError, OSError) as e:
            problems.append("地圖機能升級：" + str(e)[:160])

    # ---------- 地圖機能補充來源（在地美食；每月重做一次，併進格子時和 OSM 去重） ----------
    if plan_food:
        prog.stage("地圖機能補充（觀光署餐飲、食藥署餐飲場所）")
        try:
            fres = food.refresh(fcfg, pcfg, root, now)
            src["poi_extra"].update(ok=fres.get("ok"), updated=fres.get("updated"), count=fres.get("count"), merged=fres.get("merged"),
                                    sources={k: {kk: vv for kk, vv in v.items() if kk in ("ok", "rows", "error", "kept_old", "version")} for k, v in fres["sources"].items()})
            if fres["errors"]:
                src["poi_extra"]["error"] = fres["errors"][0][:200]
                problems += ["地圖機能補充：" + m[:160] for m in fres["errors"][:3]]
        except (SourceError, ValueError, KeyError, TypeError, OSError) as e:
            src["poi_extra"].update(ok=False, error=str(e)[:200])
            problems.append("地圖機能補充：" + str(e)[:160])

    # ---------- 停車補充點（桃園市政府開放資料；每週重抓一次，1 個請求） ----------
    if plan_park:
        prog.stage("停車補充（桃園市政府 停車率 路外、路邊）")
        try:
            kres = parking.refresh(kcfg, pcfg, root, now)
            src["parking"].update({k: v for k, v in kres.items() if k in ("ok", "error", "updated", "count")})
            if not kres.get("ok"):
                problems.append("停車補充：" + str(kres.get("error"))[:160] + "（沿用舊的）")
        except (SourceError, ValueError, KeyError, TypeError, OSError) as e:
            src["parking"].update(ok=False, error=str(e)[:200])
            problems.append("停車補充：" + str(e)[:160])

    # ---------- 地圖機能（OSM POI，給 CRM；加值資料：每格各自更新，失敗的格子保留舊檔） ----------
    if plan_poi:
        due = len(poi.plan(pcfg, (old_p or {}).get("tiles") or {}, now))
        prog.stage("地圖機能（OpenStreetMap，補過期格）", min(due, pcfg["max_tiles_per_run"]))
        try:
            pres = poi.refresh(pcfg, out, now, on_item=lambda k, key: prog.tick(k, key))
            src["poi"].update(ok=not pres["failed"], updated=pres["updated"], summary=pres["summary"], fetched=len(pres["fetched"]),
                              failed=len(pres["failed"]), due=pres["due"], stopped=pres["stopped"])
            if pres["errors"]:
                src["poi"]["error"] = pres["errors"][0][:200]
                problems += ["地圖機能：" + m[:160] for m in pres["errors"][:3]]
        except (SourceError, ValueError, KeyError, TypeError, OSError) as e:
            src["poi"].update(ok=False, error=str(e)[:200])
            problems.append("地圖機能：" + str(e)[:160])

    prog.stage("寫入檔案")
    for name, obj in docs.items():
        write_pair(out / (name + ".json"), obj, "data/site/%s.json" % name)
    for k in ("yahoo", "fred"):
        problems += src[k]["errors"]
    if src["calendar"]["error"]:
        problems.append("日曆：" + src["calendar"]["error"])
    ends = {i: rows[-1][0].isoformat() for i, rows in daily.items() if rows}
    meta = {"schema": 2, "generated_at": now.isoformat(timespec="seconds"), "mode": "offline" if args.offline else args.mode,
            "sources": src, "problems": problems[:20], "latest": {"twii": ends.get("twii"), "spx": ends.get("spx")}}
    write_pair(out / "meta.json", meta, "data/site/meta.json")
    save_series(sdir / "daily.csv", daily, "close")
    save_series(sdir / "fred.csv", fred, "value")
    save_series(sdir / "fund_nav.csv", navs, "nav")
    if inst:
        chips.save_inst(sdir / "inst.csv", inst)
    if hl:
        outlook.save_hl(sdir / "hl.csv", hl)

    n_t = sum(len(g["tiles"]) for g in docs["overview"]["groups"])
    extra = ""
    if "funds" in docs:
        extra += "；基金 台壽 %d・南山 %d 檔" % tuple(docs["funds"]["companies"].get(c, {}).get("count", 0) for c in ("tlife", "nanshan"))
    if "news" in docs:
        extra += "；新聞 %d 組" % len(docs["news"]["items"])
    if "newsfeed" in docs:
        extra += "；新聞頁 %d 則（重點 %d）" % (len(docs["newsfeed"]["items"]), sum(1 for i in docs["newsfeed"]["items"] if i.get("hot")))
    prog.done()
    log("完成（%s，%d 秒）：市場方塊 %d 個、趨勢圖 %d 張、總經 %d 項、行事曆 %d 筆；氣氛：%s%s"
        % (meta["mode"], round(time.time() - t_start), n_t, len(docs["trends"]["charts"]), len(docs["macro"]), len(docs["calendar"]), docs["overview"]["mood"]["label"], extra))
    for m in problems[:10]:
        log("[警告] " + m)
    return 2 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
